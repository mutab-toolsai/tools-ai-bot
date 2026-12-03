"""Plugin slots. Cloning and dubbing run on Fish Audio once FISH_API_KEY is set."""
import httpx, os, subprocess, tempfile
from config import FISH_API_KEY, FISH_MODEL
ENABLED = {"clone": bool(FISH_API_KEY), "dub": bool(FISH_API_KEY), "apk": False, "video": False}

def _to_wav(path):
    """Telegram voice is ogg/opus; convert to wav for the clone reference when ffmpeg exists."""
    out = tempfile.mktemp(suffix=".wav")
    try:
        subprocess.run(["ffmpeg", "-y", "-i", path, "-ar", "44100", "-ac", "1", out],
                       check=True, capture_output=True, timeout=60)
        return out
    except Exception:
        return path   # send original bytes (opus 48kHz mono is a supported format)

async def fish_tts(text, sample_path=None):
    """Fish Audio TTS; with sample_path it speaks in that voice (one-shot clone). Returns (ok, bytes|err)."""
    if not FISH_API_KEY: return False, "no key"
    import ormsgpack
    body = {"text": text, "format": "mp3"}
    if sample_path:
        body["references"] = [{"audio": open(_to_wav(sample_path), "rb").read(), "text": ""}]
    async with httpx.AsyncClient(timeout=180) as c:
        r = await c.post("https://api.fish.audio/v1/tts",
            headers={"Authorization": f"Bearer {FISH_API_KEY}", "content-type": "application/msgpack", "model": FISH_MODEL},
            content=ormsgpack.packb(body))
    if r.status_code != 200: return False, f"{r.status_code}: {r.text[:150]}"
    return True, r.content

async def clone_voice(sample_path, text):
    return await fish_tts(text, sample_path)

async def build_apk(*a, **k): raise NotImplementedError   # needs an Android build worker (SDK/Gradle); no free engine
async def make_video(*a, **k): raise NotImplementedError  # no free video-gen engine
