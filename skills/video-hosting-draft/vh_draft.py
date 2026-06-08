#!/usr/bin/env python3
"""video-hosting-draft — stage 1 of the human-in-the-loop pipeline.

Two subcommands:

  inspect --src <drive-folder-url|id|local-path> [--work DIR]
      Pull the module materials (videos + designer template package + cover
      rules) into a local work dir and print a JSON *manifest*: every video
      with any brief/transcript text, every template image, and the verbatim
      text of any rules/spec file. Claude reads this to (a) write 3 title +
      3 description variants per video and (b) translate the designers' rules
      into a normalized cover spec.

  run --work DIR --variants variants.json --src <...> [--sheet-id ID] [--sheet-title T]
      Composite 3 covers per video from the templates, upload them to Drive so
      the editor can see them, and create/populate the editor Google Sheet with
      all draft variants + an approval workflow. Writes state.json.

Drive + Sheets go through the `gws` CLI. Cover compositing is vh_covers.py.
No creative text is generated here — Claude supplies it in variants.json.
"""
from __future__ import annotations
import argparse, json, os, re, subprocess, sys, shutil

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import vh_covers  # noqa: E402

CONFIG_DIR = os.path.expanduser("~/.config/video-hosting")
STATE_PATH = os.path.join(CONFIG_DIR, "state.json")
DEFAULT_WORK = os.path.expanduser("~/.cache/video-hosting/work")

VIDEO_EXT = {".mp4", ".mov", ".webm", ".m4v", ".mkv", ".avi"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp"}
TEXT_EXT = {".txt", ".md", ".json", ".yaml", ".yml", ".csv", ".srt", ".vtt"}
RULES_HINT = re.compile(r"(rule|spec|guide|readme|инструк|правил|шаблон|cover|обложк|превью)", re.I)

# Editor sheet columns (1-indexed). A..N are for humans; O..T machine/output.
HEADERS = [
    "status", "video", "pick",
    "title 1", "title 2", "title 3",
    "description 1", "description 2", "description 3",
    "cover 1", "cover 2", "cover 3",
    "final title (optional)", "final description (optional)",
    "published id", "published url", "notes",
    "_video_path", "_video_drive_id", "_cover_paths",
]
COL = {h: i for i, h in enumerate(HEADERS)}  # 0-indexed
MACHINE_COLS = ["_video_path", "_video_drive_id", "_cover_paths"]


# --------------------------------------------------------------------------- gws
def gws(service_args, params=None, body=None, upload=None, output=None):
    cmd = ["gws"] + service_args
    if params is not None:
        cmd += ["--params", json.dumps(params)]
    if body is not None:
        cmd += ["--json", json.dumps(body)]
    if upload is not None:
        cmd += ["--upload", upload]
    if output is not None:
        cmd += ["--output", output]
    cmd += ["--format", "json"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = p.stdout
    # gws may print a "Using keyring backend" banner before the JSON
    i = min([x for x in (out.find("{"), out.find("[")) if x != -1] or [-1])
    payload = None
    if i != -1:
        try:
            payload = json.loads(out[i:])
        except Exception:
            payload = None
    if p.returncode != 0 or (isinstance(payload, dict) and payload.get("error")):
        msg = (payload or {}).get("error") if isinstance(payload, dict) else None
        raise RuntimeError(f"gws {' '.join(service_args)} failed: {msg or p.stderr.strip() or out.strip()}")
    if output is not None:
        return output
    return payload


def drive_folder_id(src):
    m = re.search(r"/folders/([A-Za-z0-9_-]+)", src) or re.search(r"[?&]id=([A-Za-z0-9_-]+)", src)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_-]{20,}", src):
        return src
    return None


# --------------------------------------------------------------------------- inspect
def _drive_walk(folder_id, depth=0, max_depth=4):
    """Yield (file_meta, rel_path) for every non-folder under folder_id."""
    q = f"'{folder_id}' in parents and trashed=false"
    res = gws(["drive", "files", "list"], params={
        "q": q, "fields": "files(id,name,mimeType,size)",
        "pageSize": 200, "supportsAllDrives": True, "includeItemsFromAllDrives": True,
        "corpora": "allDrives",
    })
    for f in (res or {}).get("files", []):
        if f["mimeType"] == "application/vnd.google-apps.folder":
            if depth < max_depth:
                for sub in _drive_walk(f["id"], depth + 1, max_depth):
                    yield (sub[0], f["name"] + "/" + sub[1])
        else:
            yield (f, f["name"])


def _drive_download(file_id, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    gws(["drive", "files", "get"], params={"fileId": file_id, "alt": "media",
                                           "supportsAllDrives": True}, output=dest)
    return dest


def _classify(name):
    ext = os.path.splitext(name)[1].lower()
    if ext in VIDEO_EXT:
        return "video"
    if ext in IMAGE_EXT:
        return "image"
    if ext in TEXT_EXT:
        return "text"
    return "other"


def inspect(src, work):
    if os.path.exists(STATE_PATH) and os.path.isdir(work):
        pass
    os.makedirs(work, exist_ok=True)
    tdir = os.path.join(work, "templates"); os.makedirs(tdir, exist_ok=True)
    rdir = os.path.join(work, "rules"); os.makedirs(rdir, exist_ok=True)

    fid = drive_folder_id(src)
    manifest = {"source": src, "source_type": "drive" if fid else "local",
                "drive_folder_id": fid, "work_dir": work,
                "videos": [], "templates": [], "rules": [], "other": []}

    def handle(name, rel, *, local_path=None, drive_id=None, size=None):
        kind = _classify(name)
        entry = {"name": name, "rel": rel, "drive_id": drive_id,
                 "local_path": local_path, "size": size}
        if kind == "video":
            manifest["videos"].append(entry)
        elif kind == "image":
            dest = os.path.join(tdir, rel)  # preserve sub-path (case/ vs educational/)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if drive_id and not local_path:
                _drive_download(drive_id, dest); local_path = dest
            elif local_path and os.path.abspath(local_path) != os.path.abspath(dest):
                shutil.copy2(local_path, dest); local_path = dest
            try:
                from PIL import Image
                with Image.open(local_path) as im:
                    entry["dimensions"] = list(im.size)
            except Exception:
                pass
            entry["local_path"] = local_path
            manifest["templates"].append(entry)
        elif kind == "text":
            dest = os.path.join(rdir, rel)  # preserve sub-path
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if drive_id and not local_path:
                _drive_download(drive_id, dest); local_path = dest
            elif local_path and os.path.abspath(local_path) != os.path.abspath(dest):
                shutil.copy2(local_path, dest); local_path = dest
            entry["local_path"] = local_path
            try:
                with open(local_path, "r", errors="replace") as fh:
                    entry["content"] = fh.read()[:20000]
            except Exception:
                entry["content"] = None
            entry["is_rules_like"] = bool(RULES_HINT.search(name))
            manifest["rules"].append(entry)
        else:
            manifest["other"].append(entry)

    if fid:
        for meta, rel in _drive_walk(fid):
            handle(meta["name"], rel, drive_id=meta["id"], size=meta.get("size"))
    else:
        root = os.path.abspath(os.path.expanduser(src))
        if not os.path.isdir(root):
            raise SystemExit(f"Not a folder and not a Drive link: {src}")
        for dp, _dn, fns in os.walk(root):
            for fn in fns:
                if fn.startswith("."):
                    continue
                full = os.path.join(dp, fn)
                rel = os.path.relpath(full, root)
                handle(fn, rel, local_path=full, size=os.path.getsize(full))

    return manifest


# --------------------------------------------------------------------------- run
def _template_for(templates, category, want=None):
    """Pick the template image. Priority: explicit `want` path suffix > the
    category's own template.png > first non-example image > first image."""
    def rel(t):
        return (t.get("rel") or t.get("local_path") or "").replace("\\", "/").lower()
    if want:
        w = want.replace("\\", "/").lower()
        for t in templates:
            if rel(t).endswith(w) or os.path.basename(rel(t)) == os.path.basename(w):
                return t["local_path"]
    if category:
        for t in templates:
            r = rel(t)
            if f"/{category.lower()}/" in r and os.path.basename(r) == "template.png":
                return t["local_path"]
        for t in templates:  # any template.png under a matching category dir
            if f"/{category.lower()}/" in rel(t) and "example" not in rel(t):
                return t["local_path"]
    non_example = [t for t in templates if "example" not in rel(t)]
    return (non_example or templates)[0]["local_path"]


def _ensure_covers_folder(manifest):
    """Create/find a Drive folder to hold covers so the editor can preview them."""
    parent = manifest.get("drive_folder_id")
    name = "_covers (video-hosting drafts)"
    q = f"name='{name}' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    if parent:
        q += f" and '{parent}' in parents"
    res = gws(["drive", "files", "list"], params={"q": q, "fields": "files(id,name)",
              "supportsAllDrives": True, "includeItemsFromAllDrives": True, "corpora": "allDrives"})
    files = (res or {}).get("files", [])
    if files:
        return files[0]["id"]
    body = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent:
        body["parents"] = [parent]
    created = gws(["drive", "files", "create"], params={"supportsAllDrives": True}, body=body)
    return created["id"]


def _upload_cover(path, folder_id):
    created = gws(["drive", "files", "create"], params={"supportsAllDrives": True},
                  body={"name": os.path.basename(path), "parents": [folder_id]}, upload=path)
    fid = created["id"]
    try:
        gws(["drive", "permissions", "create"], params={"fileId": fid, "supportsAllDrives": True},
            body={"role": "reader", "type": "anyone"})
    except Exception:
        pass
    return fid


def _image_formula(file_id):
    return f'=IMAGE("https://lh3.googleusercontent.com/d/{file_id}=w400")'


def run(work, variants_path, src, sheet_id, sheet_title):
    manifest = inspect(src, work)  # re-resolve (idempotent; ensures templates present)
    templates = manifest["templates"]
    if not templates:
        raise SystemExit("No template images found in the materials.")
    data = json.loads(open(variants_path).read())
    specs = data.get("cover_specs") or {}
    global_spec = data.get("cover_spec", {})  # legacy single-spec fallback
    videos = data["videos"]
    sheet_title = sheet_title or data.get("sheet_title") or "Video drafts"

    def spec_for(category):
        return specs.get(category, global_spec) if (specs or global_spec) else {}

    # ---- pre-validate every title against the SPEC contract; fail fast ------
    problems = []
    for v in videos:
        cat = v.get("category")
        for i, var in enumerate(v.get("variants", [])[:3], 1):
            ok, why = vh_covers.validate_title(var.get("title", ""), cat)
            if not ok:
                problems.append(f"  {v.get('video_name') or v.get('key')} variant {i}: {why}  -> {var.get('title')!r}")
    if problems:
        raise SystemExit("Title validation failed (regenerate these, do not truncate):\n" + "\n".join(problems))

    coversdir = os.path.join(work, "covers"); os.makedirs(coversdir, exist_ok=True)
    cov_folder = _ensure_covers_folder(manifest)

    rows = []
    for v in videos:
        key = re.sub(r"[^A-Za-z0-9_-]+", "_", str(v.get("key") or v.get("video_name") or "video"))
        cat = v.get("category")
        spec = spec_for(cat)
        vlist = v["variants"][:3]
        while len(vlist) < 3:
            vlist.append(dict(vlist[-1]))  # pad if Claude gave fewer
        cover_formulas, cover_paths = [], []
        for i, var in enumerate(vlist):
            tpl = _template_for(templates, cat, var.get("template"))
            outp = os.path.join(coversdir, f"{key}_v{i+1}.png")
            per = {**spec, **var["cover_spec"]} if var.get("cover_spec") else spec
            vh_covers.render_cover(tpl, outp, var["title"], spec=per, eyebrow=var.get("eyebrow"))
            fid = _upload_cover(outp, cov_folder)
            cover_formulas.append(_image_formula(fid))
            cover_paths.append(outp)
        row = [""] * len(HEADERS)
        row[COL["status"]] = "draft"
        row[COL["video"]] = v.get("video_name") or key
        row[COL["pick"]] = ""
        for i in range(3):
            row[COL[f"title {i+1}"]] = vlist[i]["title"]
            row[COL[f"description {i+1}"]] = vlist[i].get("description", "")
            row[COL[f"cover {i+1}"]] = cover_formulas[i]
        row[COL["_video_path"]] = v.get("video_path") or ""
        row[COL["_video_drive_id"]] = v.get("video_drive_id") or ""
        row[COL["_cover_paths"]] = json.dumps(cover_paths)
        rows.append(row)

    sheet_id, sheet_url, gid = _write_sheet(sheet_id, sheet_title, rows)

    os.makedirs(CONFIG_DIR, exist_ok=True)
    state = {"spreadsheet_id": sheet_id, "spreadsheet_url": sheet_url, "gid": gid,
             "covers_drive_folder_id": cov_folder, "work_dir": work,
             "source": src, "video_count": len(rows)}
    with open(STATE_PATH, "w") as fh:
        json.dump(state, fh, indent=2)
    return state


def _write_sheet(sheet_id, title, rows):
    values = [HEADERS] + rows
    if not sheet_id:
        created = gws(["sheets", "spreadsheets", "create"],
                      body={"properties": {"title": title},
                            "sheets": [{"properties": {"title": "Drafts"}}]})
        sheet_id = created["spreadsheetId"]
        gid = created["sheets"][0]["properties"]["sheetId"]
    else:
        meta = gws(["sheets", "spreadsheets", "get"],
                   params={"spreadsheetId": sheet_id, "fields": "sheets.properties"})
        gid = meta["sheets"][0]["properties"]["sheetId"]
    end_col = chr(ord("A") + len(HEADERS) - 1)
    gws(["sheets", "spreadsheets", "values", "update"],
        params={"spreadsheetId": sheet_id, "range": f"A1:{end_col}{len(values)}",
                "valueInputOption": "USER_ENTERED"},
        body={"values": values})
    _format_sheet(sheet_id, gid, len(rows))
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit#gid={gid}"
    return sheet_id, url, gid


def _format_sheet(sheet_id, gid, nrows):
    reqs = []
    # header bold + freeze
    reqs.append({"repeatCell": {"range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1},
        "cell": {"userEnteredFormat": {"textFormat": {"bold": True},
                 "backgroundColor": {"red": 0.15, "green": 0.17, "blue": 0.25},
                 "horizontalAlignment": "CENTER"}}, "fields": "userEnteredFormat"}})
    reqs.append({"updateSheetProperties": {"properties": {"sheetId": gid,
        "gridProperties": {"frozenRowCount": 1, "frozenColumnCount": 2}}, "fields": "gridProperties.frozenRowCount,gridProperties.frozenColumnCount"}})
    # taller data rows so IMAGE() covers are visible
    if nrows:
        reqs.append({"updateDimensionProperties": {"range": {"sheetId": gid, "dimension": "ROWS",
            "startIndex": 1, "endIndex": 1 + nrows}, "properties": {"pixelSize": 130}, "fields": "pixelSize"}})
    # wider cover columns
    for h in ("cover 1", "cover 2", "cover 3"):
        c = COL[h]
        reqs.append({"updateDimensionProperties": {"range": {"sheetId": gid, "dimension": "COLUMNS",
            "startIndex": c, "endIndex": c + 1}, "properties": {"pixelSize": 230}, "fields": "pixelSize"}})
    # wrap text on the textual columns
    for h in ("title 1", "title 2", "title 3", "description 1", "description 2", "description 3",
              "final title (optional)", "final description (optional)", "notes"):
        c = COL[h]
        reqs.append({"repeatCell": {"range": {"sheetId": gid, "startRowIndex": 1, "endRowIndex": 1 + max(nrows, 1),
            "startColumnIndex": c, "endColumnIndex": c + 1},
            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
            "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment"}})
    # dropdown validations
    def dropdown(col, options):
        return {"setDataValidation": {"range": {"sheetId": gid, "startRowIndex": 1,
            "endRowIndex": 1 + max(nrows, 1), "startColumnIndex": col, "endColumnIndex": col + 1},
            "rule": {"condition": {"type": "ONE_OF_LIST",
                "values": [{"userEnteredValue": o} for o in options]}, "strict": False, "showCustomUi": True}}}
    reqs.append(dropdown(COL["status"], ["draft", "approved", "published"]))
    reqs.append(dropdown(COL["pick"], ["1", "2", "3"]))
    # hide machine columns
    for h in MACHINE_COLS:
        c = COL[h]
        reqs.append({"updateDimensionProperties": {"range": {"sheetId": gid, "dimension": "COLUMNS",
            "startIndex": c, "endIndex": c + 1}, "properties": {"hiddenByUser": True}, "fields": "hiddenByUser"}})
    try:
        gws(["sheets", "spreadsheets", "batchUpdate"], params={"spreadsheetId": sheet_id},
            body={"requests": reqs})
    except Exception as e:
        sys.stderr.write(f"[warn] formatting skipped: {e}\n")


# --------------------------------------------------------------------------- cli
def main(argv):
    ap = argparse.ArgumentParser(prog="vh_draft")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pi = sub.add_parser("inspect")
    pi.add_argument("--src", required=True)
    pi.add_argument("--work", default=DEFAULT_WORK)
    pr = sub.add_parser("run")
    pr.add_argument("--src", required=True)
    pr.add_argument("--work", default=DEFAULT_WORK)
    pr.add_argument("--variants", required=True)
    pr.add_argument("--sheet-id", default=None)
    pr.add_argument("--sheet-title", default=None)
    a = ap.parse_args(argv)
    if a.cmd == "inspect":
        print(json.dumps(inspect(a.src, a.work), ensure_ascii=False, indent=2))
    elif a.cmd == "run":
        state = run(a.work, a.variants, a.src, a.sheet_id, a.sheet_title)
        print(json.dumps(state, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main(sys.argv[1:])
