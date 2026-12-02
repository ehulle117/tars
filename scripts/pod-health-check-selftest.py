# Runs pod-health-check's detection logic (from the ConfigMap) against fake pods.
#   python3 scripts/pod-health-check-selftest.py   (needs PyYAML)
import datetime
import yaml

doc = next(d for d in yaml.safe_load_all(open("apps/pod-health-check.yaml")) if d and d.get("kind") == "ConfigMap")
src = next(iter(doc["data"].values()))
now = datetime.datetime.now(datetime.timezone.utc)


def failed(name, mins, kind="Job"):
    end = (now - datetime.timedelta(minutes=mins)).isoformat().replace("+00:00", "Z")
    return {"metadata": {"namespace": "apps", "name": name, "ownerReferences": [{"kind": kind}]},
            "status": {"phase": "Failed", "containerStatuses": [{"name": "c", "state": {"terminated": {"finishedAt": end}}}]}}


pods = [failed("recent-job", 5), failed("old-job", 300), failed("not-a-job", 5, "ReplicaSet")]
g = {"datetime": datetime.datetime, "timezone": datetime.timezone, "api_get": lambda _: {"items": pods}}
exec(src[src.index("PENDING_MINUTES"):src.index("ctx =")], g)
exec(src[src.index("def minutes_since"):src.index("if not issues:")], g)
issues = g["issues"]
assert len(issues) == 1 and "recent-job" in issues[0], issues
print("PASSED")
