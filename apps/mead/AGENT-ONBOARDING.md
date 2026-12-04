# Mead Log for Claude

Gabe: this connects your Claude to Mead Log, the app Ethan and you use to track the mead.
Give this whole file to Claude and ask it to set things up. Ethan sends you a token
separately; wherever this file says `<TOKEN>`, use that token.

## 1. Prerequisites

- Tailscale is installed and signed in on this computer.
- You accepted Ethan's share of the `homebrew` device.
- http://homebrew.tail94a391.ts.net opens the Mead Log web app in a browser. If it
  doesn't, fix that first (see Troubleshooting); nothing below works until it does.

## 2. Setup: Claude Code (the desktop app's Code tab, or `claude` in a terminal)

Run once (replace `<TOKEN>`):

```sh
claude mcp add --transport http --scope user mead http://homebrew.tail94a391.ts.net/mcp --header "Authorization: Bearer <TOKEN>"
```

Then `claude mcp list` should show `mead` as connected. New Claude Code sessions now have
the Mead Log tools.

## 3. Setup: regular chat in the Claude desktop app

The chat side reaches Mead Log through a small local bridge (`mcp-remote`), which needs
**Node.js 18 or newer** (`node --version` to check; install from nodejs.org if missing).

Do **not** use Settings → Connectors: those run from Anthropic's cloud, which can't reach
the tailnet.

Edit `claude_desktop_config.json` (create it if missing):

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

If it already has an `mcpServers` object, add the `mead` entry inside it rather than
replacing the file.

```json
{
  "mcpServers": {
    "mead": {
      "command": "npx",
      "args": ["-y", "mcp-remote@0.17.4", "http://homebrew.tail94a391.ts.net/mcp",
               "--allow-http", "--header", "Authorization:${AUTH_HEADER}"],
      "env": { "AUTH_HEADER": "Bearer <TOKEN>" }
    }
  }
}
```

`--allow-http` is required because the address is plain http; the traffic still travels
inside Tailscale's encrypted tunnel.

Then fully quit the Claude app (not just close the window) and reopen it.

## 4. For Claude: how to use Mead Log

Mead Log is Ethan and Gabe's shared record of their home meadery:

- **Batches**, each with a status: planned, primary, secondary, aging, bottled (also
  archived; recipes are stored as batches with status recipe).
- **Recipes**, **gravity readings**, **log events** (pitch, nutrient, degas, rack,
  stabilize, backsweeten, bottle, tasting, note).
- The **TOSNA nutrient schedule** (Fermaid-O) and each batch's next step.
- **Reminders / tasks**, **inventory** (the shelf), the **shopping list**.
- A shared **who-paid ledger** between Ethan and Gabe, with balances and settle-up.

### Tools

| Tool | Use it to |
|------|-----------|
| `get_everything` | Read the full state: batches (readings, ingredients, log, reminders, next step, TOSNA doses, plan vs stock), recipes, tasks, inventory, shopping list, payments and balances, `people`, and the allowed values for kinds and units. Call it first. |
| `add_reading(batch_id, sg, temp_f?, taken_on?, ph?, note?)` | Log a gravity reading. Returns the batch's fresh summary (next task, ABV). |
| `log_event(batch_id, kind, note?, on_date?, rating?)` | Add a log entry (kind from the list above; rating 1-5 for tastings). |
| `complete_task(batch_id, reminder_id?, note?)` | Mark a task done. With `reminder_id`: closes that reminder. Without: logs the event that completes the batch's next step, such as a nutrient dose. Same as replying "done" in Discord or Mark done on the web. |
| `add_purchase(name, qty, unit, paid?, kind?, inventory_id?, paid_by?, spent_on?, notes?)` | Record something bought for the shelf. With `inventory_id`: restocks that item (the unit is converted to the item's unit). Without: adds a new item. `paid` is the total price; leave it out for gifts or an unknown price. |
| `record_payment(amount, paid_to?, item?, paid_by?, paid_on?, note?)` | Record a shared cost (`item`, no `paid_to`) or one person paying the other back (`paid_to`). Returns the new balances. |
| `create_batch(name, volume_gal, yeast?, style?, n_need?, nutrient_protocol?, goferm?, target_og?, target_fg?, notes?, source_url?, ingredients?)` | Plan a new batch (status planned), optionally with its ingredients. All or nothing. |
| `add_ingredient(batch_id, kind, name, amount, unit, ppg?)` | Add an ingredient to a batch or recipe. |

Dates are `YYYY-MM-DD` and default to today.

### House rules

- Call `get_everything` first and use the ids it returns. Never guess an id.
- Batch volumes are exactly as stated. Never infer a volume from OG or honey math.
- SG to 3 decimals (e.g. 1.042). Temperatures in °F. Pass the raw hydrometer reading and
  its temperature; the app does the temperature correction itself.
- TOSNA is 4 Fermaid-O doses: 24h, 48h, 72h, then the 4th at the 1/3 sugar break or day 7,
  whichever comes first. No doses after the 4th. Use `complete_task` to mark a dose done.
- When restocking, reuse the existing `inventory_id` instead of creating a duplicate item.
- Kinds and units come from `get_everything`'s allowed lists. Payer names exactly as in
  `people`.
- Before recording any money (`record_payment`, or `add_purchase` with a price), confirm the
  amount and who paid with Gabe.
- Writes are credited to Gabe automatically (the token says who he is); `paid_by` defaults
  to him.
- There are no edit or delete tools. If something was recorded wrong, tell Gabe to fix it in
  the web UI at http://homebrew.tail94a391.ts.net (or ask Ethan).

## 5. Troubleshooting

- **401**: the token is missing or wrong. Check it was pasted exactly, with `Bearer ` in
  front; otherwise ask Ethan for a new one.
- **421**: wrong host name in the URL. Use exactly `homebrew.tail94a391.ts.net`.
- **Can't connect / timeouts**: Tailscale is off on this computer, or the `homebrew` share
  wasn't accepted. Check the web app opens in a browser.
- **Tools missing in chat**: fully quit and reopen the Claude app; check `node --version`
  is 18 or newer; check the config file is valid JSON.
- **Settings → Connectors fails**: expected. Use the config file in section 3 instead.
