"""Archive > Frequent: ONE shared list kept on the server (settings table), so a cleared browser cache loses nothing."""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_blaze_poll import env  # noqa: F401
from test_quick_test_button import dry

def fz(s, action, name="221126_ELECTION", mid="1103586"): return s.call("POST", "/api/archive/frequent", {"action": action, "name": name, "media_id": mid})
def lst(s): return s.call("GET", "/api/archive/frequent")[1]["clips"]

def test_use_pin_unpin_and_the_list_is_shared(env, tmp_path):
    s, f, p, e = dry(tmp_path)
    assert lst(s) == []
    assert fz(s, "use")[0] == 200 and lst(s) == [], "Attach / Play alone never pins a clip"
    assert fz(s, "pin")[0] == 200 and fz(s, "use")[0] == 200 and fz(s, "use")[0] == 200
    a = lst(s); assert len(a) == 1 and a[0]["count"] == 2 and a[0]["media_id"] == "1103586", "pinned first, then each use counts"
    assert fz(s, "pin", "OTHER_CLIP", "5")[0] == 200 and len(lst(s)) == 2
    assert fz(s, "unpin")[0] == 200
    assert [x["media_id"] for x in lst(s)] == ["5"]
    assert fz(s, "unpin", "OTHER_CLIP", "5")[0] == 200 and lst(s) == []

def test_bad_requests_are_refused(env, tmp_path):
    s, f, p, e = dry(tmp_path)
    assert s.call("POST", "/api/archive/frequent", {"action": "boom", "name": "X"})[0] == 400
    assert s.call("POST", "/api/archive/frequent", {"action": "use"})[0] == 400
    assert s.call("POST", "/api/archive/frequent", {"action": "use", "name": ["x"]})[0] == 400

# ---- archive groups: a dropdown, one scan (and one cache) per group ----
import time
from test_blaze_poll import media
from test_quick_test_button import run

def arch(s, **b): return s.call("POST", "/api/support/archive", b)
def grp(m, g): m["objGroup"] = g; return m

def test_the_group_list_and_a_scan_per_group(env, tmp_path):
    s, f, p, e = dry(tmp_path)
    r = s.call("GET", "/api/archive/frequent")[1]; assert r["groups"] == ["PROMOS", "PROGRAMS", "NEWS", "ADS"] and r["default"] == "PROMOS"
    st, a = arch(s); assert st == 200 and a["group"] == "PROMOS", "no group named: the first one"
    st, b = arch(s, group="ads"); assert st == 200 and b["group"] == "ADS" and b["id"] != a["id"], "its own scan"
    assert arch(s, group="ads")[1]["id"] == b["id"], "a scan already queued is not queued twice"
    st, body = arch(s, group="BOGUS"); assert st == 422 and "PROMOS" in str(body)

def test_each_group_is_read_from_blaze_and_cached_on_its_own(env, tmp_path):
    s, f, p, e = dry(tmp_path); f.group_key = "objGroup"
    f.medias = [grp(media(30, "ADS_ONE.mxf"), "ADS"), grp(media(31, "PROMO_ONE.mxf"), "PROMOS")]
    out = {}
    for g in ("PROMOS", "ADS"):
        jid = arch(s, group=g)[1]["id"]; run(p); j = s.call("GET", "/api/support/jobs/%d" % jid)[1]; assert j["state"] == "DONE", j
        out[g] = [m["name"] for m in j["result"]["media"]]
    assert out["PROMOS"] == ["PROMO_ONE.mxf"] and out["ADS"] == ["ADS_ONE.mxf"]
    st, again = arch(s, group="ADS"); assert again.get("cached") is True, "opened again within 30 minutes: nothing is searched"
    assert arch(s, group="ADS", refresh=True)[1].get("cached") is None, "Refresh always searches again"

def test_archive_play_looks_back_the_archive_days_not_just_yesterday(env, tmp_path, monkeypatch):
    import datetime as dt
    from autoid_lite import preview
    root = tmp_path / "ONAIR"; day = dt.date.today() - dt.timedelta(days=28)
    d = root / day.strftime("%d-%m-%Y"); d.mkdir(parents=True); (d / "281126_OLD_CLIP.mxf").write_bytes(b"x")
    monkeypatch.setenv("NITRO_DIR", str(root)); monkeypatch.setenv("NITRO_DATE_PATH", "%d-%m-%Y"); monkeypatch.setenv("NITRO_SCAN_DAYS_BACK", "1")
    assert preview.find_nitro_file("281126_OLD_CLIP")[0] is None, "the normal window is still today +/- 1 day"
    path, where = preview.find_nitro_file("281126_OLD_CLIP", back=365, ahead=1)
    assert path and path.endswith("281126_OLD_CLIP.mxf")

# ---- Archive Play: Blaze's own low-res copy first, then the Nitro ONAIR folder ----
import threading, http.server, urllib.parse as up

def _fake_blaze(have, need_cookie=False):
    seen = []
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Cookie"), self.headers.get("Range")))
            name = up.unquote(self.path.split("/DataService/file/", 1)[-1])
            if name in have and (self.headers.get("Cookie") or not need_cookie): self.send_response(206); self.send_header("Content-Type", "video/mp4"); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ab")
            else: self.send_response(401 if need_cookie and name in have else 404); self.end_headers()
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, seen

def _env(monkeypatch, tmp_path, srv):
    monkeypatch.setenv("BLAZE_URL", "http://127.0.0.1:%d" % srv.server_port); monkeypatch.setenv("BLAZE_SESSION_ID", "SID1"); monkeypatch.setenv("BLAZE_USERNAME", "ed")
    monkeypatch.setenv("AUTOID_ENV", str(tmp_path / "none.env"))

def test_blaze_lowres_address_uses_the_exact_clip_name_and_needs_no_login(env, tmp_path, monkeypatch):
    from autoid_lite import api_fullscan as af
    srv, seen = _fake_blaze({"281126_TPK JUDGE COLLECTOR ARRIVED SPOT .mxf.lowres.mp4", "301126_CHECK (tpk issues).mxf.lowres.mp4"})
    try:
        _env(monkeypatch, tmp_path, srv)
        url, hdr, why = af.blaze_lowres("281126_TPK JUDGE COLLECTOR ARRIVED SPOT .mxf")
        assert url.endswith("/DataService/file/281126_TPK%20JUDGE%20COLLECTOR%20ARRIVED%20SPOT%20.mxf.lowres.mp4") and why == "", "the space before .mxf is kept"
        assert seen[0][1] is None and seen[0][2] == "bytes=0-1" and "Cookie" not in hdr, "no login is sent when none is needed: one tiny ranged GET"
        assert af.blaze_lowres("301126_CHECK (tpk issues).mxf")[0].endswith("301126_CHECK%20%28tpk%20issues%29.mxf.lowres.mp4")
        assert af.blaze_lowres("301126_CHECK (tpk issues)")[0], "a name without .mxf is tried with it"
        url, hdr, why = af.blaze_lowres("NOT_THERE.mxf"); assert url is None and "no low-res copy" in why
        monkeypatch.setenv("PREVIEW_FROM_BLAZE", "0"); assert af.blaze_lowres("x.mxf")[0] is None
    finally: srv.shutdown()

def test_blaze_lowres_retries_with_the_session_only_if_blaze_asks_for_it(env, tmp_path, monkeypatch):
    from autoid_lite import api_fullscan as af
    srv, seen = _fake_blaze({"A B.mxf.lowres.mp4"}, need_cookie=True)
    try:
        _env(monkeypatch, tmp_path, srv)
        url, hdr, why = af.blaze_lowres("A B.mxf"); assert url and "sessionId=SID1" in hdr
        assert seen[0][1] is None and seen[1][1] == "sessionId=SID1; username=ed", "first without, then with the session"
    finally: srv.shutdown()

def test_blaze_unreachable_is_a_clear_reason_not_a_crash(env, tmp_path, monkeypatch):
    from autoid_lite import api_fullscan as af
    monkeypatch.setenv("BLAZE_URL", "http://127.0.0.1:1"); monkeypatch.setenv("AUTOID_ENV", str(tmp_path / "none.env"))
    url, hdr, why = af.blaze_lowres("A.mxf"); assert url is None and "could not be reached" in why

def test_the_stream_reads_from_the_web_address_with_the_session(monkeypatch):
    from autoid_lite import preview
    got = {}
    def fake_popen(cmd, **k): got["cmd"] = cmd; raise OSError("no ffmpeg in the test")
    monkeypatch.setattr(preview.subprocess, "Popen", fake_popen)
    sem = threading.Semaphore(1); sem.acquire()
    preview.Stream(None, sem, "http://blaze/DataService/file/a.mxf.lowres.mp4", "Cookie: sessionId=S\r\n").run(None)
    c = got["cmd"]; i = c.index("-i"); assert c[i + 1] == "http://blaze/DataService/file/a.mxf.lowres.mp4" and "-headers" in c and "-protocol_whitelist" in c
