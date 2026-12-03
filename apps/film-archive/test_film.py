import json
import math
import os
import time

import numpy as np
import tifffile
import pytest
from PIL import Image, ImageDraw

import crop
import develop


def fake_scan(deg=0.6, W=1500, H=1000, fw=1400, fh=920):
    """Same scene as FilmBorderCrop.lrplugin/selftest.swift: pale film border with sprocket holes and a dark
    holder edge, a tilted picture whose lower part is a flat pinkish field close to the border colour."""
    im = Image.new("RGB", (W, H), (250, 181, 158))
    d = ImageDraw.Draw(im)
    d.rectangle([0, H - 12, W, H], fill=(26, 26, 26))  # holder
    for x in range(40, W, 180):
        d.rectangle([x, 0, x + 59, 5], fill="white")
        d.rectangle([x, H - 20, x + 59, H - 15], fill="white")
    t = -math.radians(deg)  # drawn counter-clockwise on screen

    def poly(x0, y0, x1, y1, fill):  # rectangle in picture coords (centre origin, y down), rotated
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        d.polygon([(W / 2 + x * math.cos(t) - y * math.sin(t), H / 2 + x * math.sin(t) + y * math.cos(t))
                   for x, y in pts], fill=fill)

    poly(-fw / 2, -fh / 2, fw / 2, fh / 2, (230, 115, 51))
    poly(-fw / 2, fh / 2 - fh * 0.3, fw / 2, fh / 2, (242, 148, 122))
    for i in range(40):  # texture with edges of its own
        x, y = -fw / 2 + 60 + i * 32, (i % 5) * 60
        poly(x, -(y + 140), x + 25, -y, (int((0.6 + (i % 5) * 0.05) * 255), 77, 38))
    return np.asarray(im), t, (W, H, fw, fh)


def test_detect_finds_tilted_frame():
    img, t, (W, H, fw, fh) = fake_scan()
    f = crop.detect(img, margin=0)
    assert abs(math.degrees(f["angle"] - t)) < 0.15
    assert abs(f["cx"] - W / 2) < 6 and abs(f["cy"] - H / 2) < 6
    assert abs(f["w"] - fw) < 8 and abs(f["h"] - fh) < 8
    assert f["base_mask"].sum() > 1000


def test_detect_gives_up_on_a_plain_photo():
    rng = np.random.default_rng(0)
    with pytest.raises(crop.NoFrame):
        crop.detect(rng.integers(0, 255, (400, 600, 3), dtype=np.uint8))


def test_invert_keeps_greys_neutral():
    # A grey ramp shot on a negative whose three dye layers have different contrast, under an orange base.
    base = np.array([0.18, 0.04, 0.012], np.float32)
    L = np.tile(np.geomspace(0.01, 1, 600, dtype=np.float32), (400, 1))[..., None]
    gammas = np.array([0.6, 0.65, 0.7], np.float32)
    neg = base * (L / 0.01) ** -gammas
    y = develop.invert(neg.copy(), base, "color")
    mid = y[200, 60:540]
    assert np.abs(mid - mid.mean(-1, keepdims=True)).max() < 0.02  # neutral
    assert (np.diff(mid[:, 1]) >= -1e-6).all()  # brighter scene -> brighter positive


@pytest.fixture
def client(tmp_path, monkeypatch):
    import main
    from fastapi.testclient import TestClient
    monkeypatch.setattr(main, "FILM_ROOT", tmp_path)
    with TestClient(main.app) as c:
        yield c, tmp_path


def test_roll_upload_and_bad_files(client):
    c, root = client
    r = c.post("/roll", data={"stock": "Portra 400", "film": "color", "shot": "2026-12-02"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/roll/1"
    d = root / "2026" / "2026-12-02 Portra 400 #001"
    assert json.loads((d / "roll.json").read_text())["stock"] == "Portra 400"

    assert c.post("/roll/1/upload", files={"file": ("notes.txt", b"x")}).status_code == 400
    assert c.post("/roll/1/upload", files={"file": ("../../etc/x.NEF", b"x")}).status_code == 200  # name stripped
    assert (d / "raw" / "x.NEF").exists() and not (root / "etc").exists()

    # A corrupt raw file ends up as an error on its frame; the worker keeps going.
    for _ in range(100):
        f = json.loads((d / "roll.json").read_text())["frames"]["x"]
        if f["status"] == "error":
            break
        time.sleep(0.1)
    assert f["status"] == "error"
    assert c.get("/roll/1").status_code == 200 and "x" in c.get("/roll/1/grid").text
    assert c.get("/img/1/jpg/..%2Froll.json").status_code == 404


def test_backfill_classifies_old_folders(tmp_path, monkeypatch):
    import backfill
    d = tmp_path / "2026" / "2026-04-18"
    (d / "exports").mkdir(parents=True)
    for n in ["DSC_1.NEF", "DSC_1.JPG", "DSC_1-2.JPG", "exports/DSC_1.jpg", "DSC_2.NEF", "DSC_3.NEF",
              "DSC_3-positive.tif", "DSC_3-positive-2.tif", "X_merged.NEFX", "X_merged.jpg", "Y_merged.TIF", "notes.DAT"]:
        (d / n).write_bytes(b"")
    os.utime(d / "DSC_3-positive.tif", (1, 1))  # the -2 edit is newer
    frames, skipped = backfill.plan(d)
    assert frames["DSC_1"] == {"positive": "exports/DSC_1.jpg", "raw": "DSC_1.NEF", "status": "queued"}
    assert frames["DSC_2"] == {"raw": "DSC_2.NEF", "status": "queued", "jpg_only": True}
    assert frames["DSC_3"]["positive"] == "DSC_3-positive-2.tif"
    assert frames["DSC_3"]["other_edits"] == ["DSC_3-positive.tif"]
    assert frames["X_merged"]["positive"] == "X_merged.jpg"
    assert frames["Y_merged"]["status"] == "unsupported"
    assert sorted(skipped) == ["DSC_1-2.JPG", "DSC_1.JPG"]  # camera JPEGs of the negative

    scans = tmp_path / "2025" / "2025-11-08"
    scans.mkdir(parents=True)
    (scans / "img1.tif").write_bytes(b"")
    (scans / "cam half wink.jpg").write_bytes(b"")
    (scans / "cam half wink-2.jpg").write_bytes(b"")  # a different picture, not a copy
    frames, _ = backfill.plan(scans)
    assert frames == {"img1": {"positive": "img1.tif", "status": "queued"},
                      "cam_half_wink": {"positive": "cam half wink.jpg", "status": "queued"},
                      "cam_half_wink-2": {"positive": "cam half wink-2.jpg", "status": "queued"}}

    monkeypatch.setattr(backfill, "FILM_ROOT", tmp_path)
    import main
    monkeypatch.setattr(main, "FILM_ROOT", tmp_path)
    backfill.main(write=False)
    assert not (d / "roll.json").exists()
    backfill.main(write=True)
    assert json.loads((scans / "roll.json").read_text())["id"] == 1  # oldest folder first
    assert json.loads((d / "roll.json").read_text())["status"] == "archived"


def test_split_suggests_lab_rolls_and_scanning_pauses():
    import split
    lab = {f"0005073{r}{f:04d}": {} for r in (6, 7) for f in range(1, 4)}
    stems, breaks, _ = split.suggest(lab)
    assert breaks == {"000507370001"}

    # Real scan times from the rolls hand-split in Lightroom (2026-09-08): 7 rolls, 253 frames.
    rolls = {"Sam 1": ("17:26:34", 29, "17:29:11"), "Sam 2": ("17:31:25", 35, "17:34:58"),
             "Ethan 1": ("17:37:02", 35, "17:41:02"), "Ethan 2": ("17:43:27", 40, "17:45:34"),
             "Ethan 3": ("17:47:18", 39, "17:49:30"), "Ethan 4": ("17:50:58", 39, "17:52:45"),
             "Ethan 5": ("17:54:22", 36, "17:56:20")}
    import datetime
    frames, firsts, n = {}, set(), 0
    for name, (start, count, end) in rolls.items():
        t0 = datetime.datetime.fromisoformat(f"2026-09-08T{start}")
        step = (datetime.datetime.fromisoformat(f"2026-09-08T{end}") - t0) / (count - 1)
        for i in range(count):
            stem = f"DSC_{n:04d}"
            frames[stem] = {"taken": (t0 + step * i).isoformat()}
            if i == 0 and name != "Sam 1":
                firsts.add(stem)
            n += 1
    frames["DSC_9999"] = {"taken": ""}  # no scan time: never causes a break
    _, breaks, gaps = split.suggest(frames)
    assert breaks == firsts
    assert split.capture_time(type("P", (), {"name": "img20251108_15512585.tif"})()) == "2025-11-08T15:51:25.85"
    assert split.capture_time(type("P", (), {"name": "img20200130-15441471.tif"})()) == "2020-01-30T15:44:14.71"


def _scan(rolls, every, strip_pause=None, roll_pause=120, bases=None):
    """Frames scanned roll after roll: `every` s apart, a pause between strips of 6 and between rolls."""
    import datetime
    t, frames, firsts, n = datetime.datetime(2026, 1, 1), {}, set(), 0
    for r, count in enumerate(rolls):
        for i in range(count):
            if i == 0 and r:
                t += datetime.timedelta(seconds=roll_pause)
                firsts.add(f"F{n:04d}")
            elif i and strip_pause and i % 6 == 0:
                t += datetime.timedelta(seconds=strip_pause)
            else:
                t += datetime.timedelta(seconds=every)
            frames[f"F{n:04d}"] = {"taken": t.isoformat(), **({"base_rgb": bases[r]} if bases else {})}
            n += 1
    return frames, firsts


def test_split_flatbed_strips_stay_together():
    import split
    # A flatbed: ~35 s a frame, ~4-7 min between strips of 6, ~13 min between rolls.
    frames, firsts = _scan([36, 36, 36, 36], every=35, strip_pause=300, roll_pause=800)
    assert split.suggest(frames)[1] == firsts


def test_split_film_stock_change_without_a_pause():
    import split
    orange, clear = [0.10, 0.086, 0.043], [0.14, 0.21, 0.18]
    frames, firsts = _scan([36, 36], every=4, roll_pause=4, bases=[orange, clear])
    assert split.suggest(frames)[1] == firsts


def test_split_makes_rolls_and_queued_frames_follow(client):
    c, root = client
    import main
    c.post("/roll", data={"stock": "HP5", "film": "bw", "shot": "2026-09-08"})
    r = main.get_roll(1)
    frames, firsts = _scan([36, 36], every=4)
    r["frames"] = {s: {**f, "raw": f"raw/{s}.NEF", "status": "done"} for s, f in frames.items()}
    main.write_roll(r)
    page = c.get("/roll/1/split").text
    assert 'value="F0036" checked' in page and "2 rolls" in page and firsts == {"F0036"}
    assert c.post("/roll/1/split", data={"starts": ["F0036"]}, follow_redirects=False).status_code == 303
    a, b = main.get_roll(1), main.get_roll(2)
    assert len(a["frames"]) == 36 and sorted(b["frames"])[0] == "F0036" and len(b["frames"]) == 36
    assert b["stock"] == "HP5" and b["split_from"] == 1 and b["file"].name == "roll-002.json"
    main.set_frame(1, "F0071", status="flagged")  # a job queued before the split lands in the new roll
    assert main.get_roll(2)["frames"]["F0071"]["status"] == "flagged" and "F0071" not in main.get_roll(1)["frames"]
    assert c.post("/roll/1/split", data={"starts": ["nope"]}).status_code == 400


def test_thumbnail_of_16bit_scan_tiffs(tmp_path):
    a = np.zeros((3000, 2000, 3), np.uint16)
    a[:, :1000] = 65535  # left half white
    for name, kw in (("flat.tif", {}), ("packed.tif", {"compression": "zlib", "planarconfig": "separate"})):
        tifffile.imwrite(tmp_path / name, np.moveaxis(a, -1, 0) if kw else a, **kw)
        develop.thumbnail(tmp_path / name, tmp_path / "t.jpg")
        im = np.asarray(Image.open(tmp_path / "t.jpg"))
        assert max(im.shape[:2]) == 480 and im[:, :100].min() > 240 and im[:, -100:].max() < 15


def test_reprocess_a_backfilled_positive(client, monkeypatch):
    import backfill
    c, root = client
    d = root / "2025" / "2025-08-30"
    d.mkdir(parents=True)
    Image.new("RGB", (60, 40), "white").save(d / "img1.jpg")
    monkeypatch.setattr(backfill, "FILM_ROOT", root)
    backfill.main(write=True)
    assert c.post("/roll/1/frame/img1/reprocess").status_code == 409  # archived
    c.post("/roll/1/reopen")
    assert c.post("/roll/1/frame/img1/rotate").status_code == 409  # nothing to develop
    assert c.post("/roll/1/frame/img1/reprocess").status_code == 200
    for _ in range(50):
        if json.loads((d / "roll.json").read_text())["frames"]["img1"]["status"] == "done":
            break
        time.sleep(0.1)
    assert (d / "thumbs" / "img1.jpg").exists()
