"""Core features of AI Media Studio (no UI code here).

Every long function takes a ``progress(fraction, message)`` callback. The web app's
callback raises ``Cancelled`` when the user presses Stop, so calling it often also
makes the work stoppable.
"""
import asyncio
import contextvars
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
from pathlib import Path

import edge_tts
import requests
import yt_dlp
from PIL import Image

ROOT = Path(__file__).parent
OUT = ROOT / "output"
# Public (shared server) mode: each visitor works in their own folder with their own keys.
# app.py sets these per request; worker threads run in a copy of the request's context.
_user_out = contextvars.ContextVar("user_out", default=None)
_user_keys = contextvars.ContextVar("user_keys", default=None)


def out():
    """The output folder of whoever is using the studio right now."""
    return _user_out.get() or OUT


def use_folder(folder, keys=None):
    """Public mode: send this request's (and its jobs') files to `folder`, using `keys`."""
    folder = Path(folder)
    for sub in LIBRARY_DIRS + ("_work", "_uploads"):
        (folder / sub).mkdir(parents=True, exist_ok=True)
    _user_out.set(folder)
    _user_keys.set(dict(keys or {}))


LIBRARY_DIRS = ("downloads", "voice", "clone", "movies")
for sub in (*LIBRARY_DIRS, "_work", "_uploads"):
    (OUT / sub).mkdir(parents=True, exist_ok=True)

SETTINGS_FILE = ROOT / "settings.json"
SETTING_KEYS = ("anthropic_key", "elevenlabs_key", "replicate_token", "pollinations_key")
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = shutil.which("ffprobe") or "ffprobe"
ASPECTS = {"16:9": (1280, 720), "9:16": (720, 1280), "1:1": (1080, 1080)}
NOOP = lambda *a: None  # noqa: E731


class UserError(Exception):
    """An error message meant for the user."""


class Cancelled(yt_dlp.utils.DownloadCancelled):
    """The user pressed Stop. A yt-dlp DownloadCancelled, so yt-dlp never swallows it
    (it skips other errors in playlist mode)."""


def stamp():
    """Time stamp for file names; the random tail keeps two jobs in the same second apart."""
    return time.strftime("%Y%m%d_%H%M%S_") + os.urandom(2).hex()


def load_settings():
    keys = _user_keys.get()
    if keys is not None:  # public mode: the visitor's own keys, sent by their browser
        return {k: keys.get(k, "") for k in SETTING_KEYS}
    if SETTINGS_FILE.exists():
        try:
            return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return {k: "" for k in SETTING_KEYS}


def save_settings(values):
    if values.get("clear"):
        SETTINGS_FILE.unlink(missing_ok=True)
        return
    cur = load_settings()
    for k in SETTING_KEYS:
        v = (values.get(k) or "").strip()
        if v:
            cur[k] = v
    SETTINGS_FILE.write_text(json.dumps(cur, indent=2), encoding="utf-8")


NO_FFMPEG = ("ffmpeg is not installed. Install it (Windows: open PowerShell and run  winget install Gyan.FFmpeg ), then restart the studio.")


def run(cmd, cwd=None):
    if ONLINE and cmd and cmd[0] == FFMPEG:  # the free server has 512 MB: keep ffmpeg small
        cmd = [cmd[0], "-filter_threads", "1", *cmd[1:-1], "-threads", "2", cmd[-1]]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)
    except FileNotFoundError as e:
        raise UserError(NO_FFMPEG) from e
    if p.returncode != 0:
        raise UserError(f"ffmpeg failed: {p.stderr[-800:]}")
    return p


def media_duration(path):
    p = run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)])
    return float(p.stdout.strip())


def wait(seconds, tick):
    """Sleep in 1-second steps, calling tick(remaining) so a Stop press is noticed quickly."""
    end = time.time() + seconds
    while (left := end - time.time()) > 0:
        tick(int(left) + 1)
        time.sleep(min(1, left))


def concat_mp3(parts, path):
    if len(parts) == 1:
        Path(parts[0]).replace(path)
        return
    lst = Path(path).with_suffix(".txt")
    lst.write_text("".join(f"file '{Path(p).as_posix()}'\n" for p in parts), encoding="utf-8")
    try:
        run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(path)])
    finally:
        lst.unlink(missing_ok=True)


# ------------------------------------------------------------------ 1. Downloader
BROWSERS = ("chrome", "edge", "firefox", "brave", "opera")


def download_video(url, mode="video", quality="best", playlist=False, subtitles=False,
                   thumbnail=False, browser="", progress=NOOP):
    url = (url or "").strip()
    if not url:
        raise UserError("Paste a video link first.")
    files, partials = [], set()

    def hook(d):
        for k in ("tmpfilename", "filename"):
            if d.get(k):
                partials.add(Path(d[k]))
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            info = d.get("info_dict") or {}
            idx, cnt = info.get("playlist_index"), info.get("n_entries") or info.get("playlist_count")
            label = f"Downloading {idx}/{cnt}" if playlist and idx and cnt else "Downloading"
            frac = d.get("downloaded_bytes", 0) / total if total else 0
            if playlist and idx and cnt:
                frac = (idx - 1 + frac) / cnt
            progress(min(frac, 0.99), label)
        elif d.get("status") == "finished":
            progress(0.99, "Processing")

    opts = {
        "progress_hooks": [hook],
        "post_hooks": [lambda f: files.append(Path(f))],
        "noplaylist": not playlist,
        "playlistend": 50,
        "windowsfilenames": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreerrors": "only_download" if playlist else False,
    }
    if os.path.isabs(FFMPEG):
        opts["ffmpeg_location"] = str(Path(FFMPEG).parent)
    if browser:
        if browser not in BROWSERS:
            raise UserError("Unknown browser.")
        opts["cookiesfrombrowser"] = (browser,)
    folder = out() / "downloads" / ("%(playlist_title).60s" if playlist else "")
    if mode == "audio":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3",
                                   "preferredquality": "192"}]
        label = ""
    else:
        h = {"1080": 1080, "720": 720, "480": 480}.get(quality)
        cap = f"[height<={h}]" if h else ""
        opts["format"] = f"bv*{cap}+ba/b{cap}/bv*+ba/b"
        if quality == "max":
            # Highest resolution in any codec (VP9/AV1/HEVC may not play in every player).
            opts["format_sort"] = ["res", "fps", "vcodec:h264", "acodec:aac"]
        else:
            # Prefer H.264 + AAC so the MP4 plays in every browser, phone, editor and
            # Windows player (TikTok and YouTube often offer HEVC/VP9/AV1 first).
            opts["format_sort"] = ["vcodec:h264", "res", "fps", "acodec:aac", "ext"]
        opts["merge_output_format"] = "mp4"
        label = {"max": " highest"}.get(quality, f" {h}p" if h else "")
    opts["outtmpl"] = str(folder / f"%(title).80s [%(id)s]{label}.%(ext)s")
    pps = opts.setdefault("postprocessors", [])
    if subtitles:
        opts.update(writesubtitles=True, writeautomaticsub=True,
                    # original Khmer/English tracks only: "km.*" would also pull machine
                    # translations such as "km-en" and run into YouTube's 429 limit
                    subtitleslangs=["km", "km-orig", "en", "en-orig", "en-(US|GB)"])
        pps.append({"key": "FFmpegSubtitlesConvertor", "format": "srt"})
    if thumbnail:
        opts["writethumbnail"] = True
        pps.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg"})
    warning = ""
    try:
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
        except yt_dlp.utils.DownloadError as e:
            if not (subtitles and "subtitle" in str(e).lower()):
                raise
            # subtitles are a bonus: never lose the video because of them
            warning = "Subtitles could not be downloaded (the site limited requests); the video is saved."
            opts.update(writesubtitles=False, writeautomaticsub=False,
                        postprocessors=[p for p in pps if p["key"] != "FFmpegSubtitlesConvertor"])
            files.clear()
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
    except (Cancelled, KeyboardInterrupt):
        for f in partials:  # leave no half-downloaded files behind
            for junk in (f, f.with_name(f.name + ".part"), f.with_name(f.name + ".ytdl")):
                if junk.suffix in (".part", ".ytdl") or junk not in files:
                    junk.unlink(missing_ok=True)
        raise
    except yt_dlp.utils.DownloadError as e:
        msg = re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")
        low = msg.lower()
        if "not a bot" in low:
            raise UserError(YT_BLOCKED if ONLINE else
                            "YouTube asked to confirm you're not a bot: choose your browser under "
                            "'Use my login from' and try again.") from e
        if "cookie" in low and browser:
            raise UserError(f"Could not read your {browser.title()} login. Close {browser.title()} "
                            "completely and try again, or choose Firefox.") from e
        if not browser and re.search(r"\b(private video|log ?in|sign in|age[- ]restricted|"
                                     r"confirm your age|members[- ]only)\b", low):
            msg += " — this video needs a login: choose your browser under 'Use my login from'."
        raise UserError(f"Download failed: {msg}") from e
    except Exception as e:  # noqa: BLE001 - e.g. cookie database errors
        if browser:
            raise UserError(f"Could not read your {browser.title()} login ({e}). Close the browser "
                            "completely and try again, or choose Firefox.") from e
        raise
    if (not info or not files) and ONLINE and re.search(r"youtu\.?be", url):
        raise UserError(YT_BLOCKED)
    if not info:
        raise UserError("Nothing was downloaded from this link.")
    extras = []
    for f in files:
        extras += [p for p in f.parent.glob(glob_escape(f.stem) + "*")
                   if p.suffix.lower() in (".srt", ".jpg") and p not in extras]
    if not files:
        raise UserError("Nothing could be downloaded from this link (videos may be private or removed).")
    return {"file": files[0], "files": files + extras, "title": info.get("title", "video"),
            "count": len(files), "warning": warning}


def glob_escape(s):
    return re.sub(r"([\[\]?*])", r"[\1]", s)


# The online version runs on a server, and YouTube asks servers to prove they are not a bot.
ONLINE = os.environ.get("PUBLIC_MODE") == "1"
YT_BLOCKED = ("YouTube blocks downloads on the online version. Download YouTube videos with the app on "
              "your own computer; TikTok, Facebook and other sites work here.")


def download_many(text, progress=NOOP, **kw):
    """Download several links (one per line or separated by spaces)."""
    urls = [u for u in re.split(r"\s+", (text or "").strip()) if u]
    if not urls:
        raise UserError("Paste a video link first.")
    if len(urls) == 1:
        return download_video(urls[0], progress=progress, **kw)
    files, failed, titles = [], [], []
    for i, u in enumerate(urls):
        sub = lambda f, m, i=i: progress((i + f) / len(urls), f"Link {i+1}/{len(urls)}: {m}")  # noqa: E731
        try:
            r = download_video(u, progress=sub, **kw)
            files += r["files"]; titles.append(r["title"])
            if r.get("warning"):
                failed.append(f"{u} → {r['warning']}")
        except UserError as e:
            failed.append(f"{u} → {e}")
    if not files:
        raise UserError("None of the links could be downloaded:\n" + "\n".join(failed))
    return {"file": files[0], "files": files, "count": len(titles),
            "title": f"{len(titles)} of {len(urls)} links downloaded",
            "warning": "\n".join(failed)}


# ------------------------------------------------------------------ 2. Text to voice
_VOICES = None


def list_voices():
    global _VOICES
    if _VOICES is None:
        try:
            voices = asyncio.run(edge_tts.list_voices())
        except Exception as e:  # noqa: BLE001
            raise UserError("Could not load the voice list. Check your internet connection.") from e
        _VOICES = sorted(({"id": v["ShortName"], "gender": v["Gender"], "locale": v["Locale"]}
                          for v in voices), key=lambda v: v["id"])
    return _VOICES


def split_text(text, limit=700):
    """Split long text into chunks at sentence (or word) boundaries."""
    sentences = re.split(r"(?<=[.!?។៕\n])\s*", text.strip())
    chunks, cur = [], ""
    for s in sentences:
        while len(s) > limit:  # very long sentence: cut at a space
            cut = s.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            chunks.append((cur + " " + s[:cut]).strip()); cur = ""
            s = s[cut:].strip()
        if len(cur) + len(s) + 1 > limit and cur:
            chunks.append(cur); cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        chunks.append(cur)
    return [c for c in chunks if c.strip()]


def srt_time(sec):
    ms = int(round(sec * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def make_srt(cues):
    """cues: [(start_sec, end_sec, text)]"""
    return "".join(f"{i}\n{srt_time(a)} --> {srt_time(b)}\n{t}\n\n"
                   for i, (a, b, t) in enumerate(cues, 1))


KHMER_VOICES = {"Female": "km-KH-SreymomNeural", "Male": "km-KH-PisethNeural"}


def voice_for_text(text, voice):
    """A voice of another language cannot read Khmer script (it returns no audio):
    mostly-Khmer text gets the Khmer voice of the same gender instead."""
    letters = [c for c in text if c.isalpha()]
    khmer = sum("ក" <= c <= "៿" for c in letters)
    if voice.startswith("km-") or not letters or khmer < len(letters) / 2:
        return voice
    gender = next((v["gender"] for v in list_voices() if v["id"] == voice), "Female")
    return KHMER_VOICES.get(gender, KHMER_VOICES["Female"])


def edge_speak(text, voice, rate=0, pitch=0, path=None, progress=NOOP, srt=False):
    if not (text or "").strip():
        raise UserError("Type some text first.")
    if voice not in {v["id"] for v in list_voices()}:
        raise UserError(f"The voice '{voice}' is not available. Pick another voice.")
    voice = voice_for_text(text, voice)
    path = Path(path or out() / "voice" / f"tts_{stamp()}.mp3")
    chunks = split_text(text)
    parts = [path.with_name(f"{path.stem}_part{i:03d}.mp3") for i in range(len(chunks))]
    cues = [[] for _ in chunks]
    done = [0]

    async def one(i, sem):
        async with sem:
            for attempt in range(3):
                try:
                    comm = edge_tts.Communicate(chunks[i], voice, rate=f"{int(rate):+d}%",
                                                pitch=f"{int(pitch):+d}Hz")
                    audio, marks = bytearray(), []

                    async def collect():
                        async for ch in comm.stream():
                            if ch["type"] == "audio":
                                audio.extend(ch["data"])
                            elif ch["type"] == "SentenceBoundary":
                                marks.append((ch["offset"] / 1e7, (ch["offset"] + ch["duration"]) / 1e7,
                                              ch["text"]))

                    await asyncio.wait_for(collect(), timeout=120)
                    if audio:
                        parts[i].write_bytes(audio)
                        cues[i] = marks
                        break
                except Exception:  # noqa: BLE001
                    if attempt == 2:
                        raise
                    await asyncio.sleep(2 + attempt * 3)
            done[0] += 1
            progress(done[0] / len(chunks) * 0.95, f"Making voice {done[0]}/{len(chunks)}")

    async def go():
        sem = asyncio.Semaphore(4)
        await asyncio.gather(*(one(i, sem) for i in range(len(chunks))))

    try:
        asyncio.run(go())
        offsets, t = [], 0.0
        if srt:
            for p in parts:
                offsets.append(t)
                t += media_duration(p)
        concat_mp3(parts, path)
    except (UserError, Cancelled):
        raise
    except Exception as e:  # noqa: BLE001
        print(f"edge-tts failed: {e!r}", flush=True)
        if type(e).__name__ == "NoAudioReceived":
            raise UserError("This voice could not read the text. Pick a voice in the same language "
                            "as the text (for Khmer: km-KH).") from e
        raise UserError("The voice service did not answer. Check your internet connection and "
                        "try again, or pick another voice.") from e
    finally:
        for p in parts:
            p.unlink(missing_ok=True)
    if srt:
        all_cues = [(a + off, b + off, txt) for off, cs in zip(offsets, cues) for a, b, txt in cs]
        path.with_suffix(".srt").write_text(make_srt(all_cues), encoding="utf-8")
    return path


# ------------------------------------------------------------------ 3. Voice clone (ElevenLabs)
EL = "https://api.elevenlabs.io/v1"


def _el_key():
    key = load_settings().get("elevenlabs_key", "")
    if not key:
        raise UserError("Add your ElevenLabs API key in Settings first.")
    return key


def _el(method, path, **kw):
    """Call ElevenLabs and turn every failure into a clear message."""
    headers = {"xi-api-key": _el_key(), **kw.pop("headers", {})}
    try:
        r = requests.request(method, EL + path, headers=headers, timeout=kw.pop("timeout", 180), **kw)
    except requests.RequestException as e:
        raise UserError("Could not reach ElevenLabs. Check your internet connection and try again.") from e
    if r.status_code < 400:
        return r
    try:
        detail = r.json().get("detail", {})
        msg = detail.get("message") if isinstance(detail, dict) else str(detail)
        code = (detail.get("status") or detail.get("code") or "") if isinstance(detail, dict) else ""
    except ValueError:
        msg, code = r.text[:200], ""
    low = f"{code} {msg or ''}".lower()
    # Checked before the 401 test: ElevenLabs answers these with 401 too, though the key is fine.
    if "voice_cloning" in low or "subscription" in low or "upgrade" in low or "plan" in low or r.status_code == 402:
        raise UserError("Your ElevenLabs plan does not include voice cloning. "
                        "Instant voice cloning needs the Starter plan or higher.")
    if "quota" in low or "credits" in low:
        raise UserError("Your ElevenLabs account is out of credits for this month.")
    if "permission" in low:
        raise UserError("Your ElevenLabs API key is missing a permission. On elevenlabs.io open "
                        "Developers > API Keys, edit the key and allow Voices (write) and Text to Speech, "
                        "or create a key with full access, then save it in Settings.")
    if r.status_code == 401 or "api_key" in code:
        raise UserError("Your ElevenLabs API key is not valid. Copy it again from elevenlabs.io "
                        "(Developers > API Keys) and save it in Settings.")
    if r.status_code == 404:
        raise UserError("That cloned voice was not found. Click 'Refresh list' and pick it again.")
    raise UserError(f"ElevenLabs could not do this ({r.status_code}): {msg}")


def cloned_voices():
    r = _el("GET", "/voices", timeout=30)
    return [{"id": v["voice_id"], "name": v["name"]} for v in r.json().get("voices", [])
            if v.get("category") in ("cloned", "generated", "professional")]


def _as_mp3(path):
    """Browser recordings (WebM/Ogg) often carry no length and ElevenLabs may refuse them:
    turn anything that is not MP3/WAV/M4A/FLAC into a clean mono MP3."""
    path = Path(path)
    if path.suffix.lower() in (".mp3", ".wav", ".m4a", ".flac"):
        return path
    out = path.with_suffix(".mp3")
    try:
        run([FFMPEG, "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", "44100", "-b:a", "192k", str(out)])
    except UserError as e:
        raise UserError(f"'{path.name.split('_', 3)[-1]}' is not an audio file that can be read.") from e
    path.unlink(missing_ok=True)
    return out


def clone_voice(name, sample_paths, consent):
    if not consent:
        raise UserError("Please confirm you own this voice or have the speaker's permission.")
    if not sample_paths:
        raise UserError("Upload at least one clear audio sample (30 seconds to a few minutes).")
    sample_paths = [_as_mp3(s) for s in sample_paths]
    total = 0.0
    for s in sample_paths:
        try:
            total += media_duration(s)
        except UserError as e:
            raise UserError(f"'{Path(s).name.split('_', 3)[-1]}' is not an audio file that can be read.") from e
    if total < 10:
        raise UserError(f"The samples are only {total:.0f} seconds long. Upload at least 30 seconds "
                        "of clear speech for a good clone.")
    _el_key()
    name = (name or "").strip() or f"My voice {stamp()}"
    files = [("files", (Path(s).name, open(s, "rb"))) for s in sample_paths]
    try:
        r = _el("POST", "/voices/add", data={"name": name}, files=files)
    finally:
        for _, (_, fh) in files:
            fh.close()
    return {"id": r.json()["voice_id"], "name": name}


def delete_cloned_voice(voice_id):
    if not voice_id:
        raise UserError("Pick a cloned voice first.")
    _el("DELETE", f"/voices/{voice_id}", timeout=30)


def eleven_speak(text, voice_id, stability=0.5, similarity=0.75, path=None, progress=NOOP):
    if not (text or "").strip():
        raise UserError("Type some text first.")
    if not voice_id:
        raise UserError("Create or pick a cloned voice first.")
    path = Path(path or out() / "clone" / f"clone_{stamp()}.mp3")
    chunks = split_text(text, 2500)
    parts = []
    try:
        for i, chunk in enumerate(chunks):
            progress(i / len(chunks), f"Speaking part {i+1}/{len(chunks)}")
            r = _el("POST", f"/text-to-speech/{voice_id}", headers={"accept": "audio/mpeg"},
                    json={"text": chunk, "model_id": "eleven_multilingual_v2",
                          "voice_settings": {"stability": float(stability),
                                             "similarity_boost": float(similarity)}})
            part = path.with_name(f"{path.stem}_part{i:03d}.mp3")
            part.write_bytes(r.content)
            parts.append(part)
        concat_mp3(parts, path)
    finally:
        for p in parts:
            p.unlink(missing_ok=True)
    return path


# ------------------------------------------------------------------ 4a. AI story writer
STORY_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "character": {"type": "string"},
        "scenes": {"type": "array", "items": {
            "type": "object",
            "properties": {"narration": {"type": "string"}, "image_prompt": {"type": "string"}},
            "required": ["narration", "image_prompt"], "additionalProperties": False}},
    },
    "required": ["title", "character", "scenes"],
    "additionalProperties": False,
}


def story_prompt(idea, scenes, language, style):
    return f"""Write a short video story from this idea: {idea}

Rules:
- Exactly {scenes} scenes. Each scene is shown as one picture while a narrator reads it.
- "narration": 1-2 short, vivid sentences in {language} (natural spoken {language}, no scene numbers).
- "image_prompt": in English, a concrete visual description of that scene for an image AI:
  who is in frame, action, place, time of day, camera angle, mood. Visual style: {style}.
  No text, letters or logos in the picture.
- "character": in English, one sentence fixing the main character's look (age, face, hair,
  clothes, colours) so every picture shows the same person or creature. Empty if no character.
- "title": a short title in {language}.
- Give the story a hook in scene 1, a turn in the middle and a satisfying ending.
Reply with JSON only: {{"title": "...", "character": "...", "scenes": [{{"narration": "...", "image_prompt": "..."}}]}}"""


# Scripts a small free model sometimes mixes into another language (e.g. a Thai word in Khmer).
FOREIGN = {"Khmer": r"[฀-๿຀-໿က-႟]", "Thai": r"[ក-៿຀-໿]"}


def _clean_narration(text, language):
    pat = FOREIGN.get(language)
    if pat:
        text = re.sub(r"\s{2,}", " ", re.sub(pat + "+", "", text))
    return text.strip()


def _check_story(data, scenes, language=""):
    try:
        out = {"title": str(data.get("title", "")).strip(),
               "character": str(data.get("character", "")).strip(),
               "scenes": [{"narration": _clean_narration(str(s["narration"]), language),
                           "image_prompt": str(s["image_prompt"]).strip()}
                          for s in data["scenes"] if str(s.get("narration", "")).strip()]}
    except (KeyError, TypeError, AttributeError) as e:
        raise UserError("The AI writer returned a story in the wrong shape. Try again.") from e
    if not out["scenes"]:
        raise UserError("The AI writer returned an empty story. Try again.")
    out["scenes"] = out["scenes"][:max(scenes, 1) + 2]
    return out


def story_request(idea, scenes=6, language="English", style="Cinematic"):
    """The writer's prompt and the scene count, checked."""
    idea = (idea or "").strip()
    if not idea:
        raise UserError("Type a story idea first, e.g. 'a lost puppy finds its way home'.")
    scenes = max(2, min(int(scenes), 20))
    return story_prompt(idea, scenes, language, style), scenes


def story_from_text(text, scenes, language=""):
    """A story the visitor's browser got from the free writer (the online server is blocked there)."""
    text = re.sub(r"^```(?:json)?|```$", "", (text or "").strip()).strip()
    try:
        data = json.loads(text)
    except ValueError as e:
        raise UserError("The AI writer returned a story in the wrong shape. Try again.") from e
    return _check_story(data, max(2, min(int(scenes), 20)), language)


def write_story(idea, scenes=6, language="English", style="Cinematic", progress=NOOP):
    prompt, scenes = story_request(idea, scenes, language, style)
    key = load_settings().get("anthropic_key", "")
    progress(0.1, "Writing the story with Claude" if key else "Writing the story")
    data = _story_claude(prompt, key) if key else _story_free(prompt, progress)
    progress(1, "Done")
    return _check_story(data, scenes, language)


def _story_claude(prompt, key):
    import anthropic  # imported here so the rest of the app works without it

    client = anthropic.Anthropic(api_key=key, max_retries=2)
    try:
        resp = client.beta.messages.create(
            model="claude-opus-5-5",
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "low",
                           "format": {"type": "json_schema", "schema": STORY_SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.AuthenticationError as e:
        raise UserError("Your Anthropic API key is not valid. Check it in Settings "
                        "(platform.claude.com > API keys).") from e
    except anthropic.PermissionDeniedError as e:
        raise UserError("Your Anthropic API key is not allowed to use this model.") from e
    except anthropic.RateLimitError as e:
        raise UserError("Claude is busy for your account right now. Wait a minute and try again.") from e
    except anthropic.BadRequestError as e:
        msg = getattr(e, "message", str(e))
        if "credit" in msg.lower() or "billing" in msg.lower():
            raise UserError("Your Anthropic account has no credit left. Add credit at platform.claude.com.") from e
        raise UserError(f"Claude could not write this story: {msg}") from e
    except anthropic.APIStatusError as e:
        raise UserError(f"Claude had a problem ({e.status_code}). Try again in a minute.") from e
    except anthropic.APIConnectionError as e:
        raise UserError("Could not reach Claude. Check your internet connection.") from e
    if resp.stop_reason == "refusal":
        raise UserError("Claude declined to write this story. Try a different idea.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except ValueError as e:
        raise UserError("Claude's story could not be read. Try again.") from e


def _story_free(prompt, progress):
    key = load_settings().get("pollinations_key", "")
    hdr = {"Authorization": f"Bearer {key}"} if key else {}
    body = {"model": "openai", "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": prompt}]}
    last = ""
    for attempt in range(6):
        try:
            r = requests.post("https://text.pollinations.ai/openai", json=body, headers=hdr, timeout=120)
            if r.ok:
                text = r.json()["choices"][0]["message"]["content"]
                text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
                return json.loads(text)
            last = f"HTTP {r.status_code}"
            m = re.search(r"(?:wait|after) (\d+) ?s", r.text)
            if r.status_code in (402, 429) and m:
                wait(int(m.group(1)) + 2, lambda s: progress(0.2, f"Waiting {s}s (free writer limit)"))
                continue
        except (requests.RequestException, ValueError, KeyError, IndexError) as e:
            last = str(e)[:120]
        wait(5 + attempt * 5, lambda s: progress(0.2, "Retrying"))
    raise UserError(f"The free story writer did not answer ({last}). Try again, or add an "
                    "Anthropic key in Settings for Claude.")


# ------------------------------------------------------------------ 4b. AI movie
STYLES = {
    "Cinematic": "cinematic film still, dramatic lighting, shallow depth of field, 35mm, highly detailed",
    "Anime": "2D anime illustration, hand-drawn cel shading, clean line art, flat vibrant colors, Japanese animation key visual",
    "Cartoon": "2D cartoon illustration, bold outlines, flat bright colors, children's book style",
    "3D animated": "3d animated movie style, soft lighting, cute, highly detailed render",
    "Realistic photo": "photorealistic, natural light, 8k photo",
    "Watercolor": "watercolor painting, soft textures, storybook illustration",
    "Comic book": "comic book panel, ink outlines, halftone shading, dynamic composition",
    "Pixel art": "detailed pixel art, 16-bit retro game style",
    "Dark fantasy": "dark fantasy art, moody, epic, volumetric fog",
}


def split_scenes(story):
    lines = [l.strip() for l in (story or "").splitlines() if l.strip()]
    if len(lines) >= 2:
        return lines
    return [p for p in re.split(r"(?<=[.!?។])\s+", (story or "").strip()) if p]


def to_english(text):
    """Image/video AI understands English best: translate other languages (Khmer etc.)
    for the picture prompt only. Narration and subtitles keep the original words."""
    if text.isascii():
        return text
    try:
        r = requests.get("https://translate.googleapis.com/translate_a/single",
                         params={"client": "gtx", "sl": "auto", "tl": "en", "dt": "t", "q": text},
                         timeout=15)
        out = "".join(part[0] for part in r.json()[0] if part[0])
        return out or text
    except Exception:  # noqa: BLE001 - translation is a nice-to-have
        return text


def build_prompt(text, style, character=""):
    parts = [STYLES.get(style, ""), to_english(text)]
    if character:
        parts.append(f"Main character: {to_english(character)}")
    return ". ".join(p for p in parts if p) + ". No text, no watermark."


def gen_image(prompt, seed, path, size=(1280, 720), progress=NOOP):
    w, h = size
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt)
           + f"?width={w}&height={h}&nologo=true&seed={seed}&model=flux")
    key = load_settings().get("pollinations_key", "")
    hdr = {"Authorization": f"Bearer {key}"} if key else {}
    last = ""
    for attempt in range(8):
        try:
            r = requests.get(url, headers=hdr, timeout=180)
            if r.ok and r.headers.get("content-type", "").startswith("image"):
                Path(path).write_bytes(r.content)
                img = Image.open(path).convert("RGB")
                if not key:  # free tier stamps a small logo bottom-right: crop it off (keeps shape)
                    iw, ih = img.size
                    img = img.crop((int(iw * .06), 0, iw, int(ih * .94)))
                fit_image(img, size).save(path, "JPEG", quality=95)
                return Path(path)
            last = f"HTTP {r.status_code}"
            m = re.search(r"Retry after (\d+)s", r.text)
            if r.status_code == 402 and m:  # free tier: 1 image / 45 s
                wait(int(m.group(1)) + 2,
                     lambda s: progress(f"waiting {s}s (free image limit; a Pollinations key removes it)"))
                continue
        except requests.RequestException as e:
            last = str(e)
        wait(5 + attempt * 5, lambda s: progress("retrying"))
    raise UserError(f"The image service did not answer ({last}). Try again in a minute.")


def fit_image(img, size):
    """Cover-crop an image to exactly size (no stretching)."""
    w, h = size
    iw, ih = img.size
    scale = max(w / iw, h / ih)
    img = img.resize((max(w, round(iw * scale)), max(h, round(ih * scale))), Image.LANCZOS)
    iw, ih = img.size
    left, top = (iw - w) // 2, (ih - h) // 2
    return img.crop((left, top, left + w, top + h))


def gen_video_replicate(prompt, model, path, progress=NOOP):
    token = load_settings().get("replicate_token", "")
    if not token:
        raise UserError("AI video clips need a Replicate API token (Settings).")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", model or ""):
        raise UserError("The Replicate model name should look like 'owner/model', e.g. minimax/video-01.")
    hdr = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def call(method, url, **kw):
        try:
            r = requests.request(method, url, headers=hdr, timeout=kw.pop("timeout", 60), **kw)
        except requests.RequestException as e:
            raise UserError("Could not reach Replicate. Check your internet connection.") from e
        if r.status_code in (401, 403):
            raise UserError("Your Replicate API token is not valid. Copy it again from "
                            "replicate.com (Account > API tokens) and save it in Settings.")
        if r.status_code == 402:
            raise UserError("Your Replicate account needs billing set up or more credit.")
        if r.status_code == 404:
            raise UserError(f"Replicate model '{model}' was not found. Check the name on replicate.com.")
        if r.status_code == 422:
            raise UserError(f"Replicate model '{model}' does not accept a text prompt this way. "
                            "Try minimax/video-01.")
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", "")
            except ValueError:
                detail = "the service refused the request"
            raise UserError(f"Replicate error {r.status_code}: {str(detail)[:200]}")
        return r

    pred = call("POST", f"https://api.replicate.com/v1/models/{model}/predictions",
                json={"input": {"prompt": prompt}}).json()
    t0 = time.time()
    try:
        while pred["status"] not in ("succeeded", "failed", "canceled"):
            if time.time() - t0 > 900:
                raise UserError("The video clip took longer than 15 minutes. Try again later.")
            wait(5, lambda s: progress(f"making video clip ({int(time.time() - t0)}s)"))
            pred = call("GET", pred["urls"]["get"]).json()
    except Cancelled:
        try:  # don't keep paying for a clip nobody will use
            call("POST", pred["urls"]["cancel"])
        except UserError:
            pass
        raise
    if pred["status"] != "succeeded":
        raise UserError(f"Replicate could not make the clip: {pred.get('error') or pred['status']}")
    out = pred["output"]
    out = out[0] if isinstance(out, list) else out
    try:
        Path(path).write_bytes(requests.get(out, timeout=300).content)
    except requests.RequestException as e:
        raise UserError("Could not download the finished clip from Replicate.") from e
    return Path(path)


KHMER = re.compile(r"[ក-៿᧠-᧿]")


def _break_ok(t, i):
    """True if a line may break before t[i] without splitting a Khmer letter cluster."""
    c, prev = t[i], t[i - 1]
    if prev == "្":  # coeng: next consonant is a subscript
        return False
    return not KHMER.match(c) or "ក" <= c <= "ឳ"


AFTER_BREAK = set(" ​—–-,;:!?)។៕៖")   # a line may end with these
NO_LINE_START = set("—–,;:!?)។៕៖")           # a line should not start with these


def _break_rank(t, i):
    """How good it is to start a new line at t[i]: 4 space/punctuation, 3 change of script,
    2 before a Khmer consonant that starts a syllable (a vowel sign or coeng follows it),
    1 before a consonant that is probably a final consonant (may be inside a word),
    0 never (splits a letter cluster or a Latin word)."""
    c, prev = t[i], t[i - 1]
    if c == " " or prev in AFTER_BREAK:
        return 0 if c in NO_LINE_START else 4
    if c in NO_LINE_START or not _break_ok(t, i):
        return 0
    kc, kp = bool(KHMER.match(c)), bool(KHMER.match(prev))
    if not kc and not kp:
        return 0 if (c.isalnum() and prev.isalnum()) else 3
    if kc != kp:
        return 3
    nxt = t[i + 1] if i + 1 < len(t) else ""
    # vowel signs, ំ ះ ៈ, the register shifters ៉ ៊ and coeng follow a syllable's first consonant;
    # bantoc ់ and the other marks (U+17CB-17D1) sit on a final consonant
    return 2 if ("ា" <= nxt <= "៊" or nxt == "្") else 1


def wrap_caption(text, max_chars):
    """Balanced line wrapping. Khmer is written without spaces between words, so inside long
    runs it breaks at the best syllable boundary near the middle, never inside a cluster."""
    text = " ".join(text.split())
    lines = []
    while len(text) > max_chars:
        n = -(-len(text) // max_chars)                    # lines still needed
        target = min(max_chars, -(-len(text) // n) + 1)  # balanced length
        lo = max(1, int(target * 0.6))
        best, best_key = None, None
        for i in range(1, min(max_chars, len(text) - 1) + 1):
            r = _break_rank(text, i)
            if r:
                key = (i >= lo, r, -abs(i - target))
                if best_key is None or key > best_key:
                    best, best_key = i, key
        cut = best or max_chars
        lines.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        lines.append(text)
    return lines


def ass_time(sec):
    cs = int(round(sec * 100))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def caption_ass(text, dur, path, size=(1280, 720)):
    """Subtitle file rendered by ffmpeg/libass, which shapes Khmer and other complex scripts."""
    w, h = size
    khmer = bool(KHMER.search(text))
    fsize = round(min(w, h) * (0.052 if w >= h else 0.05))
    while True:  # long text: up to 25% smaller letters instead of a wall of lines
        max_chars = max(16, int((w - 120) / (fsize * (0.62 if khmer else 0.5))))
        lines = wrap_caption(text, max_chars)
        if len(lines) <= 3 or fsize <= round(min(w, h) * 0.039):
            break
        fsize = round(fsize * 0.92)
    if os.name == "nt":
        font = "Khmer UI" if khmer else "Segoe UI"
    else:
        font = "Noto Sans Khmer" if khmer else "Noto Sans"
    body = r"\N".join(l.replace("{", "(").replace("}", ")") for l in lines)
    margin_v = round(h * (0.12 if h > w else 0.05))
    Path(path).write_text(f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font},{fsize},&H00FFFFFF,&H00FFFFFF,&H80000000,&H80000000,1,0,0,0,100,100,0,0,3,10,0,2,60,60,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,{ass_time(dur)},Default,,0,0,0,,{{\\fad(250,200)}}{body}
""", encoding="utf-8-sig")
    return Path(path)


CAMERA_MOVES = ("zoom_in", "pan_right", "zoom_out", "pan_left")


def camera_filter(move, dur, size):
    w, h = size
    frames = max(int(dur * 30), 1)
    p = f"min(on/{frames},1)"
    z, x, y = {
        "zoom_in": (f"1+0.22*{p}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
        "zoom_out": (f"1.22-0.22*{p}", "iw/2-(iw/zoom/2)", "ih/2-(ih/zoom/2)"),
        "pan_right": ("1.18", f"(iw-iw/zoom)*{p}", "ih/2-(ih/zoom/2)"),
        "pan_left": ("1.18", f"(iw-iw/zoom)*(1-{p})", "ih/2-(ih/zoom/2)"),
    }[move]
    return (f"[0:v]scale={w*2}:{h*2},zoompan=z='{z}':d=1:x='{x}':y='{y}':s={w}x{h}:fps=30,"
            "setsar=1")


def make_scene_clip(visual, is_video, audio, captions, text, out, idx, size=(1280, 720), fade=0.0):
    """fade > 0: fade in from and out to black inside the clip (online, where clips are joined
    without crossfades to stay within the server's memory)."""
    w, h = size
    dur = media_duration(audio) + 0.6
    if is_video:
        vin = ["-stream_loop", "-1", "-i", str(visual)]
        fc = f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps=30,setsar=1"
    else:
        vin = ["-loop", "1", "-framerate", "30", "-i", str(visual)]
        fc = camera_filter(CAMERA_MOVES[idx % len(CAMERA_MOVES)], dur, size)
    if captions:
        # relative file name + cwd avoids Windows path escaping inside the filter
        ass = caption_ass(text, dur, Path(out).with_suffix(".ass"), size)
        fc += f",ass={ass.name}"
    fc += "[v]"
    amap = "1:a"
    if fade:
        f = min(fade, dur / 4)
        fc = (fc[:-3] + f",fade=t=in:st=0:d={f:.3f},fade=t=out:st={dur - f:.3f}:d={f:.3f}[v];"
              f"[1:a]afade=t=in:st=0:d={f:.3f},afade=t=out:st={dur - f:.3f}:d={f:.3f}[a]")
        amap = "[a]"
    run([FFMPEG, "-y", *vin, "-i", str(audio), "-filter_complex", fc, "-map", "[v]", "-map", amap,
         "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
         "-r", "30", "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k", str(out)],
        cwd=Path(out).parent)
    return Path(out)


TRANSITIONS = {"fade": "fade", "dip to black": "fadeblack", "slide": "slideleft",
               "dissolve": "dissolve", "none": None}


def xfade_graph(durations, transition="fade", t=0.5):
    """filter_complex joining clips with video + audio crossfades. Returns (graph, out_v, out_a)."""
    n = len(durations)
    t = min(t, min(durations) / 3)
    parts, v, a, total = [], "[0:v]", "[0:a]", durations[0]
    for k in range(1, n):
        off = total - t
        parts.append(f"{v}[{k}:v]xfade=transition={transition}:duration={t:.3f}:offset={off:.3f}[v{k}]")
        parts.append(f"{a}[{k}:a]acrossfade=d={t:.3f}[a{k}]")
        v, a = f"[v{k}]", f"[a{k}]"
        total += durations[k] - t
    return ";".join(parts), v, a


def join_clips(clips, out, transition="fade"):
    xf = TRANSITIONS.get(transition)
    if len(clips) == 1 or not xf or ONLINE:  # online: the fades are already inside each clip
        lst = Path(out).with_suffix(".txt")
        lst.write_text("".join(f"file '{c.as_posix()}'\n" for c in clips), encoding="utf-8")
        run([FFMPEG, "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)])
        return Path(out)
    graph, v, a = xfade_graph([media_duration(c) for c in clips], xf)
    cmd = [FFMPEG, "-y"]
    for c in clips:
        cmd += ["-i", str(c)]
    run(cmd + ["-filter_complex", graph, "-map", v, "-map", a, "-c:v", "libx264", "-preset", "veryfast",
               "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(out)])
    return Path(out)


def make_movie(story, style="Cinematic", visuals="images", replicate_model="minimax/video-01",
               narrator="neural", voice="en-US-AndrewNeural", clone_id="", rate=0,
               captions=True, music=None, music_vol=0.15, aspect="16:9", transition="fade",
               character="", prompts="", progress=NOOP):
    scenes = split_scenes(story)
    if not scenes:
        raise UserError("Write your story first (one scene per line works best).")
    if len(scenes) > 30:
        raise UserError("Please keep it to 30 scenes or fewer.")
    if narrator == "clone" and not clone_id:
        raise UserError("Pick a cloned voice in the Voice clone tab first, or choose the neural narrator.")
    prompt_lines = [p.strip() for p in (prompts or "").splitlines() if p.strip()]
    if len(prompt_lines) != len(scenes):
        prompt_lines = []  # story was edited: fall back to the narration text
    work = out() / "_work" / stamp()
    work.mkdir(parents=True)
    try:
        if music:  # keep a copy: uploads are cleaned up, but a scene may be redone later
            music = Path(shutil.copy(music, work / ("music" + Path(music).suffix.lower())))
        proj = {"scenes": scenes, "prompts": prompt_lines or list(scenes), "style": style,
                "visuals": visuals, "replicate_model": replicate_model, "narrator": narrator,
                "voice": voice, "clone_id": clone_id, "rate": int(rate), "captions": bool(captions),
                "music": music.name if music else "", "music_vol": float(music_vol),
                "aspect": aspect if aspect in ASPECTS else "16:9", "transition": transition,
                "character": character, "seed": int(time.time()) % 100000,  # one seed: one look
                "visual_files": [""] * len(scenes), "clip_files": [""] * len(scenes), "movie": ""}
        n = len(scenes)
        for i in range(n):
            _render_scene(work, proj, i, lambda f, m: progress((i + f) / n, f"Scene {i+1}/{n}: {m}"),
                          new_voice=True)
        progress(0.96, "Joining scenes")
        return _finish_movie(work, proj, progress)
    except BaseException:  # error or Stop: leave no half-made files behind
        shutil.rmtree(work, ignore_errors=True)
        raise


IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif")
VIDEO_EXT = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi")


def use_own_visual(src, dest, size):
    """Turn the user's own picture or video clip into a scene visual.
    dest has no extension; returns (path, is_video)."""
    src = Path(src)
    ext = src.suffix.lower()
    if ext in IMAGE_EXT:
        try:
            from PIL import ImageOps
            with Image.open(src) as im:
                im = ImageOps.exif_transpose(im).convert("RGB")  # phone photos: keep them upright
                out = dest.with_suffix(".jpg")
                fit_image(im, size).save(out, quality=92)
                return out, False
        except OSError as e:
            raise UserError("That picture could not be opened. Use a JPG, PNG or WEBP file.") from e
    if ext in VIDEO_EXT:
        out = dest.with_suffix(ext)
        shutil.copy(src, out)
        try:
            if media_duration(out) <= 0:
                raise ValueError
        except Exception as e:  # noqa: BLE001
            out.unlink(missing_ok=True)
            raise UserError("That video could not be read. Use an MP4 or MOV file.") from e
        return out, True
    raise UserError("Upload a picture (JPG, PNG, WEBP) or a video clip (MP4, MOV, WEBM).")


# Own narration: trim silence at both ends, then even out the loudness so a phone or laptop
# microphone sounds like the AI voices in the other scenes.
TRIM = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.15"
VOICE_FILTER = f"{TRIM},areverse,{TRIM},areverse,loudnorm=I=-16:TP=-1.5:LRA=11"


def use_own_voice(src, dest):
    """Turn the user's recording (any audio or video file) into the scene's narration MP3."""
    tmp = Path(dest).with_name(Path(dest).stem + "_new.mp3")
    try:
        run([FFMPEG, "-y", "-i", str(src), "-vn", "-af", VOICE_FILTER, "-ac", "2", "-ar", "44100",
             "-b:a", "192k", str(tmp)])
        secs = media_duration(tmp)
    except UserError as e:
        tmp.unlink(missing_ok=True)
        raise UserError("That recording could not be read. Record again or use an MP3/M4A/WAV file.") from e
    if secs < 0.5:
        tmp.unlink(missing_ok=True)
        raise UserError("The recording is silent. Check the microphone and record again.")
    tmp.replace(dest)
    return Path(dest)


def _render_scene(work, proj, i, progress, new_voice=False, own=None, own_voice=None, keep_visual=False):
    """Make (or remake) scene i: narration, picture or video clip, then the scene's video.
    own: the user's own picture or clip; own_voice: the user's own narration recording;
    keep_visual: reuse the scene's current picture (only the narration changed)."""
    text, size = proj["scenes"][i], ASPECTS[proj["aspect"]]
    audio = work / f"a{i:02d}.mp3"
    own_list = proj.setdefault("own_voice", [False] * len(proj["scenes"]))
    if own_voice:
        progress(0, "voice")
        use_own_voice(own_voice, audio)
        own_list[i] = True
    elif new_voice or not audio.exists():
        own_list[i] = False
        progress(0, "voice")
        if proj["narrator"] == "clone":
            eleven_speak(text, proj["clone_id"], path=audio)
        else:
            edge_speak(text, proj["voice"], proj["rate"], 0, path=audio)
    progress(0.3, "picture")
    prompt = build_prompt(proj["prompts"][i] or text, proj["style"], proj["character"])
    tag = f"{i:02d}_{os.urandom(2).hex()}"  # new name each time, so the browser shows the new one
    sub = lambda m: progress(0.3, m)  # noqa: E731
    old_visual = proj["visual_files"][i]
    if keep_visual and old_visual and (work / old_visual).exists():
        visual, is_video = work / old_visual, not old_visual.endswith(".jpg")
    elif own:
        visual, is_video = use_own_visual(own, work / f"v{tag}", size)
    elif proj["visuals"] == "video":
        visual = gen_video_replicate(prompt, (proj["replicate_model"] or "").strip(), work / f"v{tag}.mp4", sub)
        is_video = True
    else:
        seed = proj["seed"] + proj.get("redo", {}).get(str(i), 0) * 7919  # a redo gets a new picture
        visual, is_video = gen_image(prompt, seed, work / f"v{tag}.jpg", size, sub), False
    progress(0.7, "rendering")
    fade = 0.4 if ONLINE and TRANSITIONS.get(proj["transition"]) else 0.0
    clip = make_scene_clip(visual, is_video, audio, proj["captions"], text, work / f"s{tag}.mp4", i, size,
                           fade=fade)
    for old in (proj["visual_files"][i], proj["clip_files"][i]):
        if old and old != visual.name:
            (work / old).unlink(missing_ok=True)
            (work / old).with_suffix(".ass").unlink(missing_ok=True)
    proj["visual_files"][i], proj["clip_files"][i] = visual.name, clip.name


def _finish_movie(work, proj, progress=NOOP):
    """Join the scene clips, add music, write the SRT and save the project. Returns the result."""
    clips = [work / c for c in proj["clip_files"]]
    joined = join_clips(clips, work / "joined.mp4", proj["transition"])
    final = out() / "movies" / f"movie_{stamp()}.mp4"
    music = work / proj["music"] if proj["music"] else None
    if music and music.exists():
        progress(0.98, "Adding music")
        dur = media_duration(joined)
        run([FFMPEG, "-y", "-i", str(joined), "-stream_loop", "-1", "-i", str(music),
             "-filter_complex",
             f"[1:a]volume={float(proj['music_vol'])},afade=t=out:st={max(dur - 2, 0):.2f}:d=2[m];"
             "[0:a][m]amix=inputs=2:duration=first:normalize=0[a]",
             "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(final)])
    else:
        shutil.copy(joined, final)
    (work / "joined.mp4").unlink(missing_ok=True)
    (work / "joined.txt").unlink(missing_ok=True)
    if proj["captions"]:  # also give the subtitles as a file, for YouTube/TikTok uploads
        srt, t = [], 0.0
        durs = [media_duration(c) for c in clips]
        overlap = (0.0 if ONLINE or not TRANSITIONS.get(proj["transition"]) or len(clips) == 1
                   else min(0.5, min(durs) / 3))
        for text, d in zip(proj["scenes"], durs):
            srt.append((t, t + d - 0.6, text))
            t += d - overlap
        final.with_suffix(".srt").write_text(make_srt(srt), encoding="utf-8")
    proj["movie"] = final.name
    (work / "project.json").write_text(json.dumps(proj, ensure_ascii=False, indent=1), encoding="utf-8")
    files = [final] + ([final.with_suffix(".srt")] if proj["captions"] else [])
    return {"file": final, "files": files, "project": work.name,
            "scenes": [{"text": s, "prompt": p, "image": work / v if v.endswith(".jpg") else None,
                        "video": work / v if not v.endswith(".jpg") else None,
                        "audio": work / f"a{k:02d}.mp3",
                        "own_voice": bool(proj.get("own_voice", [False] * len(proj["scenes"]))[k])}
                       for k, (s, p, v) in enumerate(zip(proj["scenes"], proj["prompts"], proj["visual_files"]))],
            "images": [work / v for v in proj["visual_files"] if v.endswith(".jpg")]}


def load_project(project):
    if not re.fullmatch(r"\d{8}_\d{6}_[0-9a-f]{4}", project or ""):
        raise UserError("Unknown movie project.")
    work = out() / "_work" / project
    try:
        return work, json.loads((work / "project.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise UserError("This movie can no longer be edited (its scene files were cleaned up "
                        "after 7 days). Make it again.") from e


def redo_scene(project, scene, text=None, prompt=None, own=None, own_voice=None, replace=True,
               progress=NOOP):
    """Remake one scene (a new picture, and new narration if the text changed), then rebuild
    the movie. own_voice: the user's recorded narration; when only the narration changes, the
    picture is kept. replace=True deletes the previous version of the movie."""
    work, proj = load_project(project)
    n = len(proj["scenes"])
    i = int(scene)
    if not 0 <= i < n:
        raise UserError("That scene does not exist.")
    new_voice = False
    if text is not None and text.strip() and text.strip() != proj["scenes"][i]:
        proj["scenes"][i], new_voice = " ".join(text.split()), True
    prompt_changed = prompt is not None and " ".join(prompt.split()) != proj["prompts"][i]
    if prompt_changed:
        proj["prompts"][i] = " ".join(prompt.split())
    keep_visual = bool(own_voice) and not own and not prompt_changed
    if not keep_visual:
        proj.setdefault("redo", {})[str(i)] = proj.get("redo", {}).get(str(i), 0) + 1
    old_movie = out() / "movies" / proj["movie"] if proj.get("movie") else None
    try:
        _render_scene(work, proj, i, lambda f, m: progress(f * 0.9, f"Scene {i+1}/{n}: {m}"),
                      new_voice and not own_voice, own, own_voice, keep_visual)
    finally:
        for f in (own, own_voice):  # a copy is now in the project
            if f and Path(f).parent.name == "_uploads":
                Path(f).unlink(missing_ok=True)
    progress(0.92, "Joining scenes")
    result = _finish_movie(work, proj, progress)
    if replace and old_movie and old_movie != result["file"]:
        old_movie.unlink(missing_ok=True)
        old_movie.with_suffix(".srt").unlink(missing_ok=True)
    return result


# ------------------------------------------------------------------ Library
def prune_users(root, max_age):
    """Public mode: delete visitors' folders not touched for `max_age` seconds."""
    cutoff = time.time() - max_age
    for d in Path(root).glob("*"):
        try:
            newest = max([f.stat().st_mtime for f in d.rglob("*")] + [d.stat().st_mtime])
            if newest < cutoff:
                shutil.rmtree(d)
        except OSError:
            pass


def prune_temp(max_age=7 * 86400):
    """Delete movie projects (scene files) and uploads older than 7 days (run at start-up)."""
    cutoff = time.time() - max_age
    for sub in ("_work", "_uploads"):
        for p in (out() / sub).iterdir():
            try:
                if p.stat().st_mtime < cutoff:
                    shutil.rmtree(p) if p.is_dir() else p.unlink()
            except OSError:
                pass  # in use: try again next start


def list_library():
    items = []
    for sub in LIBRARY_DIRS:
        for f in (out() / sub).rglob("*"):
            if f.is_file() and not f.name.endswith((".part", ".ytdl", ".txt")):
                st = f.stat()
                items.append({"folder": sub, "path": f.relative_to(out()).as_posix(), "name": f.name,
                              "size": st.st_size, "time": st.st_mtime})
    return sorted(items, key=lambda i: -i["time"])


def delete_output(rel):
    p = (out() / rel).resolve()
    roots = [(out() / s).resolve() for s in LIBRARY_DIRS]
    if not any(r in p.parents for r in roots) or not p.is_file():
        raise UserError("That file can't be deleted.")
    p.unlink()
    parent = p.parent
    if parent not in roots and not any(parent.iterdir()):
        parent.rmdir()  # empty playlist folder
