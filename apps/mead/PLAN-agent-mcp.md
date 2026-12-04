# Plan: an MCP server for Gabe's Claude (and yours)

Goal: Gabe's Claude (desktop app) can read everything in Mead Log and add readings, events, finished tasks,
purchases, payments, recipes and ingredients, with each write credited to the person whose token made it.
No edit or delete tools: mistakes are fixed in the web UI.

Each phase is self-contained: read the cited lines first, copy the pattern, run the phase's checks.

**Ground rules for every phase**
- Work in a separate git worktree off `origin/main` (other sessions share the tars checkout). Commit/push only with the user's OK.
- Tests: `cd apps/mead && python -m pytest -q` (Python ≥ 3.10; the Mac's system 3.9 can't install `mcp`). Everything existing stays green.
- Existing web routes, `bot.py`, and `/api/ispindel` keep working with **no token** (the bot and the iSpindel can't send one).
- Line numbers are origin/main `2e2ea4d`.

---

## Phase 0: What exists (documentation discovery, done)

### The app (verified by reading `main.py`, `bot.py`, `test_app.py`, `apps/mead.yaml`)

| Need | Exists | Where |
|---|---|---|
| Transaction | `with db() as con:`; an `HTTPException` inside rolls back the block | `main.py:98-102` |
| Number parsing | `num(v)` works on JSON numbers too; 400 "not a number" | `193-199` |
| Who did it | `who(request)` = `who` cookie; the only identity today | `127-129` |
| Reading | `add_reading`: sg 0.980-1.200, `taken_on` default today, iSpindel angle pairing, `INSERT INTO reading (... who, angle)` | `539-554` |
| Event | `add_event`: `INSERT INTO event (batch_id, on_date, kind, note, rating, who)`; **`kind` not checked against `EVENTS` (`26`)** | `645-655` |
| Reminder done | `reminder_action` done: `UPDATE reminder SET done_on` + `"Done: {task}"` note event | `607-623` |
| Computed next step done | insert an event of `stats()["done_kind"]` (what `/tasks` "Mark done" and the bot's `done` do) | `next_action 329-357`, `tasks_page 626-642`, `bot.py:167-173` |
| New stock item | `inventory_add`: INSERT inventory + `record_payment` | `1004-1015` |
| Restock | `inventory_adjust`: weighted-average unit cost + `record_payment(... " (restock)")` | `1018-1033` |
| Who-paid ledger | `record_payment(con, f, amount, item, batch_id=None)`; `f` is any `.get()` dict | `133-138` |
| Payment / settle up | `money_add`: needs `paid_by`, amount > 0, item or `paid_to`, `paid_by != paid_to` | `1085-1096` |
| Balances | `balances(rows)`, `settle_up(rows)` | `141-167` |
| New batch | `batch_create` (name only) then `batch_update` (**full overwrite**; status/n_need/protocol validated) | `412-419`, `453-471` |
| Ingredient | `add_ingredient`: amount required, honey ppg defaults to `chem.HONEY_PPG`; kind/unit not validated | `523-536` |
| Derived numbers | `stats(con, b)` (dates and `sqlite3.Row`s inside: not plain JSON), `summary(b, s)`, `plan_rows(...)` | `229-326`, `1217-1221`, `724-750` |
| Task list | `api_tasks()` → list of dicts (reminders carry `reminder` id) | `1302-1329` |
| JSON route precedent | `/api/batch/{bid}` returns a dict; `/api/ispindel` reads `await request.json()` | `1332-1336`, `1244-1279` |
| Constants for validation | `STATUSES 24`, `KINDS 25`, `EVENTS 26`, `INV_KINDS 27-28`, `UNITS 29`, `PROTOCOLS 41`, `chem.N_FACTOR` | `main.py`, `chem.py:104` |
| Tests | module-level `TestClient(main.app)` + temp `MEAD_DB`; `c.post(..., json=...)` precedent | `test_app.py:1-11`, `416+` |
| Deploy | container `mead` env only `TZ` (`mead.yaml:92-94`); optional-secret precedent `HA_TOKEN` (`mead.yaml`, mead-bot env); Tailscale sidecar forwards :80 → 127.0.0.1:8770 (`51-57`) | `apps/mead.yaml` |

### The MCP SDK (verified by installing `mcp==2.3.0` with fastapi 0.128.8 / uvicorn 0.39.0 and running it)

- **`mcp` 2.x renamed the API.** `from mcp.server import MCPServer`; `from mcp.server.mcpserver import Context`;
  `from mcp.server.mcpserver.exceptions import ToolError`; `from mcp.server.transport_security import TransportSecuritySettings`.
- Transport options go to `mcp.streamable_http_app(streamable_http_path=..., transport_security=...)`, not the constructor.
- The host app's lifespan must run `async with mcp.session_manager.run(): yield`, or every request fails
  "Task group is not initialized". `session_manager` exists only after `streamable_http_app()` is called.
- Host check is on by default and allows only localhost: anything else gets **421 Invalid Host header**.
  Allow `"homebrew.tail94a391.ts.net"`, `"homebrew.case.local"` and the `":*"` forms.
- `@mcp.tool()` (with parentheses); type hints = schema, docstring = description; `raise ToolError("msg")` → `isError`.
- Who's calling: an ASGI wrapper puts the person in `scope["state"]`; tools read `ctx.request_context.request.state.person`.
- Tested working snippet: `scratchpad/app_probe2.py` (copied into Phase 3 below). HTTP test handshake: `scratchpad/probe_test2.py`.
- Dependencies pulled in: pydantic ≥ 2.12, starlette, anyio, `httpx2`, sse-starlette, pyjwt, jsonschema, opentelemetry-api. `uv pip check`: no conflicts with fastapi 0.128.8.

### Clients
- **Claude Code / desktop Code tab:** `claude mcp add --transport http --scope user mead <url> --header "Authorization: Bearer <token>"`.
- **Desktop chat:** Settings → Connectors connect from Anthropic's cloud (support article 11175166) and can't reach the tailnet.
  Use a local stdio bridge in `claude_desktop_config.json`: `npx -y mcp-remote@0.17.4 <url> --allow-http --header Authorization:${AUTH_HEADER}`
  (`--allow-http` is required for a non-localhost `http://` URL; checked in mcp-remote's source). Needs Node 18+.
- Gabe reaches only `homebrew` (shared device; grant `autogroup:shared → tag:game tcp:80`), at `http://homebrew.tail94a391.ts.net`.

### Anti-patterns (don't)
- Don't use `FastMCP` / `from mcp.server.fastmcp` (v1 API; raises `ModuleNotFoundError` in 2.x) or `create_connected_server_and_client_session` (removed).
- Don't `app.mount("/mcp", ...)` with the default path (serves `/mcp/mcp`).
- Don't disable the host check; list the hosts.
- Don't use the SDK's OAuth `AuthSettings` (needs a fake issuer and invites OAuth discovery). Plain bearer wrapper.
- Don't put auth on existing form routes or `/api/ispindel`.
- Don't call `batch_update` from tools: it blanks fields not sent.
- Don't return error strings from tools; raise `ToolError`.

---

## Phase 1: Pull the write logic out of the routes (`main.py`)

Routes today parse the form and do the SQL in one function. Split the SQL half into plain functions
`(con, ..., by)` so the web routes and the MCP tools run the **same** code. Pure move: no behaviour change.

**Implement** (one helper per route, placed right above its route; each route becomes `f = await request.form()` → helper):
- `insert_reading(con, bid, f, by)` from `add_reading 539-554` (keep the iSpindel pairing; return the new id).
- `insert_event(con, bid, f, by)` from `add_event 645-655`.
- `close_reminder(con, bid, rid, by)` from the `done` branch of `reminder_action 607-623`.
- `add_stock(con, f)` from `inventory_add 1004-1015`, `restock(con, iid, f)` from `inventory_adjust 1018-1033`.
- `insert_payment(con, f)` from `money_add 1085-1096`.
- `insert_ingredient(con, bid, f)` from `add_ingredient 523-536`.

**Verify**
- `python -m pytest -q` green with no test changes (this is the proof nothing moved).
- `bot.py` unchanged.

**Guard**: helpers take any `.get()` mapping (form or dict), raise `HTTPException(400, ...)` exactly as now.

---

## Phase 2: Read everything (`everything(con)` + `GET /api/all`)

**Implement** `everything(con) -> dict`, plain JSON (dates → ISO strings, `Row` → `dict`):
- `batches`: every batch row + `summary(b, s)` + readings (with `sg_c`), ingredients, events, open reminders,
  `next`/`due_label`/`done_kind`, `tosna` (doses), `plan_rows` with `inv` reduced to `{id, name, qty, unit}`.
  Recipes (`status='recipe'`) included, flagged by status.
- `tasks`: `api_tasks()`'s list (reuse; don't re-derive).
- `inventory`: all rows; `shopping`: open rows.
- `money`: last 50 payments, `balances`, `settle_up`.
- `people`: `payers()`; `allowed`: `STATUSES, EVENTS, KINDS, INV_KINDS, UNITS, PROTOCOLS, N_FACTOR keys`.
- `GET /api/all` returns it (token required, Phase 3 wrapper reused as a check).

**Verify**
- Test: create a batch with a reading → `/api/all` includes it, `json.dumps` round-trips, a reminder id appears under `tasks`.
- `/api/all` without a token → 401.

**Guard**: no photos/binary; read-only connection is fine but `db()` is OK too (no writes).

---

## Phase 3: Tokens and the `/mcp` endpoint (`main.py`, `requirements.txt`)

**Implement**
1. `requirements.txt` += `mcp==2.3.0`.
2. Tokens from env `MEAD_TOKENS="Gabe:<token>,Ethan:<token>"` → `TOKENS = {token: person}`; empty/missing = MCP and `/api/all` refuse everyone.
   Compare with `secrets.compare_digest` over the map.
3. Copy the tested snippet (`scratchpad/app_probe2.py`): `mcp = MCPServer("mead-log", instructions=...)`; `BearerAuth` ASGI wrapper
   (401 JSON without a valid token, sets `scope["state"]["person"]`);
   `mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", transport_security=TransportSecuritySettings(allowed_hosts=[...]))`;
   `app = FastAPI(lifespan=...)` running `mcp.session_manager.run()`; `app.add_route("/mcp", BearerAuth(mcp_app), methods=["GET","POST","DELETE"])`.
   Allowed hosts: `homebrew.tail94a391.ts.net`, `homebrew.case.local`, `100.96.7.74`, each bare and `:*`.
4. `person(ctx)` helper: `ctx.request_context.request.state.person`.

Tested shape (from the research probe; the scratchpad copy may be gone):
```python
from contextlib import asynccontextmanager
from starlette.responses import JSONResponse
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings

mcp = MCPServer("mead-log")

class BearerAuth:  # ASGI wrapper: static token -> person
    def __init__(self, app): self.app = app
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            auth = dict(scope["headers"]).get(b"authorization", b"").decode()
            p = person_for(auth.removeprefix("Bearer ").strip()) if auth.startswith("Bearer ") else None
            if p is None:
                return await JSONResponse({"error": "unauthorized"}, 401)(scope, receive, send)
            scope.setdefault("state", {})["person"] = p
        await self.app(scope, receive, send)

mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp",
    transport_security=TransportSecuritySettings(allowed_hosts=[...]))

@asynccontextmanager
async def lifespan(app):
    async with mcp.session_manager.run():  # required: mounted sub-app lifespans never run
        yield

app = FastAPI(lifespan=lifespan)
app.add_route("/mcp", BearerAuth(mcp_app), methods=["GET", "POST", "DELETE"])
```
HTTP test handshake: POST `/mcp` with `Accept: application/json, text/event-stream`, `Content-Type: application/json`,
`Authorization`; `initialize` (protocolVersion "2025-06-18") → `mcp-session-id` header; `notifications/initialized` (202);
then `tools/call`. Responses are SSE: parse the last `data:` line.

**Verify**
- Test over HTTP: `with TestClient(main.app, base_url="http://homebrew.tail94a391.ts.net") as c:` (copy `probe_test2.py`'s
  initialize → initialized → `tools/list`): lists the tools; no token → 401; bad Host → 421.
- Existing tests still use the module-level client without `with`: confirm they pass (lifespan only needed for `/mcp`).

**Guard**: v2 names only (see anti-patterns). No change to existing routes' auth.

---

## Phase 4: The tools (`main.py`)

Every write runs in one `with db() as con:`, calls the Phase 1 helper, credits `person(ctx)`, and returns the new row
(or the batch's fresh `summary`) so the agent can confirm. `HTTPException` → `ToolError(detail)`.

| Tool | Args | Does |
|---|---|---|
| `get_everything()` | — | `everything(con)` |
| `add_reading` | `batch_id, sg, temp_f=None, taken_on=None, ph=None, note=None` | `insert_reading`; returns reading + batch summary (next task, ABV) |
| `log_event` | `batch_id, kind, note=None, on_date=None, rating=None` | `kind` must be in `EVENTS`; rating 1-5 |
| `complete_task` | `batch_id, reminder_id=None, note=None` | reminder id → `close_reminder`; else the batch's `done_kind` → `insert_event` (400 if none) — same as Discord `done` |
| `add_purchase` | `name, qty, unit, paid, kind=None, inventory_id=None, paid_by=None, spent_on=None, notes=None` | `inventory_id` → `restock`; else `add_stock`; `paid_by` defaults to the caller |
| `record_payment` | `amount, paid_to=None, item=None, paid_by=None, paid_on=None, note=None` | `insert_payment`; `paid_by` defaults to the caller |
| `create_batch` | `name, volume_gal, yeast=None, style=None, n_need="medium", nutrient_protocol="tosna", goferm=True, target_og=None, target_fg=None, notes=None, source_url=None, ingredients=[]` | one INSERT with these columns, `status='planned'`, then `insert_ingredient` per item; all or nothing |
| `add_ingredient` | `batch_id, kind, name, amount, unit, ppg=None` | `kind` in `KINDS`, `unit` in `UNITS`; `insert_ingredient` |

Server `instructions` (sent to the agent on connect): call `get_everything` first; volumes are as stated (never infer
from OG); temps in °F, SG to 3 decimals; reuse an existing `inventory_id` instead of adding a duplicate item; no edits/deletes here.

**Verify** (HTTP tests, Gabe's token)
- `add_reading` → reading `who='Gabe'`; out-of-range sg → `isError`.
- `complete_task` on a reminder → `done_on` set, gone from `/api/tasks`; on a TOSNA batch → a `nutrient` event.
- `add_purchase` restock → qty and weighted cost as `inventory_adjust`; payment `paid_by='Gabe'`.
- `record_payment` Gabe → Ethan → balances move; same person both sides → `isError`.
- `create_batch` with two ingredients → planned batch, 2 rows; a bad unit in the 2nd → nothing created.
- `log_event` with an unknown kind → `isError`.

**Guard**: no tool reaches `batch_update`, `delete_row`, `inventory_save` or `money_save`.

---

## Phase 5: Deploy (`apps/mead.yaml`, cluster)

1. `mead` container env (`mead.yaml:92-94`): `MEAD_TOKENS` from Secret `mead-api-tokens` key `tokens`, `optional: true` (copy the `HA_TOKEN` pattern).
2. **With the user's OK** (it creates access keys): generate two tokens (`python3 -c "import secrets;print(secrets.token_urlsafe(32))"`),
   `kubectl -n apps create secret generic mead-api-tokens --from-literal=tokens='Gabe:…,Ethan:…'`.
   Note: the Tailscale sidecar's Role can read Secrets in `apps` (`apps/tailscale-router.yaml:21`); same exposure as the existing secrets.
3. Commit/push with the user's OK; after CI: `kubectl -n apps rollout restart deploy/mead`.
4. Real checks: `curl` `/api/all` with and without the token (200 / 401) over `homebrew.case.local`;
   `claude mcp add` on this Mac with Ethan's token over `http://homebrew.tail94a391.ts.net/mcp`, then `claude mcp list` shows it connected
   and a `get_everything` call returns the live batches. Web UI, Discord bot and iSpindel still work (one Discord reply, `/api/ispindel` log).

---

## Phase 6: Onboarding file for Gabe (`apps/mead/AGENT-ONBOARDING.md`)

One file Gabe can hand to his Claude. **No token inside** (sent separately).
1. Prerequisites: Tailscale share accepted; `http://homebrew.tail94a391.ts.net` opens in a browser.
2. Setup, Code tab: the `claude mcp add ... --scope user` line with `<TOKEN>` placeholder; check with `claude mcp list`.
3. Setup, chat: Node 18+; the `claude_desktop_config.json` block (macOS and Windows paths); restart the app.
4. For the agent: what Mead Log is; the tools and when to use each; house rules (call `get_everything` first; volumes as stated;
   SG 3 decimals and °F; TOSNA = 4 doses, last at the 1/3 break or day 7; reuse inventory ids; payer names as in `people`;
   confirm with Gabe before recording money; no edits/deletes, point him to the web UI for fixes).
5. Troubleshooting: 401 (token), 421 (wrong host name), can't connect (Tailscale off / share not accepted), connectors in Settings won't work.

**Verify**: follow the file on this Mac as written (Code tab path), from a fresh `claude` session with nothing else configured.

---

## Phase 7: Final verification

1. `python -m pytest -q` green.
2. Greps: `grep -n "fastmcp\|FastMCP" apps/mead` → none; `grep -n "enable_dns_rebinding_protection=False" apps/mead` → none;
   tools file has no `DELETE`/`batch_update`/`money_save` calls.
3. `bot.py` and `test_bot.py` untouched; `/api/ispindel` test still passes without a token.
4. Live checks from Phase 5 step 4 repeated after the final deploy.

## Open choices
1. Plain REST write endpoints too (besides MCP)? Plan says **no**: MCP covers both Claude setups; add REST when a non-Claude client needs it.
2. Should `/api/all` need a token? Plan says **yes** (the web UI is open on the LAN anyway, but the tailnet name shouldn't hand out JSON dumps to anything).
3. Extra tools later: shopping-list add, take stock for a batch, bottling. Left out to keep the first cut small.
