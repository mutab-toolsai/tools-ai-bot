"""Plugin slots. Cloning and dubbing run on Fish Audio once FISH_API_KEY is set."""
import httpx, os, subprocess, tempfile, asyncio
from config import FISH_API_KEY, FISH_MODEL, FREESOUND_API_KEY, ELEVENLABS_API_KEY
ENABLED = {"clone": bool(FISH_API_KEY), "dub": bool(FISH_API_KEY), "apk": False, "video": False, "isolate": True, "sfx": bool(FREESOUND_API_KEY), "elabs": bool(ELEVENLABS_API_KEY)}

async def el_voices():
    """Full ElevenLabs voice library. Returns [(voice_id, name, category)] or []."""
    if not ELEVENLABS_API_KEY: return []
    async with httpx.AsyncClient(timeout=30, headers={"xi-api-key": ELEVENLABS_API_KEY}) as c:
        r = await c.get("https://api.elevenlabs.io/v1/voices")
        if r.status_code != 200: return []
        return [(v.get("voice_id", ""), v.get("name", "?"), v.get("category", "")) for v in r.json().get("voices", [])]

async def el_tts(voice_id, text):
    """ElevenLabs TTS with the platform default global tone (no voice_settings overrides).
    Returns (ok, mp3_bytes|err)."""
    if not ELEVENLABS_API_KEY: return False, "no key"
    async with httpx.AsyncClient(timeout=180, headers={"xi-api-key": ELEVENLABS_API_KEY}) as c:
        r = await c.post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}",
                         json={"text": text, "model_id": "eleven_multilingual_v2"})
        if r.status_code != 200: return False, f"{r.status_code}: {r.text[:150]}"
        return True, r.content

SILENCE_CHAINS = {
    "1": "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.05,silenceremove=stop_periods=-1:stop_duration=0.2:stop_threshold=-50dB,afftdn=nr=16:nf=-30,loudnorm=I=-16:TP=-1.5",
    "2": "afftdn=nr=18:nf=-32:nt=w,deesser=i=0.4:m=0.5,loudnorm=I=-16:TP=-1.5",
    "3": "silenceremove=start_periods=1:start_threshold=-42dB:start_silence=0.1,silenceremove=stop_periods=-1:stop_duration=0.35:stop_threshold=-42dB,compand=attacks=0.01:decays=0.25:points=-80/-80|-40/-25|-20/-12|0/-4,loudnorm=I=-16:TP=-1.5",
    "4": "silenceremove=start_periods=1:start_threshold=-40dB:start_silence=0.1,silenceremove=stop_periods=-1:stop_duration=0.5:stop_threshold=-40dB,loudnorm=I=-16:TP=-1.5:LRA=11",
}

async def remove_silence(in_path, mode="4"):
    """AI-style silence/breath cleanup. Modes: 1 silence+breaths, 2 breaths only,
    3 silence with soft word crossfade padding, 4 normal high-quality. Returns (ok, path|err)."""
    af = SILENCE_CHAINS.get(mode, SILENCE_CHAINS["4"])
    out = tempfile.mktemp(suffix=".mp3")
    try:
        await asyncio.to_thread(subprocess.run, ["ffmpeg", "-y", "-i", in_path, "-af", af, out], check=True, capture_output=True, timeout=600)
        return True, out
    except FileNotFoundError:
        return False, "ffmpeg missing"
    except Exception as e:
        return False, str(e)[:150]

async def find_sfx(query, hq=True):
    """Text-to-sound-effect via Freesound's free library (CC-licensed real recordings).
    hq picks the 128k ogg preview (paid plans); free gets the standard preview.
    Returns (name, ogg_bytes) or None when nothing matches."""
    if not FREESOUND_API_KEY: return None
    h = {"Authorization": f"Token {FREESOUND_API_KEY}"}
    async with httpx.AsyncClient(timeout=60, headers=h) as c:
        results = []
        for flt in ("duration:[0.5 TO 15]", ""):
            params = {"query": query, "fields": "id,name,duration,previews", "page_size": 5, "sort": "score"}
            if flt: params["filter"] = flt
            r = await c.get("https://freesound.org/apiv2/search/text/", params=params)
            r.raise_for_status()
            results = r.json().get("results", [])
            if results: break
        if not results: return None
        best = results[0]
        prev = best.get("previews") or {}
        if hq:
            url = prev.get("preview-hq-ogg") or prev.get("preview-lq-ogg") or prev.get("preview-hq-mp3")
        else:
            url = prev.get("preview-lq-ogg") or prev.get("preview-lq-mp3") or prev.get("preview-hq-ogg")
        if not url: return None
        a = await c.get(url)
        a.raise_for_status()
        return str(best.get("name", "sound"))[:80], a.content

def ffmpeg_reverse(src):
    """Reverse an audio file with ffmpeg areverse; returns path of an opus ogg."""
    out = tempfile.mktemp(suffix="_rev.ogg")
    subprocess.run(["ffmpeg", "-y", "-i", src, "-af", "areverse", "-c:a", "libopus", "-b:a", "48k", out],
                   check=True, capture_output=True, timeout=180)
    return out

async def _to_wav(path):
    """Telegram voice is ogg/opus; convert to wav for the clone reference when ffmpeg exists."""
    out = tempfile.mktemp(suffix=".wav")
    try:
        await asyncio.to_thread(subprocess.run, ["ffmpeg", "-y", "-i", path, "-ar", "44100", "-ac", "1", out],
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
        body["references"] = [{"audio": open(await _to_wav(sample_path), "rb").read(), "text": ""}]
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

async def isolate_voice(in_path, high=False):
    """Free local engine: ffmpeg spectral denoise + voice-band isolation. high = Pro quality chain. Returns (ok, path|err)."""
    out = tempfile.mktemp(suffix=".mp3")
    af = ("highpass=f=60,lowpass=f=12000,afftdn=nr=20:nf=-35:nt=w,anlmdn=s=0.00001,deesser=i=0.3,equalizer=f=250:t=q:w=1.5:g=2,equalizer=f=3000:t=q:w=2:g=4,acompressor=threshold=-18dB:ratio=2.5:attack=5:release=120,alimiter=limit=0.95,loudnorm=I=-15:TP=-1.5:LRA=9"
          if high else
          "highpass=f=100,lowpass=f=9000,afftdn=nr=16:nf=-26:nt=w,anlmdn,pan=mono|c0=0.5*c0+0.5*c1,acompressor=threshold=-20dB:ratio=2,loudnorm=I=-16:TP=-1.5")
    try:
        await asyncio.to_thread(subprocess.run, ["ffmpeg", "-y", "-i", in_path, "-af", af, out], check=True, capture_output=True, timeout=300)
        return True, out
    except FileNotFoundError:
        return False, "ffmpeg missing"
    except Exception as e:
        return False, str(e)[:150]


async def separate_stems(in_path):
    """Free local stem separation (ffmpeg mid/side): needs a stereo track. Returns (ok, (vocals_mp3, music_mp3) | err)."""
    import json as _json
    try:
        pr = await asyncio.to_thread(subprocess.run,
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_streams", in_path],
            check=True, capture_output=True, timeout=30)
        ch = next((s.get("channels", 1) for s in _json.loads(pr.stdout).get("streams", []) if s.get("codec_type") == "audio"), 1)
    except FileNotFoundError:
        return False, "ffmpeg missing"
    except Exception:
        ch = 2
    if ch < 2:
        return False, "mono"
    voc = tempfile.mktemp(suffix=".mp3"); mus = tempfile.mktemp(suffix=".mp3")
    try:
        # vocals: mid channel, voice band, denoise
        await asyncio.to_thread(subprocess.run,
            ["ffmpeg", "-y", "-i", in_path, "-af",
             "pan=mono|c0=0.5*c0+0.5*c1,highpass=f=180,lowpass=f=9000,afftdn=nr=6:nf=-25", voc],
            check=True, capture_output=True, timeout=300)
        # music: out-of-phase stereo (side channel) drops centered vocals
        await asyncio.to_thread(subprocess.run,
            ["ffmpeg", "-y", "-i", in_path, "-af",
             "pan=stereo|c0=c0-c1|c1=c1-c0", mus],
            check=True, capture_output=True, timeout=300)
        return True, (voc, mus)
    except Exception as e:
        return False, str(e)[:150]
