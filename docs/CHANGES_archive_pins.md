# Archive: Full clips + Frequently used clips tabs

- Archive page now has two tabs: **Full clips** (everything in the PROMOS archive) and **Frequently used clips**.
- **📌 Pin** on any Full clips row adds it to Frequently used. **📌 Unpin** (on either tab) removes it.
- Pins are stored in the server database (table `archive_pins`), shared by all editors. Clearing the browser cache or localStorage does not affect them. Nothing is kept in the browser.
- New endpoints: GET /api/archive/pins, POST /api/archive/pin {media_id, name, group, pinned}.
- Pinned clips keep their name, so they stay in Frequently used even if they later drop out of the archive scan window (Attach / Play still work).
- The page explains pinning: the intro text, a hint line under the tabs (changes per tab) and Pin/Unpin tooltips.
