"""Film archive: rolls of camera-scanned film. FastAPI + Jinja; each roll is a folder on Case with a roll.json.

Upload a roll's raw scans; a background worker straightens, crops and inverts each frame (develop.py)
and writes a 16-bit TIFF + JPEG beside the raw files.
"""
import datetime
import json
import os
import queue
import re
import shutil
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageDraw

FILM_ROOT = Path(os.environ.get("FILM_ROOT", "/film"))
RAW_EXT = {".nef", ".nrw", ".cr2", ".cr3", ".arw", ".dng", ".raf", ".orf", ".rw2"}
FILMS = {"color": "Colour negative", "bw": "B&W negative", "slide": "Slide"}
META = ("stock", "film", "iso", "push", "camera", "lens", "shot", "developed", "lab", "notes")
OUT_DIRS = ("tif", "jpg", "thumbs")

lock = threading.Lock()  # ponytail: one lock for every roll.json; fine for one person and one worker
jobs: "queue.Queue[tuple[int, str]]" = queue.Queue()
tpl = Jinja2Templates(directory=Path(__file__).parent / "templates")


# ---- rolls on disk ----

def all_rolls():
    """Every roll, newest first. A folder holds roll.json, plus roll-NNN.json for each roll split off it.
    ponytail: reads every roll file per request; fine to ~1000 rolls."""
    rolls = []
    for p in FILM_ROOT.glob("*/*/roll*.json"):
        r = json.loads(p.read_text())
        r["dir"], r["file"] = p.parent, p
        rolls.append(r)
    return sorted(rolls, key=lambda r: r["id"], reverse=True)


def get_roll(rid):
    for r in all_rolls():
        if r["id"] == rid:
            return r
    raise HTTPException(404, "no such roll")


def write_roll(r):
    """Atomic: a crash mid-write never leaves a half roll file."""
    f = r.get("file") or r["dir"] / "roll.json"
    data = {k: v for k, v in r.items() if k not in ("dir", "file")}
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, f)


def owner(rid, stem):
    """The roll holding a frame. Usually `rid`, but a split may have moved the frame to a roll beside it
    while it waited in the worker queue."""
    r = get_roll(rid)
    if stem not in r["frames"]:
        for o in all_rolls():
            if o["dir"] == r["dir"] and stem in o["frames"]:
                return o
    return r


def set_frame(rid, stem, **fields):
    with lock:
        r = owner(rid, stem)
        r["frames"].setdefault(stem, {}).update(fields)
        write_roll(r)


def contact_path(r):
    return r["dir"] / ("contact.jpg" if r["file"].name == "roll.json" else f"contact-{r['id']:03d}.jpg")


def queue_frame(rid, stem):
    set_frame(rid, stem, status="queued", msg="")
    jobs.put((rid, stem))


def safe_name(s):
    return re.sub(r"[^\w .+-]", "", s).strip() or "Unknown"


# ---- worker ----

def process(rid, stem):
    import develop  # heavy imports (rawpy/numpy) stay out of the request path's startup

    with lock:
        r = owner(rid, stem)
        f = r["frames"][stem]
        film, rot, nocrop = r.get("film", "color"), f.get("rot", 0), f.get("nocrop", False)
    d = r["dir"]
    set_frame(rid, stem, status="processing")
    for sub in OUT_DIRS:
        (d / sub).mkdir(exist_ok=True)
    if f.get("positive"):  # a finished positive from before this app (backfill): only needs a thumbnail
        develop.thumbnail(d / f["positive"], d / "thumbs" / f"{stem}.jpg")
        set_frame(rid, stem, status="done", msg="")
    else:
        pos, info = develop.develop(d / f["raw"], film=film, rot=rot, nocrop=nocrop)
        tif = None if f.get("jpg_only") else d / "tif" / f"{stem}.tif"
        develop.save(pos, tif, d / "jpg" / f"{stem}.jpg", d / "thumbs" / f"{stem}.jpg")
        flagged = not info["found"] and not nocrop
        set_frame(rid, stem, status="flagged" if flagged else "done", angle=info["angle"], base=info["base"],
                  base_rgb=info["base_rgb"],
                  msg="frame edges not found: check the crop" if flagged else "")
    finish_archived(rid, stem)


def finish_archived(rid, stem):
    """An archived roll whose last frame just finished (backfill) gets its contact sheet."""
    r = owner(rid, stem)
    if r["status"] == "archived" and not any(f.get("status") in ("queued", "processing") for f in r["frames"].values()):
        contact_sheet(r)


def worker():
    while True:
        rid, stem = jobs.get()
        try:
            process(rid, stem)
        except Exception as e:  # a bad file must not stop the worker
            try:
                set_frame(rid, stem, status="error", msg=f"{type(e).__name__}: {e}"[:300])
            except Exception:
                pass


@asynccontextmanager
async def lifespan(app):
    threading.Thread(target=worker, daemon=True).start()
    # Frames left queued by a restart get picked up again. One that was mid-processing may be what killed
    # the app (out of memory), so it waits for a manual reprocess instead of crash-looping the pod.
    for r in all_rolls():
        for stem, f in r["frames"].items():
            if f.get("status") == "processing":
                set_frame(r["id"], stem, status="error", msg="interrupted by a restart: reprocess to retry")
            elif f.get("status") == "queued":
                jobs.put((r["id"], stem))
    yield


app = FastAPI(lifespan=lifespan)


# ---- pages ----

@app.get("/", response_class=HTMLResponse)
def index(request: Request, q: str = "", status: str = ""):
    rolls = all_rolls()
    if q:
        ql = q.lower()
        rolls = [r for r in rolls if ql in " ".join(str(r.get(k, "")) for k in META).lower()]
    if status:
        rolls = [r for r in rolls if r["status"] == status]
    return tpl.TemplateResponse(request, "index.html", {
        "rolls": rolls, "q": q, "status": status, "films": FILMS, "today": datetime.date.today().isoformat()})


@app.post("/roll")
def new_roll(stock: str = Form(...), film: str = Form("color"), shot: str = Form("")):
    if film not in FILMS:
        raise HTTPException(400, "bad film type")
    with lock:
        rid = max((r["id"] for r in all_rolls()), default=0) + 1
        date = shot or datetime.date.today().isoformat()
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise HTTPException(400, "bad date")
        d = FILM_ROOT / date[:4] / f"{date} {safe_name(stock)} #{rid:03d}"
        (d / "raw").mkdir(parents=True)
        write_roll({"dir": d, "id": rid, "stock": stock.strip(), "film": film, "shot": date, "status": "open",
                    "created": datetime.datetime.now().isoformat(timespec="seconds"), "frames": {}})
    return RedirectResponse(f"/roll/{rid}", 303)


@app.get("/roll/{rid}", response_class=HTMLResponse)
def roll_page(request: Request, rid: int):
    return tpl.TemplateResponse(request, "roll.html", {"r": get_roll(rid), "films": FILMS})


@app.get("/roll/{rid}/grid", response_class=HTMLResponse)
def roll_grid(request: Request, rid: int):
    return tpl.TemplateResponse(request, "grid.html", {"r": get_roll(rid)})


@app.post("/roll/{rid}")
def edit_roll(rid: int, stock: str = Form(""), film: str = Form("color"), iso: str = Form(""),
              push: str = Form(""), camera: str = Form(""), lens: str = Form(""), shot: str = Form(""),
              developed: str = Form(""), lab: str = Form(""), notes: str = Form("")):
    if film not in FILMS:
        raise HTTPException(400, "bad film type")
    with lock:
        r = get_roll(rid)
        redo = film != r.get("film")
        # The folder keeps its original name; roll.json is what the app reads.
        r.update(stock=stock.strip(), film=film, iso=iso.strip(), push=push.strip(), camera=camera.strip(),
                 lens=lens.strip(), shot=shot, developed=developed, lab=lab.strip(), notes=notes.strip())
        write_roll(r)
    if redo:  # a different film type means every frame develops differently (finished positives stay)
        for stem, f in r["frames"].items():
            if f.get("raw") and not f.get("positive"):
                queue_frame(rid, stem)
    return RedirectResponse(f"/roll/{rid}", 303)


@app.post("/roll/{rid}/upload")
def upload(rid: int, file: UploadFile):
    name = Path(file.filename or "").name
    stem, ext = os.path.splitext(name)
    if ext.lower() not in RAW_EXT or not re.fullmatch(r"[\w.-]+", stem):
        raise HTTPException(400, f"not a raw scan: {name}")
    r = get_roll(rid)
    if r["status"] == "archived":
        raise HTTPException(409, "roll is archived; reopen it first")
    tmp = r["dir"] / "raw" / f".{name}.part"
    with open(tmp, "wb") as out:
        shutil.copyfileobj(file.file, out, 1 << 20)
    os.replace(tmp, r["dir"] / "raw" / name)
    set_frame(rid, stem, raw=f"raw/{name}")
    queue_frame(rid, stem)
    return {"ok": True, "frame": stem}


@app.post("/roll/{rid}/frame/{stem}/{action}")
def frame_action(rid: int, stem: str, action: str):
    with lock:
        r = get_roll(rid)
        if r["status"] == "archived":
            raise HTTPException(409, "roll is archived; reopen it first")
        f = r["frames"].get(stem)
        if f is None:
            raise HTTPException(404, "no such frame")
        if action == "reprocess" and f.get("positive"):
            pass  # a finished positive (backfill) only needs its thumbnail redone
        elif f.get("positive") or not f.get("raw"):
            raise HTTPException(409, "this frame has no raw scan to develop")
        f.pop("jpg_only", None)  # a redo writes the TIFF too
        if action == "rotate":
            f["rot"] = (f.get("rot", 0) + 1) % 4
        elif action == "nocrop":
            f["nocrop"] = not f.get("nocrop", False)
        elif action != "reprocess":
            raise HTTPException(400, "unknown action")
        write_roll(r)
    queue_frame(rid, stem)
    return RedirectResponse(f"/roll/{rid}#{stem}", 303)


@app.get("/roll/{rid}/split", response_class=HTMLResponse)
def split_page(request: Request, rid: int):
    import split

    r = get_roll(rid)
    # an empty time is re-checked for scanner files: their time is in the name, so that costs nothing
    todo = [s for s, f in r["frames"].items() if "taken" not in f or (not f["taken"] and split.SCANNER.search(s))]
    if todo:  # read capture times once (outside the lock: a big roll takes a few seconds over NFS)
        times = {s: split.capture_time(r["dir"] / (r["frames"][s].get("raw") or r["frames"][s]["positive"])) for s in todo}
        with lock:
            r = get_roll(rid)
            for s, t in times.items():
                if s in r["frames"]:
                    r["frames"][s]["taken"] = t
            write_roll(r)
    stems, breaks, gaps = split.suggest(r["frames"])
    sizes, n = [], 0
    for s in stems:
        if s in breaks:
            sizes.append(n)
            n = 0
        n += 1
    sizes.append(n)
    return tpl.TemplateResponse(request, "split.html", {"r": r, "stems": stems, "breaks": breaks, "gaps": gaps,
                                                        "sizes": sizes, "untimed": sum(not r["frames"][s].get("taken") for s in stems)})


@app.post("/roll/{rid}/split")
def do_split(rid: int, starts: list[str] = Form(default=[])):
    """Each ticked frame starts a new roll. The first group stays in this roll; each later one becomes a new
    roll in the same folder (roll-NNN.json) with this roll's details. Files don't move."""
    import split

    with lock:
        r = get_roll(rid)
        stems, _, _ = split.suggest(r["frames"])
        if not set(starts) <= set(stems):
            raise HTTPException(400, "unknown frame")
        groups = [[]]
        for s in stems:
            if s in starts and groups[-1]:
                groups.append([])
            groups[-1].append(s)
        next_id = max(o["id"] for o in all_rolls()) + 1
        made = []
        for g in groups[1:]:
            nr = {k: v for k, v in r.items() if k not in ("dir", "file", "id", "frames")}
            nr.update(dir=r["dir"], file=r["dir"] / f"roll-{next_id:03d}.json", id=next_id, split_from=r["id"],
                      frames={s: r["frames"][s] for s in g})
            write_roll(nr)  # new rolls first: a crash midway leaves frames in two rolls, never in none
            made.append(nr)
            next_id += 1
        for nr in made:
            for s in nr["frames"]:
                del r["frames"][s]
        write_roll(r)
    if r["status"] == "archived":
        for x in [r] + made:
            contact_sheet(x)
    return RedirectResponse(f"/roll/{rid}", 303)


@app.post("/roll/{rid}/archive")
def archive(rid: int):
    r = get_roll(rid)
    contact_sheet(r)
    with lock:
        r = get_roll(rid)
        r["status"] = "archived"
        r["archived"] = datetime.datetime.now().isoformat(timespec="seconds")
        write_roll(r)
    return RedirectResponse(f"/roll/{rid}", 303)


@app.post("/roll/{rid}/reopen")
def reopen(rid: int):
    with lock:
        r = get_roll(rid)
        r["status"] = "open"
        write_roll(r)
    return RedirectResponse(f"/roll/{rid}", 303)


def contact_sheet(r, cols=6, cell=320, pad=8):
    thumbs = [(s, r["dir"] / "thumbs" / f"{s}.jpg") for s in sorted(r["frames"])]
    thumbs = [(s, p) for s, p in thumbs if p.exists()]
    rows = max(1, -(-len(thumbs) // cols))
    head = 40
    sheet = Image.new("RGB", (cols * cell + pad, head + rows * (cell * 2 // 3 + 24) + pad), "black")
    d = ImageDraw.Draw(sheet)
    d.text((pad, 12), f"#{r['id']:03d}  {r.get('stock', '')}  {r.get('shot', '')}  {r.get('camera', '')}", fill="white")
    for i, (stem, p) in enumerate(thumbs):
        im = Image.open(p)
        im.thumbnail((cell - pad, cell * 2 // 3 - pad))
        x, y = pad + (i % cols) * cell, head + (i // cols) * (cell * 2 // 3 + 24)
        sheet.paste(im, (x, y))
        d.text((x, y + cell * 2 // 3 - 4), stem, fill="#bbb")
    sheet.save(contact_path(r), quality=90)


@app.get("/img/{rid}/{kind}/{name}")
def image(rid: int, kind: str, name: str):
    if kind not in OUT_DIRS + ("contact", "positive") or not re.fullmatch(r"[\w.-]+", name):
        raise HTTPException(404)
    r = get_roll(rid)
    d = r["dir"]
    if kind == "positive":  # name is the frame; its file comes from roll.json and must sit inside the roll
        rel = r["frames"].get(name, {}).get("positive")
        p = (d / rel).resolve() if rel else d / "-"
        if d.resolve() not in p.parents:
            raise HTTPException(404)
    else:
        p = contact_path(r) if kind == "contact" else d / kind / name
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)
