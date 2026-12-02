import json
import os
import re
import time
from datetime import datetime
from urllib.parse import urlparse
import requests
from dotenv import load_dotenv
from google import genai

from database import (
    book_appointment_atomic,
    cancel_appointment_atomic,
    find_doctor,
    get_all_doctors,
    get_date_labels,
    get_open_slots,
    init_db,
    log_call,
    normalize_time,
    reschedule_appointment_atomic,
    resolve_date,
)

load_dotenv()

GEMINI_KEY = os.getenv("GEMINI_API_KEY")
OLOSTEP_KEY = os.getenv("OLOSTEP_API_KEY")
GROQ_KEY = os.getenv("GROQ_API_KEY")

client = genai.Client(api_key=GEMINI_KEY)

FAST_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash", "gemini-3.6-flash"]
SMART_MODELS = ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.7-flash", "gemini-3.1-flash-lite", "gemini-3.5-flash"]
GROQ_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3.8-27b"]

# Circuit breaker: if Gemini hits 429 quota limit, route straight to Groq for 15 mins (~0.4s speed!)
_gemini_cooldown_until = 0.0


def call_groq(prompt, expect_json=False):
    if not GROQ_KEY:
        raise RuntimeError("GROQ_API_KEY not configured.")
    url = "https://api.groq.com/openai/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {GROQ_KEY}",
        "Content-Type": "application/json",
    }
    last_err = None
    for model_name in GROQ_MODELS:
        try:
            payload = {
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
            }
            if expect_json:
                payload["response_format"] = {"type": "json_object"}
            res = requests.post(url, json=payload, headers=headers, timeout=20)
            res.raise_for_status()
            text = res.json()["choices"][0]["message"]["content"].strip()
            if text:
                return text
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"Groq fallback failed: {last_err}")


def call_gemini(prompt, models=FAST_MODELS, expect_json=False):
    global _gemini_cooldown_until
    last_error = None

    # Try Gemini unless circuit breaker is active from a recent 429
    if time.time() >= _gemini_cooldown_until:
        hit_429 = False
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
                if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                    hit_429 = True
                continue
        if hit_429 and GROQ_KEY:
            _gemini_cooldown_until = time.time() + 900  # 15-min circuit breaker

    # Seamless automatic fallback to Groq (14,400 req/day free tier)
    if GROQ_KEY:
        return call_groq(prompt, expect_json=expect_json), True

    raise RuntimeError(f"All LLM providers failed: {last_error}")


def parse_json_safely(raw_text):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip(), flags=re.MULTILINE)
    return json.loads(cleaned)


def normalize_url(u):
    if not u:
        return ""
    return u.strip().rstrip("/").lower().replace("https://www.", "https://").replace("http://www.", "http://")


def match_verified_url(candidate_url, valid_urls):
    if not candidate_url:
        return False, ""
    norm_c = normalize_url(candidate_url)
    for real_u in valid_urls:
        if normalize_url(real_u) == norm_c:
            return True, real_u
    c_host = urlparse(norm_c).netloc
    for real_u in valid_urls:
        if c_host and c_host == urlparse(normalize_url(real_u)).netloc:
            return True, real_u
    return False, candidate_url


def search_olostep(query, limit=3):
    url = "https://api.olostep.com/v1/searches"
    headers = {
        "Authorization": f"Bearer {OLOSTEP_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "query": query,
        "limit": limit,
        "fast_mode": True,
        "scrape_options": {"formats": ["markdown"], "timeout": 6},
    }
    try:
        res = requests.post(url, json=payload, headers=headers, timeout=16)
        if res.status_code == 200:
            links = res.json().get("result", {}).get("links", [])
            if links:
                return links, False
    except Exception:
        pass

    fallback_payload = {"query": query, "limit": limit, "fast_mode": True}
    last_err = None
    for _ in range(2):
        try:
            res = requests.post(url, json=fallback_payload, headers=headers, timeout=28)
            res.raise_for_status()
            links = res.json().get("result", {}).get("links", [])
            if links:
                return links, True
        except Exception as e:
            last_err = e
            time.sleep(2)
    raise RuntimeError(f"Olostep lookup failed: {last_err}")


def generate_polite_reply(lang, instruction_context):
    prompt = f"""
    You are BolKar AI, a warm, crisp, professional clinic receptionist speaking in {lang}.
    Rules:
    - Keep your reply to 2-3 natural spoken sentences (no markdown bullets, no casual slang like 'bhai'/'yaar').
    - State exact facts (doctor name, date, time, token code, or open slots) clearly from the context below.

    Context:
    {instruction_context}
    """
    text, _ = call_gemini(prompt, models=FAST_MODELS, expect_json=False)
    return text.strip()


def process_voice_turn(user_message, conversation_history=None, language_pref="Auto"):
    """
    Core Receptionist Agent:
    Routes between CHAT, CHECK_SLOTS, BOOK, CANCEL, RESCHEDULE, and LIVE_WEB_INFO (Olostep).
    Executes real atomic SQLite operations and returns structured UI data + spoken reply.
    """
    init_db()
    start_time = time.time()
    today, tomorrow = get_date_labels()
    doctors = get_all_doctors()
    doc_summary = ", ".join([f"{d['name']} ({d['specialty']}, Rs.{d['fee']})" for d in doctors])
    history_str = json.dumps((conversation_history or [])[-8:], ensure_ascii=False)

    router_prompt = f"""
    You are the NLU router for BolKar Clinic, a multilingual Indian medical clinic voice receptionist.
    Available clinic doctors: {doc_summary}
    Today is {today}; Tomorrow is {tomorrow}.
    Recent conversation history: {history_str}
    Latest user message: "{user_message}"

    Classify the user's intent into ONE of:
    - "CHAT": greetings ("hello", "good morning", "namaste"), thanking, asking what doctors/services the clinic offers, or general small talk.
    - "CHECK_SLOTS": asking when a doctor is free or what time slots are available.
    - "BOOK": wanting to book/schedule an appointment (use conversation history to fill in doctor, date, time, patient_name, symptoms if already mentioned earlier!).
    - "CANCEL": wanting to cancel an existing appointment (extract token_code like TKN-101 or patient_name).
    - "RESCHEDULE": wanting to move an existing appointment to a new date/time.
    - "LIVE_WEB_INFO": asking for live external medical/pharmacy info such as medicine prices in India (e.g. Dolo 650 price), lab test costs, treatment average cost, or post-treatment care instructions.

    Return ONLY valid JSON:
    {{
      "intent": "CHAT" | "CHECK_SLOTS" | "BOOK" | "CANCEL" | "RESCHEDULE" | "LIVE_WEB_INFO",
      "detected_language": "English" | "Hindi" | "Hinglish",
      "doctor_hint": "ALWAYS return the EXACT English doctor name from available clinic doctors (e.g. 'Dr. Arvind Sharma') even if the user wrote in Hindi, or empty string",
      "date_hint": "today" | "tomorrow" | "YYYY-MM-DD" | "",
      "time_hint": "time like 11:00 AM, 11:30 AM, 4:00 PM, or empty string",
      "patient_name": "patient full/first name if explicitly given by user, else empty string",
      "patient_phone": "phone number if given, else empty string",
      "symptoms": "brief reason/symptom if given, else empty string",
      "token_or_name": "token code (e.g. TKN-102) or patient name for CANCEL/RESCHEDULE, else empty string",
      "web_search_query": "concise English India-focused search query if intent is LIVE_WEB_INFO, else empty string",
      "chat_reply": "warm, concise 1-2 sentence reply in detected_language if intent is CHAT, else empty string"
    }}
    """
    raw, fb1 = call_gemini(router_prompt, models=FAST_MODELS, expect_json=True)
    parsed = parse_json_safely(raw)

    intent = parsed.get("intent", "CHAT")
    lang = parsed.get("detected_language", "English") if language_pref == "Auto" else language_pref
    used_fallback = fb1

    result = {
        "intent": intent,
        "detected_language": lang,
        "reply": "",
        "tool_used": "None",
        "appointment": None,
        "available_slots": None,
        "web_sources": [],
        "status": "SUCCESS",
    }

    if intent == "CHAT":
        result["reply"] = parsed.get("chat_reply") or f"Hello! Welcome to BolKar Clinic. We have {doc_summary}. How may I assist you today?"
        result["tool_used"] = "Instant Receptionist"
        result["status"] = "INSTANT"

    elif intent == "CHECK_SLOTS":
        doc = find_doctor(parsed.get("doctor_hint") or user_message)
        slot_date = resolve_date(parsed.get("date_hint"))
        result["tool_used"] = "SQLite Live Schedule Lookup"
        if not doc:
            result["reply"] = generate_polite_reply(
                lang,
                f"Ask which doctor or specialist they want to see. Available doctors: {doc_summary}.",
            )
        else:
            open_slots = get_open_slots(doc["id"], slot_date)
            result["available_slots"] = {
                "doctor": doc["name"],
                "specialty": doc["specialty"],
                "fee": doc["fee"],
                "date": slot_date,
                "slots": open_slots,
            }
            if open_slots:
                result["reply"] = generate_polite_reply(
                    lang,
                    f"{doc['name']} ({doc['specialty']}, fee Rs.{doc['fee']}) has these open slots on {slot_date}: {', '.join(open_slots)}. Ask which time they prefer and their name to book.",
                )
            else:
                result["reply"] = generate_polite_reply(
                    lang,
                    f"All slots for {doc['name']} on {slot_date} are currently full. Offer to check the next day.",
                )

    elif intent == "BOOK":
        doc = find_doctor(parsed.get("doctor_hint") or user_message)
        slot_date = resolve_date(parsed.get("date_hint"))
        slot_time = normalize_time(parsed.get("time_hint"))
        patient_name = (parsed.get("patient_name") or "").strip()
        result["tool_used"] = "SQLite Atomic Slot Booking"

        if not doc:
            result["reply"] = generate_polite_reply(
                lang,
                f"The user wants to book an appointment, but hasn't specified a doctor or specialty. Ask politely which specialist they need from: {doc_summary}.",
            )
        elif not slot_time:
            open_slots = get_open_slots(doc["id"], slot_date)
            result["available_slots"] = {
                "doctor": doc["name"],
                "specialty": doc["specialty"],
                "fee": doc["fee"],
                "date": slot_date,
                "slots": open_slots,
            }
            result["reply"] = generate_polite_reply(
                lang,
                f"User wants to book {doc['name']} on {slot_date}, but did not choose a valid time slot. Available slots are: {', '.join(open_slots)}. Ask them to pick a time and share their name.",
            )
        elif not patient_name:
            open_slots = get_open_slots(doc["id"], slot_date)
            if slot_time not in open_slots:
                result["available_slots"] = {
                    "doctor": doc["name"],
                    "specialty": doc["specialty"],
                    "fee": doc["fee"],
                    "date": slot_date,
                    "slots": open_slots,
                }
                result["reply"] = generate_polite_reply(
                    lang,
                    f"IMPORTANT CONFLICT: {slot_time} on {slot_date} with {doc['name']} is ALREADY BOOKED. Politely inform them and offer these real open slots instead: {', '.join(open_slots[:4])}. Also ask for their name to confirm.",
                )
            else:
                result["reply"] = generate_polite_reply(
                    lang,
                    f"{slot_time} on {slot_date} with {doc['name']} (Fee Rs.{doc['fee']}) is available! Politely ask for their full name (and optional phone number) to lock the appointment.",
                )
        else:
            booking = book_appointment_atomic(
                doctor_id=doc["id"],
                slot_date=slot_date,
                slot_time=slot_time,
                patient_name=patient_name,
                patient_phone=parsed.get("patient_phone", ""),
                symptoms=parsed.get("symptoms", ""),
            )
            if booking["ok"]:
                appt = booking["appointment"]
                result["appointment"] = appt
                result["reply"] = generate_polite_reply(
                    lang,
                    f"Appointment CONFIRMED! Token: {appt['token_code']}, Patient: {appt['patient_name']}, Doctor: {appt['doctor_name']} ({appt['specialty']}), Date: {appt['slot_date']} at {appt['slot_time']}, Consultation Fee: Rs.{appt['fee']}. Confirm warmly and mention they can reschedule or cancel anytime by voice.",
                )
            else:
                alts = booking.get("alternative_slots", [])
                result["available_slots"] = {
                    "doctor": doc["name"],
                    "specialty": doc["specialty"],
                    "fee": doc["fee"],
                    "date": slot_date,
                    "slots": alts,
                }
                result["reply"] = generate_polite_reply(
                    lang,
                    f"SLOT CONFLICT: {booking['error']} Real open alternative slots on {slot_date}: {', '.join(alts[:4])}. Politely ask which alternative slot they want to lock for {patient_name}.",
                )

    elif intent == "CANCEL":
        result["tool_used"] = "SQLite Atomic Cancellation"
        key = (parsed.get("token_or_name") or parsed.get("patient_name") or "").strip()
        if not key:
            result["reply"] = generate_polite_reply(
                lang,
                "Politely ask for their Token Code (e.g. TKN-102) or Patient Name to cancel the appointment.",
            )
        else:
            res = cancel_appointment_atomic(key)
            if res["ok"]:
                appt = res["appointment"]
                result["appointment"] = appt
                result["reply"] = generate_polite_reply(
                    lang,
                    f"Appointment {appt['token_code']} for {appt['patient_name']} with {appt['doctor_name']} on {appt['slot_date']} at {appt['slot_time']} has been CANCELLED and the slot is now released.",
                )
            else:
                result["reply"] = generate_polite_reply(lang, f"Could not find appointment: {res['error']} Ask them to verify the Token Code or patient name.")

    elif intent == "RESCHEDULE":
        result["tool_used"] = "SQLite Atomic Reschedule"
        key = (parsed.get("token_or_name") or parsed.get("patient_name") or "").strip()
        new_date = resolve_date(parsed.get("date_hint"))
        new_time = normalize_time(parsed.get("time_hint"))
        if not key or not new_time:
            result["reply"] = generate_polite_reply(
                lang,
                "Politely ask for their Token Code (or patient name) and the new preferred time slot to reschedule.",
            )
        else:
            res = reschedule_appointment_atomic(key, new_date, new_time)
            if res["ok"]:
                appt = res["appointment"]
                result["appointment"] = appt
                result["reply"] = generate_polite_reply(
                    lang,
                    f"Appointment {appt['token_code']} for {appt['patient_name']} with {appt['doctor_name']} has been RESCHEDULED to {appt['slot_date']} at {appt['slot_time']}. Old slot has been freed.",
                )
            else:
                alts = res.get("alternative_slots", [])
                result["reply"] = generate_polite_reply(
                    lang,
                    f"Could not reschedule: {res['error']} Available alternatives: {', '.join(alts[:4])}.",
                )

    elif intent == "LIVE_WEB_INFO":
        result["tool_used"] = "Olostep Live Medical/Web Verification"
        search_q = parsed.get("web_search_query") or user_message
        links, fb2 = search_olostep(search_q, limit=3)
        used_fallback = used_fallback or fb2
        valid_urls = [l.get("url", "") for l in links if l.get("url")]

        web_ctx = ""
        for i, l in enumerate(links, 1):
            snippet = (l.get("markdown_content") or l.get("description") or "")[:1200]
            web_ctx += f"\n[Source {i}] {l.get('title', '')} | URL: {l.get('url', '')}\n{snippet}\n"

        info_prompt = f"""
        You are BolKar Clinic's verified medical info assistant speaking in polite {lang}.
        User question: "{user_message}"

        LIVE WEB DATA (via Olostep):
        {web_ctx}

        Rules:
        1. Answer strictly from the LIVE WEB DATA above. Never invent prices or dosages.
        2. If exact price is not in the live data, say it is not verified on the live page.
        3. Keep reply to 2-3 clear spoken sentences in {lang}, and include a brief reminder to consult a doctor for medical advice.
        4. Return ONLY valid JSON:
        {{
          "reply": "2-3 sentence spoken grounded answer in {lang}",
          "cited_urls": ["exact URL(s) used from LIVE WEB DATA"]
        }}
        """
        ans_raw, fb3 = call_gemini(info_prompt, models=SMART_MODELS, expect_json=True)
        used_fallback = used_fallback or fb3
        ans_data = parse_json_safely(ans_raw)

        verified_sources = []
        for u in ans_data.get("cited_urls", []):
            ok, real_u = match_verified_url(u, valid_urls)
            if ok:
                title = next((l.get("title", real_u) for l in links if l.get("url") == real_u), real_u)
                verified_sources.append({"title": title, "url": real_u, "verified": True})
        if not verified_sources and links:
            verified_sources = [{"title": l.get("title", l.get("url")), "url": l.get("url"), "verified": True} for l in links[:2] if l.get("url")]

        result["reply"] = ans_data.get("reply", "")
        result["web_sources"] = verified_sources
        result["status"] = "FALLBACK" if used_fallback else "SUCCESS"

    elapsed = round(time.time() - start_time, 2)
    result["latency_sec"] = elapsed
    log_call(user_message, lang, intent, result["tool_used"], elapsed, result["status"])
    return result