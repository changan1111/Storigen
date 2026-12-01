"""v11.1.0 Full scan (Add media): the dashboard's Add media lists the files Quick Support already knows (the last BLAZE_MEDIA_DAYS days). With the 'Full scan' check box ON, the typed text is searched in Blaze's media list
using the same BLAZE_MEDIA_DAYS window and the editor picks one of the files found. Archive Select is separate: it reads BLAZE_ARCHIVE_DAYS (default 365) from BLAZE_ARCHIVE_GROUP (default PROMOS).
Nothing here writes to Blaze. A scan is a read-only LIST request that carries the search text (the poller answers it, see blaze/fullscan.py); an attach of a file found that way is the normal ADD request
(same Yes first, same poller rules, same read-back). It sits in its own mixin (before SupportMixin) so that api_support.py, the Quick Support source, stays exactly as it was."""
from __future__ import annotations
import json
import os
import re
import time
from .api_support import NAME_MAX, TITLE_MAX, PICK_SECS, LIST_SECS, iso_in, sup_text
from .blaze.keys import media_key
from .common import HttpError, opt
from . import config, preview
from .db import now_iso

ARCHIVE_DEFAULT_GROUPS = "PROMOS,PROGRAMS,NEWS,ADS"
def archive_groups(raw=None, first=None):
    """The groups the Archive dropdown offers: BLAZE_ARCHIVE_GROUPS (default PROMOS,PROGRAMS,NEWS,ADS). BLAZE_ARCHIVE_GROUP (default PROMOS) is the one selected first. Capital letters, digits, _ and - only."""
    raw = os.getenv("BLAZE_ARCHIVE_GROUPS") if raw is None else raw; first = (os.getenv("BLAZE_ARCHIVE_GROUP") if first is None else first) or "PROMOS"
    out = []
    for x in [first] + (raw or ARCHIVE_DEFAULT_GROUPS).split(","):
        x = x.strip().upper()
        if x and re.fullmatch(r"[A-Z0-9_-]{1,30}", x) and x not in out: out.append(x)
    return out or ["PROMOS"]
ARCHIVE_CACHE_MIN = 30      # a finished archive scan is reused for this many minutes


def blaze_lowres(name):
    """-> (url, headers, why). Blaze keeps a low-res MP4 of every finished clip and its own player uses it:  <BLAZE_URL>/DataService/file/<clip name as Blaze has it>.lowres.mp4
    e.g. clip "281126_TPK JUDGE COLLECTOR ARRIVED SPOT .mxf" -> http://10.1.10.101/DataService/file/281126_TPK%20JUDGE%20COLLECTOR%20ARRIVED%20SPOT%20.mxf.lowres.mp4  (the name is used EXACTLY: spaces inside it, even the one before .mxf, stay).
    It plays without a login (checked by hand with the Cookie off). If Blaze ever asks for one, the same address is tried again with the session from autoid.env. Read only: one tiny ranged GET to see that the copy exists."""
    import urllib.error, urllib.parse, urllib.request
    try: v = config.load_env()
    except Exception: v = {}
    g = lambda k: (v.get(k) or os.getenv(k) or "").strip()
    base, sid, user = g("BLAZE_URL").rstrip("/"), g("BLAZE_SESSION_ID"), g("BLAZE_USERNAME")
    if os.getenv("PREVIEW_FROM_BLAZE", "1") == "0": return None, None, "Play from Blaze is switched off (PREVIEW_FROM_BLAZE=0)"
    if not base.startswith("http"): return None, None, "BLAZE_URL is not set"
    n = (name or "").strip(); cands = [n] if n.lower().endswith(".mxf") else [n + ".mxf", n]      # the title already ends with .mxf; if a list ever gives it without, add it
    cookie = "sessionId=%s; username=%s" % (sid, user) if sid else ""
    why = "no clip name"
    for c in [x for x in cands if x]:
        url = base + "/DataService/file/" + urllib.parse.quote(c, safe="") + ".lowres.mp4"
        for with_cookie in ((False, True) if cookie else (False,)):
            h = {"X-Requested-With": "XMLHttpRequest", "Referer": base + "/blaze/", "User-Agent": "autoid-lite/1"}
            if with_cookie: h["Cookie"] = cookie
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers={**h, "Range": "bytes=0-1"}), timeout=6) as r:
                    if r.status in (200, 206): return url, "".join("%s: %s\r\n" % kv for kv in h.items() if kv[0] != "User-Agent"), ""
                    why = "Blaze answered %s" % r.status
            except urllib.error.HTTPError as e: why = "Blaze has no low-res copy of it (answer %s)" % e.code
            except Exception as e: why = "Blaze could not be reached (%s)" % e.__class__.__name__; break
    return None, None, why

class FullScanMixin:
    def a_archive_preview(self, r):
        """Play preview of an Archive Select clip. An archived clip belongs to no story, so its file is looked for on Nitro by the clip's NAME (then by its MOS clip ID), over the
        last BLAZE_ARCHIVE_DAYS day folders, every time it is asked for. Nothing is stored. Streamed exactly like every other preview."""
        import os
        name, mid = str(r.q.get("name") or "").strip(), str(r.q.get("id") or "").strip()
        if not name and not mid: raise HttpError(400, "the clip name is needed")
        try: back = int(os.getenv("BLAZE_ARCHIVE_DAYS", "365") or 365)
        except ValueError: back = 365
        url, hdr, why = blaze_lowres(name) if name else (None, None, "no clip name")
        if url: return preview.open_url_stream(url, hdr)                        # the same copy the Blaze player shows: it stays when playout moves or deletes the file
        path, where = None, ""
        for t in [x for x in (name, mid) if x]:
            path, where = preview.find_nitro_file(t, back=back, ahead=1)
            if path: break
        if not path: raise HttpError(404, "Could not play %s. Blaze: %s. Nitro ONAIR folder: no file with this name (looked in: %s)." % (name or mid, why, where))
        return preview.open_stream(path)

    def a_sup_archive(self, r):
        """Queue a read-only scan of the whole archive group (PROMOS) for BLAZE_ARCHIVE_DAYS days. It belongs to no story: the editor chooses date, bulletin and story only when attaching.
        A finished scan newer than ARCHIVE_CACHE_MIN minutes is reused, so opening the tab is instant; {"refresh": true} (the Refresh button) always scans again."""
        self.sup_on()
        refresh = r.body.get("refresh") is True; sid, rid = "archive:all", "archive"
        groups = archive_groups(); group = str(opt(r.body.get("group")) or groups[0]).strip().upper()
        if group not in groups: raise HttpError(422, "unknown archive group (choose one of: %s)" % ", ".join(groups))
        mark = "__ARCHIVE_PROMOS__" if group == "PROMOS" else "__ARCHIVE_%s__" % group      # one scan, and one 30-minute cache, per group
        with self.db.tx() as cur:
            self.sup_expire(cur)
            old = cur.one("SELECT id FROM support_jobs WHERE kind='LIST' AND state IN ('QUEUED','WORKING') AND blaze_story_id=? AND blaze_rundown_id=? AND media_name=? ORDER BY id DESC LIMIT 1", (sid, rid, mark))
            if old: return {"id": old["id"], "group": group}
            if not refresh:
                since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ARCHIVE_CACHE_MIN * 60))
                fresh = cur.one("SELECT id FROM support_jobs WHERE kind='LIST' AND state='DONE' AND blaze_story_id=? AND blaze_rundown_id=? AND media_name=? AND COALESCE(updated_at,'')>=? ORDER BY id DESC LIMIT 1", (sid, rid, mark, since))
                if fresh: return {"id": fresh["id"], "cached": True, "group": group}
            jid = cur.insert("""INSERT INTO support_jobs(kind,state,by_user,created_at,updated_at,expires_at,blaze_rundown_id,rundown,blaze_story_id,story,media_name) VALUES('LIST','QUEUED',?,?,?,?,?,?,?,?,?)""",
                             (r.user["username"], now_iso(), now_iso(), iso_in(LIST_SECS), rid, "Archive", sid, "Archive", mark))
            return {"id": jid, "group": group}

    def a_sup_find(self, r):
        """Ask the poller to search the whole Blaze media list for files whose name contains the typed text. Read only."""
        self.sup_on(); b = r.body; text = sup_text(b.get("name"), "the search text", NAME_MAX)
        if len(text) < 3: raise HttpError(422, "type at least 3 characters of the clip name to scan the full media list")
        with self.db.tx() as cur:
            st = self.sup_story(cur, opt(b.get("rundown")), opt(b.get("story"))); self.sup_expire(cur); sid = "find:" + st["blaze_story_id"]      # 'find:' keeps it apart from the delete picker's story list
            old = cur.one("SELECT id FROM support_jobs WHERE kind='LIST' AND state IN ('QUEUED','WORKING') AND blaze_story_id=? AND blaze_rundown_id=? AND media_name=? ORDER BY id DESC LIMIT 1", (sid, st["blaze_rundown_id"], text))
            if old: return {"id": old["id"]}
            jid = cur.insert("""INSERT INTO support_jobs(kind,state,by_user,created_at,updated_at,expires_at,blaze_rundown_id,rundown,blaze_story_id,story,media_name) VALUES('LIST','QUEUED',?,?,?,?,?,?,?,?,?)""",
                             (r.user["username"], now_iso(), now_iso(), iso_in(LIST_SECS), st["blaze_rundown_id"], st["rundown"], sid, self.sup_title(st), text))
            return {"id": jid}

    def a_sup_add(self, r):
        """Without full_scan: the Quick Support add, untouched. With full_scan: attach one exact Blaze file the Full scan found (it may be older than the registry's window)."""
        b = r.body
        if b.get("full_scan") is not True: return super().a_sup_add(r)
        self.sup_on()
        if b.get("confirm") is not True: raise HttpError(400, "confirmation missing: the editor must answer Yes")
        mid = opt(b.get("media_id")); title = re.sub(r"\.[A-Za-z0-9]{2,4}$", "", sup_text(b.get("media_title"), "the clip title", TITLE_MAX))
        archive = b.get("archive") is True        # Archive Select (PROMOS ...): the file is chosen by its exact MOS id, so its name need not look like DDMMYY_STORY_NAME
        if not mid or not re.fullmatch(r"\d{1,18}", str(mid)) or not title or not (archive or media_key(title)): raise HttpError(400, "pick one file from the Full scan list")
        with self.db.tx() as cur:
            st = self.sup_story(cur, opt(b.get("rundown")), opt(b.get("story"))); self.sup_expire(cur)
            for x in cur.q("SELECT id, media_id FROM support_jobs WHERE kind='ADD' AND state IN ('QUEUED','WORKING') AND blaze_story_id=?", (st["blaze_story_id"],)):
                if x["media_id"] == mid: raise HttpError(409, "this clip is already queued for this story (request %d)" % x["id"])
            jid = cur.insert("""INSERT INTO support_jobs(kind,state,by_user,created_at,updated_at,expires_at,blaze_rundown_id,rundown,blaze_story_id,story,media_id,media_name,msg) VALUES('ADD','QUEUED',?,?,?,?,?,?,?,?,?,?,?)""",
                             (r.user["username"], now_iso(), now_iso(), iso_in(PICK_SECS), st["blaze_rundown_id"], st["rundown"], st["blaze_story_id"], self.sup_title(st), mid, title, "Queued: waiting for the poller (Full scan)"))
            self.log(cur, r.user["username"], "support_add_queued", {"id": jid, "story": self.sup_title(st), "blaze_story_id": st["blaze_story_id"], "show": st["blaze_rundown_id"], "bulletin": st["rundown"], "media": title, "media_id": mid, "typed": False, "full_scan": True, "bulletin_aired": self.aired(st["start_at"])})
            return {"ok": True, "id": jid, "aired": self.aired(st["start_at"])}

    # ---------- Archive > Frequent: ONE list for the whole desk, kept in the settings table (survives cleared browser caches, same on every PC) ----------
    FREQ_KEY = "archive.frequent"; FREQ_MAX = 200
    def freq_read(self, cur):
        row = cur.one("SELECT value FROM settings WHERE key=?", (self.FREQ_KEY,))
        try: a = json.loads(row["value"]) if row else []
        except ValueError: a = []                       # a damaged value never breaks the Archive page
        return [x for x in a if isinstance(x, dict) and (x.get("media_id") or x.get("name"))] if isinstance(a, list) else []
    @staticmethod
    def freq_key(x): return str(x.get("media_id") or x.get("name") or "")
    def a_freq_get(self, r):
        g = archive_groups()
        with self.db.tx() as cur: return {"clips": self.freq_read(cur), "groups": g, "default": g[0]}
    def a_freq_set(self, r):
        """action: pin (added, kept), unpin (removed from Frequent), use (an editor pressed Attach / Play on a clip that is already pinned: count +1; a clip that is not pinned is never added by this)."""
        self.sup_on(); b = r.body or {}; act = b.get("action")
        if act not in ("use", "pin", "unpin"): raise HttpError(400, "action must be use, pin or unpin")
        name = sup_text(b.get("name"), "the clip name", NAME_MAX); mid = sup_text(b.get("media_id"), "the MOS clip ID", NAME_MAX); grp = sup_text(b.get("group"), "the group", NAME_MAX)
        if not (name or mid): raise HttpError(400, "send the clip name or MOS clip ID")
        k = mid or name; ms = int(time.time() * 1000)
        with self.db.tx() as cur:
            a = self.freq_read(cur); e = next((x for x in a if self.freq_key(x) == k), None)
            if act == "use" and e is None: return {"clips": a}              # only the Pin button pins
            if act == "unpin": a = [x for x in a if self.freq_key(x) != k]
            elif e is None: a.append({"name": name, "media_id": mid, "group": grp, "count": 0, "last": ms})
            elif act == "use": e["count"] = int(e.get("count") or 0) + 1; e["last"] = ms; e["name"] = name or e.get("name", "")
            if len(a) > self.FREQ_MAX:                  # the list stays short: the least used, oldest ones go first
                a.sort(key=lambda x: (int(x.get("count") or 0), int(x.get("last") or 0)), reverse=True); a = a[:self.FREQ_MAX]
            cur.x("INSERT INTO settings(key,value,updated_at,updated_by) VALUES(?,?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                  (self.FREQ_KEY, json.dumps(a), now_iso(), r.user["username"]))
            return {"clips": a}
