import asyncio
import os
import tempfile
import edge_tts
from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()
client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))

VOICE_MAP = {
    "Hindi": "hi-IN-SwaraNeural",
    "Hinglish": "en-IN-NeerjaNeural",
    "English": "en-IN-NeerjaNeural",
}

STT_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-2.5-flash",
]


def transcribe_audio(audio_bytes, mime_type="audio/webm"):
    """Converts Hindi, Hinglish, or English voice audio into clean text using Gemini."""
    clean_mime = (mime_type or "audio/webm").split(";")[0].strip()
    if clean_mime == "video/webm":
        clean_mime = "audio/webm"

    prompt = (
        "Transcribe this user voice request accurately. "
        "The user may speak in English, Hindi, or Hinglish. "
        "Return ONLY the transcribed text, nothing else."
    )
    last_err = None
    for model_name in STT_MODELS:
        try:
            res = client.models.generate_content(
                model=model_name,
                contents=[
                    prompt,
                    types.Part.from_bytes(data=audio_bytes, mime_type=clean_mime),
                ],
            )
            text = (res.text or "").strip()
            if text:
                return text
        except Exception as e:
            last_err = e
            continue
    raise RuntimeError(f"Audio transcription failed: {last_err}")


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