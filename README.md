# BolKar AI — Multilingual Voice Clinic Receptionist

> **Live Public App:** [https://bolkar-ai.onrender.com](https://www.google.com/search?q=https%3A%2F%2Fwww.google.com%2Furl%3Fsa%3DE%26source%3Dgmail%26q%3Dhttps%3A%2F%2Fbolkar-ai.onrender.com)  
> **Launch Demo Video (1080p):** [https://youtu.be/bpxvK7rcyys](https://youtu.be/bpxvK7rcyys)  
> **Track & Statement:** Homingo Hackathon Edition 01 — **LLM Apps Track (Statement C2: Voice is the Interface)**

**BolKar AI** is a voice-first, multilingual AI clinic receptionist for Indian healthcare practices. It listens naturally in **English, Hindi, or Hinglish**, verifies live doctor schedules in real time, prevents double-booking with **atomic SQLite slot locking**, summarizes uploaded prescriptions/lab reports into a **3-bullet Pre-Visit Doctor Brief**, and grounds live medicine/test pricing via **Olostep**.

---

## Why BolKar AI Is Not a Generic Chatbot Wrapper

Standard LLMs can generate polite text, but they cannot run a live clinic front desk. BolKar AI solves the operational loop end-to-end:

1. **Atomic Slot Locking & Conflict Resolution:** Prevents double-booking at the database level. If a patient requests a booked or blocked slot (e.g., Dr. Sharma at 11:00 AM), BolKar AI immediately detects the conflict and offers real open alternatives.
2. **2-Sided Live Clinic Desk:** Every voice booking, reschedule, or cancellation (`TKN-101+`) updates the **Clinic Desk** schedule grid and patient queue in real time, complete with downloadable `.ics` Calendar Invites.
3. **Zero-Friction Receptionist Override:** Front-desk staff can tap any slot on the Clinic Desk to block walk-in patients or emergency breaks, and the Voice AI respects that constraint immediately.
4. **Smart Doctor Delay Engine:** Marking a doctor `+15m` or `+30m` delayed automatically recalculates adjusted arrival ETAs for every confirmed patient in the queue and generates bilingual (English + Hinglish) arrival alerts.
5. **Pre-Visit Prescription / Report OCR:** Patients can upload a photo of an old prescription or lab report; Gemini Vision extracts visible facts into a **3-bullet Doctor Brief** attached directly to their token on the Clinic Desk.
6. **Live Medical & Pharmacy Verification (Powered by Olostep):** Questions like *"Dolo 650 ka live price India mein kya hai?"* or *"Root canal average cost?"* trigger **Olostep** live web search + bounded scraping with automatic `504` retry and strict URL verification (`0%` fabricated links).

---

## System Architecture

```mermaid
flowchart LR
    U[Patient / Receptionist Browser] -->|Voice Audio / Text / Report Image| API[FastAPI Server - server.py]
    API -->|Audio| STT[Groq Whisper v3 Turbo + Gemini STT Fallback]
    API -->|Image| OCR[Gemini + Groq Vision OCR -> 3-Bullet Brief]
    API -->|Intent & Entities| NLU[6-Intent Router - engine.py]
    NLU -->|CHAT| FAST[Instant Reply ~0.9s]
    NLU -->|CHECK / BOOK / CANCEL / RESCHEDULE| DB[(SQLite Atomic Slots - bolkar_clinic.db)]
    NLU -->|LIVE_WEB_INFO| OLO[Olostep /v1/searches + 504 Retry]
    FAST & DB & OLO -->|Reply Text| TTS[Edge-TTS Indian Voices]
    TTS -->|Base64 MP3 + JSON| U
    DB -->|Live Sync| DESK[2-Sided Clinic Reception Desk]
```

---

## Automated 25-Case Evaluation & Grounding Proof

Instead of relying on a single happy-path demo, BolKar AI includes a reproducible evaluation suite (`eval_benchmark.py`) executed against an isolated database (`benchmark_results.json` and `benchmark_report.csv`), also inspectable live inside the app's **Evaluation & Proof** tab.

| Metric | Measured Result | Scope |
| :--- | :--- | :--- |
| **Overall Benchmark Pass Rate** | **92.0% (23 / 25)** | English, Hinglish, and Hindi Devanagari |
| **Clinic Voice Actions Pass Rate** | **90.0% (18 / 20)** | Instant Chat (`5/5`), Live Slots (`5/5`), Guardrails, Conflict Lock, Reschedule & Cancel |
| **Olostep Live Web Pass Rate** | **100.0% (5 / 5)** | Medicine prices, lab test costs, and post-extraction care |
| **URL Grounding Rate** | **100.0% (12 / 12)** | `0.0%` fabricated or unverified URLs |
| **Clinic Median Latency (p50)** | **1.66s** | Mean `3.37s` across 20 clinic turns |
| **Olostep Live Lookup Latency** | **13.21s – 22.79s** | Includes live search, scrape, and automatic `504` fallback recovery |

---

## Tech Stack

- **Backend:** FastAPI, Uvicorn, Python 3.14 (`server.py`, `engine.py`, `database.py`, `voice.py`)
- **AI, STT & Vision:** Google Gemini (`gemini-3.5-flash-lite` primary) + Groq automatic resilience fallback (`openai/gpt-oss-120b`, `whisper-large-v3-turbo` multilingual STT, `qwen/qwen3.8-27b` Vision OCR)
- **Live Web Grounding:** Olostep `/v1/searches` API (`fast_mode: True` + automatic retry/backoff)
- **Voice Input / Output:** Gemini Multilingual Audio Transcription + Edge-TTS (`en-IN-NeerjaNeural`, `hi-IN-SwaraNeural`)
- **Database:** SQLite (`bolkar_clinic.db`) with atomic slot locking and call telemetry
- **Frontend:** HTML5, Tailwind CSS, Vanilla JS, Chart.js (`static/index.html`) — custom dark equalizer audio controls
- **Deployment:** Render (`https://bolkar-ai.onrender.com`)

---

## Local Setup

1. **Clone the repository:**
   ```bash
   git clone https://github.com/Jiyansh-Gokhru/bolkar-ai.git
   cd bolkar-ai
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables:**
   Copy `.env.example` to `.env` and add your keys:
   ```env
   GEMINI_API_KEY=your_gemini_api_key_here
   OLOSTEP_API_KEY=your_olostep_api_key_here
   ```

4. **Run the application:**
   ```bash
   uvicorn server:app --reload
   ```
   Open `http://127.0.0.1:8000` in your browser (or `http://127.0.0.1:8000/docs` for Swagger API docs).

5. **Run the 25-case automated benchmark:**
   ```bash
   python eval_benchmark.py
   ```

---

## Key API Endpoints

- `POST /api/transcribe` — Transcribes multilingual speech audio (`English`, `Hindi`, `Hinglish`)
- `POST /api/chat` — Routes 6 intents (`CHAT`, `CHECK_SLOTS`, `BOOK`, `CANCEL`, `RESCHEDULE`, `LIVE_WEB_INFO`) and returns structured state + Indian voice MP3
- `POST /api/upload-report` — Gemini Vision OCR converting prescriptions/lab reports into a 3-bullet Doctor Brief
- `GET /api/desk` — Live doctor slot grid and patient queue
- `POST /api/desk/toggle-slot` — 1-tap receptionist slot override (walk-ins / emergency breaks)
- `POST /api/desk/delay` — Smart Doctor Delay Engine recalculating queue ETAs and bilingual alerts
- `GET /api/appointments/{token_code}/calendar` — Generates downloadable `.ics` Calendar Invite
- `GET /api/metrics` & `GET /api/benchmark` — Live telemetry and 25-case evaluation scorecard
