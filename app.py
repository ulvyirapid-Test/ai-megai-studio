"""
AI Media Studio - local web app.
Run:  python app.py             this computer only (opens http://127.0.0.1:7860)
      python app.py --network   also phones and other devices, with a password
      python app.py --set-password
      PUBLIC_MODE=1 python app.py   shared online server (Hugging Face): every visitor gets their
                                    own folder, uses their own keys, and files go after 24 hours
"""
import argparse
import contextvars
import datetime
import os
import getpass
import sys
import threading
import traceback
import urllib.parse
import uuid
import webbrowser
from pathlib import Path

from flask import Flask, abort, jsonify, redirect, request, send_from_directory, session
from werkzeug.utils import secure_filename

import access
import core

PORT = int(os.environ.get("PORT", "7860"))
app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config.update(SECRET_KEY=access.secret_key(), SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE="Lax", PERMANENT_SESSION_LIFETIME=datetime.timedelta(days=30))
JOBS = {}
NETWORK = False   # True when started with --network
PUBLIC = os.environ.get("PUBLIC_MODE") == "1"
USERS = core.OUT / "users"
KEEP_HOURS = 24
MAX_JOBS_PER_VISITOR = 2
if PUBLIC:
    # The studio may be shown inside huggingface.co (an iframe): the visitor cookie must work there.
    app.config.update(SESSION_COOKIE_SAMESITE="None", SESSION_COOKIE_SECURE=True,
                      MAX_CONTENT_LENGTH=300 * 1024 * 1024)


def visitor():
    return session.get("uid", "")


@app.before_request
def require_sign_in():
    """Public mode: open to all, each visitor in their own folder. Otherwise this computer needs no
    password and every other device must sign in."""
    if PUBLIC:
        # Our page always sends this header; another site's form cannot, so it cannot act for a visitor.
        if request.method == "POST" and request.headers.get("X-Studio") != "1" and request.path != "/login":
            return err("Please reload the page.", 403)
        if not session.get("uid"):
            session.permanent = True
            session["uid"] = uuid.uuid4().hex
        keys = {k: request.headers.get("X-Key-" + k.replace("_", "-"), "")[:400].strip() for k in core.SETTING_KEYS}
        core.use_folder(USERS / session["uid"], keys)
        return None
    if access.is_local(request) or request.path in ("/login", "/static/login.html"):
        return None
    if not access.has_password():  # never open to the network without a password
        if request.path.startswith(("/api/", "/files/")):
            return err("Set a password in Settings on the computer first.", 403)
        return redirect("/login?e=nopw")
    if session.get("ok") == access.version():
        return None
    if request.path.startswith(("/api/", "/files/")):
        return err("Please sign in again.", 401)
    return redirect("/login")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return send_from_directory(app.static_folder, "login.html")
    ip = request.remote_addr or "?"
    if ip in ("127.0.0.1", "::1"):  # came through a tunnel: the real device is in the header
        ip = request.headers.get("X-Forwarded-For", ip).split(",")[0].strip()
    if not access.can_try(ip):
        return redirect("/login?e=wait")
    if not access.check(request.form.get("password")):
        access.failed(ip)
        return redirect("/login?e=wrong")
    access.cleared(ip)
    session.clear()
    session.permanent = True
    session["ok"] = access.version()
    return redirect("/")


@app.get("/logout")
def logout():
    session.clear()
    return redirect("/login")


@app.get("/api/access")
def api_access():
    if PUBLIC:
        return jsonify({"public": True, "local": False, "network": False, "password": True, "urls": [],
                        "keep_hours": KEEP_HOURS})
    return jsonify({"public": False, "local": access.is_local(request), "network": NETWORK, "password": access.has_password(),
                    "urls": access.addresses(PORT) if NETWORK else []})


@app.post("/api/password")
def api_password():
    if not access.is_local(request):
        return err("The password can only be changed on the computer running the studio.", 403)
    try:
        access.set_password(request.get_json().get("password"))
    except ValueError as e:
        return err(str(e))
    return jsonify({"ok": True})


def file_url(p):
    rel = Path(p).resolve().relative_to(core.out().resolve()).as_posix()
    return "/files/" + urllib.parse.quote(rel)  # titles can contain # ? % & emoji


def start_job(fn, *args, **kwargs):
    if PUBLIC and sum(1 for j in JOBS.values() if j["owner"] == visitor() and j["status"] == "running")             >= MAX_JOBS_PER_VISITOR:
        raise core.UserError("You already have 2 jobs running. Wait for one to finish (or press Stop).")
    jid = uuid.uuid4().hex[:16]
    job = JOBS[jid] = {"status": "running", "progress": 0.0, "message": "Starting",
                       "result": None, "cancel": False, "owner": visitor()}

    def progress(frac, msg):
        if job["cancel"]:
            raise core.Cancelled()
        if frac is not None:
            job["progress"] = round(float(frac), 3)
        job["message"] = msg

    def worker():
        try:
            job["result"] = fn(*args, progress=progress, **kwargs)
            job["status"], job["progress"], job["message"] = "done", 1.0, "Done"
        except Exception as e:  # noqa: BLE001
            if job["cancel"]:
                job["status"], job["message"] = "cancelled", "Stopped."
            elif isinstance(e, core.UserError):
                job["status"], job["message"] = "error", str(e)
            else:
                traceback.print_exc()
                job["status"], job["message"] = "error", f"Unexpected error: {e}"

    # The job keeps this request's folder and keys (public mode), even after the request ends.
    threading.Thread(target=contextvars.copy_context().run, args=(worker,), daemon=True).start()
    return jsonify({"job": jid})


def save_uploads(field):
    paths = []
    for f in request.files.getlist(field):
        if f and f.filename:
            # secure_filename drops non-Latin letters ("រូប.jpg" -> "jpg"): keep the extension
            ext = Path(f.filename).suffix.lower()
            name = secure_filename(Path(f.filename).stem) or "upload"
            p = core.out() / "_uploads" / f"{core.stamp()}_{name}{ext if ext.isascii() else ''}"
            f.save(p)
            paths.append(p)
    return paths


def err(msg, code=400):
    return jsonify({"error": msg}), code


@app.errorhandler(core.UserError)
def user_error(e):
    return err(str(e))


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/files/<path:rel>")
def files(rel):
    return send_from_directory(core.out(), rel, as_attachment=request.args.get("dl") == "1")


@app.get("/api/job/<jid>")
def job(jid):
    j = JOBS.get(jid)
    if not j or j["owner"] != visitor():
        abort(404)
    out = {k: j[k] for k in ("status", "progress", "message")}
    r = j["result"]
    if j["status"] == "done" and r:
        if "file" in r:
            out["file"] = file_url(r["file"])
            out["name"] = Path(r["file"]).name
        out["files"] = [{"url": file_url(f), "name": Path(f).name} for f in r.get("files", [])]
        out["images"] = [file_url(i) for i in r.get("images", [])]
        for k in ("title", "warning", "count", "story"):
            if r.get(k):
                out[k] = r[k]
        if r.get("project"):
            out["project"] = r["project"]
            out["scenes"] = [{"text": sc["text"], "prompt": sc["prompt"],
                              "image": file_url(sc["image"]) if sc["image"] else None,
                              "video": file_url(sc["video"]) if sc.get("video") else None,
                              "audio": file_url(sc["audio"]), "own_voice": sc.get("own_voice", False)}
                             for sc in r["scenes"]]
    return jsonify(out)


@app.post("/api/job/<jid>/cancel")
def cancel(jid):
    j = JOBS.get(jid)
    if not j or j["owner"] != visitor():
        abort(404)
    j["cancel"] = True
    return jsonify({"ok": True})


# ---- downloader
@app.post("/api/download")
def api_download():
    d = request.get_json()
    if not (d.get("url") or "").strip():
        raise core.UserError("Paste a video link first.")
    return start_job(core.download_many, d.get("url"), mode=d.get("mode", "video"),
                     quality=d.get("quality", "best"), playlist=bool(d.get("playlist")),
                     subtitles=bool(d.get("subtitles")), thumbnail=bool(d.get("thumbnail")),
                     browser="" if PUBLIC else d.get("browser") or "")


# ---- text to voice
@app.get("/api/voices")
def api_voices():
    return jsonify(core.list_voices())


@app.post("/api/tts")
def api_tts():
    d = request.get_json()
    if not (d.get("text") or "").strip():
        raise core.UserError("Type some text first.")

    def go(progress):
        p = core.edge_speak(d.get("text"), d.get("voice"), d.get("rate", 0), d.get("pitch", 0),
                            progress=progress, srt=bool(d.get("srt")))
        srt = p.with_suffix(".srt")
        return {"file": p, "files": [p] + ([srt] if srt.exists() else [])}
    return start_job(go)


# ---- voice clone
@app.get("/api/clones")
def api_clones():
    return jsonify(core.cloned_voices())


@app.post("/api/clone")
def api_clone():
    samples = save_uploads("samples")
    try:
        v = core.clone_voice(request.form.get("name"), samples, request.form.get("consent") == "true")
    finally:  # voice recordings are personal: never keep them on disk after the request
        for s in samples:
            for f in (s, s.with_suffix(".mp3")):
                f.unlink(missing_ok=True)
    return jsonify(v)


@app.post("/api/clone_delete")
def api_clone_delete():
    core.delete_cloned_voice(request.get_json().get("voice_id"))
    return jsonify({"ok": True})


@app.post("/api/clone_tts")
def api_clone_tts():
    d = request.get_json()
    if not (d.get("text") or "").strip():
        raise core.UserError("Type some text first.")
    if not d.get("voice_id"):
        raise core.UserError("Create or pick a cloned voice first.")
    return start_job(lambda progress: {"file": core.eleven_speak(
        d.get("text"), d.get("voice_id"), d.get("stability", 0.5), d.get("similarity", 0.75),
        progress=progress)})


# ---- movie
@app.get("/api/options")
def api_options():
    return jsonify({"styles": list(core.STYLES), "aspects": list(core.ASPECTS),
                    "transitions": list(core.TRANSITIONS)})


# Online, the free writer refuses the server, so the visitor's browser asks it instead:
# the page gets the prompt here, sends it to the writer, and hands the answer back to be checked.
@app.post("/api/story/prompt")
def api_story_prompt():
    d = request.get_json()
    prompt, scenes = core.story_request(d.get("idea"), d.get("scenes", 6), d.get("language", "English"),
                                        d.get("style", "Cinematic"))
    return jsonify({"prompt": prompt, "scenes": scenes})


@app.post("/api/story/check")
def api_story_check():
    d = request.get_json()
    return jsonify({"story": core.story_from_text(d.get("text"), d.get("scenes", 6), d.get("language", ""))})


@app.post("/api/story")
def api_story():
    d = request.get_json()
    if not (d.get("idea") or "").strip():
        raise core.UserError("Type a story idea first, e.g. 'a lost puppy finds its way home'.")
    return start_job(lambda progress: {"story": core.write_story(
        d.get("idea"), d.get("scenes", 6), d.get("language", "English"), d.get("style", "Cinematic"),
        progress=progress)})


@app.post("/api/movie")
def api_movie():
    f = request.form
    music = save_uploads("music")
    return start_job(
        core.make_movie, f.get("story"), style=f.get("style", "Cinematic"),
        visuals=f.get("visuals", "images"), replicate_model=f.get("replicate_model", "minimax/video-01"),
        narrator=f.get("narrator", "neural"), voice=f.get("voice", "en-US-AndrewNeural"),
        clone_id=f.get("clone_id", ""), rate=int(f.get("rate", 0) or 0),
        captions=f.get("captions") == "true", music=music[0] if music else None,
        music_vol=float(f.get("music_vol", 0.15) or 0.15), aspect=f.get("aspect", "16:9"),
        transition=f.get("transition", "fade"), character=f.get("character", ""),
        prompts=f.get("prompts", ""))


@app.post("/api/movie/redo")
def api_movie_redo():
    # JSON, or a form when the user uploads their own picture or clip for the scene
    d = request.form if request.files or request.form else (request.get_json(silent=True) or {})
    core.load_project(d.get("project"))  # fail fast with a clear message
    own, voice = save_uploads("visual"), save_uploads("voice")
    return start_job(core.redo_scene, d.get("project"), int(d.get("scene", 0) or 0),
                     text=d.get("text"), prompt=d.get("prompt"), own=own[0] if own else None,
                     own_voice=voice[0] if voice else None)


# ---- library
@app.get("/api/library")
def api_library():
    items = core.list_library()
    for i in items:
        i["url"] = "/files/" + urllib.parse.quote(i["path"])
    return jsonify(items)


@app.post("/api/library/delete")
def api_library_delete():
    core.delete_output(request.get_json().get("path", ""))
    return jsonify({"ok": True})


# ---- settings
@app.get("/api/settings")
def get_settings():
    s = core.load_settings()
    return jsonify({k: bool(s.get(k)) for k in core.SETTING_KEYS} | {"output": "" if PUBLIC else str(core.OUT)})


@app.post("/api/settings")
def post_settings():
    if PUBLIC:
        return err("In the online studio your keys are kept only in your own browser.")
    core.save_settings(request.get_json())
    return jsonify({"ok": True})


@app.post("/api/open_output")
def open_output():
    import os
    if not access.is_local(request):
        return err("The folder can only be opened on the computer running the studio.", 403)
    os.startfile(core.OUT)  # noqa: S606 - opens the user's own output folder in Explorer
    return jsonify({"ok": True})


def ask_password():
    print("Choose a password for phones and other devices (at least 6 characters).")
    print("This computer will not need it.")
    while True:
        pw = getpass.getpass("New password (hidden while you type): ")
        if pw != getpass.getpass("Type it again: "):
            print("The two passwords are different. Try again.")
            continue
        try:
            access.set_password(pw)
        except ValueError as e:
            print(e)
            continue
        print("Password saved. Other devices are signed out and must use the new password.")
        return


def janitor():
    """Public mode: hourly, delete visitors' files and finished jobs older than KEEP_HOURS."""
    while True:
        core.prune_users(USERS, KEEP_HOURS * 3600)
        for jid in [k for k, j in JOBS.items() if j["status"] != "running"][:-500]:
            JOBS.pop(jid, None)
        threading.Event().wait(3600)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--network", action="store_true", help="also allow phones and other devices")
    ap.add_argument("--set-password", action="store_true", help="choose or change the password")
    args = ap.parse_args()
    if args.set_password:
        ask_password()
        sys.exit(0)
    if not (core.shutil.which("ffmpeg") and core.shutil.which("ffprobe")):
        print("WARNING: " + core.NO_FFMPEG)
    if PUBLIC:
        USERS.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=janitor, daemon=True).start()
        print(f"AI Media Studio (public mode) on port {PORT}")
        app.run(host="0.0.0.0", port=PORT, threaded=True)
        sys.exit(0)
    core.prune_temp()
    NETWORK = args.network
    url = f"http://127.0.0.1:{PORT}"
    print(f"AI Media Studio running at {url}  (press Ctrl+C to stop)")
    if NETWORK:
        print("On a phone or other device (same Wi-Fi, or Tailscale), open:")
        for u in access.addresses(PORT) or ["(no network found)"]:
            print("   ", u)
        print("Keep this window open." + ("" if access.has_password() else
              "  First set a password in Settings (on this computer)."))
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    app.run(host="0.0.0.0" if NETWORK else "127.0.0.1", port=PORT, threaded=True)
