# Archive in its own browser tab + Play button

- The nav item is now **Archive** and opens Archive Select in a new browser tab (like Reports), so the Story page is untouched and you switch between the two tabs. The old in-page tab and the "Open in new window" button are gone.
- The Archive tab no longer writes the shared saved-tab setting, so reloading the Story page never lands on Archive.
- Each archive row now has **▶ Play** next to **Attach**. It opens a player window (Attach is also in it). The file is found on Nitro by clip name, then MOS clip ID, over the last BLAZE_ARCHIVE_DAYS day folders (new endpoint GET /api/archive/preview). Nothing is stored; closing the window stops the stream.
