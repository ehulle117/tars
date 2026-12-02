"""Self-test for apps/adguard-bridge.yaml: runs the embedded bridge against mock
router + AdGuard servers (login hash, allowlist, re-login on expired session).
Needs Python 3.12 with a libc crypt that does MD5-crypt (Linux/musl, not macOS),
so run it in the bridge's own image from the repo root:
    tar -cf - apps/adguard-bridge.yaml scripts/adguard-bridge-selftest.py | \
      kubectl -n default run bridge-test --rm -i --restart=Never --image=python:3.12-alpine --quiet -- \
      sh -c 'mkdir /t && cd /t && tar -xf - && python -W ignore scripts/adguard-bridge-selftest.py'
"""
import pathlib, re
import hashlib, json, os, threading, time, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
REF = "$1$abcdefgh$m0GEcrVJ/dOCBGom8LzeG."  # openssl passwd -1 -salt abcdefgh test-p@ss
METHOD = {"m": "sha256"}  # router "hash-method"; the test runs both sha256 (current firmware) and md5 (older)
def expected(): return hashlib.new(METHOD["m"], f"root:{REF}:n1".encode()).hexdigest()
state = {"sid": "sid1", "logins": 0, "expire_once": False}
class Router(BaseHTTPRequestHandler):
    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if req["method"] == "challenge": res = {"alg": 1, "salt": "abcdefgh", "nonce": "n1", "hash-method": METHOD["m"]}
        else:
            assert req["params"]["hash"] == expected(), "login hash mismatch"
            state["logins"] += 1; state["sid"] = f"sid{state['logins']}"; res = {"sid": state["sid"]}
        b = json.dumps({"result": res}).encode(); self.send_response(200); self.end_headers(); self.wfile.write(b)
    def log_message(self, *a): pass
class AdGuard(BaseHTTPRequestHandler):
    def handle_any(self):
        ok = self.headers.get("Cookie") == f"Admin-Token={state['sid']}" and not state["expire_once"]
        state["expire_once"] = False
        b = json.dumps({"path": self.path, "method": self.command}).encode() if ok else b"unauthorized"
        self.send_response(200 if ok else 401); self.end_headers(); self.wfile.write(b)
    do_GET = do_POST = handle_any
    def log_message(self, *a): pass
for port, h in ((8001, Router), (8002, AdGuard)):
    threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", port), h).serve_forever, daemon=True).start()
os.environ.update(ROUTER_URL="http://127.0.0.1:8001", ADGUARD_URL="http://127.0.0.1:8002", ROUTER_PASSWORD="test-p@ss")
yaml = (pathlib.Path(__file__).resolve().parent.parent / "apps" / "adguard-bridge.yaml").read_text()
src = "\n".join(l[4:] for l in re.search(r"  bridge.py: \|\n(.*?)\n---", yaml, re.S).group(1).split("\n"))
src = src.replace('("0.0.0.0", 3000)', '("127.0.0.1", 8003)')
threading.Thread(target=exec, args=(src, {"__name__": "__main__"}), daemon=True).start(); time.sleep(1)
def call(m, p, body=None):
    try:
        with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8003" + p, body, method=m), timeout=5) as r: return r.status, r.read()
    except urllib.error.HTTPError as e: return e.code, e.read()
assert call("GET", "/control/status")[0] == 200; assert state["logins"] == 1
assert call("GET", "/control/stats?interval=1")[0] == 200
assert call("POST", "/control/protection", b'{"enabled":false}')[0] == 200
assert call("GET", "/control/querylog")[0] == 403, "non-allowlisted path must be refused"
assert call("POST", "/control/status")[0] == 403, "wrong method must be refused"
assert call("GET", "/control/../control/querylog")[0] == 403
state["expire_once"] = True
assert call("GET", "/control/filtering/status")[0] == 200 and state["logins"] == 2, "must re-login once on 401"
assert call("GET", "/healthz")[0] == 200
METHOD["m"] = "md5"; state["expire_once"] = True
assert call("GET", "/control/status")[0] == 200 and state["logins"] == 3, "md5 hash-method (older firmware) must also log in"
print("ALL BRIDGE TESTS PASSED, logins:", state["logins"])
