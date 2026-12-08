import os
import io
import sys
import asyncio
import functools
import aiohttp
import discord
from dotenv import load_dotenv
from google import genai
from google.genai import errors as genai_errors
from PIL import Image
from datetime import datetime, timezone, timedelta

load_dotenv()

TW_TZ = timezone(timedelta(hours=8))
GEMINI_API_KEY    = os.environ["GEMINI_API_KEY"]
DISCORD_TOKEN     = os.environ["DISCORD_TOKEN"]
WATCH_CHANNEL_IDS = [int(x) for x in os.environ["WATCH_CHANNEL_IDS"].split(",") if x.strip()]

client_genai = genai.Client(api_key=GEMINI_API_KEY)
SKIP_TAGS = ("preview", "exp", "latest", "tts", "audio", "live", "-image", "lite")
SPOILER_FLAG = 1 << 3  # Discord attachment flag IS_SPOILER
LOOKBACK = timedelta(hours=24)


def _fetch_flash_models() -> list[str]:
    models = sorted(
        [m.name.removeprefix("models/") for m in client_genai.models.list()
         if "flash" in m.name and not any(t in m.name for t in SKIP_TAGS)],
        reverse=True,
    )
    if not models:
        raise RuntimeError("no available Flash models found")
    print(f"[INFO] available Flash models: {models}")
    return models


@functools.cache
def gemini_models() -> tuple[str, ...]:
    """Fetched on first use so importing bot.py makes no network calls."""
    return tuple(_fetch_flash_models())


def build_prompt(date_str: str) -> str:
    return f"""
該圖片為 Wordle 的遊戲截圖。
請從圖片中辨識出今日的答案（全綠的單字），並**嚴格**依照以下格式輸出，不得新增或省略任何欄位：

{date_str}
<英文單字，大寫>
<詞性縮寫> <繁體中文解釋>
<含該單字的英文例句>
<該例句的繁體中文翻譯>
"""

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


def _is_rate_limit(e: Exception) -> bool:
    msg = str(e).upper()
    return "429" in msg or "RESOURCE_EXHAUSTED" in msg or "QUOTA" in msg


async def analyze_image(image_bytes: bytes, date_str: str) -> str:
    image = Image.open(io.BytesIO(image_bytes))
    part = genai.types.Part.from_bytes(data=image_bytes, mime_type=Image.MIME.get(image.format, "image/jpeg"))
    prompt = build_prompt(date_str)
    models = gemini_models()
    for i, model in enumerate(models):
        delay = 10
        while True:
            try:
                r = await asyncio.to_thread(
                    client_genai.models.generate_content,
                    model=model,
                    contents=[prompt, part],
                )
                print(f"[INFO] model used: {model}")
                return r.text.strip()
            except genai_errors.ClientError as e:
                if _is_rate_limit(e):
                    print(f"[WARN] {model} rate limited ({e}), retrying in {delay}s")
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 300)
                else:
                    print(f"[ERROR] {model} client error ({e})")
                    raise
            except genai_errors.ServerError as e:
                has_fallback = i < len(models) - 1
                print(f"[WARN] {model} server error ({e}), {'trying fallback model' if has_fallback else 'no more fallback models'}")
                if not has_fallback:
                    raise
                break


def is_spoiler(attachment: dict) -> bool:
    """Discord marks spoilers with a SPOILER_ filename prefix or the IS_SPOILER flag."""
    return attachment["filename"].startswith("SPOILER_") or bool(attachment.get("flags", 0) & SPOILER_FLAG)


def format_reply(analysis: str, spoiler: bool) -> str:
    body = f"```\n{analysis}\n```"
    return f"||{body}||" if spoiler else body


def image_attachments(msg: dict) -> list[dict]:
    return [a for a in msg.get("attachments", []) if (a.get("content_type") or "").startswith("image/")]


def message_date_str(msg: dict) -> str:
    return datetime.fromisoformat(msg["timestamp"]).astimezone(TW_TZ).strftime("%Y/%m/%d")


def pick_pending(messages: list[dict], bot_id: str, now: datetime) -> list[dict]:
    """From newest-first messages, return user image messages posted after this bot's
    last message and within LOOKBACK, oldest first."""
    pending = []
    for msg in messages:
        if msg.get("author", {}).get("id") == bot_id:
            break
        if datetime.fromisoformat(msg["timestamp"]) < now - LOOKBACK:
            break
        if not msg.get("author", {}).get("bot") and image_attachments(msg):
            pending.append(msg)
    return pending[::-1]


async def process_image(session: aiohttp.ClientSession, url: str, filename: str, date_str: str, spoiler: bool) -> str | None:
    async with session.get(url) as resp:
        if resp.status != 200:
            print(f"[WARN] failed to download image: {filename} (HTTP {resp.status})")
            return None
        image_bytes = await resp.read()
    print(f"[INFO] analyzing image: {filename}")
    return format_reply(await analyze_image(image_bytes, date_str), spoiler)


async def run_once():
    headers = {"Authorization": f"Bot {DISCORD_TOKEN}"}
    now = datetime.now(timezone.utc)
    async with aiohttp.ClientSession(headers=headers) as session:
        async with session.get("https://discord.com/api/v10/users/@me") as resp:
            resp.raise_for_status()
            bot_id = (await resp.json())["id"]
        for channel_id in WATCH_CHANNEL_IDS:
            async with session.get(f"https://discord.com/api/v10/channels/{channel_id}/messages?limit=100") as resp:
                if resp.status != 200:
                    print(f"[WARN] failed to fetch channel {channel_id} messages: HTTP {resp.status}")
                    continue
                messages = await resp.json()

            pending = pick_pending(messages, bot_id, now)
            print(f"[INFO] channel {channel_id}: {len(pending)} image message(s) to process")
            for msg in pending:
                att = image_attachments(msg)[0]
                try:
                    reply = await process_image(session, att["url"], att["filename"], message_date_str(msg), is_spoiler(att))
                except Exception as e:
                    print(f"[ERROR] failed to process message {msg['id']}: {e}")
                    continue
                if not reply:
                    continue
                payload = {"content": reply, "message_reference": {"message_id": msg["id"]}}
                async with session.post(f"https://discord.com/api/v10/channels/{channel_id}/messages", json=payload) as r:
                    ok = r.status == 200
                    print(f"[{'OK' if ok else 'ERROR'}] replied to message {msg['id']}" + ("" if ok else f" (HTTP {r.status})"))


@client.event
async def on_ready():
    print(f"[OK] bot online: {client.user} (ID: {client.user.id})")
    print(f"[INFO] watching channel IDs: {WATCH_CHANNEL_IDS}" if WATCH_CHANNEL_IDS else "[INFO] watching all channels")


@client.event
async def on_message(message: discord.Message):
    if message.author == client.user or (WATCH_CHANNEL_IDS and message.channel.id not in WATCH_CHANNEL_IDS):
        return
    images = [a for a in message.attachments if a.content_type and a.content_type.startswith("image/")]
    if not images:
        return
    date_str = datetime.now(TW_TZ).strftime("%Y/%m/%d")
    async with message.channel.typing():
        async with aiohttp.ClientSession() as session:
            for att in images:
                try:
                    reply = await process_image(session, att.url, att.filename, date_str, att.is_spoiler())
                    if reply:
                        await message.reply(reply)
                except Exception as e:
                    print(f"[ERROR] failed to process image: {e}")


if __name__ == "__main__":
    if "--run_once" in sys.argv:
        asyncio.run(run_once())
    else:
        client.run(DISCORD_TOKEN)
