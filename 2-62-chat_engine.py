import httpx, os
from config import CHAT_API, CHAT_MODEL, GROQ_API_KEY
GROQ_CHAT_MODEL = os.environ.get("GROQ_CHAT_MODEL", "llama-3.3-70b-versatile")  # free tier, fast, strong Arabic

async def _groq(history):
    """Groq chat completions: consistently ~1s (the main 'bot feels slow' fix of v1.9)."""
    async with httpx.AsyncClient(timeout=45) as c:
        r = await c.post("https://api.groq.com/openai/v1/chat/completions",
                         headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                         json={"model": GROQ_CHAT_MODEL, "messages": history})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

async def _pollinations(history):
    """Free Pollinations OpenAI-compatible endpoint, no key (fallback)."""
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(CHAT_API, json={"model": CHAT_MODEL, "messages": history})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]

async def ask(history):
    """history: list of {role, content}. Groq when its free key is set, else Pollinations;
    falls over to the other on failure so chat never dies."""
    if GROQ_API_KEY:
        try:
            return await _groq(history)
        except Exception:
            return await _pollinations(history)
    return await _pollinations(history)
