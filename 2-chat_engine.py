import httpx
from config import CHAT_API, CHAT_MODEL
async def ask(history):
    """history: list of {role, content}. Free Pollinations OpenAI-compatible endpoint, no key."""
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(CHAT_API, json={"model": CHAT_MODEL, "messages": history})
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]
