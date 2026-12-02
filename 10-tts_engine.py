import tempfile, os, re, edge_tts
def _voice(text):
    return "ar-SA-HamedNeural" if re.search(r"[\u0600-\u06FF]", text) else "en-US-GuyNeural"
async def speak(text):
    """Free Microsoft Edge neural voices. Returns path to mp3."""
    path = tempfile.mktemp(suffix=".mp3")
    await edge_tts.Communicate(text, _voice(text)).save(path)
    return path
