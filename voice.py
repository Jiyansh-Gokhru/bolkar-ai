import asyncio
import os
import tempfile
import edge_tts
import requests
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
GROQ_KEY = os.getenv("GROQ_API_KEY")

VOICE_MAP = {
    "Hindi": "hi-IN-SwaraNeural",
    "Hinglish": "en-IN-NeerjaNeural",
    "English": "en-IN-NeerjaNeural",
}


def transcribe_audio(audio_bytes, mime_type="audio/webm"):
    """True multilingual auto-detect STT using Groq Whisper Large V3 Turbo (with Gemini fallback)."""
    # Primary: Groq Whisper Large V3 Turbo (~0.3s, auto-detects English, Hindi, Hinglish!)
    if GROQ_KEY:
        try:
            url = "https://api.groq.com/openai/v1/audio/transcriptions"
            headers = {"Authorization": f"Bearer {GROQ_KEY}"}
            files = {"file": ("speech.webm", audio_bytes, "audio/webm")}
            data = {"model": "whisper-large-v3-turbo", "response_format": "json"}
            res = requests.post(url, headers=headers, files=files, data=data, timeout=20)
            res.raise_for_status()
            text = (res.json().get("text") or "").strip()
            if text:
                return text
        except Exception:
            pass

    # Fallback: Gemini STT
    clean_mime = (mime_type or "audio/webm").split(";")[0].strip()
    prompt = "Transcribe this audio accurately in the exact language spoken (English, Hindi, or Hinglish). Return ONLY the transcript."
    for model_name in ["gemini-3.5-flash-lite", "gemini-3.5-flash"]:
        try:
            res = client.models.generate_content(
                model=model_name,
                contents=[prompt, types.Part.from_bytes(data=audio_bytes, mime_type=clean_mime)],
            )
            text = (res.text or "").strip()
            if text:
                return text
        except Exception:
            continue
    raise RuntimeError("Audio transcription failed.")


async def _generate_tts(text, voice, output_path):
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(output_path)


def text_to_speech(text, language="English"):
    """Generates natural Indian voice audio (MP3 bytes) from text."""
    voice = VOICE_MAP.get(language, "en-IN-NeerjaNeural")
    with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as tmp:
        tmp_path = tmp.name
    try:
        asyncio.run(_generate_tts(text, voice, tmp_path))
        with open(tmp_path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)