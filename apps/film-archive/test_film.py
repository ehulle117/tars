import json
import math
import os
import time

import numpy as np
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
