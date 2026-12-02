import base64
import json
import os
import time
from datetime import datetime, timedelta
import requests
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from google.genai import types
from pydantic import BaseModel

from database import (
    attach_clinical_brief,
    cancel_appointment_atomic,
    get_clinic_desk_state,
    get_metrics_summary,
    init_db,
    log_call,
    set_doctor_delay,
    toggle_slot_block,
)
from engine import FAST_MODELS, client as gemini_client, parse_json_safely, process_voice_turn
from voice import text_to_speech, transcribe_audio

init_db()

app = FastAPI(title="BolKar AI — Multilingual Voice Clinic Receptionist", version="3.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = os.path.dirname(__file__)
STATIC_DIR = os.path.join(BASE_DIR, "static")
if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

GROQ_VISION_MODELS = [
    "qwen/qwen3.8-27b",
    "meta-llama/llama-4-scout-17b-16e-instruct",
]


def _run_groq_vision_ocr(file_bytes: bytes, mime_type: str, prompt: str) -> str | None:
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    if not groq_key:
        return None
    b64 = base64.b64encode(file_bytes).decode("utf-8")
    data_uri = f"data:{mime_type};base64,{b64}"
    headers = {
        "Authorization": f"Bearer {groq_key}",
        "Content-Type": "application/json",
    }
    for model_name in GROQ_VISION_MODELS:
        try:
            payload = {
                "model": model_name,
                "temperature": 0.1,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": data_uri}},
                        ],
                    }
                ],
            }
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers=headers,
                json=payload,
                timeout=25,
            )
            if resp.status_code == 200:
                content = resp.json()["choices"][0]["message"]["content"].strip()
                if content:
                    return content
        except Exception:
            continue
    return None


class ChatTurnRequest(BaseModel):
    message: str
    conversation_history: list = []
    language_pref: str = "Auto"


class ToggleSlotRequest(BaseModel):
    doctor_id: int
    slot_date: str
    slot_time: str


class DelayUpdateRequest(BaseModel):
    doctor_id: int
    delay_mins: int


@app.get("/")
def root():
    index_path = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"app": "BolKar Clinic Voice AI", "status": "running"}


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "BolKar Clinic Voice AI", "version": "3.1.0"}


@app.post("/api/transcribe")
async def api_transcribe(file: UploadFile = File(...)):
    try:
        audio_bytes = await file.read()
        mime_type = file.content_type or "audio/webm"
        transcript = transcribe_audio(audio_bytes, mime_type=mime_type)
        return {"transcript": transcript}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/chat")
def api_chat(req: ChatTurnRequest):
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    try:
        res = process_voice_turn(
            user_message=req.message.strip(),
            conversation_history=req.conversation_history,
            language_pref=req.language_pref,
        )
        audio_b64 = None
        try:
            mp3_bytes = text_to_speech(res["reply"], language=res["detected_language"])
            audio_b64 = base64.b64encode(mp3_bytes).decode("utf-8")
        except Exception:
            audio_b64 = None

        res["audio_base64"] = audio_b64
        return res
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/upload-report")
async def api_upload_report(
    file: UploadFile = File(...),
    token_code: str = Form(default=""),
):
    """Pre-Visit Prescription / Lab Report OCR -> 3-Bullet Doctor Brief attached to Clinic Desk."""
    t0 = time.time()
    try:
        file_bytes = await file.read()
        mime_type = file.content_type or "image/jpeg"
        if mime_type == "application/octet-stream" and file.filename:
            ext = file.filename.lower().rsplit(".", 1)[-1]
            mime_type = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}.get(ext, "image/jpeg")

        prompt = """
        You are a clinical intake assistant preparing a Pre-Visit Doctor Brief from an uploaded prescription or lab report.
        Extract ONLY visible facts — never invent values or diagnoses. If the image is unclear or not a medical document, state that honestly.
        Return ONLY valid JSON (no markdown fences, no extra text):
        {
          "bullets": [
            "Medications / History: ...",
            "Key Findings / Values: ...",
            "Doctor Watch-outs / Pre-Visit Note: ..."
          ],
          "patient_reply": "Polite 2-sentence confirmation summarizing what was captured and noting that the doctor will review it before consultation."
        }
        """
        raw_text = None
        ocr_provider = "Gemini Vision OCR -> Doctor Brief"

        for model_name in FAST_MODELS:
            try:
                res = gemini_client.models.generate_content(
                    model=model_name,
                    contents=[prompt, types.Part.from_bytes(data=file_bytes, mime_type=mime_type)],
                    config={"response_mime_type": "application/json", "temperature": 0.1},
                )
                raw_text = res.text.strip()
                break
            except Exception as e:
                if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                    break
                continue

        if not raw_text:
            raw_text = _run_groq_vision_ocr(file_bytes, mime_type, prompt)
            ocr_provider = "Groq Vision OCR -> Doctor Brief"

        if not raw_text:
            raise RuntimeError("Vision OCR model unavailable.")

        parsed = parse_json_safely(raw_text)
        bullets = parsed.get("bullets", [])[:3]
        brief_text = " | ".join(bullets)
        linked = attach_clinical_brief(brief_text, token_code=token_code or None)

        reply = parsed.get("patient_reply", "Your report has been summarized for the doctor.")
        if linked:
            reply += f" Attached to token {linked['token_code']} for {linked['doctor_name']}."

        audio_b64 = None
        try:
            mp3_bytes = text_to_speech(reply, language="English")
            audio_b64 = base64.b64encode(mp3_bytes).decode("utf-8")
        except Exception:
            audio_b64 = None

        elapsed = round(time.time() - t0, 2)
        log_call(f"[OCR Report Upload: {file.filename}]", "English", "REPORT_OCR", ocr_provider, elapsed, "SUCCESS")

        return {
            "intent": "REPORT_OCR",
            "detected_language": "English",
            "tool_used": ocr_provider,
            "reply": reply,
            "bullets": bullets,
            "linked_appointment": linked,
            "latency_sec": elapsed,
            "audio_base64": audio_b64,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/desk")
def api_desk():
    init_db()
    return get_clinic_desk_state()


@app.post("/api/desk/toggle-slot")
def api_toggle_slot(req: ToggleSlotRequest):
    res = toggle_slot_block(req.doctor_id, req.slot_date, req.slot_time)
    if not res["ok"]:
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@app.post("/api/desk/delay")
def api_set_delay(req: DelayUpdateRequest):
    res = set_doctor_delay(req.doctor_id, req.delay_mins)
    if not res["ok"]:
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@app.post("/api/desk/reset")
def api_reset_desk():
    import database
    if os.path.exists(database.DB_NAME):
        os.remove(database.DB_NAME)
    init_db()
    return {"status": "reset", "desk": get_clinic_desk_state()}


@app.post("/api/appointments/{token_code}/cancel")
def api_cancel_appointment(token_code: str):
    res = cancel_appointment_atomic(token_code)
    if not res["ok"]:
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@app.get("/api/appointments/{token_code}/calendar")
def api_download_calendar(token_code: str):
    state = get_clinic_desk_state()
    appt = next((a for a in state["appointments"] if a["token_code"] == token_code), None)
    if not appt:
        raise HTTPException(status_code=404, detail="Appointment not found.")

    try:
        start_dt = datetime.strptime(f"{appt['slot_date']} {appt['slot_time']}", "%Y-%m-%d %I:%M %p")
    except Exception:
        start_dt = (datetime.now() + timedelta(days=1)).replace(hour=11, minute=0, second=0, microsecond=0)
    end_dt = start_dt + timedelta(minutes=30)
    fmt = "%Y%m%dT%H%M%S"

    ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//BolKar AI//Clinic Voice Receptionist//EN",
        "BEGIN:VEVENT",
        f"UID:{appt['token_code']}@bolkar.ai",
        f"DTSTAMP:{datetime.now().strftime(fmt)}",
        f"DTSTART:{start_dt.strftime(fmt)}",
        f"DTEND:{end_dt.strftime(fmt)}",
        f"SUMMARY:Clinic Appointment ({appt['token_code']}) — {appt['doctor_name']}",
        f"DESCRIPTION:Patient: {appt['patient_name']} | Specialty: {appt['specialty']} | Fee: Rs.{appt['fee']} | Symptoms: {appt['symptoms'] or 'General consultation'}",
        "END:VEVENT",
        "END:VCALENDAR",
    ])
    return Response(
        content=ics,
        media_type="text/calendar",
        headers={"Content-Disposition": f'attachment; filename="{appt["token_code"]}.ics"'},
    )


@app.get("/api/metrics")
def api_metrics():
    return get_metrics_summary()


@app.get("/api/benchmark")
def api_benchmark():
    path = os.path.join(BASE_DIR, "benchmark_results.json")
    if not os.path.exists(path):
        return {"available": False, "summary": None, "results": []}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    data["available"] = True
    return data