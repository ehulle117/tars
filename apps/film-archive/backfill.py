"""Backfill: turn the film folders from before this app into archived rolls, in place.

Each date folder YYYY/YYYY-MM-DD with no roll.json becomes one roll (stock "Unknown"). Nothing is moved,
renamed or changed: the app only adds roll.json, thumbs/, and for a raw scan with no finished positive
a JPEG in jpg/. The app's worker does the slow part once the pod restarts (it picks up queued frames).

    python backfill.py                                   dry run: what each folder would become
    python backfill.py --write [--skip 2026-07-23 ...]   write the roll.json files, then restart the pod:
        kubectl -n apps rollout restart deploy/film-archive
--skip leaves out folders that aren't film (e.g. digital test shots filed under film/).
"""
import datetime
import re
import sys

from main import FILM_ROOT, all_rolls, write_roll

RAW = {".nef"}  # what develop.py can read
UNREADABLE_RAW = {".nefx"}  # NX Studio pixel-shift merges: rawpy can't open them
IMAGES = {".jpg", ".jpeg", ".tif", ".tiff"}


def key(stem):
    return re.sub(r"[^\w.-]", "_", stem)


def base_key(stem):
    """DSC_7195-positive-2 -> DSC_7195: how an edit names the raw scan it came from."""
    return key(re.sub(r"(-positive)?(-\d+)?$", "", stem, flags=re.I))


def plan(d):
    """(frames, skipped) for one date folder. Which images are finished positives:
    anything in exports/, *-positive*, NX Studio *_merged*.jpg, and every image in a folder with no raw
    scans (scanner TIFFs, lab JPEGs). A plain JPEG beside raw scans is the camera's own JPEG of the
    negative, and a *_merged.TIF is an unedited negative: neither is a positive."""
    top = [p for p in d.iterdir() if p.is_file()]
    exports = [p for p in (d / "exports").iterdir() if p.is_file()] if (d / "exports").is_dir() else []
    raws = {key(p.stem): p for p in top if p.suffix.lower() in RAW | UNREADABLE_RAW}
    rel = lambda p: str(p.relative_to(d))  # noqa: E731
    positives, negatives, skipped = {}, {}, []
    for p in top + exports:
        ext, name = p.suffix.lower(), p.stem.lower()
        if ext not in IMAGES:
            continue
        if "_merged" in name and ext in (".tif", ".tiff"):
            negatives[key(p.stem)] = p
        elif p.parent.name == "exports" or "-positive" in name or "_merged" in name or not raws:
            # Edits of one raw scan share its frame; any other image is a frame of its own
            # ("lonely walk-2.jpg" is a different picture from "lonely walk.jpg").
            b = base_key(p.stem)
            positives.setdefault(b if b in raws else key(p.stem), []).append(p)
        else:
            skipped.append(rel(p))
    frames = {}
    for k, ps in positives.items():
        ps = sorted(ps, key=lambda p: p.stat().st_mtime, reverse=True)
        f = {"positive": rel(ps[0]), "status": "queued"}  # the latest edit is shown
        if len(ps) > 1:
            f["other_edits"] = [rel(p) for p in ps[1:]]
        if k in raws:
            f["raw"] = rel(raws[k])
        frames[k] = f
    for k, p in raws.items():
        if k in frames:
            continue
        if p.suffix.lower() in RAW:
            frames[k] = {"raw": rel(p), "status": "queued", "jpg_only": True}
        else:
            frames[k] = {"raw": rel(p), "status": "unsupported", "msg": "pixel-shift .NEFX: can't be developed here"}
    for k, p in negatives.items():
        frames.setdefault(k, {"raw": rel(p), "status": "unsupported", "msg": "merged TIFF negative: can't be developed here"})
    return frames, skipped


def main(write, skip=()):
    folders = sorted(d for d in FILM_ROOT.glob("*/*") if d.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d.name)
                     and not (d / "roll.json").exists() and d.name not in skip)
    next_id = max((r["id"] for r in all_rolls()), default=0) + 1
    now = datetime.datetime.now().isoformat(timespec="seconds")
    totals = dict(frames=0, positives=0, develop=0, unsupported=0, skipped=0)
    for d in folders:
        frames, skipped = plan(d)
        n_pos = sum("positive" in f for f in frames.values())
        n_dev = sum(f.get("jpg_only", False) for f in frames.values())
        n_bad = sum(f["status"] == "unsupported" for f in frames.values())
        for k, v in dict(frames=len(frames), positives=n_pos, develop=n_dev, unsupported=n_bad, skipped=len(skipped)).items():
            totals[k] += v
        print(f"{d.relative_to(FILM_ROOT)}: {len(frames)} frames = {n_pos} finished, {n_dev} to develop, "
              f"{n_bad} unsupported; {len(skipped)} camera JPEGs of negatives ignored"
              + (f" -> roll #{next_id:03d}" if write and frames else ""))
        if not frames or not write:
            continue
        write_roll({"dir": d, "id": next_id, "stock": "Unknown", "film": "color", "shot": d.name, "status": "archived",
                    "created": now, "archived": now, "notes": f"Backfilled from {d.relative_to(FILM_ROOT)}.",
                    "frames": frames})
        next_id += 1
    print("total:", totals, "" if write else "(dry run: nothing written; add --write)")


if __name__ == "__main__":
    args = sys.argv[1:]
    skip = args[args.index("--skip") + 1:] if "--skip" in args else []
    main("--write" in args, skip)
