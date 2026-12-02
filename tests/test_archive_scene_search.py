"""Scene search on the Archive page: the descriptions endpoint, and that the page ranks exactly like the pilot tool that is measured (tools/archive_search_pilot.py)."""
import json, os, pathlib, re, shutil, subprocess, sys
import pytest
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "tools")); sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "tests"))
from test_blaze_poll import env  # noqa: F401
from test_quick_test_button import dry
import archive_search_pilot as pilot

CLIPS = [
    {"name": "281126_TPK JUDGE COLLECTOR ARRIVED SPOT .mxf", "media_id": "1", "group": "PROMOS", "summary": "A police jeep drives through a crowded market street near a temple.", "tags": ["police", "jeep", "crowd", "temple"]},
    {"name": "281126_PHONO CBE BIRDFLU_VIS.mxf", "media_id": "2", "group": "PROMOS", "summary": "Workers in protective suits collect chickens in a poultry farm.", "tags": ["bird flu", "poultry", "workers"]},
    {"name": "301126_ELECTION_PROMO.mxf", "media_id": "3", "group": "PROMOS", "summary": "Voters stand in a long queue outside a polling booth.", "tags": ["election", "voters", "queue"]},
    {"name": "261126_RAIN_VIS.mxf", "media_id": "4", "group": "PROMOS", "summary": "Heavy rain floods a road and vehicles move slowly.", "tags": ["rain", "flood", "road"]},
    {"name": "NEWS_TAMIL.mxf", "media_id": "5", "group": "NEWS", "summary": "தமிழ் செய்தி வாசிப்பு in a studio.", "tags": ["studio", "anchor"]},
]


def _write_index(tmp_path, clips, extra=None):
    d = tmp_path / "data" / "pilot"; d.mkdir(parents=True, exist_ok=True)
    data = {c["name"]: c for c in clips}; data.update(extra or {}); f = d / "archive_index.json"; f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8"); return f


def test_the_descriptions_endpoint(env, tmp_path, monkeypatch):
    s, f, p, e = dry(tmp_path); monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    st, body = s.call("GET", "/api/archive/scenes"); assert st == 200 and body == {"clips": [], "count": 0}, "no index yet: no scene search, nothing breaks"
    fl = _write_index(tmp_path, CLIPS, {"BAD.mxf": {"name": "BAD.mxf", "error": "no low-res copy"}})
    st, body = s.call("GET", "/api/archive/scenes"); assert st == 200 and body["count"] == 5 and all(c["summary"] for c in body["clips"]), "a clip that could not be described is left out"
    assert body["clips"][0]["media_id"] and body["clips"][0]["group"] == "PROMOS"
    _write_index(tmp_path, CLIPS[:2]); os.utime(fl, (fl.stat().st_atime, fl.stat().st_mtime + 5))
    assert s.call("GET", "/api/archive/scenes")[1]["count"] == 2, "a newer index file is picked up without a restart"


@pytest.mark.skipif(not shutil.which("node"), reason="node is needed")
def test_the_page_ranks_exactly_like_the_measured_pilot(tmp_path):
    src = (ROOT / "autoid_lite" / "web" / "index.html").read_text(encoding="utf-8")
    a = src.index("const SC_SPLIT="); b = src.index("function hlScene(")
    js = "const ARCHIVE={sceneIx:null};\n" + src[a:b] + "\nconst clips=%s;ARCHIVE.sceneIx=sceneBuild(clips);\nconst out={};for(const q of %s)out[q]=sceneSearch(q,null,50).map(x=>[x.c.name,x.s]);console.log(JSON.stringify(out));" % (json.dumps(CLIPS, ensure_ascii=False), json.dumps(QUERIES, ensure_ascii=False))
    (tmp_path / "t.js").write_text(js, encoding="utf-8")
    got = json.loads(subprocess.run(["node", str(tmp_path / "t.js")], capture_output=True, text=True, check=True).stdout)
    ix = pilot.Index(CLIPS)
    for q in QUERIES:
        want = ix.search(q, 50); js_res = got[q]
        assert [n for n, _ in js_res] == [c["name"] for _, c in want][:len(js_res)], q
        for (n, s_js), (s_py, c) in zip(js_res, want): assert abs(s_js - s_py) < 2e-3, (q, n, s_js, s_py)
        if want: assert js_res and js_res[0][0] == want[0][1]["name"], "the best clip is the same"
        assert len(js_res) <= len(want) and all(s >= js_res[0][1] * 0.35 - 1e-9 for _, s in js_res), "only results close to the best are kept"


QUERIES = ["police jeep in a crowded street", "people queueing to vote", "chickens farm", "TPK judge", "rain flood", "தமிழ் செய்தி", "zzzz nothing", "studio"]


# ---- Describe clips from the Archive page (background run, same Groq key as Describe with AI) ----
import threading, time
from autoid_lite import api_archive_pictures as pics


def _fresh(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data")); monkeypatch.setitem(pics._DESC, "running", False)
    for k, v in (("stop", False), ("done", 0), ("skipped", 0), ("total", 0), ("err", ""), ("current", "")): monkeypatch.setitem(pics._DESC, k, v)


def test_pending_skips_described_and_recently_failed_clips(env, tmp_path, monkeypatch):
    _fresh(monkeypatch, tmp_path)
    pics._save_entry("A.mxf", {"name": "A.mxf", "summary": "x", "tags": []})
    pics._save_entry("B.mxf", {"name": "B.mxf", "error": "no copy", "at": time.time()})
    pics._save_entry("C.mxf", {"name": "C.mxf", "error": "no copy", "at": time.time() - 90000})
    got = [c["name"] for c in pics._pending([{"name": n} for n in ("A.mxf", "B.mxf", "C.mxf", "D.mxf", "")])]
    assert got == ["C.mxf", "D.mxf"], "described: never again; failed today: not again today; failed long ago: tried again"


def test_a_run_saves_descriptions_notes_failures_and_stops_on_a_limit(env, tmp_path, monkeypatch):
    _fresh(monkeypatch, tmp_path); calls = []
    def fake(c):
        calls.append(c["name"])
        if c["name"] == "B.mxf": raise pics._Skip("Blaze has no low-res copy")
        if c["name"] == "D.mxf": raise pics._Stop("The hourly limit for AI summaries is reached (GROQ_MAX_PER_HOUR)")
        return {"summary": "A police jeep in a street.", "tags": ["police", "jeep"], "duration_s": 5}
    monkeypatch.setattr(pics, "_describe_one", fake)
    pics._run_batch(pics._pending([{"name": n, "media_id": str(i), "group": "promos"} for i, n in enumerate(("A.mxf", "B.mxf", "C.mxf", "D.mxf", "E.mxf"))]))
    d = pics._read_index()
    assert d["A.mxf"]["summary"] and d["C.mxf"]["group"] == "PROMOS" and "summary" not in d["B.mxf"] and d["B.mxf"]["error"]
    assert calls == ["A.mxf", "B.mxf", "C.mxf", "D.mxf"], "the limit ends the run: E is left for next time"
    assert pics._DESC["done"] == 2 and pics._DESC["skipped"] == 1 and "hourly limit" in pics._DESC["err"] and pics._DESC["running"] is False


def test_the_button_needs_the_groq_key_and_runs_one_batch_at_a_time(env, tmp_path, monkeypatch):
    from autoid_lite import clipsummary
    s, f, p, e = dry(tmp_path); _fresh(monkeypatch, tmp_path); monkeypatch.setenv("ARCHIVE_DESCRIBE_BATCH", "3")
    monkeypatch.setattr(clipsummary, "ai_available", lambda: False)
    st, body = s.call("GET", "/api/archive/describe"); assert st == 200 and body["available"] is False
    st, body = s.call("POST", "/api/archive/describe", {"clips": [{"name": "A.mxf"}]}); assert st == 503 and "GROQ_API_KEY" in str(body)
    monkeypatch.setattr(clipsummary, "ai_available", lambda: True); gate = threading.Event()
    monkeypatch.setattr(pics, "_describe_one", lambda c: (gate.wait(5), {"summary": "s " + c["name"], "tags": [], "duration_s": 1})[1])
    assert s.call("POST", "/api/archive/describe", {"clips": "nope"})[0] == 400
    clips = [{"name": "C%d.mxf" % i, "media_id": str(i), "group": "PROMOS"} for i in range(6)]
    st, body = s.call("POST", "/api/archive/describe", {"clips": clips}); assert st == 200 and body["running"] and body["total"] == 3, "at most ARCHIVE_DESCRIBE_BATCH clips per press"
    assert s.call("POST", "/api/archive/describe", {"clips": clips})[0] == 409, "a second press while it runs is refused"
    assert s.call("POST", "/api/archive/describe", {"stop": True})[1]["stop"] is True
    gate.set()
    for _ in range(100):
        body = s.call("GET", "/api/archive/describe")[1]
        if not body["running"]: break
        time.sleep(0.05)
    assert not body["running"] and 1 <= body["done"] <= 3 and body["described"] == body["done"]
    assert s.call("GET", "/api/archive/scenes")[1]["count"] == body["described"], "what was described is at once in scene search"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is needed")
def test_describing_one_clip_end_to_end_with_a_stand_in_groq(env, tmp_path, monkeypatch):
    from autoid_lite import clipsummary
    import test_archive_pictures as tp
    _fresh(monkeypatch, tmp_path); mp4, jpg = tp._media(tmp_path); nm = "281126_TPK JUDGE .mxf"
    srv, seen = tp._blaze({nm + ".lowres.mp4": mp4}); got = {}
    try:
        tp._env(monkeypatch, tmp_path, srv)
        def fake_groq(jpegs, **k): got["n"] = len(jpegs); got["jpeg"] = all(j[:3] == b"\xff\xd8\xff" for j in jpegs); return {"summary": "A police jeep in a street.", "tags": ["police"]}
        monkeypatch.setattr(clipsummary, "ask_groq", fake_groq)
        d = pics._describe_one({"name": nm}); assert d["summary"].startswith("A police") and d["tags"] == ["police"] and d["duration_s"] and got["n"] >= 1 and got["jpeg"], "real pictures were cut from the low-res copy"
        with pytest.raises(pics._Skip): pics._describe_one({"name": "NO_COPY.mxf"})
        from autoid_lite.common import HttpError
        def limit(jpegs, **k): raise HttpError(429, "The hourly limit for AI summaries is reached (GROQ_MAX_PER_HOUR). Try again later")
        monkeypatch.setattr(clipsummary, "ask_groq", limit)
        with pytest.raises(pics._Stop): pics._describe_one({"name": nm})
    finally: srv.shutdown()
