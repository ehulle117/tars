"""Suggest where one folder's frames break into separate rolls.

Lab scans name each file <8-digit roll id><4-digit frame>, so those split exactly. Everything else is scored:
  - pauses while scanning, relative to the folder's usual pause (camera ~4 s, flatbed ~35 s per frame). On the
    hand-split 2026-09-08 rolls, pauses within a roll were at most 6x the median and between rolls 22x+; a
    flatbed pauses up to ~13x between strips of one roll;
  - a jump in the film base's hue, which marks a change of film stock (same-stock rolls look alike, so this
    can't separate those; within a roll the hue spread was ~0.002, between stocks 0.5+);
  - roll length: groups of 33-40 frames (36-exp plus leaders) or ~24 cost nothing, tiny or huge groups a lot,
    which also stops a flatbed's per-strip pauses from splitting every 6 frames.
The best set of breaks is found by dynamic programming. The user confirms every split.
"""
import datetime
import math
import re

import tifffile
from PIL import Image

LAB = re.compile(r"^(\d{8})\d{4}$")
# A pause scores 0 at GAP_NEUTRAL x the folder's median pause. Measured: within-roll pauses up to 6x (camera),
# strip changes up to ~13x (flatbed); roll changes 21x+ in both. Checked on 2026-09-08 (hand split, 6/6) and by eye
# on 2025-11-08 (flatbed).
GAP_NEUTRAL, GAP_WEIGHT = 12, 3
SCANNER = re.compile(r"img(\d{8})[_-](\d{6})(\d{2})")  # img20251108_15512585 (img20200130-15441471 on the old scanner)


def capture_time(path):
    """When the frame was scanned, as an ISO string, or "" if the file doesn't say."""
    m = SCANNER.search(path.name)
    if m:
        return datetime.datetime.strptime(m[1] + m[2], "%Y%m%d%H%M%S").isoformat() + f".{m[3]}"
    try:
        ext = path.suffix.lower()
        if ext in (".nef", ".nefx", ".tif", ".tiff"):
            with tifffile.TiffFile(path) as tf:
                tags = tf.pages[0].tags
                exif = tags["ExifTag"].value if "ExifTag" in tags else {}
                when, sub = exif.get("DateTimeOriginal"), exif.get("SubsecTimeOriginal", "")
        else:
            exif = Image.open(path).getexif().get_ifd(0x8769)
            when, sub = exif.get(36867), exif.get(37521, "")
        if when:
            t = datetime.datetime.strptime(when.strip(), "%Y:%m:%d %H:%M:%S").isoformat()
            return f"{t}.{sub.strip()}" if str(sub).strip() else t
    except Exception:  # unreadable or odd metadata: no time, the frame just isn't used for gaps
        pass
    return ""


def ordered(frames):
    """Frame names in scanning order: lab scans by name, everything else by time (untimed ones by name)."""
    if all(LAB.match(s) for s in frames):
        return sorted(frames)
    return sorted(frames, key=lambda s: (frames[s].get("taken") or "", s))


def _gap(a, b):
    if not (a and b):
        return None
    return (datetime.datetime.fromisoformat(b) - datetime.datetime.fromisoformat(a)).total_seconds()


def size_cost(n):
    """How unlike a roll a group of n frames is. ponytail: hand-set from 35mm 24/36-exposure rolls; tune here."""
    if 33 <= n <= 40:
        return 0.0
    if 22 <= n <= 26:
        return 0.3
    if 27 <= n <= 32:
        return 0.6
    if 41 <= n <= 44:
        return 1.0
    if n > 44:
        return 2.0 + (n - 44) * 0.15
    # Short pieces (a leftover strip, a test frame) are real but rare: a long pause can still justify one.
    return 1.5 if n >= 12 else 2.0 + (12 - n) * 0.1


def _hue(rgb):
    """Film base colour with brightness taken out: scanning light and exposure change brightness, not hue."""
    lg = [math.log(max(v, 1e-6)) for v in rgb]
    m = sum(lg) / 3
    return [v - m for v in lg]


def break_scores(frames, stems):
    """Score for starting a new roll at each frame (index 1..n-1): positive favours a break."""
    gaps = [None] + [_gap(frames[a].get("taken"), frames[b].get("taken")) for a, b in zip(stems, stems[1:])]
    known = sorted(g for g in gaps if g and g > 0)
    med = known[len(known) // 2] if known else None
    hues = [_hue(frames[s]["base_rgb"]) if frames[s].get("base_rgb") else None for s in stems]
    scores = [0.0]
    for i in range(1, len(stems)):
        sc = 0.0
        if gaps[i] is not None and med:
            sc += GAP_WEIGHT * math.log(max(gaps[i], 0.1) / (GAP_NEUTRAL * med))
        before = [h for h in hues[max(0, i - 3):i] if h]
        after = [h for h in hues[i:i + 3] if h]
        if before and after:
            mb = [sorted(h[c] for h in before)[len(before) // 2] for c in range(3)]
            ma = [sorted(h[c] for h in after)[len(after) // 2] for c in range(3)]
            edge = hues[i - 1] and hues[i] and sum(abs(x - y) for x, y in zip(hues[i - 1], hues[i])) > 0.05
            if edge and sum(abs(x - y) for x, y in zip(mb, ma)) > 0.05:
                sc += 4  # different film stock, starting exactly here
        scores.append(sc)
    return scores, gaps


def suggest(frames):
    """Frames that should start a new roll, and the pause in seconds before every frame (None if unknown)."""
    stems = ordered(frames)
    if stems and all(LAB.match(s) for s in stems):
        breaks = {s for p, s in zip(stems, stems[1:]) if LAB.match(p)[1] != LAB.match(s)[1]}
        return stems, breaks, {}
    scores, gaps = break_scores(frames, stems)
    n = len(stems)
    # best[j]: lowest cost for the first j frames; a group is stems[i:j], started by a break at i (if i > 0).
    best, prev = [0.0] + [math.inf] * n, [0] * (n + 1)
    for j in range(1, n + 1):
        for i in range(max(0, j - 120), j):
            c = best[i] + size_cost(j - i) - (scores[i] if i else 0)
            if c < best[j]:
                best[j], prev[j] = c, i
    breaks, j = set(), n
    while j:
        if prev[j]:
            breaks.add(stems[prev[j]])
        j = prev[j]
    return stems, breaks, {s: g for s, g in zip(stems, gaps)}
