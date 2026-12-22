# Runs tars-alerts' script (from the ConfigMap) against a fake queue and Discord.
#   python3 scripts/tars-alerts-selftest.py   (needs PyYAML)
import json
import os
import sys
import tempfile
import time
import types
import yaml

doc = next(d for d in yaml.safe_load_all(open("apps/tars-alerts.yaml")) if d["kind"] == "ConfigMap")
sent = []
lib = types.ModuleType("alert_lib")
lib.discord_post = lambda token, path, payload: sent.append((path, payload)) or {"id": f"m{len(sent)}"}
sys.modules["alert_lib"] = lib
os.environ.update(DISCORD_BOT_TOKEN="x", ALERTS_CHANNEL_ID="42")
os.environ.pop("KUMA_PUSH_URL", None)

with tempfile.TemporaryDirectory() as tmp:
    src = doc["data"]["check.py"].replace('"/queue/', f'"{tmp}/')
    queue, state_path = f"{tmp}/.tars-triage-queue", f"{tmp}/.tars-alert-state.json"
    os.mkdir(queue)

    def run(text, state=None):
        """Queue one finding, run the job, return what it sent."""
        if state is not None:
            json.dump(state, open(state_path, "w"))
        open(f"{queue}/pod-check-20261222120000.txt", "w").write(text)
        sent.clear()
        exec(src, {})
        assert not os.listdir(queue)
        return list(sent)

    (path, first), = run("- pod restarted 3 times @everyone")
    assert path == "/channels/42/messages" and first["content"].startswith("**pod-check**\n- pod"), first
    assert first["allowed_mentions"] == {"parse": []} and "message_reference" not in first
    assert run("- pod restarted 9 times @everyone") == []  # same finding, digits ignored

    state = json.load(open(state_path))
    key, = state
    day_old = time.time() - 86400
    (path, again), = run("- pod restarted 9 times @everyone", {key: {"message": "m1", "last": day_old}})
    assert path == "/channels/42/messages" and "still happening" in again["content"]
    assert again["message_reference"]["message_id"] == "m1"

    # State left over from the forum: posts afresh, never into the old thread.
    (path, moved), = run("- pod restarted 9 times @everyone", {key: {"thread": "t1", "last": time.time()}})
    assert path == "/channels/42/messages" and "message_reference" not in moved

    (_, long), = run("- " + "x" * 5000)
    assert len(long["content"]) == 2000
print("PASSED")
