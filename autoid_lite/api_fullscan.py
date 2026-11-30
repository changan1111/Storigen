"""v11.1.0 Full scan (Add media): the dashboard's Add media lists the files Quick Support already knows (the last BLAZE_MEDIA_DAYS days). With the 'Full scan' check box ON, the typed text is searched in Blaze's media list
using the same BLAZE_MEDIA_DAYS window and the editor picks one of the files found. Archive Select is separate: it reads BLAZE_ARCHIVE_DAYS (default 365) from BLAZE_ARCHIVE_GROUP (default PROMOS).
Nothing here writes to Blaze. A scan is a read-only LIST request that carries the search text (the poller answers it, see blaze/fullscan.py); an attach of a file found that way is the normal ADD request
(same Yes first, same poller rules, same read-back). It sits in its own mixin (before SupportMixin) so that api_support.py, the Quick Support source, stays exactly as it was."""
from __future__ import annotations
import re
import time
from .api_support import NAME_MAX, TITLE_MAX, PICK_SECS, LIST_SECS, iso_in, sup_text
from .blaze.keys import media_key
from .common import HttpError, opt
from . import preview
from .db import now_iso

ARCHIVE_CACHE_MIN = 30      # a finished archive scan is reused for this many minutes


class FullScanMixin:
    def a_archive_preview(self, r):
        """Play preview of an Archive Select clip. An archived clip belongs to no story, so its file is looked for on Nitro by the clip's NAME (then by its MOS clip ID), over the
        last BLAZE_ARCHIVE_DAYS day folders, every time it is asked for. Nothing is stored. Streamed exactly like every other preview."""
        import os
        name, mid = str(r.q.get("name") or "").strip(), str(r.q.get("id") or "").strip()
        if not name and not mid: raise HttpError(400, "the clip name is needed")
        try: back = int(os.getenv("BLAZE_ARCHIVE_DAYS", "365") or 365)
        except ValueError: back = 365
        path, where = None, ""
        for t in [x for x in (name, mid) if x]:
            path, where = preview.find_nitro_file(t, back=back, ahead=1)
            if path: break
        if not path: raise HttpError(404, "No file named %s was found in the Nitro ONAIR folder (looked in: %s). It may have been removed from Nitro, or it has another name there." % (name or mid, where))
        return preview.open_stream(path)

    def a_archive_pins(self, r):
        """Frequently used archive clips (shared by every editor). Stored in the database, so they survive a cleared browser cache."""
        with self.db.tx() as cur:
            rows = cur.q("SELECT media_id, name, group_name, pinned_by, pinned_at FROM archive_pins ORDER BY name COLLATE NOCASE")
        return {"pins": rows}

    def a_archive_pin(self, r):
        """Pin (pinned=true) or unpin (pinned=false) one archive clip by its MOS clip ID."""
        b = r.body; mid = str(b.get("media_id") or "").strip(); name = str(b.get("name") or "").strip()[:300]
        if not re.fullmatch(r"\d{1,18}", mid): raise HttpError(400, "a valid MOS clip ID is needed")
        pinned = b.get("pinned") is True
        with self.db.tx() as cur:
            if pinned:
                if not name: raise HttpError(400, "the clip name is needed")
                cur.x("INSERT INTO archive_pins(media_id,name,group_name,pinned_by,pinned_at) VALUES(?,?,?,?,?) ON CONFLICT(media_id) DO UPDATE SET name=excluded.name, group_name=excluded.group_name",
                      (mid, name, str(b.get("group") or "")[:100], r.user["username"], now_iso()))
            else: cur.x("DELETE FROM archive_pins WHERE media_id=?", (mid,))
            self.log(cur, r.user["username"], "ARCHIVE_PIN" if pinned else "ARCHIVE_UNPIN", {"media_id": mid, "name": name})
        return {"ok": True, "pinned": pinned}

    def a_sup_archive(self, r):
        """Queue a read-only scan of the whole archive group (PROMOS) for BLAZE_ARCHIVE_DAYS days. It belongs to no story: the editor chooses date, bulletin and story only when attaching.
        A finished scan newer than ARCHIVE_CACHE_MIN minutes is reused, so opening the tab is instant; {"refresh": true} (the Refresh button) always scans again."""
        self.sup_on()
        refresh = r.body.get("refresh") is True; sid, rid = "archive:all", "archive"
        with self.db.tx() as cur:
            self.sup_expire(cur)
            old = cur.one("SELECT id FROM support_jobs WHERE kind='LIST' AND state IN ('QUEUED','WORKING') AND blaze_story_id=? AND blaze_rundown_id=? AND media_name=? ORDER BY id DESC LIMIT 1", (sid, rid, "__ARCHIVE_PROMOS__"))
            if old: return {"id": old["id"]}
            if not refresh:
                since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ARCHIVE_CACHE_MIN * 60))
                fresh = cur.one("SELECT id FROM support_jobs WHERE kind='LIST' AND state='DONE' AND blaze_story_id=? AND blaze_rundown_id=? AND media_name=? AND COALESCE(updated_at,'')>=? ORDER BY id DESC LIMIT 1", (sid, rid, "__ARCHIVE_PROMOS__", since))
                if fresh: return {"id": fresh["id"], "cached": True}
            jid = cur.insert("""INSERT INTO support_jobs(kind,state,by_user,created_at,updated_at,expires_at,blaze_rundown_id,rundown,blaze_story_id,story,media_name) VALUES('LIST','QUEUED',?,?,?,?,?,?,?,?,?)""",
                             (r.user["username"], now_iso(), now_iso(), iso_in(LIST_SECS), rid, "Archive", sid, "Archive", "__ARCHIVE_PROMOS__"))
            return {"id": jid}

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
