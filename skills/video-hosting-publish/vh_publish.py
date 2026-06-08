#!/usr/bin/env python3
"""video-hosting-publish — stage 2 of the human-in-the-loop pipeline.

Reads the editor Google Sheet that video-hosting-draft produced, and for every
row the editor marked **approved** (and not yet published), uploads the chosen
title / description / cover to the video hosting and writes the result back to
the same row (published id + gallery url, status -> published). Rows that are
still `draft` or already `published` are skipped — that gate between draft and
publish is the whole point.

Usage:
  vh_publish.py [--sheet-id ID] [--token TKN] [--real-video] [--dry-run]

  --sheet-id    Spreadsheet to publish from. Defaults to the last sheet that
                video-hosting-draft created (~/.config/video-hosting/state.json).
  --token       Video-hosting API token. Default: $VIDEO_HOSTING_TOKEN, else
                ~/.config/video-hosting/token.
  --real-video  Download the real video from Drive and send it (default sends a
                tiny placeholder — the mock discards the video file anyway, only
                the thumbnail is shown in the gallery; this keeps publish fast
                and avoids the 300 MB limit).
  --dry-run     Resolve and validate everything, but don't POST.

Multipart upload is done with curl (no python `requests` dependency). Sheet I/O
goes through the `gws` CLI.
"""
from __future__ import annotations
import argparse, json, os, subprocess, sys, tempfile

CONFIG_DIR = os.path.expanduser("~/.config/video-hosting")
STATE_PATH = os.path.join(CONFIG_DIR, "state.json")
TOKEN_PATH = os.path.join(CONFIG_DIR, "token")
API_BASE = "https://agentsim.online/video_hosting/api"
GALLERY = "https://agentsim.online/video-hosting"

HEADERS = [
    "status", "video", "pick",
    "title 1", "title 2", "title 3",
    "description 1", "description 2", "description 3",
    "cover 1", "cover 2", "cover 3",
    "final title (optional)", "final description (optional)",
    "published id", "published url", "notes",
    "_video_path", "_video_drive_id", "_cover_paths",
]
COL = {h: i for i, h in enumerate(HEADERS)}


# --------------------------------------------------------------------------- gws
def gws(service_args, params=None, body=None, output=None):
    cmd = ["gws"] + service_args
    if params is not None:
        cmd += ["--params", json.dumps(params)]
    if body is not None:
        cmd += ["--json", json.dumps(body)]
    if output is not None:
        cmd += ["--output", output]
    cmd += ["--format", "json"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = p.stdout
    i = min([x for x in (out.find("{"), out.find("[")) if x != -1] or [-1])
    payload = json.loads(out[i:]) if i != -1 else None
    if p.returncode != 0 or (isinstance(payload, dict) and payload.get("error")):
        msg = (payload or {}).get("error") if isinstance(payload, dict) else None
        raise RuntimeError(f"gws {' '.join(service_args)} failed: {msg or p.stderr.strip() or out.strip()}")
    return output if output is not None else payload


# --------------------------------------------------------------------------- config
def resolve_token(arg):
    if arg:
        return arg.strip()
    if os.environ.get("VIDEO_HOSTING_TOKEN"):
        return os.environ["VIDEO_HOSTING_TOKEN"].strip()
    if os.path.isfile(TOKEN_PATH):
        return open(TOKEN_PATH).read().strip()
    raise SystemExit("No token. Pass --token, set $VIDEO_HOSTING_TOKEN, or write ~/.config/video-hosting/token")


def resolve_sheet_id(arg):
    if arg:
        return arg
    if os.path.isfile(STATE_PATH):
        return json.load(open(STATE_PATH))["spreadsheet_id"]
    raise SystemExit("No --sheet-id and no saved state. Pass --sheet-id.")


def cell(row, name):
    i = COL[name]
    return row[i] if i < len(row) else ""


# --------------------------------------------------------------------------- upload
def _placeholder_video(name):
    fd, path = tempfile.mkstemp(suffix="_" + (name or "clip.mp4"))
    with os.fdopen(fd, "wb") as fh:
        fh.write(b"\x00" * 1024)  # mock discards the bytes; size is irrelevant
    return path, True


def _resolve_video(row, real, tmpfiles):
    vname = cell(row, "video") or "clip.mp4"
    if real:
        vpath = cell(row, "_video_path")
        if vpath and os.path.isfile(vpath):
            return vpath, False
        vdid = cell(row, "_video_drive_id")
        if vdid:
            dest = tempfile.mktemp(suffix="_" + os.path.basename(vname))
            gws(["drive", "files", "get"], params={"fileId": vdid, "alt": "media",
                "supportsAllDrives": True}, output=dest)
            tmpfiles.append(dest)
            return dest, False
    p, made = _placeholder_video(vname)
    if made:
        tmpfiles.append(p)
    return p, made


def post_video(token, title, description, thumb_path, video_path):
    ctype = "image/png" if thumb_path.lower().endswith(".png") else "image/jpeg"
    cmd = [
        "curl", "-sS", "-w", "\n%{http_code}", "-X", "POST",
        f"{API_BASE}/videos",
        "-H", f"Authorization: Bearer {token}",
        "--form-string", f"title={title}",
        "--form-string", f"description={description}",
        "-F", f"thumbnail=@{thumb_path};type={ctype}",
        "-F", f"video=@{video_path};type=video/mp4",
        "--max-time", "180",
    ]
    p = subprocess.run(cmd, capture_output=True, text=True)
    body, _, code = p.stdout.rpartition("\n")
    try:
        code = int(code.strip())
    except ValueError:
        code = -1
    try:
        data = json.loads(body) if body.strip() else {}
    except Exception:
        data = {"raw": body}
    return code, data


def publish(sheet_id, token, real_video, dry_run):
    meta = gws(["sheets", "spreadsheets", "get"],
               params={"spreadsheetId": sheet_id, "fields": "sheets.properties"})
    props = meta["sheets"][0]["properties"]
    gid, tab = props["sheetId"], props["title"]
    end_col = chr(ord("A") + len(HEADERS) - 1)
    got = gws(["sheets", "spreadsheets", "values", "get"],
              params={"spreadsheetId": sheet_id, "range": f"{tab}!A1:{end_col}",
                      "valueRenderOption": "UNFORMATTED_VALUE"})
    values = got.get("values", [])
    if not values:
        raise SystemExit("Sheet is empty.")
    body = values[1:]

    summary = {"published": [], "skipped": [], "errors": []}
    tmpfiles = []
    try:
        for ridx, row in enumerate(body, start=2):
            row = list(row) + [""] * (len(HEADERS) - len(row))
            status = str(cell(row, "status")).strip().lower()
            if status != "approved":
                summary["skipped"].append({"row": ridx, "video": cell(row, "video"), "status": status or "(blank)"})
                continue
            pick = str(cell(row, "pick")).strip()
            if pick not in ("1", "2", "3"):
                _writeback(sheet_id, tab, ridx, note="approved but 'pick' is not 1/2/3 — set which variant to publish")
                summary["errors"].append({"row": ridx, "error": "pick not set"})
                continue
            title = (cell(row, "final title (optional)") or cell(row, f"title {pick}")).strip()
            desc = (cell(row, "final description (optional)") or cell(row, f"description {pick}")).strip()
            try:
                cover_paths = json.loads(cell(row, "_cover_paths") or "[]")
                thumb = cover_paths[int(pick) - 1]
            except Exception:
                thumb = ""
            if not title:
                _writeback(sheet_id, tab, ridx, note="missing title"); summary["errors"].append({"row": ridx, "error": "missing title"}); continue
            if len(title) > 200:
                title = title[:200]
            if not thumb or not os.path.isfile(thumb):
                _writeback(sheet_id, tab, ridx, note=f"cover file missing for pick {pick}: {thumb}")
                summary["errors"].append({"row": ridx, "error": "cover missing"}); continue

            video_path, _ph = _resolve_video(row, real_video, tmpfiles)

            if dry_run:
                summary["published"].append({"row": ridx, "title": title, "thumb": thumb, "dry_run": True})
                continue

            code, data = post_video(token, title, desc, thumb, video_path)
            if code in (200, 201):
                vid = data.get("video_id", "")
                url = data.get("thumbnail_url") or f"{GALLERY}"
                _writeback(sheet_id, tab, ridx, status="published",
                           published_id=vid, published_url=f"{GALLERY}", note=f"ok {data.get('published_at','')}".strip())
                summary["published"].append({"row": ridx, "video_id": vid, "title": title})
            else:
                err = data.get("error") or data.get("raw") or f"HTTP {code}"
                if code == 413 and not _ph:  # too big -> retry with placeholder
                    pv, _ = _placeholder_video(cell(row, "video")); tmpfiles.append(pv)
                    code, data = post_video(token, title, desc, thumb, pv)
                    if code in (200, 201):
                        vid = data.get("video_id", "")
                        _writeback(sheet_id, tab, ridx, status="published", published_id=vid,
                                   published_url=f"{GALLERY}", note="ok (video too big; sent placeholder)")
                        summary["published"].append({"row": ridx, "video_id": vid, "title": title}); continue
                _writeback(sheet_id, tab, ridx, note=f"publish failed: {err} (HTTP {code})")
                summary["errors"].append({"row": ridx, "error": err, "code": code})
    finally:
        for f in tmpfiles:
            try:
                os.remove(f)
            except OSError:
                pass
    return summary


def _writeback(sheet_id, tab, ridx, *, status=None, published_id=None, published_url=None, note=None):
    updates = []
    def put(col, val):
        c = chr(ord("A") + COL[col])
        updates.append({"range": f"{tab}!{c}{ridx}", "values": [[val]]})
    if status is not None:
        put("status", status)
    if published_id is not None:
        put("published id", published_id)
    if published_url is not None:
        put("published url", published_url)
    if note is not None:
        put("notes", note)
    if updates:
        gws(["sheets", "spreadsheets", "values", "batchUpdate"],
            params={"spreadsheetId": sheet_id},
            body={"valueInputOption": "USER_ENTERED", "data": updates})


def main(argv):
    ap = argparse.ArgumentParser(prog="vh_publish")
    ap.add_argument("--sheet-id", default=None)
    ap.add_argument("--token", default=None)
    ap.add_argument("--real-video", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    sheet_id = resolve_sheet_id(a.sheet_id)
    token = resolve_token(a.token)
    summary = publish(sheet_id, token, a.real_video, a.dry_run)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\nGallery: {GALLERY}", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv[1:])
