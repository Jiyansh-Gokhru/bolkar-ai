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
    append_session_chat,
    delete_action,
    get_metrics_summary,
    get_recent_sessions,
    get_saved_actions,
    get_session_by_id,
    init_db,
    save_action,
    save_session,
    update_action_status,
)
from engine import handle_followup, run_concierge_pipeline
from voice import text_to_speech, transcribe_audio

init_db()

app = FastAPI(title="BolKar AI — Multilingual Voice-to-Action Concierge", version="2.1.0")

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


class SearchRequest(BaseModel):
    query: str
    priority: str = "Balanced"
    language_pref: str = "Auto"


class FollowupRequest(BaseModel):
    message: str
    last_result: dict
    session_id: int | None = None
    conversation_history: list = []


class ActionCreate(BaseModel):
    title: str
    category: str = "General"
    price_info: str = "Not Verified"
    decision_score: int = 0
    source_url: str = ""
    notes: str = ""
    status: str = "Shortlisted"


class StatusUpdate(BaseModel):
    status: str


@app.get("/")
def root():
    index_path = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"app": "BolKar AI Backend", "status": "running"}


@app.get("/api/health")
def health():
    return {"status": "ok", "service": "BolKar AI", "version": "2.1.0"}


@app.post("/api/transcribe")
async def api_transcribe(file: UploadFile = File(...)):
    try:
        audio_bytes = await file.read()
        mime_type = file.content_type or "audio/webm"
        transcript = transcribe_audio(audio_bytes, mime_type=mime_type)
        return {"transcript": transcript}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/search")
def api_search(req: SearchRequest):
    if not req.query.strip():
        raise HTTPException(status_code=400, detail="Query cannot be empty.")
    try:
        result = run_concierge_pipeline(
            req.query.strip(),
            priority=req.priority,
            language_pref=req.language_pref,
        )

        # Persist only real research/comparison sessions (skip small-talk CHAT turns)
        if result.get("mode") == "COMPARE":
            session_id = save_session(
                user_query=result["user_query"],
                category=result["category"],
                detected_language=result["detected_language"],
                result_dict=result,
            )
            result["session_id"] = session_id
        else:
            result["session_id"] = None

        audio_b64 = None
        try:
            mp3_bytes = text_to_speech(
                result["voice_summary"],
                language=result["detected_language"],
            )
            audio_b64 = base64.b64encode(mp3_bytes).decode("utf-8")
        except Exception:
            audio_b64 = None

        result["audio_base64"] = audio_b64
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/followup")
def api_followup(req: FollowupRequest):
    try:
        resp = handle_followup(
            req.message,
            req.last_result,
            conversation_history=req.conversation_history,
        )
        action_type = resp.get("action", "ANSWER")
        saved_item = None

        if action_type in ("BOOK", "SHORTLIST") and resp.get("option_index"):
            idx = int(resp["option_index"]) - 1
            options = req.last_result.get("options", [])
            if 0 <= idx < len(options):
                opt = options[idx]
                status_label = "Booked" if action_type == "BOOK" else "Shortlisted"
                booking_details = resp.get("booking_details", "").strip()
                notes_text = f"Booking details: {booking_details}" if booking_details else f"Voice command: {req.message}"

                action_id = save_action(
                    title=opt["name"],
                    category=req.last_result.get("category", "General"),
                    price_info=opt.get("price", "Not Verified"),
                    decision_score=opt.get("decision_score", 0),
                    source_url=opt.get("source_url", ""),
                    notes=notes_text,
                    status=status_label,
                )
                ref_code = f"BK-{datetime.now().strftime('%Y%m%d')}-{action_id:03d}"
                saved_item = {
                    "id": action_id,
                    "ref_code": ref_code,
                    "title": opt["name"],
                    "price_info": opt.get("price", "Not Verified"),
                    "source_url": opt.get("source_url", ""),
                    "status": status_label,
                    "booking_details": booking_details or "Confirmed via Voice Concierge",
                    "calendar_url": f"/api/actions/{action_id}/calendar",
                }

        reply_text = resp.get("reply", "")
        if req.session_id:
            append_session_chat(req.session_id, req.message, reply_text, action=action_type)

        audio_b64 = None
        try:
            lang = req.last_result.get("detected_language", "English")
            mp3_bytes = text_to_speech(reply_text, language=lang)
            audio_b64 = base64.b64encode(mp3_bytes).decode("utf-8")
        except Exception:
            audio_b64 = None

        return {
            "action": action_type,
            "reply": reply_text,
            "saved_item": saved_item,
            "audio_base64": audio_b64,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/sessions")
def api_list_sessions():
    return {"sessions": get_recent_sessions(limit=15)}


@app.get("/api/sessions/{session_id}")
def api_get_session(session_id: int):
    session = get_session_by_id(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found.")
    return session


@app.get("/api/actions")
def api_get_actions():
    return {"actions": get_saved_actions()}


@app.post("/api/actions")
def api_create_action(item: ActionCreate):
    action_id = save_action(
        title=item.title,
        category=item.category,
        price_info=item.price_info,
        decision_score=item.decision_score,
        source_url=item.source_url,
        notes=item.notes,
        status=item.status,
    )
    ref_code = f"BK-{datetime.now().strftime('%Y%m%d')}-{action_id:03d}"
    return {
        "id": action_id,
        "ref_code": ref_code,
        "status": item.status,
        "calendar_url": f"/api/actions/{action_id}/calendar",
    }


@app.patch("/api/actions/{action_id}")
def api_update_action(action_id: int, body: StatusUpdate):
    update_action_status(action_id, body.status)
    return {"id": action_id, "status": body.status}


@app.delete("/api/actions/{action_id}")
def api_delete_action(action_id: int):
    delete_action(action_id)
    return {"id": action_id, "deleted": True}


@app.get("/api/actions/{action_id}/calendar")
def api_download_calendar(action_id: int):
    actions = get_saved_actions()
    item = next((a for a in actions if a["id"] == action_id), None)
    if not item:
        raise HTTPException(status_code=404, detail="Action not found.")

    start_dt = (datetime.now() + timedelta(days=1)).replace(hour=11, minute=0, second=0, microsecond=0)
    end_dt = start_dt + timedelta(hours=1)
    fmt = "%Y%m%dT%H%M%S"

    ics = "\r\n".join([
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//BolKar AI//Voice-to-Action Concierge//EN",
        "BEGIN:VEVENT",
        f"UID:bolkar-{action_id}@bolkar.ai",
        f"DTSTAMP:{datetime.now().strftime(fmt)}",
        f"DTSTART:{start_dt.strftime(fmt)}",
        f"DTEND:{end_dt.strftime(fmt)}",
        f"SUMMARY:BolKar AI Booking: {item['title']}",
        f"DESCRIPTION:Price: {item['price_info']} | Score: {item['decision_score']}/100 | Notes: {item['notes']} | Source: {item['source_url']}",
        "END:VEVENT",
        "END:VCALENDAR",
    ])
    return Response(
        content=ics,
        media_type="text/calendar",
        headers={"Content-Disposition": f'attachment; filename="bolkar-booking-{action_id}.ics"'},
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