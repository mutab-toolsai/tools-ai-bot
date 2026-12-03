import tempfile, re, edge_tts

# 30 real neural voices across languages, genders and styles (Microsoft Edge neural TTS).
VOICES = [
    ("ar-SA-HamedNeural", "سعودي رجالي 🇸🇦"), ("ar-SA-ZariyahNeural", "سعودية نسائي 🇸🇦"),
    ("ar-EG-ShakirNeural", "مصري رجالي 🇪🇬"), ("ar-EG-SalmaNeural", "مصرية نسائي 🇪🇬"),
    ("ar-AE-HamdanNeural", "إماراتي رجالي 🇦🇪"), ("ar-AE-FatimaNeural", "إماراتية نسائي 🇦🇪"),
    ("ar-JO-TaimNeural", "أردني رجالي 🇯🇴"), ("ar-JO-SanaNeural", "أردنية نسائي 🇯🇴"),
    ("ar-MA-JamalNeural", "مغربي رجالي 🇲🇦"), ("ar-MA-MounaNeural", "مغربية نسائي 🇲🇦"),
    ("en-US-GuyNeural", "US male 🇺🇸"), ("en-US-AriaNeural", "US female 🇺🇸"),
    ("en-US-ChristopherNeural", "US deep male 🇺🇸"), ("en-US-JennyNeural", "US warm female 🇺🇸"),
    ("en-US-EricNeural", "US neutral male 🇺🇸"), ("en-US-MichelleNeural", "US clear female 🇺🇸"),
    ("en-GB-RyanNeural", "British male 🇬🇧"), ("en-GB-SoniaNeural", "British female 🇬🇧"),
    ("en-AU-WilliamNeural", "Aussie male 🇦🇺"), ("en-AU-NatashaNeural", "Aussie female 🇦🇺"),
    ("fr-FR-HenriNeural", "French male 🇫🇷"), ("fr-FR-DeniseNeural", "French female 🇫🇷"),
    ("es-ES-AlvaroNeural", "Spanish male 🇪🇸"), ("es-ES-ElviraNeural", "Spanish female 🇪🇸"),
    ("de-DE-ConradNeural", "German male 🇩🇪"), ("de-DE-KatjaNeural", "German female 🇩🇪"),
    ("tr-TR-AhmetNeural", "Turkish male 🇹🇷"), ("tr-TR-EmelNeural", "Turkish female 🇹🇷"),
    ("hi-IN-MadhurNeural", "Hindi male 🇮🇳"), ("hi-IN-SwaraNeural", "Hindi female 🇮🇳"),
]
STYLES = {"normal": {}, "slow": {"rate": "-15%"}, "fast": {"rate": "+15%"}, "warm": {"rate": "-5%", "pitch": "-4Hz"}, "bright": {"rate": "+8%", "pitch": "+4Hz"}}
STYLE_LABELS = {"normal": "عادي / Normal", "slow": "🐢 بطيء", "fast": "⚡ سريع", "warm": "🔥 دافئ", "bright": "✨ حيوي"}

def _auto_voice(text):
    return "ar-SA-HamedNeural" if re.search(r"[\u0600-\u06FF]", text) else "en-US-GuyNeural"

async def speak(text, voice=None, style="normal"):
    """Free Microsoft Edge neural voices. Returns path to mp3."""
    path = tempfile.mktemp(suffix=".mp3")
    try:
        await edge_tts.Communicate(text, voice or _auto_voice(text), **STYLES.get(style, {})).save(path)
    except Exception:
        # some voices refuse some texts (NoAudioReceived): retry plain auto voice
        await edge_tts.Communicate(text, _auto_voice(text)).save(path)
    return path
