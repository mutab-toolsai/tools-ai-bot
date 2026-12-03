"""AI narrated-video engine (honest route, all free engines):
LLM writes a scene script -> Edge neural TTS narrates it -> per-scene visuals
(AI images from Pollinations keyless with pacing, Wikimedia Commons, or a
procedural gradient slide) -> ffmpeg assembly with Ken Burns motion, crossfade,
burned subtitles and a Freesound music bed.
Nothing here claims to be Veo-style text-to-video generation."""
import asyncio, json, logging, math, os, re, subprocess, tempfile, time
import httpx
import chat_engine as chat
import tts_engine as tts
from config import FREESOUND_API_KEY

log = logging.getLogger("probot")
UA = {"User-Agent": "ToolsAIBot/1.0 (telegram bot; contact: mteabalsharari@gmail.com)"}
POLLI_MIN_GAP = 47          # keyless Pollinations pacing rule (seconds between calls)
_polli_last = 0.0
WK_API = "https://commons.wikimedia.org/w/api.php"

FONTS = {
    "Amiri-Bold.ttf": "https://raw.githubusercontent.com/google/fonts/main/ofl/amiri/Amiri-Bold.ttf",
    "OpenSans-Bold.ttf": "https://fonts.gstatic.com/s/opensans/v44/memSYaGs126MiZpBA-UvWbX2vVnXBbObj2OVZyOOSr4dVJWUgsg-1y4n.ttf",
}

def ensure_fonts():
    """Subtitle fonts ship as a runtime download (repo upload flow can't carry folders)."""
    os.makedirs("fonts", exist_ok=True)
    for name, url in FONTS.items():
        p = os.path.join("fonts", name)
        if os.path.exists(p) and os.path.getsize(p) > 50000: continue
        try:
            import urllib.request
            req = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
            with urllib.request.urlopen(req, timeout=60) as r, open(p, "wb") as f:
                f.write(r.read())
        except Exception as e:
            log.warning("font fetch %s: %s", name, e)

def res_for(minutes):
    if minutes <= 3: return 1280, 720
    if minutes <= 10: return 854, 480
    return 640, 360

async def plan_scenes(topic, lang, minutes):
    """LLM scene script. Returns (title, [(narration, visual_query, caption)]) or None."""
    n = max(3, round(minutes * 60 / 8))
    wps = max(10, round(minutes * 60 * 2.1 / n))   # ~2.1 spoken words/sec
    langname = "Arabic" if lang == "ar" else "English"
    prompt = (f"Write a narrated video script about: {topic}\n"
              f"Exactly {n} scenes. Narration language: {langname}. Each scene narration is about {wps} words.\n"
              f"Reply ONLY in this format, one scene per line, no extra text:\n"
              f"TITLE: <short title in {langname}>\n"
              f"SCENE|<narration text in {langname}>|<english image search keywords for this scene, 3-6 words>|<on-screen caption in {langname}, max 40 chars>\n"
              f"(repeat SCENE lines, {n} total)")
    for _ in range(2):
        try:
            ans = await chat.ask([{"role": "user", "content": prompt}])
        except Exception as e:
            log.warning("plan_scenes llm: %s", e); continue
        title, scenes = "", []
        for line in ans.splitlines():
            line = line.strip()
            if line.upper().startswith("TITLE:"):
                title = line[6:].strip()[:80]
            elif line.upper().startswith("SCENE|"):
                parts = line[6:].split("|")
                if len(parts) >= 3 and parts[0].strip():
                    scenes.append((parts[0].strip(), re.sub(r"[^\w\s-]", "", parts[1].strip())[:80], parts[2].strip()[:60]))
        if len(scenes) >= max(3, int(n * 0.6)):
            return title or topic[:60], scenes
        log.warning("plan_scenes: parsed %d/%d scenes, retrying", len(scenes), n)
    return None

async def _narrate(text, path):
    p = await tts.speak(text)
    os.replace(p, path)

def _duration(path):
    try:
        r = subprocess.run(["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                            "-of", "csv=p=0", path], capture_output=True, timeout=30)
        return max(0.8, float(r.stdout.decode().strip()))
    except Exception:
        return 5.0

async def _polli_image(query, dest):
    """One keyless Pollinations AI image, honoring the pacing rule. Returns bool."""
    global _polli_last
    wait = POLLI_MIN_GAP - (time.time() - _polli_last)
    if wait > 0:
        await asyncio.sleep(wait)
    _polli_last = time.time()
    from urllib.parse import quote
    url = f"https://image.pollinations.ai/prompt/{quote(query + ', cinematic, high quality')}?width=1280&height=720&nologo=true&seed={int(time.time())%9999}"
    try:
        async with httpx.AsyncClient(timeout=90, headers=UA) as c:
            r = await c.get(url)
            if r.status_code == 200 and r.content[:2] == b"\xff\xd8":
                with open(dest, "wb") as f: f.write(r.content)
                return True
            log.info("polli status %s", r.status_code)
    except Exception as e:
        log.info("polli err %s", e)
    return False

async def _wikimedia_image(query, dest):
    """Best landscape photo from Wikimedia Commons. Returns bool."""
    params = {"action": "query", "generator": "search", "gsrsearch": f"{query} filetype:bitmap",
              "gsrnamespace": "6", "gsrlimit": "8", "prop": "imageinfo",
              "iiprop": "url|size|mime", "iiurlwidth": "1600", "format": "json"}
    try:
        async with httpx.AsyncClient(timeout=30, headers=UA) as c:
            r = await c.get(WK_API, params=params)
            pages = (r.json().get("query") or {}).get("pages", {})
            best = None
            for p in pages.values():
                ii = (p.get("imageinfo") or [{}])[0]
                if ii.get("width", 0) >= 800 and ii.get("width", 0) >= ii.get("height", 1) and ii.get("thumburl"):
                    if not best or ii["width"] > best["width"]: best = ii
            if not best: return False
            img = await c.get(best["thumburl"])
            if img.status_code == 200 and len(img.content) > 10000:
                with open(dest, "wb") as f: f.write(img.content)
                return True
    except Exception as e:
        log.info("wikimedia err %s", e)
    return False

GRADS = [("0x0f2027", "0x2c5364"), ("0x141e30", "0x243b55"), ("0x232526", "0x414345"),
         ("0x0f0c29", "0x302b63"), ("0x1a2a6c", "0x2a4858"), ("0x360033", "0x0b8793")]

def _gradient_slide(i, w, h, dest):
    c1, c2 = GRADS[i % len(GRADS)]
    r = subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                        f"gradients=size={w}x{h}:c0={c1}:c1={c2}:x0=0:y0=0:x1={w}:y1={h},format=yuv420p",
                        "-frames:v", "1", dest], capture_output=True, timeout=60)
    return r.returncode == 0 and os.path.exists(dest)

async def _fetch_visual(i, query, dest, w, h, heroes_left):
    """AI image for hero scenes, Wikimedia photo next, gradient slide last. Returns (path, source)."""
    tmp = dest + ".dl"
    if heroes_left > 0 and await _polli_image(query, tmp):
        os.replace(tmp, dest); return "ai"
    if await _wikimedia_image(query, tmp):
        os.replace(tmp, dest); return "wiki"
    if _gradient_slide(i, w, h, tmp):
        os.replace(tmp, dest); return "slide"
    return None

async def _music(dest):
    """Freesound ambient bed (full-length CC preview). Returns path or None."""
    if not FREESOUND_API_KEY: return None
    try:
        async with httpx.AsyncClient(timeout=60, headers={"Authorization": f"Token {FREESOUND_API_KEY}"}) as c:
            r = await c.get("https://freesound.org/apiv2/search/text/",
                            params={"query": "ambient cinematic background", "filter": "duration:[60 TO 400]",
                                    "fields": "id,name,previews", "page_size": 5, "sort": "score"})
            res = r.json().get("results", [])
            if not res: return None
            url = (res[0].get("previews") or {}).get("preview-hq-ogg")
            if not url: return None
            a = await c.get(url)
            with open(dest, "wb") as f: f.write(a.content)
            return dest
    except Exception as e:
        log.info("music err %s", e)
    return None

def _ass_time(s):
    return f"{int(s//3600)}:{int(s%3600//60):02d}:{s%60:05.2f}"

def _write_ass(scenes, durs, w, h, path):
    ar = lambda s: bool(re.search(r"[\u0600-\u06FF]", s))
    hdr = (f"[Script Info]\nScriptType: v4.00+\nPlayResX: {w}\nPlayResY: {h}\nWrapStyle: 0\n\n"
           "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BorderStyle, Outline, Shadow, Alignment, MarginV\n"
           f"Style: AR,Amiri,{int(h/13)},&H00FFFFFF,&H80000000,1,{max(2,int(h/360))},1,2,{int(h/18)}\n"
           f"Style: EN,Open Sans,{int(h/14)},&H00FFFFFF,&H80000000,1,{max(2,int(h/360))},1,2,{int(h/18)}\n\n"
           "[Events]\nFormat: Layer, Start, End, Style, Text\n")
    lines, t0 = [], 0.0
    for (_, _, cap), d in zip(scenes, durs):
        if cap:
            cap = cap.replace("\n", " ").replace(",", "،")
            lines.append(f"Dialogue: 0,{_ass_time(t0+0.15)},{_ass_time(t0+d-0.25)},{'AR' if ar(cap) else 'EN'},{cap}")
        t0 += d
    with open(path, "w", encoding="utf-8") as f: f.write(hdr + "\n".join(lines) + "\n")

def build_video(scenes, imgs, auds, durs, music, title, minutes, out):
    """One ffmpeg pass: per-scene Ken Burns stills + concat + narration + music + subs."""
    w, h = res_for(minutes)
    tmp = tempfile.mkdtemp()
    ass = os.path.join(tmp, "subs.ass"); _write_ass(scenes, durs, w, h, ass)
    fc, maps, idx = [], [], 0
    vlabels = []
    for i, d in enumerate(durs):
        frames = max(24, int(round(d * 24)))
        fc.append(f"[{i}:v]scale={w*2}:{h*2}:force_original_aspect_ratio=increase,crop={w*2}:{h*2},"
                  f"zoompan=z='min(zoom+0.0008,1.10)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps=24,format=yuv420p[v{i}]")
        vlabels.append(f"[v{i}]")
    n = len(durs)
    fc.append("".join(vlabels) + f"concat=n={n}:v=1:a=0[vv]")
    fc.append(f"[vv]subtitles='{ass}':fontsdir=fonts[vout]")
    alabels = []
    for i in range(n):
        alabels.append(f"[{n+i}:a]")
    fc.append("".join(alabels) + f"concat=n={n}:v=0:a=1[na]")
    cmd = ["ffmpeg", "-y"]
    for p in imgs: cmd += ["-i", p]
    for p in auds: cmd += ["-i", p]
    audio_map = "na"
    if music:
        cmd += ["-stream_loop", "-1", "-i", music]
        mi = 2 * n
        total = sum(durs)
        fc.append(f"[{mi}:a]volume=0.14,afade=t=out:st={max(0,total-3):.1f}:d=3[mus]")
        fc.append("[na][mus]amix=inputs=2:duration=first:normalize=0[aout]")
        audio_map = "aout"
    fc_path = os.path.join(tmp, "fc.txt")
    with open(fc_path, "w") as f: f.write(";\n".join(fc))
    total = sum(durs)
    vb = max(200, int((43 * 8192 / total) - 116))   # keep the whole file under ~43MB
    cmd += ["-filter_complex_script", fc_path, "-map", "[vout]", "-map", f"[{audio_map}]",
            "-c:v", "libx264", "-preset", "veryfast", "-b:v", f"{vb}k", "-maxrate", f"{vb}k",
            "-bufsize", f"{2*vb}k", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart",
            "-t", f"{total:.2f}", out]
    log.info("video build: %d scenes %.0fs %dx%d vb=%dk", n, total, w, h, vb)
    r = subprocess.run(cmd, capture_output=True, timeout=7200)
    if r.returncode != 0:
        log.warning("ffmpeg video failed: %s", r.stderr.decode()[-400:])
        return False
    return True

async def make_video(topic, lang, minutes, tier, progress=None):
    """Full pipeline. Returns (ok, path|err, title, sources_used)."""
    async def say(msg):
        if progress:
            try: await progress(msg)
            except Exception: pass
    ensure_fonts()
    await say("script")
    plan = await plan_scenes(topic, lang, minutes)
    if not plan: return False, "script_failed", "", set()
    title, scenes = plan
    tmp = tempfile.mkdtemp()
    heroes = 4 if minutes <= 3 else (6 if minutes <= 10 else 8)
    imgs, auds, durs, sources = [], [], [], set()
    ok_scenes = []
    for i, (narr, vq, cap) in enumerate(scenes):
        if i % 4 == 0: await say(f"scenes:{i+1}/{len(scenes)}")
        ap = os.path.join(tmp, f"a{i}.mp3")
        try:
            await _narrate(narr[:600], ap)
        except Exception as e:
            log.info("narration skip scene %d: %s", i, e); continue
        ip = os.path.join(tmp, f"i{i}.jpg")
        src = await _fetch_visual(i, vq or title, ip, *res_for(minutes), heroes)
        if src == "ai": heroes -= 1
        if not src:
            continue
        sources.add(src)
        ok_scenes.append((narr, vq, cap)); imgs.append(ip); auds.append(ap)
        durs.append(_duration(ap) + 0.45)
    if len(ok_scenes) < 3: return False, "scenes_failed", title, sources
    await say("music")
    music = await _music(os.path.join(tmp, "music.ogg"))
    await say("render")
    out = os.path.join(tmp, "video.mp4")
    ok = await asyncio.to_thread(build_video, ok_scenes, imgs, auds, durs, music, title, minutes, out)
    if not ok: return False, "render_failed", title, sources
    return True, out, title, sources
