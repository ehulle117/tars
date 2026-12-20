# Runs sensor-check's script (from the ConfigMap) against a fake zigbee.db.
#   python3 scripts/sensor-check-selftest.py   (needs PyYAML)
import json
import os
import sqlite3
import tempfile
import time
import yaml

doc = next(d for d in yaml.safe_load_all(open("apps/sensor-check.yaml")) if d["kind"] == "ConfigMap")
src = doc["data"]["check.py"]


def run(ages):
    """ages: {ieee: hours since last contact}; returns the queued text, or None."""
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(f"{tmp}/.storage")
        with open(f"{tmp}/.storage/core.device_registry", "w") as f:
            json.dump({"data": {"devices": [
                {"identifiers": [["zha", "aa"]], "name": "SNZB", "name_by_user": "Solarium"}]}}, f)
        db = sqlite3.connect(f"{tmp}/zigbee.db")
        for table in ("zigbee_devices_v9", "zigbee_devices_v17"):  # v9 stays empty
            db.execute(f"CREATE TABLE {table} (ieee, nwk, last_seen)")
        rows = [("dongle", 0, 0)] + [(i, 5, time.time() - h * 3600) for i, h in ages.items()]
        db.executemany("INSERT INTO zigbee_devices_v17 VALUES (?, ?, ?)", rows)
        db.commit()
        os.environ.update(HA_CONFIG=tmp, QUEUE_DIR=f"{tmp}/q")
        exec(src, {})
        files = os.listdir(f"{tmp}/q") if os.path.isdir(f"{tmp}/q") else []
        return open(f"{tmp}/q/{files[0]}").read() if files else None


assert run({"aa": 1, "bb": 3.9}) is None
one = run({"aa": 5.5, "bb": 1})
assert "`Solarium` silent for 5h" in one and "bb" not in one, one
assert "`bb`" in run({"aa": 1, "bb": 5})  # unnamed device falls back to its address
every = run({"aa": 9, "bb": 9})
assert "all 2 Zigbee sensors" in every and "Solarium" not in every, every
print("PASSED")
