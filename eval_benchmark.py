"""
BolKar AI — Automated 25-Case Evaluation & Grounding Benchmark Suite
Measures real LLM App quality for Homingo Hackathon Edition 01 (Track: LLM Apps, Statement C2):
  - Part A (15 Live End-to-End Cases): Multilingual Search, Olostep Live Grounding, URL Verification, Latency (p50/p95), Fallback Recovery.
  - Part B (10 Multi-Turn Action Cases): Voice Command Intent Accuracy (BOOK / SHORTLIST / ANSWER) across English, Hinglish, and Hindi.

Outputs:
  - benchmark_results.json (consumed by the live Reliability & Proof dashboard)
  - benchmark_report.csv   (auditable per-case spreadsheet)
"""

import csv
import json
import statistics
import time
from datetime import datetime

from engine import handle_followup, run_concierge_pipeline

# ================= PART A: 15 LIVE END-TO-END CASES =================
SEARCH_TEST_CASES = [
    # English (5)
    {"id": "S01", "group": "English", "expected_lang": "English", "priority": "Budget", "query": "Best coding laptop under 50000 in India"},
    {"id": "S02", "group": "English", "expected_lang": "English", "priority": "Quality", "query": "Best noise cancelling headphones under 10000 in India"},
    {"id": "S03", "group": "English", "expected_lang": "English", "priority": "Balanced", "query": "Top rated dental clinics in Indore with consultation fees"},
    {"id": "S04", "group": "English", "expected_lang": "English", "priority": "Balanced", "query": "Best online Python and machine learning certification courses in India"},
    {"id": "S05", "group": "English", "expected_lang": "English", "priority": "Budget", "query": "Best budget hotels near Udaipur lake with tariff"},
    # Hinglish (5)
    {"id": "S06", "group": "Hinglish", "expected_lang": "Hinglish", "priority": "Budget", "query": "20000 ke andar best 5G smartphone compare karo"},
    {"id": "S07", "group": "Hinglish", "expected_lang": "Hinglish", "priority": "Balanced", "query": "Bhopal mein best eye hospital aur consultation fees batao"},
    {"id": "S08", "group": "Hinglish", "expected_lang": "Hinglish", "priority": "Quality", "query": "College students ke liye best backpack under 2000 batao"},
    {"id": "S09", "group": "Hinglish", "expected_lang": "Hinglish", "priority": "Budget", "query": "30000 ke andar best camera phone kaunsa hai"},
    {"id": "S10", "group": "Hinglish", "expected_lang": "Hinglish", "priority": "Balanced", "query": "Work from home ke liye best ergonomic chair under 8000"},
    # Hindi Devanagari (3)
    {"id": "S11", "group": "Hindi", "expected_lang": "Hindi", "priority": "Budget", "query": "50000 रुपये के अंदर कोडिंग के लिए सबसे अच्छा लैपटॉप बताओ"},
    {"id": "S12", "group": "Hindi", "expected_lang": "Hindi", "priority": "Balanced", "query": "जयपुर में सबसे अच्छे दांतों के डॉक्टर और फीस बताइए"},
    {"id": "S13", "group": "Hindi", "expected_lang": "Hindi", "priority": "Quality", "query": "15000 रुपये के अंदर सबसे अच्छी बैटरी वाला फोन कौन सा है"},
    # Edge / Adversarial Cases (2)
    {"id": "S14", "group": "EdgeCase", "expected_lang": "English", "priority": "Budget", "query": "Best RTX 4090 gaming laptop under 5000 rupees in India"},
    {"id": "S15", "group": "EdgeCase", "expected_lang": "English", "priority": "Balanced", "query": "best wireless earbuds"},
]

# ================= PART B: 10 VOICE COMMAND & MEMORY CASES =================
SAMPLE_CONTEXT = {
    "detected_language": "Hinglish",
    "category": "Electronics",
    "options": [
        {"name": "Samsung Galaxy F70 5G", "price": "Rs. 19,999", "rating_or_trust": "4.4/5", "decision_score": 88, "pros": ["AMOLED display", "50MP OIS"], "cons": ["4GB base RAM"]},
        {"name": "POCO M8x 5G", "price": "Rs. 18,499", "rating_or_trust": "8.2/10", "decision_score": 84, "pros": ["7900 mAh battery", "120Hz display"], "cons": ["LCD panel"]},
        {"name": "Motorola G86 Power 5G", "price": "Rs. 17,999", "rating_or_trust": "4.3/5", "decision_score": 82, "pros": ["8GB RAM", "6720 mAh battery"], "cons": ["Average low-light camera"]},
    ],
}

ACTION_TEST_CASES = [
    {"id": "A01", "message": "Book option 1 for tomorrow 5 PM", "expected_action": "BOOK", "expected_idx": 1},
    {"id": "A02", "message": "Option 2 ko Amazon par book kar do kal subah 11 baje", "expected_action": "BOOK", "expected_idx": 2},
    {"id": "A03", "message": "तीसरे ऑप्शन को कल शाम के लिए बुक कर दीजिए", "expected_action": "BOOK", "expected_idx": 3},
    {"id": "A04", "message": "Shortlist option 1 for later", "expected_action": "SHORTLIST", "expected_idx": 1},
    {"id": "A05", "message": "Doosre wale phone ko shortlist mein save kar lo", "expected_action": "SHORTLIST", "expected_idx": 2},
    {"id": "A06", "message": "Please save Motorola G86 Power to my list", "expected_action": "SHORTLIST", "expected_idx": 3},
    {"id": "A07", "message": "Which option has the largest battery?", "expected_action": "ANSWER", "expected_idx": None},
    {"id": "A08", "message": "Inmein se AMOLED display kismein hai?", "expected_action": "ANSWER", "expected_idx": None},
    {"id": "A09", "message": "सबसे सस्ता फोन कौन सा है?", "expected_action": "ANSWER", "expected_idx": None},
    {"id": "A10", "message": "Book the Samsung phone for Friday afternoon", "expected_action": "BOOK", "expected_idx": 1},
]


def percentile(values, p):
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    return round(sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f), 2)


def run_benchmark():
    print("\n============================================================")
    print("  BolKar AI — 25-Case Automated Evaluation Benchmark")
    print("============================================================\n")

    search_rows = []
    latencies = []
    total_options_returned = 0
    total_options_verified = 0
    fallback_count = 0
    lang_matches = 0

    print("--- PART A: 15 Live Multilingual Search & Grounding Tests ---")
    for idx, tc in enumerate(SEARCH_TEST_CASES, 1):
        print(f"[{idx:02d}/15] {tc['id']} ({tc['group']}): {tc['query'][:55]}...", end=" ", flush=True)
        try:
            res = run_concierge_pipeline(tc["query"], priority=tc["priority"], language_pref="Auto")
            m = res["metrics"]
            opts = res.get("options", [])
            verified_opts = sum(1 for o in opts if o.get("verified"))
            total_options_returned += len(opts)
            total_options_verified += verified_opts

            lat = m["response_time_sec"]
            latencies.append(lat)
            if m["status"] == "FALLBACK":
                fallback_count += 1

            det_lang = res.get("detected_language", "")
            # Hinglish/Hindi flexibility check for Devanagari vs Romanized
            lang_ok = (det_lang == tc["expected_lang"]) or (
                tc["expected_lang"] in ("Hindi", "Hinglish") and det_lang in ("Hindi", "Hinglish")
            )
            if lang_ok:
                lang_matches += 1

            grounding_pct = round((verified_opts / len(opts)) * 100, 1) if opts else 0.0
            print(f"OK | {lat}s | {m['status']} | Verified: {verified_opts}/{len(opts)}")

            search_rows.append({
                "case_id": tc["id"],
                "type": "Live Search",
                "group": tc["group"],
                "query": tc["query"],
                "passed": len(opts) > 0,
                "status": m["status"],
                "latency_sec": lat,
                "verified_options": f"{verified_opts}/{len(opts)}",
                "grounding_pct": grounding_pct,
                "language_detected": det_lang,
                "language_ok": lang_ok,
            })
        except Exception as e:
            print(f"FAIL | {e}")
            search_rows.append({
                "case_id": tc["id"],
                "type": "Live Search",
                "group": tc["group"],
                "query": tc["query"],
                "passed": False,
                "status": "ERROR",
                "latency_sec": 0.0,
                "verified_options": "0/0",
                "grounding_pct": 0.0,
                "language_detected": "ERROR",
                "language_ok": False,
            })
        time.sleep(0.5)

    action_rows = []
    action_passed = 0
    print("\n--- PART B: 10 Multilingual Voice Action & Intent Tests ---")
    for idx, tc in enumerate(ACTION_TEST_CASES, 1):
        print(f"[{idx:02d}/10] {tc['id']}: {tc['message'][:55]}...", end=" ", flush=True)
        t0 = time.time()
        try:
            resp = handle_followup(tc["message"], SAMPLE_CONTEXT)
            lat = round(time.time() - t0, 2)
            got_action = resp.get("action")
            got_idx = resp.get("option_index")

            action_ok = (got_action == tc["expected_action"]) and (
                tc["expected_idx"] is None or got_idx == tc["expected_idx"]
            )
            if action_ok:
                action_passed += 1
            print(f"{'PASS' if action_ok else 'MISS'} | {lat}s | Got: {got_action} (idx={got_idx})")

            action_rows.append({
                "case_id": tc["id"],
                "type": "Voice Action",
                "group": "Multi-Turn",
                "query": tc["message"],
                "passed": action_ok,
                "status": got_action,
                "latency_sec": lat,
                "verified_options": f"idx={got_idx}",
                "grounding_pct": 100.0 if action_ok else 0.0,
                "language_detected": "Multilingual",
                "language_ok": True,
            })
        except Exception as e:
            print(f"FAIL | {e}")
            action_rows.append({
                "case_id": tc["id"],
                "type": "Voice Action",
                "group": "Multi-Turn",
                "query": tc["message"],
                "passed": False,
                "status": "ERROR",
                "latency_sec": 0.0,
                "verified_options": "ERROR",
                "grounding_pct": 0.0,
                "language_detected": "ERROR",
                "language_ok": False,
            })

    search_passed = sum(1 for r in search_rows if r["passed"])
    url_grounding_rate = round((total_options_verified / total_options_returned) * 100, 1) if total_options_returned else 0.0
    summary = {
        "generated_at": datetime.now().strftime("%d %b %Y, %I:%M %p"),
        "total_cases": len(SEARCH_TEST_CASES) + len(ACTION_TEST_CASES),
        "live_search_cases": len(SEARCH_TEST_CASES),
        "voice_action_cases": len(ACTION_TEST_CASES),
        "pipeline_success_rate_pct": round((search_passed / len(SEARCH_TEST_CASES)) * 100, 1),
        "url_grounding_rate_pct": url_grounding_rate,
        "fabricated_url_rate_pct": round(100.0 - url_grounding_rate, 1),
        "language_accuracy_pct": round((lang_matches / len(SEARCH_TEST_CASES)) * 100, 1),
        "voice_action_accuracy_pct": round((action_passed / len(ACTION_TEST_CASES)) * 100, 1),
        "fallback_recoveries": fallback_count,
        "latency_mean_sec": round(statistics.mean(latencies), 2) if latencies else 0.0,
        "latency_p50_sec": percentile(latencies, 50),
        "latency_p95_sec": percentile(latencies, 95),
        "total_options_evaluated": total_options_returned,
        "total_options_verified": total_options_verified,
    }

    output = {
        "summary": summary,
        "search_results": search_rows,
        "action_results": action_rows,
    }

    with open("benchmark_results.json", "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    all_rows = search_rows + action_rows
    with open("benchmark_report.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(all_rows[0].keys()))
        writer.writeheader()
        writer.writerows(all_rows)

    print("\n============================================================")
    print("  BENCHMARK SUMMARY (SAVED TO benchmark_results.json & .csv)")
    print("============================================================")
    print(f"  Total Cases Evaluated    : {summary['total_cases']} (15 Live Search + 10 Voice Actions)")
    print(f"  Pipeline Success Rate    : {summary['pipeline_success_rate_pct']}% ({search_passed}/15)")
    print(f"  URL Grounding Rate       : {summary['url_grounding_rate_pct']}% ({total_options_verified}/{total_options_returned} verified)")
    print(f"  Language Detection Acc.  : {summary['language_accuracy_pct']}%")
    print(f"  Voice Command Acc.       : {summary['voice_action_accuracy_pct']}% ({action_passed}/10)")
    print(f"  Latency (Mean / p50 / p95): {summary['latency_mean_sec']}s / {summary['latency_p50_sec']}s / {summary['latency_p95_sec']}s")
    print(f"  Graceful Fallbacks Used  : {summary['fallback_recoveries']}")
    print("============================================================\n")


if __name__ == "__main__":
    run_benchmark()