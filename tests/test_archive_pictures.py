"""Archive pictures: the row thumbnail and the scrub strip (autoid_lite/api_archive_pictures.py). Real ffmpeg, fake Blaze."""
import sys, pathlib, shutil, subprocess, threading, http.server, urllib.parse as up
from types import SimpleNamespace
import pytest
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_blaze_poll import env  # noqa: F401
from test_quick_test_button import dry
from autoid_lite import api_archive_pictures as ap


def _media(tmp_path):
    mp4, jpg = tmp_path / "c.mp4", tmp_path / "t.jpg"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=6:size=320x180:rate=10", "-c:v", "mpeg4", "-movflags", "+faststart", "-y", str(mp4)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-frames:v", "1", "-y", str(jpg)], check=True)
    return mp4.read_bytes(), jpg.read_bytes()


def _blaze(files, need_cookie=False):
    seen = []
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            name = up.unquote(self.path.split("/DataService/file/", 1)[-1]); seen.append((name, self.headers.get("Cookie")))
            if name in files and (self.headers.get("Cookie") or not need_cookie): self.send_response(200); self.send_header("Content-Length", str(len(files[name]))); self.end_headers(); self.wfile.write(files[name])
            else: self.send_response(401 if name in files else 404); self.end_headers()
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen


def _env(monkeypatch, tmp_path, srv):
    monkeypatch.setenv("BLAZE_URL", "http://127.0.0.1:%d" % srv.server_port); monkeypatch.setenv("BLAZE_SESSION_ID", "SID1"); monkeypatch.setenv("BLAZE_USERNAME", "ed")
    monkeypatch.setenv("AUTOID_ENV", str(tmp_path / "none.env")); monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is needed")
def test_thumbnail_and_scrub_strip_are_made_once_and_kept(env, tmp_path, monkeypatch):
    mp4, jpg = _media(tmp_path); nm = "281126_TPK JUDGE COLLECTOR ARRIVED SPOT .mxf"
    srv, seen = _blaze({nm + ".lowres.mp4": mp4, nm + ".thumbnail.jpg": jpg})
    try:
        _env(monkeypatch, tmp_path, srv); r = SimpleNamespace(q={"name": nm})
        t = ap.ArchivePicturesMixin.a_thumb(None, r); assert t[:3] == b"\xff\xd8\xff" and t.ctype == "image/jpeg" and t.max_age > 0
        n = len(seen); assert ap.ArchivePicturesMixin.a_thumb(None, r) == t and len(seen) == n, "the second time nothing is asked from Blaze"
        s_ = ap.ArchivePicturesMixin.a_strip(None, r); (tmp_path / "s.jpg").write_bytes(s_)
        wh = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(tmp_path / "s.jpg")], capture_output=True, text=True).stdout.strip()
        assert wh == "1600,90", "10 pictures of 160x90 side by side: " + wh
        n = len(seen); assert ap.ArchivePicturesMixin.a_strip(None, r) == s_ and len(seen) == n
        for fn in (ap.ArchivePicturesMixin.a_thumb, ap.ArchivePicturesMixin.a_strip):
            with pytest.raises(ap.HttpError) as e: fn(None, SimpleNamespace(q={"name": "NO_SUCH.mxf"}))
            assert e.value.status == 404
    finally: srv.shutdown()


def test_the_address_is_the_exact_name_and_the_session_is_sent_only_if_blaze_asks(env, tmp_path, monkeypatch):
    nm = "301126_CHECK (tpk issues) தமிழ் .mxf"
    srv, seen = _blaze({nm + ".thumbnail.jpg": b"\xff\xd8\xffx"}, need_cookie=True)
    try:
        _env(monkeypatch, tmp_path, srv)
        url, hdr, why = ap.blaze_file(nm, ".thumbnail.jpg")
        assert url.endswith("301126_CHECK%20%28tpk%20issues%29%20%E0%AE%A4%E0%AE%AE%E0%AE%BF%E0%AE%B4%E0%AF%8D%20.mxf.thumbnail.jpg") and "sessionId=SID1" in hdr and why == ""
        assert seen[0][1] is None and seen[1][1] == "sessionId=SID1; username=ed", "first without a login, then with it"
        assert ap.blaze_file("NOPE.mxf", ".thumbnail.jpg")[0] is None
    finally: srv.shutdown()


def test_routes_exist_need_a_name_and_a_cache_that_fails_is_harmless(env, tmp_path, monkeypatch):
    s, f, p, e = dry(tmp_path)
    assert s.call("GET", "/api/archive/thumb")[0] == 400 and s.call("GET", "/api/archive/strip")[0] == 400
    monkeypatch.setenv("BLAZE_URL", "http://127.0.0.1:1"); monkeypatch.setenv("AUTOID_ENV", str(tmp_path / "none.env"))
    st, body = s.call("GET", "/api/archive/thumb?name=A.mxf"); assert st == 404 and "could not be reached" in str(body)
