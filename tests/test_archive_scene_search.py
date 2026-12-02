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
