"""Archive search pilot (tools/archive_search_pilot.py): ranking, the accuracy measurement, resumable indexing. No network, no Groq, no ffmpeg."""
import csv, sys, pathlib
ROOT = pathlib.Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT / "tools")); sys.path.insert(0, str(ROOT))
import archive_search_pilot as ap

CLIPS = [
    {"name": "281126_TPK JUDGE COLLECTOR ARRIVED SPOT .mxf", "summary": "A police jeep drives through a crowded market street near a temple.", "tags": ["police", "jeep", "crowd", "temple"]},
    {"name": "281126_PHONO CBE BIRDFLU_VIS.mxf", "summary": "Workers in protective suits collect chickens in a poultry farm.", "tags": ["bird flu", "poultry", "workers"]},
    {"name": "301126_ELECTION_PROMO.mxf", "summary": "Voters stand in a long queue outside a polling booth.", "tags": ["election", "voters", "queue"]},
    {"name": "261126_RAIN_VIS.mxf", "summary": "Heavy rain floods a road and vehicles move slowly.", "tags": ["rain", "flood", "road"]},
]

def test_tokens_split_names_keep_any_language_and_drop_filler():
    assert ap.tokens("281126_TPK JUDGE .mxf") == ["281126", "tpk", "judge", "mxf"]
    assert "தமிழ்" in ap.tokens("தமிழ் செய்தி") and ap.tokens("the of a") == []

def test_search_finds_the_clip_by_what_the_picture_shows():
    ix = ap.Index(CLIPS)
    assert ix.search("police jeep in a crowded street")[0][1]["name"].startswith("281126_TPK JUDGE")
    assert ix.search("people queueing to vote")[0][1]["name"].startswith("301126_ELECTION")
    assert ix.search("chickens farm")[0][1]["name"].startswith("281126_PHONO")
    assert ix.search("zzzz nothing like this") == [], "no match is shown as no match, never a guess"

def test_evaluate_counts_first_top3_and_misses():
    ix = ap.Index(CLIPS)
    rows = [{"clip_name": CLIPS[0]["name"], "query": "police jeep crowded street"},      # rank 1
            {"clip_name": CLIPS[3]["name"], "query": "road vehicles flood heavy rain"},    # rank 1
            {"clip_name": CLIPS[2]["name"], "query": "temple crowd"},                      # wrong clip first: a miss (or low rank)
            {"clip_name": CLIPS[1]["name"], "query": ""}]                                  # no query written: not counted
    r = ap.evaluate(ix, rows)
    assert r["n"] == 3 and r["top1"] == round(2 / 3, 3) and r["top10"] == round(2 / 3, 3)
    assert len(r["misses"]) == 1 and r["misses"][0]["wanted"] == CLIPS[2]["name"]
    assert r["detail"][0]["rank"] == 1

def test_index_is_resumable_and_a_stop_keeps_the_progress(tmp_path):
    path = tmp_path / "i.json"; clips = [{"name": "A.mxf", "media_id": "1"}, {"name": "B.mxf", "media_id": "2"}, {"name": "C.mxf", "media_id": "3"}]; seen = []
    def describe(c):
        seen.append(c["name"])
        if c["name"] == "B.mxf" and seen.count("B.mxf") == 1: raise ap.Stop("hourly limit")
        if c["name"] == "C.mxf": raise ap.Skip("no low-res copy")
        return {"summary": "sentence " + c["name"], "tags": ["t"], "duration_s": 5}
    quiet = lambda *a: None
    ap.build_index(clips, path, describe, log=quiet); d = ap.load_index(path)
    assert list(d) == ["A.mxf"], "stopped at B: A is saved"
    ap.build_index(clips, path, describe, log=quiet); d = ap.load_index(path)
    assert d["A.mxf"]["summary"] and d["B.mxf"]["summary"] and "error" in d["C.mxf"]
    assert seen.count("A.mxf") == 1, "an already described clip is never described (and paid for) twice"

def test_queries_template_has_only_described_clips_and_a_blank_query_column(tmp_path):
    ap.save_index(tmp_path / "i.json", {c["name"]: c for c in CLIPS} | {"BAD.mxf": {"name": "BAD.mxf", "error": "x"}})
    n = ap.cmd_queries(tmp_path / "i.json", tmp_path / "q.csv", 3)
    rows = list(csv.DictReader(open(tmp_path / "q.csv", encoding="utf-8-sig")))
    assert n == 3 and len(rows) == 3 and all(r["query"] == "" and r["clip_name"] != "BAD.mxf" for r in rows)

def test_pick_is_the_same_every_run_and_spread_over_the_list():
    big = [{"name": "C%03d" % i} for i in range(500)]
    a = ap.pick_clips(big, 50); assert a == ap.pick_clips(big, 50) and len(a) == 50 and a[0]["name"] < "C100" and a[-1]["name"] > "C400"
