"""Archive pictures (v11.3): a small picture on every Archive row, and a scrub strip (move the mouse over the picture to look through the clip).
Both come from files Blaze already keeps next to every finished clip:  <BLAZE_URL>/DataService/file/<clip name>.thumbnail.jpg  and  <clip name>.lowres.mp4.
Read only. Pictures are fetched through Storigen (the browser needs no Blaze login) and kept in data/thumbs/ (about 4000 files, the oldest are removed first).
This file stands on its own: it needs nothing from the Quick Support / preview code."""
from __future__ import annotations
import hashlib
import os
import subprocess
import threading
import time
from . import config, preview
from .common import HttpError


def blaze_file(name, suffix):
    """-> (url, headers, why) of  <BLAZE_URL>/DataService/file/<name><suffix>  if Blaze has it. The name is used EXACTLY (spaces, brackets, any language, percent-encoded as UTF-8).
    No login is sent first (it plays without one); if Blaze refuses, the same address is tried with the session from autoid.env. One tiny ranged GET."""
    import urllib.error, urllib.parse, urllib.request
    try: v = config.load_env()
    except Exception: v = {}
    g = lambda k: (v.get(k) or os.getenv(k) or "").strip()
    base, sid, user = g("BLAZE_URL").rstrip("/"), g("BLAZE_SESSION_ID"), g("BLAZE_USERNAME")
    if not base.startswith("http"): return None, None, "BLAZE_URL is not set"
    n = (name or "").strip()
    if not n: return None, None, "no clip name"
    cands = [n] if n.lower().endswith(".mxf") else [n + ".mxf", n]
    cookie = "sessionId=%s; username=%s" % (sid, user) if sid else ""; why = "no clip name"
    for c in cands:
        url = base + "/DataService/file/" + urllib.parse.quote(c, safe="") + suffix
        for with_cookie in ((False, True) if cookie else (False,)):
            h = {"X-Requested-With": "XMLHttpRequest", "Referer": base + "/blaze/", "User-Agent": "autoid-lite/1"}
            if with_cookie: h["Cookie"] = cookie
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={**h, "Range": "bytes=0-1"}), timeout=6) as r:
                    if r.status in (200, 206): return url, "".join("%s: %s\r\n" % kv for kv in h.items() if kv[0] != "User-Agent"), ""
                    why = "Blaze answered %s" % r.status
            except urllib.error.HTTPError as e: why = "Blaze has no such file (answer %s)" % e.code
            except Exception as e: why = "Blaze could not be reached (%s)" % e.__class__.__name__; break
    return None, None, why


class Img(bytes):
    """A picture's bytes that carry their own content type and browser cache time (server.py reads these two attributes)."""
    ctype = "image/jpeg"; max_age = 86400


_STRIP_SEM = threading.Semaphore(int(os.getenv("STRIP_PARALLEL", "2") or 2)); _NOPIC = {}      # at most 2 strips are cut at once; a clip with no picture is not asked again for 10 minutes
STRIP_FRAMES = 10


def _cache_file(kind, name):
    d = config.data_dir() / "thumbs"; d.mkdir(parents=True, exist_ok=True)
    return d / ("%s_%s.jpg" % (hashlib.sha1((name or "").encode("utf-8")).hexdigest()[:24], kind))


def _cache_get(kind, name):
    try: return _cache_file(kind, name).read_bytes()
    except OSError: return None


def _cache_put(kind, name, data):
    f = _cache_file(kind, name)
    try:
        f.write_bytes(data); fs = sorted(f.parent.glob("*.jpg"), key=lambda p: p.stat().st_mtime)
        if len(fs) > 4000:      # the cache stays small: the oldest 400 pictures go
            for p in fs[:400]: p.unlink(missing_ok=True)
    except OSError: pass


def _hdr_dict(hdr): return dict(l.split(": ", 1) for l in (hdr or "").split("\r\n") if ": " in l)


def _is_picture(b): return b[:3] == b"\xff\xd8\xff" or b[:8] == b"\x89PNG\r\n\x1a\n"


def make_strip(url, hdr, frames=STRIP_FRAMES, timeout=40):
    """STRIP_FRAMES small pictures (160x90) spread over the clip, side by side in ONE jpeg, cut from Blaze's low-res copy. Moving the mouse across a thumbnail shows them (scrub)."""
    import urllib.parse
    ff = preview.ffmpeg()
    if not ff: raise HttpError(503, "ffmpeg is not installed on the Storigen machine")
    try:
        from . import quality
        dur = float((quality.probe(url) or {}).get("duration_s") or 0)
    except Exception: dur = 0.0
    dur = dur if dur > 0.5 else 20.0
    vf = "fps=%.5f,scale=160:90:force_original_aspect_ratio=decrease,pad=160:90:(ow-iw)/2:(oh-ih)/2:black,tile=%dx1" % (frames / dur, frames)
    cmd = [ff, "-v", "error", "-protocol_whitelist", "http,https,tcp,tls", "-headers", hdr or "", "-i", url, "-an", "-vf", vf, "-frames:v", "1", "-q:v", "5", "-f", "image2pipe", "-vcodec", "mjpeg", "-"]
    try: out = subprocess.run(cmd, capture_output=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired: raise HttpError(504, "the picture strip took too long")
    if not _is_picture(out): raise HttpError(404, "no pictures could be cut from the low-res copy")
    return out


_SCENES = {}      # (file time, list): the descriptions are read again only when the file changes
_DESC = {"running": False, "stop": False, "done": 0, "skipped": 0, "total": 0, "err": "", "current": ""}      # the describe run that is going on now (one at a time, for the whole server)
_DLOCK, _ILOCK = threading.Lock(), threading.Lock()
DESCRIBE_BATCH = 100      # clips described per press of the button (ARCHIVE_DESCRIBE_BATCH)


class _Skip(Exception): """This clip cannot be described (no low-res copy, no picture): noted, the run goes on."""
class _Stop(Exception): """A problem that repeats for every clip (Groq limit, wrong key, no ffmpeg): the run ends, what is done stays."""


def _index_file():
    d = config.data_dir() / "pilot"; d.mkdir(parents=True, exist_ok=True); return d / "archive_index.json"


def _read_index():
    import json
    try: d = json.loads(_index_file().read_text(encoding="utf-8"))
    except (OSError, ValueError): return {}
    return d if isinstance(d, dict) else {}


def _save_entry(name, entry):
    import json
    with _ILOCK:
        data = _read_index(); data[name] = entry; f = _index_file(); tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8"); os.replace(tmp, f)


def _describe_one(c):
    """Blaze low-res copy -> temp file -> a few frames (ffmpeg, as the Describe-with-AI button) -> ONE Groq call -> {summary, tags, duration_s}. Nothing but the text is kept."""
    import shutil, tempfile, urllib.request
    from . import clipsummary as cs, quality
    if not preview.ffmpeg() or not quality.ffprobe(): raise _Stop("ffmpeg / ffprobe is not installed on the Storigen machine")
    url, hdr, why = blaze_file(c["name"], ".lowres.mp4")
    if not url: raise _Skip("Blaze has no low-res copy: " + why)
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "clip.mp4")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={**_hdr_dict(hdr), "User-Agent": "autoid-lite/1"}), timeout=60) as r, open(p, "wb") as f:
                if int(r.headers.get("Content-Length") or 0) > 150_000_000: raise _Skip("the low-res file is larger than 150 MB")
                shutil.copyfileobj(r, f)
        except _Skip: raise
        except Exception as e: raise _Skip("could not download the low-res copy (%s)" % e.__class__.__name__)
        info = quality.probe(p) or {}
        if not info.get("has_video"): raise _Skip("no picture in the low-res file")
        h = int(os.getenv("CLIP_FRAMES_HEIGHT", "360") or 360)
        jp = [j for j in (cs.grab(p, t, h) for t in cs.times(info.get("duration_s"), cs.n_frames())) if j]
        if not jp: raise _Skip("no picture could be taken from the file")
        try: out = cs.ask_groq(jp)
        except HttpError as e:
            if getattr(e, "fatal", False) or e.status in (401, 403, 429, 503): raise _Stop(str(e.detail))
            raise _Skip("Groq: %s" % e.detail)
    return {"summary": out["summary"], "tags": out.get("tags") or [], "duration_s": info.get("duration_s")}


def _pending(clips, now=None):
    """The clips that still need a description: not described, and not failed in the last 24 hours (so a clip Blaze has no copy of is not tried again and again)."""
    now = now or time.time(); have = _read_index(); out = []
    for c in clips:
        name = str(c.get("name") or "").strip()[:300]
        if not name: continue
        e = have.get(name) or {}
        if e.get("summary") or (e.get("error") and now - float(e.get("at") or 0) < 86400): continue
        out.append({"name": name, "media_id": str(c.get("media_id") or "")[:40], "group": str(c.get("group") or "").upper()[:30]})
    return out


def _run_batch(clips):
    with _DLOCK: _DESC.update(running=True, stop=False, done=0, skipped=0, total=len(clips), err="", current="")
    try:
        for c in clips:
            with _DLOCK:
                if _DESC["stop"]: break
                _DESC["current"] = c["name"]
            try:
                d = _describe_one(c)
                _save_entry(c["name"], {"name": c["name"], "media_id": c["media_id"], "group": c["group"], "summary": d["summary"], "tags": d["tags"], "duration_s": d["duration_s"], "at": time.time()})
                with _DLOCK: _DESC["done"] += 1
            except _Skip as e:
                _save_entry(c["name"], {"name": c["name"], "media_id": c["media_id"], "error": str(e), "at": time.time()})
                with _DLOCK: _DESC["skipped"] += 1
            except _Stop as e:
                with _DLOCK: _DESC["err"] = str(e)
                break
    except Exception as e:
        with _DLOCK: _DESC["err"] = "Stopped by an unexpected problem (%s)" % e.__class__.__name__
    finally:
        with _DLOCK: _DESC.update(running=False, current="")


class ArchivePicturesMixin:
    def a_describe_get(self, r):
        """State of the describe run + whether the AI is set up (the same GROQ_API_KEY as the Describe-with-AI button)."""
        from . import clipsummary
        with _DLOCK: s = dict(_DESC)
        s["available"] = clipsummary.ai_available(); s["described"] = sum(1 for v in _read_index().values() if isinstance(v, dict) and v.get("summary")); s["batch"] = int(os.getenv("ARCHIVE_DESCRIBE_BATCH", str(DESCRIBE_BATCH)) or DESCRIBE_BATCH)
        return s

    def a_describe_start(self, r):
        """Body {clips:[{name, media_id, group}]}: describes the ones not described yet, in the background, at most ARCHIVE_DESCRIBE_BATCH per press. Body {stop:true} stops the run."""
        from . import clipsummary
        b = r.body or {}
        if b.get("stop") is True:
            with _DLOCK: _DESC["stop"] = True
            return self.a_describe_get(r)
        if not clipsummary.ai_available(): raise HttpError(503, "The AI is not set up: GROQ_API_KEY is empty in autoid.env on the Storigen machine")
        if not isinstance(b.get("clips"), list): raise HttpError(400, "send the clips to describe")
        todo = _pending([c for c in b["clips"][:2000] if isinstance(c, dict)])[:max(1, int(os.getenv("ARCHIVE_DESCRIBE_BATCH", str(DESCRIBE_BATCH)) or DESCRIBE_BATCH))]
        with _DLOCK:
            if _DESC["running"]: raise HttpError(409, "A describe run is already going on")
            if not todo: return {**_DESC, "available": True, "described": sum(1 for v in _read_index().values() if isinstance(v, dict) and v.get("summary")), "note": "Nothing new to describe in this list"}
            _DESC.update(running=True, stop=False, done=0, skipped=0, total=len(todo), err="", current="")      # claimed here, so two presses cannot start two runs
        with self.db.tx() as cur: self.log(cur, r.user["username"], "archive_describe", {"clips": len(todo)})
        threading.Thread(target=_run_batch, args=(todo,), daemon=True, name="archive-describe").start()
        return self.a_describe_get(r)

    def a_scenes(self, r):
        """Scene search: the AI one-line description + tags of the archive clips described so far (written by  tools/archive_search_pilot.py index  into data/pilot/archive_index.json).
        No file = no scene search (the Archive search works by name exactly as before). The ranking is done in the page."""
        import json
        f = config.data_dir() / "pilot" / "archive_index.json"
        try: mt = f.stat().st_mtime
        except OSError: return {"clips": [], "count": 0}
        c = _SCENES.get("c")
        if not c or c[0] != mt:
            try: raw = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError): raw = {}
            out = [{"name": v.get("name") or k, "media_id": str(v.get("media_id") or ""), "group": str(v.get("group") or "").upper(), "summary": str(v.get("summary"))[:400], "tags": [str(t)[:40] for t in (v.get("tags") or [])[:12]]}
                   for k, v in (raw.items() if isinstance(raw, dict) else []) if isinstance(v, dict) and v.get("summary")]
            c = _SCENES["c"] = (mt, out)
        return {"clips": c[1], "count": len(c[1])}

    def a_thumb(self, r):
        """Archive row picture: Blaze's own <clip name>.thumbnail.jpg, fetched through Storigen (no login or mixed-content problems in the browser) and kept on disk."""
        import urllib.request
        name = str(r.q.get("name") or "").strip()
        if not name: raise HttpError(400, "the clip name is needed")
        data = _cache_get("t", name)
        if data is None:
            if time.time() - _NOPIC.get(("t", name), 0) < 600: raise HttpError(404, "no picture")
            url, hdr, why = blaze_file(name, ".thumbnail.jpg")
            if not url: _NOPIC[("t", name)] = time.time(); raise HttpError(404, "Blaze has no picture for this clip: " + why)
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={**_hdr_dict(hdr), "User-Agent": "autoid-lite/1"}), timeout=8) as resp: data = resp.read(2_000_001)
            except Exception as e: raise HttpError(404, "the picture could not be read (%s)" % e.__class__.__name__)
            if len(data) > 2_000_000 or not _is_picture(data): raise HttpError(404, "Blaze sent no picture")
            _cache_put("t", name, data)
        o = Img(data); o.ctype = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"; return o

    def a_strip(self, r):
        """Archive scrub: one jpeg with STRIP_FRAMES small pictures of the clip, made once from Blaze's low-res copy and kept on disk."""
        name = str(r.q.get("name") or "").strip()
        if not name: raise HttpError(400, "the clip name is needed")
        data = _cache_get("s", name)
        if data is None:
            if time.time() - _NOPIC.get(("s", name), 0) < 600: raise HttpError(404, "no pictures")
            url, hdr, why = blaze_file(name, ".lowres.mp4")
            if not url: _NOPIC[("s", name)] = time.time(); raise HttpError(404, "Blaze has no low-res copy: " + why)
            if not _STRIP_SEM.acquire(timeout=20): raise HttpError(429, "Other pictures are being made. Try again in a moment")
            try:
                data = _cache_get("s", name) or make_strip(url, hdr)
                _cache_put("s", name, data)
            except HttpError as e:
                if e.status == 404: _NOPIC[("s", name)] = time.time()
                raise
            finally: _STRIP_SEM.release()
        return Img(data)
