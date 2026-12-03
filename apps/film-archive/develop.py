"""Turns one camera scan (NEF) into a straightened, cropped, inverted 16-bit TIFF + JPEG."""
import math

import numpy as np
import rawpy
import tifffile
from PIL import Image

import crop

DETECT_SIZE = 1500


def decode(path):
    """Linear 16-bit RGB for developing, plus an 8-bit display render for edge detection
    (the detector's thresholds were tuned on normally rendered scans, not linear data)."""
    with rawpy.imread(str(path)) as raw:
        # Camera colour space, no white balance: the sRGB matrix pushes the orange mask's weak blue below
        # zero and clips it. Dividing by the film base later does the balancing.
        lin = raw.postprocess(gamma=(1, 1), no_auto_bright=True, output_bps=16, use_camera_wb=False,
                              user_wb=[1, 1, 1, 1], output_color=rawpy.ColorSpace.raw)
    with rawpy.imread(str(path)) as raw:
        view = raw.postprocess(half_size=True, use_camera_wb=True)
    return lin, view


def find_frame(view, lin_shape, film="color"):
    """Frame box in full-resolution pixels (None if the edges weren't found) and the film-base pixels
    (row, col index arrays in full resolution; None if no border colour was found either)."""
    small = Image.fromarray(view)
    small.thumbnail((DETECT_SIZE, DETECT_SIZE))
    small = np.asarray(small)
    s = lin_shape[1] / small.shape[1]
    try:
        f = crop.detect(small, margin=0)
        box = {k: f[k] * s for k in ("cx", "cy", "w", "h")} | {"angle": f["angle"]}
        mask = f["base_mask"]
    except crop.NoFrame as e:
        box, mask = None, e.base_mask
        if film != "slide":  # a negative's border is its brightest flat colour: try again looking only there
            try:
                f = crop.detect(small, margin=0, bright=True)
                box = {k: f[k] * s for k in ("cx", "cy", "w", "h")} | {"angle": f["angle"]}
                mask = f["base_mask"]
            except crop.NoFrame:
                pass
    if mask is None or not mask.any():
        return box, None
    ys, xs = np.nonzero(mask)
    return box, ((ys * s).astype(int).clip(0, lin_shape[0] - 1), (xs * s).astype(int).clip(0, lin_shape[1] - 1))


def cut(img, cx, cy, w, h, angle):
    """The rotated box (centre, size, clockwise angle) resampled upright, bilinear, scaled to 0..1 float32."""
    ow, oh = int(round(w)), int(round(h))
    c, s = math.cos(angle), math.sin(angle)
    out = np.empty((oh, ow, 3), np.float32)
    u = np.arange(ow, dtype=np.float32) - w / 2
    ih, iw = img.shape[:2]
    for r0 in range(0, oh, 256):  # row chunks keep the index arrays small
        v = np.arange(r0, min(r0 + 256, oh), dtype=np.float32)[:, None] - h / 2
        x = np.clip(cx + u * c - v * s, 0, iw - 1.001)
        y = np.clip(cy + u * s + v * c, 0, ih - 1.001)
        xi, yi = x.astype(np.int32), y.astype(np.int32)
        fx, fy = (x - xi)[..., None], (y - yi)[..., None]
        top = img[yi, xi] * (1 - fx) + img[yi, xi + 1] * fx
        bot = img[yi + 1, xi] * (1 - fx) + img[yi + 1, xi + 1] * fx
        out[r0:r0 + v.shape[0]] = (top * (1 - fy) + bot * fy) / 65535
    return out


def _stretch(x, lo_pct=0.1, hi_pct=99.5):
    """In place: map each channel's lo..hi percentiles to 0..1. Percentiles come from the middle 80%
    (an uncropped frame's holder and sprocket holes stay out of it), every 3rd pixel, for speed."""
    h, w = x.shape[0] // 10, x.shape[1] // 10
    sample = x[h:-h:3, w:-w:3].reshape(-1, x.shape[-1])
    lo, hi = np.percentile(sample, [lo_pct, hi_pct], axis=0)
    x -= lo.astype(np.float32)
    x /= np.maximum(hi - lo, 1e-6).astype(np.float32)
    return np.clip(x, 0, 1, out=x)


def _brighten(y, target=0.42):
    """In place: one gamma for the whole frame so its mean lands near `target`.
    ponytail: auto exposure from the mean; add a per-roll or per-frame exposure knob if frames come out off."""
    h, w = y.shape[0] // 10, y.shape[1] // 10
    m = float(y[h:-h:7, w:-w:7].mean())
    g = min(max(math.log(target) / math.log(min(max(m, 1e-3), 0.99)), 0.5), 2.0)
    return np.power(y, g, out=y)


def invert(x, base, film):
    """x: linear 0..1 float32 frame (overwritten). base: film base RGB, linear 0..1. Returns display 0..1.
    Negatives: transmittance relative to base -> density -> per-channel stretch, which also removes the
    orange mask and balances colour.
    ponytail: auto-balance per frame from percentiles; a frame dominated by one colour, or a faded old
    negative, can come out tinted."""
    if film == "slide":
        x /= max(float(np.percentile(x[::7, ::7], 99.8)), 1e-6)
        return np.power(np.clip(x, 0, 1, out=x), 1 / 2.2, out=x)
    if film == "bw":
        x = x.mean(-1, keepdims=True)
        base = np.array([base.mean()])
    x /= base.astype(np.float32)
    np.clip(x, 1e-5, 1, out=x)
    np.log10(x, out=x)
    x *= -1
    y = _brighten(_stretch(x))
    return np.repeat(y, 3, -1) if film == "bw" else y


TRIM = 0.005  # fraction of the short side cut inside the detected edge, so no border shows


def develop(path, film="color", rot=0, nocrop=False):
    """Returns (positive 0..1 float32 HxWx3, info dict). `rot` = extra quarter turns clockwise."""
    lin, view = decode(path)
    box, base_pts = find_frame(view, lin.shape, film)
    del view
    if box and not nocrop:
        g = -2 * TRIM * min(lin.shape[:2])
        img = cut(lin, box["cx"], box["cy"], box["w"] + g, box["h"] + g, box["angle"])
    else:
        img = lin.astype(np.float32)
        img /= 65535
    # The film base is the least dense part of a negative, so it's brighter than most of the picture.
    # A "border" darker than the picture's median is something else (holder, tape): use the picture's
    # brightest part instead.
    h, w = img.shape[0] // 10, img.shape[1] // 10
    centre = img[h:-h:5, w:-w:5].reshape(-1, 3)
    base = np.median(lin[base_pts], axis=0) / 65535 if base_pts is not None else None
    if base is None or (base < np.median(centre, axis=0)).any():
        base = np.percentile(centre, 99.5, axis=0)
        info_base = "picture"
    else:
        info_base = "border"
    del lin
    info = {"found": box is not None, "angle": round(math.degrees(box["angle"]), 3) if box else None,
            "base": info_base,
            # only a real border sample tells the film stock apart; the picture fallback would add noise
            "base_rgb": [round(float(v), 5) for v in base] if info_base == "border" else None}
    out = invert(img, np.maximum(base, 1e-4), film)
    if rot % 4:
        out = np.ascontiguousarray(np.rot90(out, -(rot % 4)))
    return out, info


def save(pos, tif_path, jpg_path, thumb_path):
    """16-bit TIFF master (skipped when tif_path is None), full-size JPEG, small JPEG for the web grid."""
    if tif_path:
        tifffile.imwrite(tif_path, (pos * 65535 + 0.5).astype(np.uint16), photometric="rgb", compression="zlib")
    pos *= 255
    pos += 0.5
    im = Image.fromarray(pos.astype(np.uint8))
    im.save(jpg_path, quality=92)
    im.thumbnail((480, 480))
    im.save(thumb_path, quality=85)


def thumbnail(src, thumb_path):
    """Grid thumbnail of an existing positive (JPEG, or 8/16-bit TIFF from a scanner)."""
    if str(src).lower().endswith((".tif", ".tiff")):
        try:  # flatbed scans are 1-2 GB uncompressed: map the file rather than load it (3Gi pod limit)
            a = tifffile.memmap(src, mode="r")
        except ValueError:  # compressed or tiled: has to be decoded in full
            a = tifffile.imread(src)
        if a.ndim == 3 and a.shape[0] in (3, 4) and a.shape[-1] not in (3, 4):
            a = np.moveaxis(a, 0, -1)  # planar
        if a.ndim == 3:
            a = a[..., :3]
        step = max(1, max(a.shape[:2]) // 960)
        a = np.ascontiguousarray(a[::step, ::step])  # only the rows/columns the thumbnail needs
        if a.dtype != np.uint8:
            a = (a.astype(np.float32) * (255 / np.iinfo(a.dtype).max) + 0.5).astype(np.uint8)
        im = Image.fromarray(a)
    else:
        im = Image.open(src)
        im.draft("RGB", (960, 960))  # JPEG: decode at reduced size
    im = im.convert("RGB")
    im.thumbnail((480, 480))
    im.save(thumb_path, quality=85)
