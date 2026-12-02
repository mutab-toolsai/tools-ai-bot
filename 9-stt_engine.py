import httpx
from config import GROQ_API_KEY
async def transcribe(path):
    """Groq free Whisper API if GROQ_API_KEY set; else local faster-whisper if installed."""
    if GROQ_API_KEY:
        async with httpx.AsyncClient(timeout=120) as c:
            with open(path, "rb") as f:
                r = await c.post("https://api.groq.com/openai/v1/audio/transcriptions",
                    headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                    files={"file": ("a.ogg", f)}, data={"model": "whisper-large-v3-turbo"})
        r.raise_for_status(); return r.json()["text"]
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        raise RuntimeError("No STT engine: set GROQ_API_KEY (free) or pip install faster-whisper")
    import asyncio
    def run():
        m = WhisperModel("base", compute_type="int8")
        segs, _ = m.transcribe(path)
        return " ".join(s.text for s in segs).strip()
    return await asyncio.to_thread(run)
