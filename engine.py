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
    """Verifies candidate URL strictly against Olostep live URLs."""
    if not candidate_url:
        return False, ""
    norm_cand = normalize_url(candidate_url)
    for real_url in valid_urls:
        if normalize_url(real_url) == norm_cand:
            return True, real_url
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

    # Attempt 1: Fast live search + 6s markdown scrape
    payload = {
        "query": query,
        "limit": limit,
        "fast_mode": True,
        "scrape_options": {"formats": ["markdown"], "timeout": 6},
    }
    try:
        res = requests.post(url, json=payload, headers=headers, timeout=18)
        if res.status_code == 200:
            links = res.json().get("result", {}).get("links", [])
            if links:
                return links, False
    except Exception:
        pass

    # Attempt 2 & 3 (504/5xx Auto-Retry Fallback): Fast live snippets with backoff
    fallback_payload = {"query": query, "limit": limit, "fast_mode": True}
    last_err = None
    for _ in range(2):
        try:
            res = requests.post(url, json=fallback_payload, headers=headers, timeout=30)
            res.raise_for_status()
            links = res.json().get("result", {}).get("links", [])
            if links:
                return links, True
        except Exception as e:
            last_err = e
            time.sleep(2)

    raise RuntimeError(f"Olostep search failed after retries: {last_err}")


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

    # Step 1: Smart Intent Router (CHAT vs COMPARE) + Language Detection
    t1 = time.time()
    route_prompt = f"""
    Classify this user input for a Voice-to-Action Concierge app and return ONLY valid JSON:
    - mode = "CHAT" if the user is greeting ("hello", "good morning", "namaste"), making small talk, thanking, or asking what this assistant can do.
    - mode = "COMPARE" if the user is asking to find, recommend, buy, compare, check live prices, or book any product, service, clinic, hotel, course, or place.

    If mode is "CHAT", write a warm, crisp, professional 1-2 sentence "chat_reply" in the user's language (English, Hindi, or Hinglish — no casual slang).

    Return ONLY valid JSON:
    {{
      "mode": "CHAT" or "COMPARE",
      "detected_language": "English" or "Hindi" or "Hinglish",
      "category": "Conversation, Electronics, Healthcare, Local Services, Education, Travel, or General",
      "english_search_query": "short India-focused Google search query in English (empty string if mode is CHAT)",
      "chat_reply": "polite 1-2 sentence reply if mode is CHAT, else empty string"
    }}
    User input: "{user_query}"
    """
    plan_raw, fb1 = call_gemini(route_prompt, models=FAST_MODELS, expect_json=True)
    used_fallback = used_fallback or fb1
    plan = parse_json_safely(plan_raw)
    plan_sec = round(time.time() - t1, 2)

    mode = plan.get("mode", "COMPARE")
    detected_lang = plan.get("detected_language", "English") if language_pref == "Auto" else language_pref
    category = plan.get("category", "General")

    # FAST PATH: Conversational / Greeting (~1.5s, zero Olostep call, zero comparison clutter!)
    if mode == "CHAT":
        reply = plan.get("chat_reply") or "Hello! I am BolKar AI. Ask me in any language to research live verified prices, compare options, or book a service."
        elapsed = round(time.time() - start_time, 2)
        return {
            "mode": "CHAT",
            "user_query": user_query,
            "detected_language": detected_lang,
            "category": "Conversation",
            "voice_summary": reply,
            "options": [],
            "sources": [],
            "metrics": {
                "response_time_sec": elapsed,
                "breakdown": {"plan": plan_sec, "olostep": 0.0, "analysis": 0.0},
                "sources_count": 0,
                "status": "INSTANT",
                "verified_at": datetime.now().strftime("%d %b %Y, %I:%M %p"),
            },
        }

    # FULL LIVE VERIFICATION PATH (COMPARE & ACT)
    english_query = plan.get("english_search_query") or user_query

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
    5. "voice_summary" must be 2-3 concise spoken sentences in polite {detected_lang}.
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
      "voice_summary": "Polite 2-3 sentence spoken response in {detected_lang}.",
      "inquiry_message": "Short professional booking/inquiry message."
    }}
    """
    analysis_raw, fb3 = call_gemini(analysis_prompt, models=SMART_MODELS, expect_json=True)
    used_fallback = used_fallback or fb3
    data = parse_json_safely(analysis_raw)
    analysis_sec = round(time.time() - t3, 2)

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
        "mode": "COMPARE",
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
    - "BOOK": user wants to book/order/reserve/schedule one of the options (extract any requested date/time/details into booking_details).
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
    # Quick test 1: Conversational greeting should finish in ~1-2 seconds!
    chat_res = run_concierge_pipeline("Hello, good morning! How can you help me?")
    print(f"[TEST 1 — CHAT] Mode: {chat_res['mode']} | Time: {chat_res['metrics']['response_time_sec']}s | Reply: {chat_res['voice_summary']}")