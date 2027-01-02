"""Self-test for apps/backup-restore-drill.yaml: builds fake backup sets (good,
corrupt, missing DB, stale, empty table) and runs the embedded check.py on each.
Needs Python 3.11.4+ (tarfile filter=). Run: python3 scripts/backup-restore-drill-selftest.py"""
import glob, os, sqlite3, subprocess, sys, tarfile, tempfile, textwrap, time

MANIFEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "apps", "backup-restore-drill.yaml")
CHECK = os.path.join(tempfile.mkdtemp(), "check.py")
body = open(MANIFEST).read().split("  check.py: |\n", 1)[1].split("\n---", 1)[0]
open(CHECK, "w").write(textwrap.dedent(body))


def make_db(path, table, rows=1, wal=False):
    con = sqlite3.connect(path)
    if wal:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute(f"CREATE TABLE {table} (x)")
    con.executemany(f"INSERT INTO {table} VALUES (?)", [(i,) for i in range(rows)])
    con.commit()
    return con  # caller keeps it open so the WAL file survives


def build(root, corrupt=False, drop_mead=False, stale=False, empty_states=False):
    keep = []
    for set_name, dbs in {"tars_k8s_appdata": {"home-assistant_v2.db": "states", "mead.db": "reading"},
                          "pi_k8s_appdata": {"kuma.db": "heartbeat", "adsb_tools.db": "sightings"}}.items():
        src = tempfile.mkdtemp()
        for db, table in dbs.items():
            if drop_mead and db == "mead.db":
                continue
            d = os.path.join(src, f"pvc-1_apps_{db}-pvc")
            os.makedirs(d)
            rows = 0 if (empty_states and table == "states") else 5
            keep.append(make_db(os.path.join(d, db), table, rows, wal=(db == "home-assistant_v2.db")))
        for h2 in ("cards.h2.mv.db", "cards.h2.lock.db"):  # Playmat's H2 files must be ignored
            with open(os.path.join(src, h2), "w") as f:
                f.write("H:2,block:3,blockSize:1000\n" * 50)
        if corrupt and set_name.startswith("tars"):
            p = glob.glob(f"{src}/*/mead.db")[0]
            with open(p, "r+b") as f:
                f.seek(100); f.write(b"\xff" * 3000)
        os.makedirs(f"{root}/{set_name}")
        arc = f"{root}/{set_name}/backup_x.tar.gz"
        with tarfile.open(arc, "w:gz") as t:
            t.add(src, arcname=".")
        if stale:
            os.utime(arc, (time.time() - 72 * 3600,) * 2)
    for c in keep:
        c.close()


def run(**kw):
    root = tempfile.mkdtemp()
    build(root, **kw)
    q = f"{root}/q"
    env = dict(os.environ, BACKUP_ROOT=root, QUEUE_DIR=q)
    out = subprocess.run([sys.executable, CHECK], env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    files = glob.glob(f"{q}/backup-restore-drill-*.txt")
    return open(files[0]).read() if files else ""


assert run() == "", "clean backups should queue nothing"
c = run(corrupt=True); print("corrupt ->", c); assert "mead.db" in c and ("integrity_check" in c or "open" in c)
assert "has no mead.db" in run(drop_mead=True)
assert "h old" in run(stale=True)
assert "empty `states`" in run(empty_states=True)
print("selftest ok")
