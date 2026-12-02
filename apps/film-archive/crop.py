"""Finds the film frame in a camera scan. numpy port of FilmBorderCrop.lrplugin/detect.swift.

The film border (unexposed base) is the flattest, most uniform colour in the scan. Walking outward
from the centre on each side, the frame edge is where that border colour starts. That's sampled in
10 strips per side, a robust line is fitted through them (strips where picture content happens to
look like border are thrown out), and the four lines give the tilt and the box.
"""
import math

import numpy as np

# ponytail: fixed thresholds (L1 RGB distance, luma gradient); tune here if a film stock's border reads as picture.
COLOUR_TOL, FLAT_TOL = 30.0, 16
# ponytail: 35mm 3:2 only; change for 6x7, half-frame, etc.
FRAME_ASPECT = 1.5


class NoFrame(Exception):
    base_mask = None  # set when the border colour was found but the edges weren't


def _mode(r, g, b, lum, flat):
    """Most common flat colour (picture can spill in, so a plain median drifts), skipping
    blown-out sprocket holes and the black holder. Arguments are matching 1-D pixel arrays."""
    keep = (lum >= 30) & (lum <= 245) & flat
    r, g, b = r[keep], g[keep], b[keep]
    if r.size == 0:
        return None
    key = (r >> 3) << 10 | (g >> 3) << 5 | b >> 3
    _, inv, counts = np.unique(key, return_inverse=True, return_counts=True)
    k = counts.argmax()
    if counts[k] <= 50:
        return None
    sel = inv == k
    return np.array([r[sel].mean(), g[sel].mean(), b[sel].mean()])


def _dist(r, g, b, base):
    return np.abs(r - base[0]) + np.abs(g - base[1]) + np.abs(b - base[2])


def detect(rgb, margin=0.01, bright=False):
    """rgb: HxWx3 uint8, display-rendered. bright=True takes the border colour from the brighter half of the
    scan's edge (for negatives, whose unexposed border is their brightest flat colour). Returns dict with
    angle (radians, clockwise on screen), cx, cy, w, h (pixels of this image), and
    base_mask (HxW bool: film-border pixels, for sampling the film base colour).
    Raises NoFrame."""
    ih, iw = rgb.shape[:2]
    W, H = float(iw), float(ih)
    c = rgb.astype(np.int32)
    R, G, B = c[..., 0], c[..., 1], c[..., 2]
    lum = (R * 2 + G * 5 + B) // 8
    flat = np.zeros((ih, iw), bool)
    flat[1:-1, 1:-1] = (np.abs(lum[1:-1, 2:] - lum[1:-1, :-2]) + np.abs(lum[2:, 1:-1] - lum[:-2, 1:-1])) < FLAT_TOL

    # Film border colour across the whole scan, from the outer ring.
    ring_w = max(4, min(iw, ih) // 25)
    ring = np.zeros((ih, iw), bool)
    ring[:ring_w] = ring[-ring_w:] = True
    ring[:, :ring_w] = ring[:, -ring_w:] = True
    ring[0] = ring[-1] = False
    ring[:, 0] = ring[:, -1] = False
    pick = ring
    if bright and (ring & flat).any():  # a thin border can lose the vote to a flat dark sky running to the edge
        pick = ring & (lum >= np.median(lum[ring & flat]))
    scan_base = _mode(R[pick], G[pick], B[pick], lum[pick], flat[pick])
    if scan_base is None:
        raise NoFrame("no film border at the scan edges")

    def side(arrs, length, start, step, limit):
        """arrs are (R, G, B, lum, flat) indexed [along, across]. Walk across from `start` (inside)
        toward the scan edge, stopping before `limit`. Returns the line across = p + q * along."""
        r, g, b, l, f = arrs
        # Light falls off across a scan, so each side gets its own border colour, seeded from the
        # scan-wide one so the next frame's picture peeking in at the edge can't take over.
        al = np.arange(1, length - 1, 2)
        ds = np.arange(limit - step * ring_w, limit, step)
        br, bg, bb = (x[np.ix_(al, ds)].ravel() for x in (r, g, b))
        near = _dist(br, bg, bb, scan_base) < 60
        base = _mode(br[near], bg[near], bb[near], l[np.ix_(al, ds)].ravel()[near], f[np.ix_(al, ds)].ravel()[near])
        if base is None:
            base = scan_base
        border = f & (_dist(r, g, b, base) < COLOUR_TOL)

        # Every place in each strip where border colour starts (>60% of the strip, 4+ steps in a row).
        strips, lo = 10, length // 10
        span = length * 8 // 10 // strips
        walk = np.arange(start, limit, step)
        cands = []
        for s in range(strips):
            a0 = lo + s * span
            mid = a0 + span / 2
            hits = border[a0:a0 + span][:, walk].sum(axis=0)
            # run starts very negative so a strip that is already border-coloured at `start` counts only after some picture
            run, found = -length, []
            for d, h in zip(walk, hits):
                run = run + 1 if h * 10 > span * 6 else 0
                if run == 4:
                    found.append((mid, float(d - 3 * step)))
            cands.append(found)

        # The frame edge is the straight line most strips agree on. Picture content that looks like border
        # only fools a few strips. Lines within 2 strips of the best tie; the one nearest the picture wins,
        # so sprocket rows and the next frame's border lose to the real edge.
        tol, max_slope = max(2.0, max(iw, ih) * 0.002), 0.06  # ~3.5° of tilt
        lines = []
        for i in range(strips):
            for j in range(i + 1, strips):
                for a in cands[i]:
                    for bpt in cands[j]:
                        q = (bpt[1] - a[1]) / (bpt[0] - a[0])
                        if abs(q) > max_slope:
                            continue
                        at = lambda pt: a[1] + q * (pt[0] - a[0])  # noqa: E731
                        inl = [p for p in (min(cs, key=lambda p: abs(p[1] - at(p))) for cs in cands if cs)
                               if abs(p[1] - at(p)) <= tol]
                        lines.append((len(inl), abs(at((length / 2, 0)) - start), inl))
        top = max((ln[0] for ln in lines), default=0)
        good = [ln for ln in lines if ln[0] >= max(5, top - 2)]
        if not good:
            return None
        inl = min(good, key=lambda ln: ln[1])[2]
        n = len(inl)
        ma = sum(p[0] for p in inl) / n
        md = sum(p[1] for p in inl) / n
        q = sum((p[0] - ma) * (p[1] - md) for p in inl) / sum((p[0] - ma) ** 2 for p in inl)
        return md - q * ma, q

    # Frames fill most of a scan, so each edge is searched for only in the outer 20% of its side;
    # that keeps straight lines inside the picture (horizons, buildings) out of the running.
    rows = (R, G, B, lum, flat)
    cols = tuple(x.T for x in rows)
    left = side(rows, ih, iw // 5, -1, 0)
    right = side(rows, ih, iw - iw // 5, 1, iw - 1)
    top = side(cols, iw, ih // 5, -1, 0)
    bottom = side(cols, iw, ih - ih // 5, 1, ih - 1)

    # One edge lost (e.g. pale sky running into the border)? Rebuild it from the opposite edge using the
    # frame's shape, long side along the scan's long side.
    found = sum(x is not None for x in (left, right, top, bottom))
    if found == 3:
        if top and bottom:
            h = (bottom[0] + bottom[1] * W / 2) - (top[0] + top[1] * W / 2)
            w = h * FRAME_ASPECT if iw >= ih else h / FRAME_ASPECT
            if left is None:
                left = (right[0] - w, right[1])
            if right is None:
                right = (left[0] + w, left[1])
        else:
            w = (right[0] + right[1] * H / 2) - (left[0] + left[1] * H / 2)
            h = w / FRAME_ASPECT if iw >= ih else w * FRAME_ASPECT
            if top is None:
                top = (bottom[0] - h, bottom[1])
            if bottom is None:
                bottom = (top[0] + h, top[1])
    base_mask = ring & flat & (_dist(R, G, B, scan_base) < COLOUR_TOL)
    if None in (left, right, top, bottom):
        e = NoFrame(f"{4 - found} edges not visible")
        e.base_mask = base_mask
        raise e

    def meet(hz, vt):  # horizontal line y = p + q x meets vertical line x = p + q y
        x = (vt[0] + vt[1] * hz[0]) / (1 - vt[1] * hz[1])
        return x, hz[0] + hz[1] * x

    tl, tr, bl, br = meet(top, left), meet(top, right), meet(bottom, left), meet(bottom, right)
    dist = lambda a, b: math.hypot(b[0] - a[0], b[1] - a[1])  # noqa: E731
    # Tilt from the top and bottom edges (y down, so positive = clockwise on screen).
    theta = (math.atan2(tr[1] - tl[1], tr[0] - tl[0]) + math.atan2(br[1] - bl[1], br[0] - bl[0])) / 2
    grow = 2 * margin * min(W, H)
    return {
        "angle": theta,
        "w": (dist(tl, tr) + dist(bl, br)) / 2 + grow,
        "h": (dist(tl, bl) + dist(tr, br)) / 2 + grow,
        "cx": (tl[0] + tr[0] + bl[0] + br[0]) / 4,
        "cy": (tl[1] + tr[1] + bl[1] + br[1]) / 4,
        "base_mask": base_mask,
    }
