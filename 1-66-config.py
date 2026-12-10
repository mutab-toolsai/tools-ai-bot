import os
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
OWNER_ID = int(os.environ.get("OWNER_ID") or 0)          # numeric id (preferred)
OWNER_USERNAME = os.environ.get("OWNER_USERNAME", "")     # his Telegram @username also unlocks admin          # owner's numeric Telegram id (see /myid)
DB_PATH = os.environ.get("DB_PATH", "probot.db")
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "") or os.environ.get("RENDER_EXTERNAL_URL", "")           # e.g. https://probot.onrender.com ; empty = polling
PORT = int(os.environ.get("PORT", "8080"))
import hashlib
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET") or hashlib.sha256(("wh" + BOT_TOKEN).encode()).hexdigest()[:48]
TRIAL_DAYS = 3
# Daily limits per plan. None = unlimited. TTS is characters per request.
# NOTE: spec said Plus TTS "30" (unclear unit) - values below are adjustable.
LIMITS = {
    "trial":   {"chat": 30,  "tts": 10,  "stt": 10,  "clone": 3,   "code": 5,   "dub": 3,   "isolate": 3,  "separate": 0,  "sfx": 2,   "elabs": 2,   "video": 3,   "vch": 5,   "tts_chars": 300},
    "plus":    {"chat": 200, "tts": 50,  "stt": 50,  "clone": 20,  "code": 30,  "dub": 10,  "isolate": 10, "separate": 0,  "sfx": 20,  "elabs": 10,  "video": 20,  "vch": 30,  "tts_chars": 1000},
    "pro":     {"chat": None,"tts": None,"stt": None,"clone": None,"code": None,"dub": None,"isolate": None,"separate": None,"sfx": None,"elabs": None,"video": None,"vch": None,"tts_chars": 5000},
    "expired": {"chat": 0,   "tts": 0,   "stt": 0,   "clone": 0,   "code": 0,   "dub": 0,   "isolate": 0,  "separate": 0,  "sfx": 0,   "elabs": 0,   "video": 0,   "vch": 0,   "tts_chars": 0},
}
# Max video length (minutes) per plan, per the owner's spec: free 1-3, plus 1-10, pro 1-30.
VIDEO_MAX_MIN = {"trial": 3, "plus": 10, "pro": 30, "expired": 0}
VIDEO_DUR_PICKS = {"trial": [1, 2, 3], "plus": [1, 2, 3, 5, 10], "pro": [1, 3, 5, 10, 20, 30]}
# Optional Telegram Stars prices (XTR) for buying a plan for 30 days. 0 = disabled.
STARS_PRICE = {"plus": int(os.environ.get("STARS_PLUS", "0")), "pro": int(os.environ.get("STARS_PRO", "0"))}
PLAN_DAYS = 30
# Free engines
CHAT_API = os.environ.get("CHAT_API", "https://text.pollinations.ai/openai")  # free, no key
CHAT_MODEL = os.environ.get("CHAT_MODEL", "openai")
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")         # optional free key for Whisper STT
GROQ_MODEL = os.environ.get("GROQ_MODEL", "whisper-large-v3")  # best free accuracy, strong Arabic
FISH_API_KEY = os.environ.get("FISH_API_KEY", "")         # for the voice-clone plugin
FISH_MODEL = os.environ.get("FISH_MODEL", "s2.1-pro-free")  # free developer tier model
FREESOUND_API_KEY = os.environ.get("FREESOUND_API_KEY", "")  # free Freesound API token for sound effects
ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "")  # free ElevenLabs dev key (10k credits/mo)
ELEVENLABS_MONTHLY_BUDGET = int(os.environ.get("ELEVENLABS_MONTHLY_BUDGET", "9500"))  # chars/month safety cap, free tier is 10k
ELEVENLABS_STS_MONTHLY_SECONDS = int(os.environ.get("ELEVENLABS_STS_MONTHLY_SECONDS", "900"))  # speech-to-speech safety cap, seconds/month
