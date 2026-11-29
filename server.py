import base64
import json
import os
from datetime import datetime, timedelta
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from database import (
    cancel_appointment_atomic,
    get_clinic_desk_state,
    get_metrics_summary,
    init_db,
)
from engine import process_voice_turn
from voice import text_to_speech, transcribe_audio

init_db()

app = FastAPI(title="BolKar AI — Multilingual Voice Clinic Receptionist", version="3.0.0")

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


class ChatTurnRequest(BaseModel):
    message: str
    conversation_history: list = []
    language_pref: str = "Auto"


@app.get("/")
def root():
    index_path = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"app": "BolKar Clinic Voice AI", "status": "running"}


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "BolKar Clinic Voice AI", "version": "3.0.0"}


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


@app.get("/api/desk")
def api_desk():
    init_db()
    return get_clinic_desk_state()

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
        return {"available": False, "summary": None, "search_results": [], "action_results": []}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    data["available"] = True
    return data