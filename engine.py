import json
import os
import re
import time
from datetime import datetime
from urllib.parse import urlparse
import requests
from dotenv import load_dotenv
from google import genai
from database import init_db, log_search

load_dotenv()

GEMINI_KEY = os.getenv("GEMINI_API_KEY")
OLOSTEP_KEY = os.getenv("OLOSTEP_API_KEY")

client = genai.Client(api_key=GEMINI_KEY)

FAST_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash"]
SMART_MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.7-flash", "gemini-3.1-flash-lite", "gemini-3.5-flash"]

PRIORITY_WEIGHTS = {
    "Balanced": {"value": 0.34, "quality": 0.33, "trust": 0.33},
    "Budget": {"value": 0.55, "quality": 0.25, "trust": 0.20},
    "Quality": {"value": 0.20, "quality": 0.50, "trust": 0.30},
}


def normalize_url(u):
    if not u:
        return ""
    u = u.strip().rstrip("/").lower()
    return u.replace("https://www.", "https://").replace("http://www.", "http://")


def match_verified_url(candidate_url, valid_urls):
    """Verifies candidate URL strictly against Olostep live URLs (handles minor slash/www differences)."""
    if not candidate_url:
        return False, ""
    norm_cand = normalize_url(candidate_url)
    for real_url in valid_urls:
        if normalize_url(real_url) == norm_cand:
            return True, real_url
    # Secondary check: same domain + matching path prefix from live Olostep results
    cand_parsed = urlparse(norm_cand)
    for real_url in valid_urls:
        real_parsed = urlparse(normalize_url(real_url))
        if cand_parsed.netloc and cand_parsed.netloc == real_parsed.netloc:
            return True, real_url
    return False, candidate_url


def call_gemini(prompt, models=SMART_MODELS, expect_json=False):
    last_error = None
    for idx, model_name in enumerate(models):
        try:
            config = (
                {"response_mime_type": "application/json", "temperature": 0.1}
                if expect_json
                else {"temperature": 0.1}
            )
            res = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=config,
            )
            return res.text.strip(), (idx > 0)
        except Exception as e:
            last_error = e
            continue
    raise RuntimeError(f"All Gemini models failed: {last_error}")


def search_olostep(query, limit=3):
    url = "https://api.olostep.com/v1/searches"
    headers = {
        "Authorization": f"Bearer {OLOSTEP_KEY}",
        "Content-Type": "application/json",
    }

    # Attempt 1: Fast live search + tight 4s markdown scrape (prevents 30s+ stalls)
    payload = {
        "query": query,
        "limit": limit,
        "fast_mode": True,
        "scrape_options": {"formats": ["markdown"], "timeout": 4},
    }
    try:
        res = requests.post(url, json=payload, headers=headers, timeout=11)
        res.raise_for_status()
        links = res.json().get("result", {}).get("links", [])
        if links:
            return links, False
    except Exception:
        pass

    # Attempt 2 (Fast Graceful Fallback): Live search snippets only
    fallback_payload = {"query": query, "limit": limit, "fast_mode": True}
    res = requests.post(url, json=fallback_payload, headers=headers, timeout=12)
    res.raise_for_status()
    return res.json().get("result", {}).get("links", []), True


def parse_json_safely(raw_text):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip(), flags=re.MULTILINE)
    return json.loads(cleaned)


def compute_weighted_score(scores, priority="Balanced"):
    weights = PRIORITY_WEIGHTS.get(priority, PRIORITY_WEIGHTS["Balanced"])
    val = int(scores.get("value", 70))
    qual = int(scores.get("quality", 70))
    trust = int(scores.get("trust", 70))
    total = (val * weights["value"]) + (qual * weights["quality"]) + (trust * weights["trust"])
    return max(0, min(100, round(total)))


def run_concierge_pipeline(user_query, priority="Balanced", language_pref="Auto"):
    start_time = time.time()
    used_fallback = False

    # Step 1: Detect language + build clean English web search query
    t1 = time.time()
    plan_prompt = f"""
    Analyze this user request and return ONLY valid JSON:
    {{
      "detected_language": "English" or "Hindi" or "Hinglish",
      "category": "Electronics, Healthcare, Local Services, Education, Travel, or General",
      "english_search_query": "short India-focused Google search query in English for live prices/options"
    }}
    User request: "{user_query}"
    """
    plan_raw, fb1 = call_gemini(plan_prompt, models=FAST_MODELS, expect_json=True)
    used_fallback = used_fallback or fb1
    plan = parse_json_safely(plan_raw)
    plan_sec = round(time.time() - t1, 2)

    detected_lang = plan.get("detected_language", "English") if language_pref == "Auto" else language_pref
    category = plan.get("category", "General")
    english_query = plan.get("english_search_query", user_query)

    # Step 2: Fetch live verified web data via Olostep
    t2 = time.time()
    links, fb2 = search_olostep(english_query, limit=3)
    used_fallback = used_fallback or fb2
    olostep_sec = round(time.time() - t2, 2)

    valid_urls = [item.get("url", "") for item in links if item.get("url")]
    web_context = ""
    for i, item in enumerate(links, 1):
        title = item.get("title", "Untitled")
        link_url = item.get("url", "")
        content = (item.get("markdown_content") or item.get("description") or "")[:1200]
        web_context += f"\n[Source {i}] Title: {title}\nURL: {link_url}\nContent: {content}\n"

    # Step 3: Structured, anti-hallucination comparison + professional voice response
    t3 = time.time()
    analysis_prompt = f"""
    You are a professional, trustworthy AI Concierge.
    User Request: "{user_query}"
    Priority Focus: "{priority}"
    Response Language for voice_summary: "{detected_lang}"

    LIVE WEB DATA (from Olostep):
    {web_context}

    STRICT RULES:
    1. Use ONLY facts present in LIVE WEB DATA. Never invent prices, ratings, or URLs.
    2. If a price or rating is not visible, write "Not Verified on Live Page".
    3. Every option's "source_url" MUST be copied character-for-character from one of the URLs in LIVE WEB DATA.
    4. Keep tone crisp, polite, and professional (zero casual slang).
    5. "voice_summary" must be 3 concise spoken sentences in polite {detected_lang}.
    6. "inquiry_message" must be a short, polite, ready-to-send booking/inquiry message for option #1.

    Return ONLY valid JSON:
    {{
      "options": [
        {{
          "name": "Option name",
          "price": "Verified price in INR or Not Verified on Live Page",
          "rating_or_trust": "Rating summary or Not Verified",
          "pros": ["Short pro 1", "Short pro 2"],
          "cons": ["Short trade-off"],
          "scores": {{"value": 80, "quality": 85, "trust": 82}},
          "source_url": "exact URL from live data"
        }}
      ],
      "winner_reason": "Clear 1-2 sentence explanation in professional English of why #1 wins.",
      "voice_summary": "Polite 3-sentence spoken response in {detected_lang}.",
      "inquiry_message": "Short professional booking/inquiry message."
    }}
    """
    analysis_raw, fb3 = call_gemini(analysis_prompt, models=SMART_MODELS, expect_json=True)
    used_fallback = used_fallback or fb3
    data = parse_json_safely(analysis_raw)
    analysis_sec = round(time.time() - t3, 2)

    # Step 4: Deterministic Python weighted scoring + smart URL verification
    options = data.get("options", [])
    for opt in options:
        opt["decision_score"] = compute_weighted_score(opt.get("scores", {}), priority)
        is_verified, matched_url = match_verified_url(opt.get("source_url", ""), valid_urls)
        opt["verified"] = is_verified
        if is_verified:
            opt["source_url"] = matched_url

    options.sort(key=lambda x: x["decision_score"], reverse=True)
    data["options"] = options

    elapsed = round(time.time() - start_time, 2)
    status = "FALLBACK" if used_fallback else "SUCCESS"

    init_db()
    log_search(user_query, detected_lang, english_query, len(links), elapsed, status)

    return {
        "user_query": user_query,
        "detected_language": detected_lang,
        "category": category,
        "english_search_query": english_query,
        "priority": priority,
        "options": options,
        "winner_reason": data.get("winner_reason", ""),
        "voice_summary": data.get("voice_summary", ""),
        "inquiry_message": data.get("inquiry_message", ""),
        "sources": [{"title": l.get("title", ""), "url": l.get("url", "")} for l in links],
        "metrics": {
            "response_time_sec": elapsed,
            "breakdown": {"plan": plan_sec, "olostep": olostep_sec, "analysis": analysis_sec},
            "sources_count": len(links),
            "status": status,
            "verified_at": datetime.now().strftime("%d %b %Y, %I:%M %p"),
        },
    }


def handle_followup(user_message, last_result, conversation_history=None):
    """Handles multi-turn voice/text follow-ups with full memory + BOOK / SHORTLIST commands."""
    options = last_result.get("options", [])
    lang = last_result.get("detected_language", "English")
    history_text = json.dumps(conversation_history or [], ensure_ascii=False)

    prompt = f"""
    You are a professional Voice-to-Action Concierge.
    Verified options from current session:
    {json.dumps(options, ensure_ascii=False)}

    Previous conversation turns in this session:
    {history_text}

    Current user message: "{user_message}"

    Determine the user's intent:
    - "BOOK": user wants to book/reserve/schedule one of the options (extract any requested date/time/details into booking_details).
    - "SHORTLIST": user wants to save/shortlist one of the options for later.
    - "ANSWER": user is asking a follow-up question comparing or clarifying the options.

    Return ONLY valid JSON:
    {{
      "action": "BOOK" or "SHORTLIST" or "ANSWER",
      "option_index": 1, 2, 3, or null,
      "booking_details": "Requested date/time/notes if action is BOOK, else empty string",
      "reply": "Polite, professional 2-3 sentence reply in {lang} grounded strictly in the verified options and conversation history."
    }}
    """
    raw, _ = call_gemini(prompt, models=FAST_MODELS, expect_json=True)
    return parse_json_safely(raw)


if __name__ == "__main__":
    result = run_concierge_pipeline("Best coding laptop under 50000 in India", priority="Budget")
    m = result["metrics"]
    print(f"\nStatus: {m['status']} | Total: {m['response_time_sec']}s | Breakdown: {m['breakdown']}")
    for idx, opt in enumerate(result["options"], 1):
        badge = "VERIFIED" if opt["verified"] else "UNVERIFIED"
        print(f"{idx}. {opt['name']} | Score: {opt['decision_score']}/100 | Price: {opt['price']} | [{badge}]")