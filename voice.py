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


def transcribe_audio(audio_bytes, mime_type="audio/wav"):
    """Converts Hindi, Hinglish, or English voice audio into clean text using Gemini."""
    prompt = (
        "Transcribe this user voice request accurately. "
        "The user may speak in English, Hindi, or Hinglish. "
        "Return ONLY the transcribed text, nothing else."
    )
    for model_name in ["gemini-3.5-flash", "gemini-3.5-flash-lite"]:
        try:
            res = client.models.generate_content(
                model=model_name,
                contents=[
                    prompt,
                    types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                ],
            )
            return res.text.strip()
        except Exception:
            continue
    raise RuntimeError("Could not transcribe audio.")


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


if __name__ == "__main__":
    audio = text_to_speech(
        "Hello! Your AI Voice Concierge is ready to help you compare live verified options.",
        language="English",
    )
    print(f"Voice engine ready! Generated {len(audio)} bytes of audio.")