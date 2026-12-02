"""Suggest where one folder's frames break into separate rolls.

Lab scans name each file <8-digit roll id><4-digit frame>, so those split exactly. Camera and scanner scans
split on pauses: on hand-split rolls (2026-09-08, 253 frames) frames within a roll were at most 25 s apart,
including strip changes, and rolls 88-145 s apart.
"""
import datetime
import re

import tifffile
from PIL import Image

GAP = 60  # seconds. ponytail: one threshold from one scanning session; it's only a suggestion, the user confirms
LAB = re.compile(r"^(\d{8})\d{4}$")
SCANNER = re.compile(r"img(\d{8})_(\d{6})(\d{2})")  # img20251108_15512585: date, time, hundredths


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


def suggest(frames):
    """Frames that should start a new roll, and the gap in seconds before every frame (None if unknown)."""
    stems = ordered(frames)
    gaps, breaks = {}, set()
    lab = all(LAB.match(s) for s in stems)
    for prev, s in zip(stems, stems[1:]):
        if lab:
            gaps[s] = None
            if LAB.match(prev)[1] != LAB.match(s)[1]:
                breaks.add(s)
            continue
        a, b = frames[prev].get("taken"), frames[s].get("taken")
        gaps[s] = (datetime.datetime.fromisoformat(b) - datetime.datetime.fromisoformat(a)).total_seconds() if a and b else None
        if gaps[s] is not None and gaps[s] > GAP:
            breaks.add(s)
    return stems, breaks, gaps
