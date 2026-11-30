"""Mead Log Discord bot: posts each due task at 6 AM ET; replies feed readings and steps back into the app.

Reply to a task message with:
  - a reading, e.g. "1.040" or "1.040 68F"  -> saved; with no temp, the HA_TEMP_ENTITY sensor's is used (if set)
  - "done"                                  -> logs the step (nutrient, stabilize, ...)
  - "not yet"                               -> on a reminder: ask again in its repeat interval
"""
import datetime as dt
import logging
import os
import re
from typing import Optional, Tuple
from zoneinfo import ZoneInfo

import aiohttp
import discord
from discord.ext import tasks

MEAD_URL = os.environ.get("MEAD_URL", "http://mead-svc:8770")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "http://homebrew.case.local")
HA_URL = os.environ.get("HA_URL", "http://homeassistant-svc:8123")
HA_TEMP_ENTITY = os.environ.get("HA_TEMP_ENTITY", "")  # e.g. sensor.living_room_..._temperature
HA_TOKEN = os.environ.get("HA_TOKEN", "")  # HA long-lived token; unset = no fallback
REPOST_DAYS = 3  # an open task is posted again after this many days
SG_RE = re.compile(r"\b([01]\.\d{3,4})\b")
TEMP_RE = re.compile(r"\b(\d{2,3}(?:\.\d)?)\s*°?\s*f\b", re.I)
BATCH_RE = re.compile(r"\(#(\d+)\)")
REMINDER_RE = re.compile(r"\[r(\d+)\]")
DONE_WORDS = ("done", "did it", "✅")
LATER_WORDS = ("not yet", "later", "no")
# task wording (main.next_action) -> event logged on "done"; first match wins
DONE_EVENTS = [("nutrient", "nutrient"), ("backsweeten", "backsweeten"), ("stabilize", "stabilize"),
               ("bottle", "bottle"), ("rack", "rack")]


def parse_reading(text: str) -> Optional[Tuple[float, Optional[float]]]:
    """'1.040 68F' -> (1.040, 68.0); no gravity -> None."""
    m = SG_RE.search(text)
    if not m:
        return None
    t = TEMP_RE.search(text)
    return float(m.group(1)), float(t.group(1)) if t else None


def ha_temp_f(state: dict) -> Optional[float]:
    """An HA /api/states body -> °F, or None if it's unavailable or not in °F."""
    if state.get("attributes", {}).get("unit_of_measurement") != "°F":
        return None
    try:
        return round(float(state["state"]), 1)
    except (KeyError, TypeError, ValueError):  # "unavailable", "unknown"
        return None


def batch_of(message_text: str) -> Optional[int]:
    m = BATCH_RE.search(message_text)
    return int(m.group(1)) if m else None


def reminder_of(message_text: str) -> Optional[int]:
    m = REMINDER_RE.search(message_text)
    return int(m.group(1)) if m else None


def done_event(task_text: str) -> str:
    low = task_text.lower()
    return next((ev for word, ev in DONE_EVENTS if word in low), "note")


def task_message(t: dict) -> str:
    last = f"Last reading {t['last_sg']:.3f} on {t['last_date']}." if t["last_sg"] else "No readings yet."
    link = f" Guide: <{t['link']}>" if t["link"] else ""
    if t.get("reminder"):
        again = f"in {t['every_days']} day{'s' if t['every_days'] != 1 else ''}" if t.get("every_days") else "tomorrow"
        reply = f"Reply `done`, or `not yet` to be reminded {again}. [r{t['reminder']}]"
    else:
        reply = "Reply with a reading (`1.040 68F`), `done`, or `not yet` to push it to tomorrow."
    return (f"🍯 **{t['name']}** (#{t['batch_id']}): {t['task']}\n{last}{link}\n"
            f"{reply} <{PUBLIC_URL}/batch/{t['batch_id']}>")


def main():
    logging.basicConfig(level=logging.INFO)
    log = logging.getLogger("mead-bot")
    token = os.environ["DISCORD_BOT_TOKEN"]
    channel_id = int(os.environ["CHANNEL_ID"])
    allowed = {int(u) for u in os.environ["ALLOWED_USER_IDS"].split(",") if u.strip()}
    # No privileged Message Content intent (it's off for the Tars bot): Discord still shows a bot messages
    # that mention it, and a reply pings the original author by default, so replies to tasks are readable.
    client = discord.Client(intents=discord.Intents.default())
    http: Optional[aiohttp.ClientSession] = None

    async def room_temp() -> Optional[float]:
        if not (HA_TOKEN and HA_TEMP_ENTITY):
            return None
        try:
            async with http.get(f"{HA_URL}/api/states/{HA_TEMP_ENTITY}", timeout=aiohttp.ClientTimeout(total=5),
                                headers={"Authorization": f"Bearer {HA_TOKEN}"}) as r:
                return ha_temp_f(await r.json()) if r.status == 200 else None
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            log.warning("HA temp lookup failed: %s", e)
            return None

    async def save_reading(bid: int, sg: float, temp: Optional[float], note: str) -> str:
        from_ha = temp is None and (temp := await room_temp()) is not None
        if from_ha:
            note += " (temp from HA)"
        data = {"sg": f"{sg:.3f}", "temp_f": "" if temp is None else str(temp), "note": note,
                "taken_on": dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()}
        async with http.post(f"{MEAD_URL}/batch/{bid}/reading", data=data, allow_redirects=False) as r:
            if r.status != 303:
                return f"⚠️ Not saved: {(await r.text())[:200]}"
        async with http.get(f"{MEAD_URL}/api/batch/{bid}") as r:
            b = await r.json()
        abv = f", ABV {b['abv']}%" if b["abv"] is not None else ""
        nxt = f"\nNext: {b['task']}" if b["task"] else ""
        where = f" at {temp:g}°F{' (room temp from HA)' if from_ha else ''}" if temp else ""
        return f"✅ Saved {sg:.3f}{where} for **{b['name']}**{abv}.{nxt}"

    @tasks.loop(time=dt.time(6, 0, tzinfo=ZoneInfo("America/New_York")))
    async def post_tasks():
        channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
        since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=REPOST_DAYS)
        recent = [m.content async for m in channel.history(after=since, limit=200) if m.author == client.user]
        async with http.get(f"{MEAD_URL}/api/tasks") as r:
            todo = [t for t in await r.json() if t["due"]]
        for t in todo:
            if any(f"(#{t['batch_id']})" in c and t["task"] in c for c in recent):
                continue
            await channel.send(task_message(t))
        log.info("posted tasks: %d due", len(todo))

    @client.event
    async def on_ready():
        nonlocal http
        http = http or aiohttp.ClientSession()
        log.info("logged in as %s", client.user)
        if not post_tasks.is_running():
            post_tasks.start()
            await post_tasks()  # catch up after a restart; the repost window keeps this from spamming

    @client.event
    async def on_message(msg: discord.Message):
        if msg.author.id not in allowed or msg.channel.id != channel_id or not msg.reference:
            return
        ref = msg.reference.resolved or await msg.channel.fetch_message(msg.reference.message_id)
        if ref.author != client.user or not (bid := batch_of(ref.content)):
            return
        if not msg.content.strip():
            await msg.reply("I can't see replies with the @ mention turned off — reply again with it on (the default).")
            return
        said = msg.content.strip().lower()
        if (rid := reminder_of(ref.content)) and (said in DONE_WORDS or said in LATER_WORDS):
            action = "done" if said in DONE_WORDS else "later"
            async with http.post(f"{MEAD_URL}/batch/{bid}/reminder/{rid}/{action}", allow_redirects=False) as r:
                ok = r.status == 303
            await msg.reply(("✅ Done, logged." if action == "done" else "👍 I'll ask again.") if ok
                            else "⚠️ Couldn't update that reminder (already done?).")
            return
        reading = parse_reading(msg.content)
        if reading:
            await msg.reply(await save_reading(bid, *reading, note="via Discord"))
        elif said in LATER_WORDS:
            async with http.post(f"{MEAD_URL}/batch/{bid}/snooze", allow_redirects=False) as r:
                ok = r.status == 303
            await msg.reply("👍 Pushed to tomorrow." if ok else "⚠️ Couldn't push that.")
        elif said in DONE_WORDS:
            task = ref.content.split(": ", 1)[-1].split("\n")[0]
            kind = done_event(task)
            async with http.post(f"{MEAD_URL}/batch/{bid}/event", allow_redirects=False,
                                 data={"kind": kind, "note": f"Done via Discord: {task}"}) as r:
                ok = r.status == 303
            await msg.reply(f"✅ Logged **{kind}**." if ok else "⚠️ Couldn't log that.")
        else:
            await msg.reply("Reply with a reading like `1.040` (optionally `68F`), `done`, or `not yet`.")

    client.run(token, log_handler=None)


if __name__ == "__main__":
    main()
