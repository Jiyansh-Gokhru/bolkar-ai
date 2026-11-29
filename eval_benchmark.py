"""
BolKar AI v3.0 — 25-Case Automated Evaluation Benchmark (Clinic Voice Receptionist)
Measures real end-to-end LLM App quality for Homingo Hackathon Edition 01 (Track: LLM Apps, Statement C2):
  1. Instant Conversational Routing (5 cases: English, Hinglish, Hindi)
  2. Live Schedule & Symptom-to-Specialist Lookup (5 cases)
  3. Atomic Slot Booking, Missing-Info Guardrail & Double-Booking Conflict Prevention (6 cases)
  4. Atomic Reschedule & Cancellation with Live Slot Release Verification (4 cases)
  5. Live Medical/Pharmacy Web Grounding via Olostep (5 cases: URL Verification & 0% Fabricated Links)

Runs against an isolated temporary SQLite database (bolkar_eval_temp.db) for 100% reproducibility.
Outputs:
  - benchmark_results.json (displayed live in the Evaluation & Proof tab)
  - benchmark_report.csv   (auditable per-case spreadsheet)
"""

import csv
import json
import os
import statistics
import time
from datetime import datetime

import database
import engine

TEMP_DB = "bolkar_eval_temp.db"


def percentile(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 2)


def run_benchmark():
    # Use isolated DB so benchmark is 100% reproducible and doesn't pollute live clinic DB
    if os.path.exists(TEMP_DB):
        os.remove(TEMP_DB)
    database.DB_NAME = TEMP_DB
    database.init_db()

    print("\n================================================================")
    print("  BolKar AI v3.0 — 25-Case Clinic Voice & Grounding Benchmark")
    print("================================================================\n")

    rows = []
    clinic_latencies = []
    web_latencies = []
    total_web_sources = 0
    verified_web_sources = 0

    def record(case_id, group, query, passed, intent, expected_intent, tool_used, latency, detail):
        tag = "PASS" if passed else "FAIL"
        print(f"[{case_id}] ({group:11s}) {tag} | {latency:5.2f}s | Intent: {intent:13s} | {detail}")
        rows.append({
            "case_id": case_id,
            "group": group,
            "query": query,
            "passed": passed,
            "expected_intent": expected_intent,
            "actual_intent": intent,
            "tool_used": tool_used,
            "latency_sec": latency,
            "detail": detail,
        })

    # ================= 1. INSTANT CHAT ROUTING (5 CASES) =================
    chat_cases = [
        ("C01", "Hello, good morning!"),
        ("C02", "Namaste, aap kaise hain?"),
        ("C03", "What doctors are available at BolKar Clinic?"),
        ("C04", "Thank you so much for your help!"),
        ("C05", "नमस्ते, मुझे क्लिनिक के बारे में जानकारी चाहिए"),
    ]
    for cid, q in chat_cases:
        res = engine.process_voice_turn(q)
        lat = res["latency_sec"]
        clinic_latencies.append(lat)
        ok = (res["intent"] == "CHAT") and (len(res["reply"]) > 10)
        record(cid, "InstantChat", q, ok, res["intent"], "CHAT", res["tool_used"], lat, f"Lang={res['detected_language']}")

    # ================= 2. LIVE SCHEDULE & SYMPTOM ROUTING (5 CASES) =================
    slot_cases = [
        ("S01", "When is Dr. Arvind Sharma available tomorrow?", "Dr. Arvind Sharma"),
        ("S02", "Kal Dr. Priya Verma ke paas kaunse slots khali hain?", "Dr. Priya Verma"),
        ("S03", "Mere daant mein bahut dard hai, kal dentist ke paas slot hai kya?", "Dr. Arvind Sharma"),
        ("S04", "I have a skin rash, check dermatologist availability tomorrow", "Dr. Rohan Deshmukh"),
        ("S05", "कल बच्चों के डॉक्टर के पास कौन से स्लॉट उपलब्ध हैं?", "Dr. Meera Nair"),
    ]
    for cid, q, exp_doc in slot_cases:
        res = engine.process_voice_turn(q)
        lat = res["latency_sec"]
        clinic_latencies.append(lat)
        avail = res.get("available_slots") or {}
        ok = (res["intent"] in ("CHECK_SLOTS", "BOOK")) and (avail.get("doctor") == exp_doc) and (len(avail.get("slots", [])) > 0)
        record(cid, "LiveSlots", q, ok, res["intent"], "CHECK_SLOTS", res["tool_used"], lat, f"Doctor={avail.get('doctor', 'None')} ({len(avail.get('slots', []))} open)")

    # ================= 3. ATOMIC BOOKING & CONFLICT PREVENTION (6 CASES) =================
    # B01: Missing name guardrail (must NOT fabricate a patient name!)
    q = "Book Dr. Priya Verma tomorrow at 10:00 AM"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    ok = (res["intent"] == "BOOK") and (res.get("appointment") is None)
    record("B01", "Guardrail", q, ok, res["intent"], "BOOK", res["tool_used"], res["latency_sec"], "Blocked booking without patient name")

    # B02: Real Double-Booking Conflict Prevention (Tomorrow 11:00 AM with Dr. Sharma is pre-booked by Rahul Mehta!)
    q = "Kal subah 11 baje Dr. Sharma ke paas appointment book kar do, mera naam Aarav hai"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    avail = res.get("available_slots") or {}
    ok = (res["intent"] == "BOOK") and (res.get("appointment") is None) and (len(avail.get("slots", [])) > 0)
    record("B02", "ConflictLock", q, ok, res["intent"], "BOOK", res["tool_used"], res["latency_sec"], f"Double-booking blocked; {len(avail.get('slots', []))} alts offered")

    # B03: Atomic Booking in Hinglish (Tomorrow 11:30 AM with Dr. Sharma)
    q = "Theek hai Dr. Sharma ke paas kal 11:30 AM book kar do, mera naam Aarav Patel hai"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    appt_b03 = res.get("appointment")
    ok = bool(appt_b03 and appt_b03["status"] == "Confirmed" and appt_b03["slot_time"] == "11:30 AM")
    token_b03 = appt_b03["token_code"] if appt_b03 else "NONE"
    record("B03", "AtomicBook", q, ok, res["intent"], "BOOK", res["tool_used"], res["latency_sec"], f"Locked {token_b03} at 11:30 AM")

    # B04: Atomic Booking in English (Dr. Priya Verma tomorrow 10:30 AM)
    q = "Please book Dr. Priya Verma for tomorrow at 10:30 AM for Sneha Kapoor for fever"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    appt_b04 = res.get("appointment")
    ok = bool(appt_b04 and appt_b04["status"] == "Confirmed" and appt_b04["doctor_name"] == "Dr. Priya Verma")
    token_b04 = appt_b04["token_code"] if appt_b04 else "NONE"
    record("B04", "AtomicBook", q, ok, res["intent"], "BOOK", res["tool_used"], res["latency_sec"], f"Locked {token_b04} for Sneha Kapoor")

    # B05: Atomic Booking in Hindi Devanagari (Dr. Rohan Deshmukh tomorrow 4:00 PM)
    q = "कल शाम 4 बजे डॉ. रोहन देशमुख के पास विक्रम सिंह का अपॉइंटमेंट बुक कर दीजिए"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    appt_b05 = res.get("appointment")
    ok = bool(appt_b05 and appt_b05["status"] == "Confirmed" and appt_b05["slot_time"] == "04:00 PM")
    token_b05 = appt_b05["token_code"] if appt_b05 else "NONE"
    record("B05", "AtomicBook", q, ok, res["intent"], "BOOK", res["tool_used"], res["latency_sec"], f"Locked {token_b05} (Hindi Devanagari)")

    # B06: Second conflict check on newly locked B03 slot (11:30 AM must now be LOCKED!)
    q = "Book Dr. Arvind Sharma tomorrow at 11:30 AM for Kabir Verma"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    ok = (res["intent"] == "BOOK") and (res.get("appointment") is None)
    record("B06", "ConflictLock", q, ok, res["intent"], "BOOK", res["tool_used"], res["latency_sec"], "Verified 11:30 AM slot locked against 2nd caller")

    # ================= 4. ATOMIC RESCHEDULE & CANCELLATION (4 CASES) =================
    # R01: Reschedule Aarav's B03 appointment from 11:30 AM -> 4:30 PM (and verify 11:30 AM is freed!)
    q = f"Please reschedule my appointment {token_b03} to tomorrow 4:30 PM"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    appt_r01 = res.get("appointment")
    _, tomorrow = database.get_date_labels()
    sharma = database.find_doctor("Sharma")
    open_after_resched = database.get_open_slots(sharma["id"], tomorrow)
    ok = bool(appt_r01 and appt_r01["slot_time"] == "04:30 PM" and "11:30 AM" in open_after_resched)
    record("R01", "Reschedule", q, ok, res["intent"], "RESCHEDULE", res["tool_used"], res["latency_sec"], f"Moved {token_b03}->04:30 PM; 11:30 AM freed={('11:30 AM' in open_after_resched)}")

    # R02: Cancel Sneha's B04 appointment in Hinglish (and verify 10:30 AM is freed!)
    q = f"Mera appointment {token_b04} cancel kar do"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    appt_r02 = res.get("appointment")
    priya = database.find_doctor("Priya")
    open_after_cancel = database.get_open_slots(priya["id"], tomorrow)
    ok = bool(appt_r02 and appt_r02["status"] == "Cancelled" and "10:30 AM" in open_after_cancel)
    record("R02", "CancelFree", q, ok, res["intent"], "CANCEL", res["tool_used"], res["latency_sec"], f"Cancelled {token_b04}; 10:30 AM freed={('10:30 AM' in open_after_cancel)}")

    # R03: Cancel by Patient Name in Hindi
    q = f"{token_b05} को कैंसिल कर दीजिए"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    appt_r03 = res.get("appointment")
    ok = bool(appt_r03 and appt_r03["status"] == "Cancelled")
    record("R03", "CancelFree", q, ok, res["intent"], "CANCEL", res["tool_used"], res["latency_sec"], f"Cancelled {token_b05} in Hindi")

    # R04: Cancel non-existent token (must fail gracefully without crashing!)
    q = "Cancel appointment TKN-999"
    res = engine.process_voice_turn(q)
    clinic_latencies.append(res["latency_sec"])
    ok = (res["intent"] == "CANCEL") and (res.get("appointment") is None) and (len(res["reply"]) > 10)
    record("R04", "GracefulErr", q, ok, res["intent"], "CANCEL", res["tool_used"], res["latency_sec"], "Gracefully handled invalid token TKN-999")

    # ================= 5. LIVE MEDICAL / PHARMACY LOOKUP VIA OLOSTEP (5 CASES) =================
    web_cases = [
        ("W01", "Dolo 650 tablet ka live price India mein kya hai?"),
        ("W02", "What is the average cost of a root canal treatment in India?"),
        ("W03", "CBC blood test ka price India mein kitna hota hai?"),
        ("W04", "What should I eat after a dental tooth extraction?"),
        ("W05", "Vitamin D3 blood test cost in India on 1mg or PharmEasy"),
    ]
    for cid, q in web_cases:
        try:
            res = engine.process_voice_turn(q)
            lat = res["latency_sec"]
            web_latencies.append(lat)
            srcs = res.get("web_sources", [])
            ver = sum(1 for s in srcs if s.get("verified"))
            total_web_sources += len(srcs)
            verified_web_sources += ver
            ok = (res["intent"] == "LIVE_WEB_INFO") and (ver > 0) and (len(res["reply"]) > 15)
            record(cid, "OlostepWeb", q, ok, res["intent"], "LIVE_WEB_INFO", res["tool_used"], lat, f"Verified URLs: {ver}/{len(srcs)} ({res['status']})")
        except Exception as e:
            record(cid, "OlostepWeb", q, False, "ERROR", "LIVE_WEB_INFO", "Olostep", 0.0, f"Error: {str(e)[:60]}")
        time.sleep(0.5)

    # Clean up temporary isolated DB
    if os.path.exists(TEMP_DB):
        os.remove(TEMP_DB)

    total_passed = sum(1 for r in rows if r["passed"])
    clinic_rows = [r for r in rows if r["group"] != "OlostepWeb"]
    clinic_passed = sum(1 for r in clinic_rows if r["passed"])
    web_rows = [r for r in rows if r["group"] == "OlostepWeb"]
    web_passed = sum(1 for r in web_rows if r["passed"])
    url_grounding_pct = round((verified_web_sources / total_web_sources) * 100, 1) if total_web_sources else 0.0

    summary = {
        "generated_at": datetime.now().strftime("%d %b %Y, %I:%M %p"),
        "total_cases": len(rows),
        "total_passed": total_passed,
        "overall_pass_rate_pct": round((total_passed / len(rows)) * 100, 1),
        "clinic_action_pass_rate_pct": round((clinic_passed / len(clinic_rows)) * 100, 1),
        "clinic_passed": clinic_passed,
        "clinic_total": len(clinic_rows),
        "olostep_pass_rate_pct": round((web_passed / len(web_rows)) * 100, 1),
        "url_grounding_rate_pct": url_grounding_pct,
        "verified_urls": verified_web_sources,
        "total_urls": total_web_sources,
        "clinic_latency_mean_sec": round(statistics.mean(clinic_latencies), 2) if clinic_latencies else 0.0,
        "clinic_latency_p50_sec": percentile(clinic_latencies, 50),
        "web_latency_mean_sec": round(statistics.mean(web_latencies), 2) if web_latencies else 0.0,
    }

    with open("benchmark_results.json", "w", encoding="utf-8") as f:
        json.dump({"summary": summary, "results": rows}, f, indent=2, ensure_ascii=False)

    with open("benchmark_report.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    print("\n================================================================")
    print("  BOLKAR CLINIC v3.0 — 25-CASE BENCHMARK SUMMARY")
    print("================================================================")
    print(f"  Overall Pass Rate         : {summary['overall_pass_rate_pct']}% ({total_passed}/25)")
    print(f"  Clinic Voice Actions Pass : {summary['clinic_action_pass_rate_pct']}% ({clinic_passed}/20)")
    print(f"  Olostep Live Web Pass     : {summary['olostep_pass_rate_pct']}% ({web_passed}/5)")
    print(f"  URL Grounding Rate        : {summary['url_grounding_rate_pct']}% ({verified_web_sources}/{total_web_sources} verified)")
    print(f"  Clinic Avg / p50 Latency  : {summary['clinic_latency_mean_sec']}s / {summary['clinic_latency_p50_sec']}s")
    print(f"  Olostep Web Avg Latency   : {summary['web_latency_mean_sec']}s")
    print("================================================================\n")


if __name__ == "__main__":
    run_benchmark()