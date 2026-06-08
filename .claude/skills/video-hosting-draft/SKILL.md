---
name: video-hosting-draft
description: Stage 1 of the video-hosting human-in-the-loop pipeline. For each edited video in a materials folder (local path or Google Drive folder), generates THREE title + THREE description variants and composites THREE cover thumbnails from the designers' preview templates, then drops every draft into a Google Sheet for an editor to review, tweak, pick, and approve. Stops there — does NOT publish. Trigger when the user wants to prepare/draft titles, descriptions and covers for videos, fill the editor sheet, or "подготовить черновики/превью/обложки" for the video hosting. The companion /video-hosting-publish skill takes over after the editor approves.
---

# video-hosting-draft

Prepares review-ready drafts and hands the lever to a human editor via Google Sheets.
The boundary is deliberate: this skill **never publishes**. It produces 3 variants of
title + description + cover per video so the editor almost always finds a keeper among
the three, edits lightly, picks one, and marks the row approved. `/video-hosting-publish`
then publishes only approved rows.

## Prerequisites
- `gws` (Google Workspace CLI) authenticated for the account that owns the materials and
  will own the editor sheet. If a call fails with `invalid_grant` / auth error, ask the
  user to run `gws auth login` (interactive browser) — you cannot do it for them.
- Pillow (already present). Cover compositing is local, no network.

## Flow (do these in order)

### 1. Inspect the materials
```bash
python3 ~/.claude/skills/video-hosting-draft/vh_draft.py inspect \
  --src "<Drive folder URL | folder id | local path>"
```
`--src` accepts a Google Drive folder link (`https://drive.google.com/drive/folders/…`),
a bare Drive folder id, or a local directory. It downloads template images + any
rules/brief text into a work dir and prints a JSON **manifest**:
- `videos[]` — each video (name, drive_id/local_path, any brief). These are the inputs.
- `templates[]` — the designers' preview templates (with pixel `dimensions`). Covers are
  built on these.
- `rules[]` — verbatim text of any README / spec / rules file in the package. **Read these
  carefully** — they define how text must sit on the covers (safe zones, fonts, colors,
  max length, uppercase, where the logo is). If a structured `spec.json` is present, prefer it.

### 2. Generate the creative + translate the rules → `variants.json`
You (Claude) do the thinking here; the script does no LLM work. For **each** video, using
the brief / filename / transcript from the manifest, write **three distinct variants**:
- variant 1: safe, clear, descriptive; variant 2: bolder / curiosity-driven; variant 3: the
  sharp one (specific number, name, tension). Make them genuinely different, not reworded.
- Titles **≤ 200 characters** (hosting limit). Descriptions 1–3 sentences.

Translate the designers' rules from step 1 into a normalized **cover_spec** (see
`vh_covers.py` header for the full shape). Key knobs: `title.box`/`box_rel`, `font`, `color`,
`align`, `uppercase`, `max_lines`, `scrim`, `shadow`, optional `eyebrow`. Respect the
package's safe zones and fonts. If the package ships font files, point `font` at their path.

Write a `variants.json` like:
```json
{
  "sheet_title": "Video drafts — <module/folder name>",
  "cover_spec": { "title": { "box_rel": [0.05,0.62,0.9,0.33], "font": "Arial Bold",
                  "color": "#FFFFFF", "align": "left", "max_lines": 3,
                  "scrim": {"opacity":0.45,"box_rel":[0,0.5,1,0.5],"gradient":true},
                  "shadow": {"opacity":0.55,"offset":[0,3],"blur":3} } },
  "videos": [
    {
      "key": "clip01", "video_name": "clip01.mp4",
      "video_drive_id": "<from manifest, if Drive>",
      "video_path": "<from manifest, if local>",
      "variants": [
        {"title": "…", "description": "…", "template": "template-a.png", "eyebrow": "Интервью"},
        {"title": "…", "description": "…", "template": "template-b.png"},
        {"title": "…", "description": "…", "template": "template-c.png"}
      ]
    }
  ]
}
```
- `template` per variant is optional — omit it and templates are assigned round-robin.
- Carry `video_drive_id` / `video_path` straight through from the manifest so publish can
  find the real video later.

### 3. Build covers + populate the editor sheet
```bash
python3 ~/.claude/skills/video-hosting-draft/vh_draft.py run \
  --src "<same --src>" --variants /path/to/variants.json
# add --sheet-id <ID> to reuse an existing sheet, or --sheet-title "…"
```
This composites 3 covers per video, uploads them to a `_covers …` Drive folder (shared
link-readable so they render in the sheet), creates the sheet, writes all variants with
`=IMAGE()` cover previews, adds `status` (draft/approved/published) and `pick` (1/2/3)
dropdowns, hides machine columns, and saves `~/.config/video-hosting/state.json`. It prints
the spreadsheet URL.

### 4. Hand off
Give the user the spreadsheet URL and tell the editor how to work the sheet:
- Compare the 3 covers + 3 titles + 3 descriptions per row.
- Set **pick** = 1/2/3. Optionally edit **final title** / **final description** to override.
- Set **status = approved** on rows that are ready (leave others as `draft`).
- Then run `/video-hosting-publish`.

## Notes
- Re-running `run` against the same `--sheet-id` rewrites the sheet from the current
  variants — regenerate variants.json if you want different drafts.
- Title hard cap is 200 chars; keep some margin so the editor can lengthen.
- Covers are saved locally under the work dir AND uploaded to Drive; the local paths are
  stored (hidden) in the sheet so publish uploads the exact reviewed image.
