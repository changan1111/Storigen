#!/usr/bin/env python3
"""Archive search PILOT: can an editor find a clip by describing the picture?  (read only; nothing in Storigen or Blaze is changed)

  python3 tools/archive_search_pilot.py index   --group PROMOS --count 200    describe ~200 archive clips once (Blaze low-res copy -> 4 frames -> Groq sentence + tags); resumable
  python3 tools/archive_search_pilot.py queries --count 50                    write data/pilot/queries.csv: editors fill the 'query' column with what THEY would type to find that clip
  python3 tools/archive_search_pilot.py eval                                  measure: how often the right clip is 1st / in the top 3 / 5 / 10  (+ list of misses)
  python3 tools/archive_search_pilot.py search "police jeep in a crowded street" [--top 10]

Files go to data/pilot/ (archive_index.json, queries.csv, eval_report.csv). Delete that folder and the pilot is gone.
Ranking = plain keyword scoring (BM25) over clip name + AI sentence + AI tags; no extra service. Queries in another language (Tamil) match English descriptions only with --translate (one small Groq text call per query; GROQ_TEXT_MODEL)."""
from __future__ import annotations
import argparse, csv, json, math, os, random, re, shutil, sys, tempfile, time, urllib.request
from collections import Counter
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1])); sys.path.insert(0, str(Path(__file__).resolve().parent))

SPLIT = re.compile(r"[\s_.,;:!?()\[\]{}<>\"'|/\\+*=&#@%^~`-]+")
STOP = set("a an and the of in on at to is are was with for by from near some two three one it its this that".split())


class Skip(Exception): """This clip cannot be described (no low-res copy, no picture): noted, the run goes on."""
class Stop(Exception): """A problem that will repeat for every clip (rate limit, wrong key): progress is saved and the run ends."""


def pilot_dir():
    from autoid_lite import config
    d = Path(config.data_dir()) / "pilot"; d.mkdir(parents=True, exist_ok=True); return d


# ------------------------------------------------------------------ search (pure, no network)
def tokens(text):
    out = []
    for w in SPLIT.split((text or "").lower()):      # split on spaces / punctuation, NOT \w: Tamil vowel signs are not "letters" for \w and would cut a word into pieces
        if not w or w in STOP or len(w) < 2: continue
        if w.isascii():
            for suf in ("ing", "es", "s"):
                if len(w) > 4 and w.endswith(suf): w = w[:-len(suf)]; break
        out.append(w)
    return out


def doc_tokens(c):
    return tokens(c.get("name", "")) * 2 + tokens(c.get("summary", "")) + tokens(" ".join(c.get("tags") or [])) * 3      # tags are the most deliberate words, then the clip name


class Index:
    def __init__(self, clips):
        self.clips = [c for c in clips if c.get("name")]; self.docs = [Counter(doc_tokens(c)) for c in self.clips]
        self.n = max(1, len(self.clips)); self.avg = (sum(sum(d.values()) for d in self.docs) / self.n) or 1.0
        self.df = Counter(t for d in self.docs for t in d)

    def search(self, query, top=10):
        q = tokens(query); res = []
        for c, d in zip(self.clips, self.docs):
            ln = sum(d.values()); s = 0.0
            for t in set(q):
                f = d.get(t, 0)
                if not f: continue
                idf = math.log(1 + (self.n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                s += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * ln / self.avg))
            if s > 0: res.append((round(s, 4), c))
        res.sort(key=lambda x: (-x[0], x[1]["name"])); return res[:top]


def evaluate(index, rows, top=10, translate=None):
    """rows: [{clip_name, query}] -> {n, top1, top3, top5, top10, mrr, misses:[...], detail:[...]}  (fractions 0..1)."""
    hit = Counter(); rr = 0.0; n = 0; misses = []; detail = []
    for r in rows:
        q = (r.get("query") or "").strip(); want = (r.get("clip_name") or "").strip()
        if not q or not want: continue
        n += 1; qq = translate(q) if translate else q; res = index.search(qq, top)
        rank = next((i + 1 for i, (_, c) in enumerate(res) if c["name"] == want), None)
        for k in (1, 3, 5, 10):
            if rank and rank <= k: hit[k] += 1
        if rank: rr += 1.0 / rank
        else: misses.append({"query": q, "wanted": want, "best": res[0][1]["name"] if res else ""})
        detail.append({"query": q, "wanted": want, "rank": rank or "", "searched_as": qq})
    f = lambda k: round(hit[k] / n, 3) if n else 0.0
    return {"n": n, "top1": f(1), "top3": f(3), "top5": f(5), "top10": f(10), "mrr": round(rr / n, 3) if n else 0.0, "misses": misses, "detail": detail}


# ------------------------------------------------------------------ indexing (resumable)
def load_index(path):
    try: return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError): return {}


def save_index(path, data): Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def pick_clips(clips, count, seed=1):
    """count clips spread over the whole list (not just the newest), the same ones every run."""
    ok = [c for c in clips if c.get("name")]
    if len(ok) <= count: return ok
    return sorted(random.Random(seed).sample(ok, count), key=lambda c: c["name"])


def build_index(clips, path, describe, log=print, sleep=0.0):
    """describe(clip) -> {summary, tags, duration_s}. Raises Skip (this clip only) or Stop (end the run, progress kept)."""
    data = load_index(path); done = skipped = 0
    for i, c in enumerate(clips, 1):
        name = c["name"]
        if data.get(name, {}).get("summary"): continue
        try: d = describe(c)
        except Skip as e: data[name] = {"name": name, "media_id": c.get("media_id", ""), "error": str(e)}; skipped += 1; log("[%d/%d] SKIP %s: %s" % (i, len(clips), name, e))
        except Stop as e: save_index(path, data); log("STOPPED: %s. Progress is saved; run the same command again to continue." % e); return data
        else:
            data[name] = {"name": name, "media_id": c.get("media_id", ""), "group": c.get("group", ""), "summary": d["summary"], "tags": d.get("tags") or [], "duration_s": d.get("duration_s")}
            done += 1; log("[%d/%d] %s -> %s" % (i, len(clips), name, d["summary"][:90]))
        save_index(path, data)
        if sleep: time.sleep(sleep)
    log("Done: %d described now, %d skipped, %d in the index." % (done, skipped, sum(1 for v in data.values() if v.get("summary"))))
    return data


def real_describe(c):
    """Blaze low-res copy -> temp file -> 4 frames (ffmpeg, as the Describe-with-AI button) -> Groq sentence + tags."""
    from autoid_lite import api_fullscan as af, clipsummary as cs, quality
    from autoid_lite.common import HttpError
    url, hdr, why = af.blaze_lowres(c["name"])
    if not url: raise Skip("Blaze has no low-res copy: " + why)
    headers = dict(l.split(": ", 1) for l in hdr.split("\r\n") if ": " in l)
    with tempfile.TemporaryDirectory() as td:
        p = str(Path(td) / "clip.mp4")
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r, open(p, "wb") as f:
                if int(r.headers.get("Content-Length") or 0) > 150_000_000: raise Skip("low-res file is larger than 150 MB")
                shutil.copyfileobj(r, f)
        except Skip: raise
        except Exception as e: raise Skip("could not download the low-res copy (%s)" % e.__class__.__name__)
        info = quality.probe(p) or {}
        if not info.get("has_video"): raise Skip("no picture in the low-res file")
        h = int(os.getenv("CLIP_FRAMES_HEIGHT", "360") or 360)
        jp = [j for j in (cs.grab(p, t, h) for t in cs.times(info.get("duration_s"), cs.n_frames())) if j]
        if not jp: raise Skip("no picture could be taken from the file")
        try: out = cs.ask_groq(jp)
        except HttpError as e:
            if getattr(e, "fatal", False) or e.status in (401, 403, 429, 503): raise Stop("%s" % e.detail)
            raise Skip("Groq: %s" % e.detail)
        return {"summary": out["summary"], "tags": out.get("tags") or [], "duration_s": info.get("duration_s")}


def list_clips(group, days):
    import blaze_poll as bp
    c = bp.Cfg(); b = bp.Blaze(c)
    if not bp.ensure_session(c, b): raise SystemExit("Blaze login failed: check BLAZE_SESSION_ID / BLAZE_USERNAME in autoid.env")
    ms, total, complete = b.archive_pages(days, group, per_page=500, max_pages=100)
    seen, out = set(), []
    for m in ms:
        t = str(m.get("title") or m.get("description") or ""); mid = m.get("id")
        if mid is None or mid in seen or not t: continue
        seen.add(mid); out.append({"media_id": str(mid), "name": t, "group": m.get("objGroup") or group})
    return out


def groq_translate(q):
    """Optional: the query in any language -> short English search words (so a Tamil query can match the English descriptions). Falls back to the query itself."""
    from autoid_lite import clipsummary as cs
    body = {"model": os.getenv("GROQ_TEXT_MODEL", "llama-3.1-8b-instant"), "temperature": 0, "max_tokens": 60,
            "messages": [{"role": "user", "content": "Translate this TV-newsroom clip search into 3 to 8 plain English search words, no punctuation, nothing else:\n" + q}]}
    try: return cs.post_groq(body, 30)["choices"][0]["message"]["content"].strip() or q
    except Exception: return q


# ------------------------------------------------------------------ commands
def clips_with_text(data): return [v for v in data.values() if v.get("summary")]


def cmd_queries(path_index, path_csv, count, seed=2):
    cl = clips_with_text(load_index(path_index))
    if not cl: raise SystemExit("The index is empty: run 'index' first.")
    pick = random.Random(seed).sample(cl, min(count, len(cl)))
    with open(path_csv, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f); w.writerow(["clip_name", "ai_description (hint only)", "query"])
        for c in pick: w.writerow([c["name"], c["summary"], ""])
    return len(pick)


def main(argv=None):
    try: sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError): pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["index", "queries", "eval", "search"]); ap.add_argument("text", nargs="?", default="")
    ap.add_argument("--group", default="PROMOS"); ap.add_argument("--days", type=int, default=365); ap.add_argument("--count", type=int, default=0)
    ap.add_argument("--top", type=int, default=10); ap.add_argument("--translate", action="store_true"); ap.add_argument("--sleep", type=float, default=0.0)
    a = ap.parse_args(argv); d = pilot_dir(); pi, pq, pr = d / "archive_index.json", d / "queries.csv", d / "eval_report.csv"
    if a.cmd == "index":
        clips = pick_clips(list_clips(a.group, a.days), a.count or 200); print("%d clips chosen from group %s (last %d days)" % (len(clips), a.group, a.days))
        build_index(clips, pi, real_describe, sleep=a.sleep)
    elif a.cmd == "queries":
        n = cmd_queries(pi, pq, a.count or 50); print("Wrote %d rows to %s\nGive it to editors: for each row they type, in the 'query' column, what they would search to find that clip (play it in Archive first). Then run: eval" % (n, pq))
    elif a.cmd == "eval":
        rows = list(csv.DictReader(open(pq, encoding="utf-8-sig"))); idx = Index(clips_with_text(load_index(pi)))
        r = evaluate(idx, rows, a.top, groq_translate if a.translate else None)
        if not r["n"]: raise SystemExit("No filled 'query' cells in %s yet." % pq)
        print("Queries tested: %d  (index: %d clips)\n  right clip FIRST   : %5.1f %%\n  in the top 3       : %5.1f %%\n  in the top 5       : %5.1f %%\n  in the top 10      : %5.1f %%\n  MRR (1.0 = always first): %.2f" % (r["n"], idx.n, r["top1"] * 100, r["top3"] * 100, r["top5"] * 100, r["top10"] * 100, r["mrr"]))
        with open(pr, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=["query", "wanted", "rank", "searched_as"]); w.writeheader(); w.writerows(r["detail"])
        for m in r["misses"][:15]: print("  MISS  %r  wanted %r  got %r" % (m["query"], m["wanted"], m["best"]))
        print("Full list: %s" % pr)
    else:
        idx = Index(clips_with_text(load_index(pi))); q = groq_translate(a.text) if a.translate else a.text
        for s, c in idx.search(q, a.top): print("%6.2f  %s\n        %s  [%s]" % (s, c["name"], c.get("summary", ""), ", ".join(c.get("tags") or [])))


if __name__ == "__main__": main()
