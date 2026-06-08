---
name: video-hosting-publish
description: Stage 2 of the video-hosting human-in-the-loop pipeline. Reads the editor Google Sheet that /video-hosting-draft filled, and publishes ONLY the rows the editor marked approved — uploading the chosen title, description, and cover thumbnail to the video hosting API, then writing the published id + gallery URL back into the same row and flipping its status to published. Draft and already-published rows are skipped. Trigger when the user wants to publish approved videos, push approved drafts to the channel/hosting, or "опубликовать одобренные ролики/обложки". Requires the personal API token from the /video-hosting gallery's "Your API token" box.
---

# video-hosting-publish

The second half of the loop: **the editor decided, now publish the decision.** It only
acts on rows whose `status` is `approved`; everything else is left untouched. That gate
between draft and publish is the feature — automation hands the lever to the human and
waits, then carries out exactly what the human approved.

## Prerequisites
- `gws` authenticated (same as draft). On `invalid_grant`, ask the user to `gws auth login`.
- The video-hosting **API token** (per-user, from the "Your API token" box at
  `https://agentsim.online/video-hosting` after Telegram login). Resolved from, in order:
  `--token`, `$VIDEO_HOSTING_TOKEN`, `~/.config/video-hosting/token`.
- A sheet produced by `/video-hosting-draft`. By default it uses the last one
  (`~/.config/video-hosting/state.json`); override with `--sheet-id`.

## API (mock video hosting, docs at /video-hosting/docs)
- `POST https://agentsim.online/video_hosting/api/videos` — multipart: `video` (file, required,
  discarded by the mock), `thumbnail` (PNG/JPEG, required — this is what shows in the gallery),
  `title` (≤200 chars, required), `description` (optional). Auth: `Authorization: Bearer <token>`.
  Returns `{video_id, title, thumbnail_url, published_at}`. Errors: 400 (missing field / bad
  thumbnail type), 401 (bad token), 413 (>300 MB).
- The script handles all of this for you via curl — you normally just run it.

## How to run
First, sanity-check what would publish without touching the API:
```bash
python3 ~/.claude/skills/video-hosting-publish/vh_publish.py --dry-run
```
Then publish for real:
```bash
python3 ~/.claude/skills/video-hosting-publish/vh_publish.py
# --sheet-id <ID>     a specific sheet (else last draft sheet)
# --token <TKN>       override token source
# --real-video        download & send the actual video from Drive (default sends a tiny
#                      placeholder — the mock discards the video; only the thumbnail matters,
#                      and this avoids the 300 MB limit and slow uploads)
```

## What it does per row
For each `approved` row not yet published:
1. Resolve **title** = `final title` if set, else `title <pick>`; **description** likewise;
   **cover** = the locally-saved cover for that `pick` (exact image the editor reviewed).
2. POST to the hosting with the token.
3. On success: write `published id` and `published url` (gallery), set `status = published`,
   note the timestamp. On failure: leave status as-is and write the reason into `notes`
   (e.g. "pick not set", "missing title", "publish failed: …"). 413 auto-retries with a
   placeholder video.

Skipped rows (status `draft`/`published`/blank) are reported but not changed.

## After running
- Report the summary (published video_ids, skipped rows, any errors) to the user.
- Point them at the gallery: `https://agentsim.online/video-hosting` to see the published
  covers, and back at the sheet to see the written-back ids/urls.
- If a row errored on `pick not set`, tell the editor to set the 1/2/3 pick and re-run —
  re-running is safe (published rows are skipped).
