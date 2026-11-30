# Plan: Start/Bottle buttons + real volume and live nutrients

Two improvements to Mead Log (`tars/apps/mead`, FastAPI + stdlib sqlite3 + Jinja).
Each phase below is self-contained: read the cited lines before writing code, copy the existing pattern, run the phase's checks.

**Ground rules for every phase**
- Work in a separate git worktree off `origin/main` (other sessions share the tars checkout). No push without the user's OK.
- Run tests with `cd apps/mead && python -m pytest -q`. All 36 existing tests must stay green.
- No new dependencies. No changes to `bot.py` (it reads `/api/tasks`; nothing here changes that contract).

---

## Phase 0: What exists (documentation discovery, done)

Allowed APIs and patterns, verified by reading the code. Line numbers are as of `origin/main` 13e26f9.

| Need | Use this (exists) | Where |
|---|---|---|
| New nullable column | append `("batch", "actual_gal", "REAL")` to `ADDED_COLUMNS`; the migrate loop adds it | `main.py:91-93`, loop `103-108` |
| One transaction | `with db() as con:`; an `HTTPException` inside rolls back everything in the block | `main.py:96-100`; relied on by `use_many` `708-718` |
| Take stock + book cost | `take_stock(con, bid, inv_id, entered, unit, on, by)`; raises 400 on short stock (`"only X unit of name on hand"`) | `main.py:634-650` |
| Plan panel rows | `plan_rows(con, b, ings)` → dicts `name, kind, amount, unit, inv, need, have, used, enough, later`; yeast grams regex + Lalvin packets | `main.py:686-705` |
| Stock match | `match_stock(name, kind, stock)` | `main.py:668-683` |
| Insert reading / event | copy the INSERTs in `add_reading` (`505-516`, sg must be 0.980-1.200) and `add_event` (`607-617`) | `main.py` |
| Close reminders | `UPDATE reminder SET done_on=? WHERE batch_id=? AND done_on IS NULL` (the bot only posts open reminders, via `/api/tasks` `1203-1230`) | `main.py:569-585` pattern |
| Who | `who(request)` | used throughout |
| Redirect | `back(path)` | used throughout |
| Derived numbers | `stats(con, b)` | `main.py:216-307` |
| Chemistry | `chem.estimate_og(ings, vol)`, `chem.tosna(og, vol, n_need, goferm)`, `chem.to_lb`, `chem.to_gal`, `chem.convert`, `chem.HONEY_PPG`, `chem.L_PER_GAL` | `chem.py` |
| Tests | module-level `TestClient(main.app)` with a temp `MEAD_DB`; create batches by POSTing `/batch` and `/batch/{bid}`; inventory via POST `/inventory` | `test_app.py:1-11`, examples `85-110`, `317-357`, `461-481` |

**Anti-patterns (things that do NOT exist; don't invent them)**
- No honey density constant in `chem.py`. Phase 1 adds one.
- No ORM, no Pydantic models, no form classes: routes read `await request.form()` and use `num()`.
- `POST /batch/{bid}/bottle` is already taken (opening bottles from the cellar). Don't reuse it.
- `POST /batch/{bid}` overwrites **every** field. New routes must `UPDATE` only their own columns.
- Seeds use `nutrient_protocol='recipe'` and store "Fermaid O" / "GoFerm PE" as `kind='nutrient'` rows. Only TOSNA batches get computed nutrients.

---

## Phase 1: Chemistry helpers (`chem.py`, `test_chem.py`)

**Implement** (copy the style of `estimate_og`, `chem.py:32-42`):
- `HONEY_LB_PER_GAL = 12.0` (honey ≈ 1.42 kg/L).
- `implied_volume(ingredients, og) -> Optional[float]`: gravity points from the ingredients (same loop as `estimate_og`, i.e. `(estimate_og(ings, 1) - 1) * 1000`) divided by `(og - 1) * 1000`. Returns None without points or with `og <= 1`.
- `water_to_add(ingredients, volume_gal) -> Optional[float]`: `volume_gal` minus the honey's volume (`to_lb` of `kind == "honey"` rows / `HONEY_LB_PER_GAL`) minus other volume-measured fermentables (`to_gal` of rows with ppg). Skip `kind == "water"` rows.
- `goferm_g(yeast_g) -> float`: `round(yeast_g * 1.25, 1)`; rehydration water = `goferm_g * 20` mL (keep it in the template, no function).

**Verify**
- `test_chem.py`: `implied_volume([{"kind":"honey","amount":8.6,"unit":"lb","ppg":35}], 1.073)` ≈ 4.12; `water_to_add([...8.6 lb honey...], 5)` ≈ 4.28; `goferm_g(10) == 12.5`; `implied_volume([], 1.05) is None`.

**Guard**: don't change `estimate_og` or `tosna` signatures.

---

## Phase 2: Actual volume (`main.py`, `templates/batch.html`)

**Implement**
1. `ADDED_COLUMNS` += `("batch", "actual_gal", "REAL")`.
2. `def vol(b): return b["actual_gal"] or b["volume_gal"]` next to `stats`.
3. Replace `b["volume_gal"]` with `vol(b)` at: `main.py:226` (est OG), `245-248` (break + TOSNA), `257-259` (cost/gal), `370-377` (past yield + bottles needed), `1045` (compare). Leave the CSV export, sorting and display of the planned size alone.
4. `stats`: when there's a reading and `implied_volume(ings, og)` differs from `vol(b)` by more than 5%, set `s["vol_hint"]` to it.
5. Details form (`batch.html:343-370`): add `<input name="actual_gal">` beside `volume_gal`; add `actual_gal=?` to the UPDATE in `batch_update` (`main.py:440-448`). Do **not** add it to `copy_batch` (`452-462`): a clone is a new brew.
6. New route `POST /batch/{bid}/volume` (form `actual_gal`, must be 0 < x ≤ 50): `UPDATE batch SET actual_gal=?` only; redirect back.
7. Stats strip (`batch.html:113-124`): when `s.vol_hint`, show "OG suggests ≈ X gal (planned Y)" with a one-button form posting to `/batch/{bid}/volume`. Calc link (`batch.html:63`): use the actual volume when set.

**Verify**
- Test: batch with 8.6 lb honey (ppg 35), volume 5, reading 1.073 → page shows the hint; POST `/volume` 4.1 → `stats()["tosna"]["total_g"]` drops by ~18%; `/batch/{bid}` save keeps `actual_gal`; clone has `actual_gal` NULL.
- `grep -n 'b\["volume_gal"\]' main.py` → only display, sort, CSV, `copy_batch`, `batch_update`, `vol()`.

---

## Phase 3: Live nutrients and water in the plan panel (`plan_rows`)

**Implement** (in `plan_rows`, `main.py:686-705`; it needs `stats`' TOSNA, so pass `s` in or recompute with `chem.tosna`):
- For `nutrient_protocol == "tosna"` batches only:
  - drop ingredient rows whose kind is `nutrient` and whose name matches `fermaid.?o|go.?ferm` (case-insensitive);
  - append computed rows: "Fermaid O (TOSNA, 4 doses)" `tosna.total_g` g with a `dose=True` flag; and, when `goferm` and the yeast has grams, "Go-Ferm (rehydration)" `goferm_g(yeast_g)` g.
- Add a water line above the table: "Honey ≈ A gal → add ≈ B gal water to reach V gal" from `water_to_add`.
- Template (`batch.html:175-205`): don't tick `dose` rows by default (they're taken per dose later), and label them "per dose".
- Ingredients table (`269-289`): for TOSNA batches, show the live nutrient totals as a read-only line under the table.

**Verify**
- Test: TOSNA batch with a stale "Fermaid O 99 g" ingredient row → `plan_rows` shows the computed amount, not 99; a `recipe`-protocol clone still shows its stored rows unchanged (existing test `317-357` must pass).

---

## Phase 4: Start this batch (`POST /batch/{bid}/start`)

**Implement** (one `with db() as con:` block, copying the INSERTs from `add_reading` and `add_event`):
- 400 unless status is `planned`.
- Form: `start_date` (default today), `sg`, `temp_f` (optional, but sg required 0.980-1.200), `actual_gal` (optional), `take` checkbox.
- `UPDATE batch SET status='primary', start_date=?, actual_gal=COALESCE(?, actual_gal)`.
- Insert the OG reading (note "OG") and a `pitch` event, note e.g. "Lalvin 71B (5 g) rehydrated in 6.2 g Go-Ferm. OG 1.072 @ 69F."
- If `take`: for each `plan_rows` row with `inv`, not `used`, not `later`, not `dose`, and `need` not None → `take_stock(...)`. A short row raises 400 and rolls back the whole start; the message names what's short.
- Card in `batch.html` above the plan panel, only when `b.status == "planned"`: those fields, `take` ticked by default, button "Start this batch".

**Verify**
- Test: planned batch + stocked honey/yeast/Go-Ferm → start → status primary, 1 reading, 1 pitch event, honey/yeast/Go-Ferm stock reduced, Fermaid O untouched; second start → 400; short honey → 400 and status still planned, no reading added.

---

## Phase 5: Bottle this batch (`POST /batch/{bid}/bottling`)

**Implement** (one `with db() as con:` block):
- 400 unless status in `primary`, `secondary`, `aging`.
- Form: `bottle_date` (default today), `filled` (whole ≥1), `new` (0..filled, default filled), `bottle_inv`, `cork_inv` (inventory ids; selects default to the packaging item whose name contains "bottle" / "cork" with the most stock).
- `UPDATE batch SET status='bottled', bottle_date=?, bottles=?`.
- `bottle` event: "25 × 750 mL (22 reused)".
- `take_stock` bottles × `new` (skip when 0) and corks × `filled`.
- Close open reminders: `UPDATE reminder SET done_on=? WHERE batch_id=? AND done_on IS NULL`.
- Card in `batch.html` near the next-task card when status is primary/secondary/aging.

**Verify**
- Test: 25 filled, 3 new → bottles stock −3, corks −25, status bottled, `bottles=25`, open reminder closed, `/api/tasks` no longer lists it; corks short → 400 and nothing changed.

---

## Phase 6: Final verification and rollout

1. `python -m pytest -q`: everything green (36 + new).
2. Greps:
   - `grep -n "/bottle\"" main.py` → still only `open_bottle`.
   - `grep -n 'b\["volume_gal"\]' main.py` → as listed in Phase 2.
   - No new imports beyond the stdlib already used.
3. Run locally (`MEAD_DB=/tmp/x.db uvicorn main:app`), open a planned batch, start it, bottle it.
4. Ask the user before committing/pushing to `main`. After CI passes: `kubectl -n apps rollout restart deploy/mead`.
5. Data cleanup (only with the user's OK): delete the 6 hand-typed nutrient ingredient rows on batches 22-24 (ids 121, 122, 125, 126, 129, 130) via `/batch/{bid}/ingredient/{id}/delete`.

## Open choices
1. "Take ingredients from stock" ticked by default at Start? (Plan assumes yes.)
2. Delete the 6 hand-typed nutrient rows after deploy? (Plan assumes yes, Phase 6 step 5.)
