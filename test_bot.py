"""
Local test script — no API key required, no external requests made.
Run this after editing bot.py and before every push.
"""
import io
import subprocess
import sys


def test_syntax():
    result = subprocess.run(
        [sys.executable, "-m", "py_compile", "bot.py"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"Syntax error:\n{result.stderr}"
    print("[PASS] syntax check")


def test_imports_and_image_part():
    from google import genai
    from google.genai import errors as genai_errors
    from PIL import Image

    assert issubclass(genai_errors.ServerError, Exception)

    img = Image.new("RGB", (100, 100), color="white")
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    image_bytes = buf.getvalue()

    image = Image.open(io.BytesIO(image_bytes))
    mime_type = Image.MIME.get(image.format, "image/jpeg")
    image_part = genai.types.Part.from_bytes(data=image_bytes, mime_type=mime_type)

    assert mime_type == "image/jpeg"
    assert image_part is not None
    print(f"[PASS] imports and Part.from_bytes (mime_type={mime_type})")


def test_dotenv_import():
    from dotenv import load_dotenv
    assert callable(load_dotenv)
    print("[PASS] python-dotenv import")


def _load_env():
    """Load .env and return True if it exists, False otherwise."""
    from pathlib import Path
    from dotenv import load_dotenv
    if not Path(".env").exists():
        return False
    load_dotenv()
    return True


def test_gemini_connectivity():
    import os
    from google import genai

    if not _load_env():
        print("[SKIP] Gemini connectivity — .env not found")
        return

    assert os.environ.get("GEMINI_API_KEY"), "GEMINI_API_KEY is missing or empty in .env"
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    models = list(client.models.list())
    assert any("gemini" in m.name for m in models), "No Gemini models found"
    print(f"[PASS] Gemini API reachable ({len(models)} models available)")


def test_fetch_flash_models_diagnostic():
    """Print raw model data to diagnose filtering issues — always passes."""
    import os
    from google import genai

    if not _load_env():
        print("[SKIP] flash models diagnostic — .env not found")
        return

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    all_models = list(client.models.list())
    flash_candidates = [m for m in all_models if "flash" in m.name.lower()]
    print(f"[DIAG] total models: {len(all_models)}")
    print(f"[DIAG] flash candidates ({len(flash_candidates)}):")
    for m in flash_candidates:
        methods = getattr(m, "supported_generation_methods", [])
        print(f"  name={m.name!r}  methods={methods}")


def test_fetch_flash_models():
    """_fetch_flash_models() must return at least one usable model."""
    if not _load_env():
        print("[SKIP] fetch flash models — .env not found")
        return

    from bot import _fetch_flash_models
    result = _fetch_flash_models()
    assert result, (
        "No stable Flash models found — "
        "see [DIAG] output above to fix SKIP_TAGS in _fetch_flash_models()"
    )
    print(f"[PASS] fetch flash models: {result}")


def test_discord_connectivity():
    import os
    import requests

    if not _load_env():
        print("[SKIP] Discord connectivity — .env not found")
        return

    assert os.environ.get("DISCORD_TOKEN"), "DISCORD_TOKEN is missing or empty in .env"
    resp = requests.get(
        "https://discord.com/api/v10/users/@me",
        headers={"Authorization": f"Bot {os.environ['DISCORD_TOKEN']}"},
        timeout=10,
    )
    assert resp.status_code == 200, f"Discord token invalid (HTTP {resp.status_code})"
    print(f"[PASS] Discord token valid (bot: {resp.json().get('username', '?')})")


def _import_bot():
    """Import bot.py with dummy env vars; importing must not hit the network."""
    import os
    for k in ("DISCORD_TOKEN", "GEMINI_API_KEY", "WATCH_CHANNEL_IDS"):
        os.environ.setdefault(k, "0" if k == "WATCH_CHANNEL_IDS" else "dummy")
    import bot
    return bot


def test_is_spoiler():
    bot = _import_bot()
    assert bot.is_spoiler({"filename": "SPOILER_a.jpg"})
    assert bot.is_spoiler({"filename": "image0.jpg", "flags": 8})
    assert bot.is_spoiler({"filename": "image0.jpg", "flags": 8 | 32})
    assert not bot.is_spoiler({"filename": "image0.jpg", "flags": 32})
    assert not bot.is_spoiler({"filename": "image0.jpg"})
    assert bot.format_reply("X", True) == "||```\nX\n```||"
    assert bot.format_reply("X", False) == "```\nX\n```"
    print("[PASS] spoiler detection (filename prefix or IS_SPOILER flag)")


def _msg(mid, hours_ago, now, author="u1", is_bot=False, image=True):
    from datetime import timedelta
    return {
        "id": mid,
        "timestamp": (now - timedelta(hours=hours_ago)).isoformat(),
        "author": {"id": author, "bot": is_bot},
        "attachments": [{"filename": f"{mid}.jpg", "content_type": "image/jpeg", "url": "u"}] if image else [],
    }


def _bot_reply(mid, hours_ago, now, bot_id, replied_to=None, content="```\nX\n```"):
    m = _msg(mid, hours_ago, now, author=bot_id, is_bot=True, image=False)
    m["content"] = content
    if replied_to is not None:
        m["referenced_message"] = replied_to
    return m


def test_pick_pending():
    from datetime import datetime, timezone
    bot = _import_bot()
    BOT = "999"
    # 2026-12-10 14:00 UTC = 2026-12-10 22:00 Taiwan time.
    now = datetime(2026, 12, 10, 14, 0, tzinfo=timezone.utc)

    # Newest first, as the Discord API returns them. Hours ago -> Taiwan date:
    # 1h, 3h -> 12/10 (21:00, 19:00); 23h, 25h -> 12/09 (23:00, 21:00).
    msgs = [
        _msg("d10_late", 1, now),
        _msg("other_bot", 2, now, author="77", is_bot=True),
        _msg("d10_early", 3, now),
        _msg("d10_text", 4, now, image=False),
        _msg("d09_late", 23, now),
        _msg("d09_early", 25, now),
    ]
    picked = [m["id"] for m in bot.pick_pending(msgs, BOT, now)]
    assert picked == ["d09_late", "d10_late"], picked

    # A date the bot already answered (detected via referenced_message) is skipped.
    answered = _bot_reply("r", 22, now, BOT, replied_to=_msg("d09_early", 25, now))
    msgs2 = msgs[:4] + [answered] + msgs[4:]
    assert [m["id"] for m in bot.pick_pending(msgs2, BOT, now)] == ["d10_late"]

    # Fallback: date found in the reply content (spoiler-wrapped).
    answered = _bot_reply("r", 2, now, BOT, content="||```\n2026/12/10\nCRANE\n```||")
    msgs3 = [msgs[0], answered] + msgs[1:]
    assert [m["id"] for m in bot.pick_pending(msgs3, BOT, now)] == ["d09_late"]

    # Messages older than LOOKBACK are ignored.
    old = [_msg("old", 49, now)]
    assert bot.pick_pending(old, BOT, now) == []
    print("[PASS] pick_pending (one reply per Taiwan date, latest message, skip answered)")


def test_rate_limit_action():
    bot = _import_bot()
    zero = "429 RESOURCE_EXHAUSTED. Quota exceeded for metric: x, limit: 0, model: m. {'retryDelay': '46992s'}"
    daily = "429 RESOURCE_EXHAUSTED. limit: 20, model: m. Please retry in 13h3m12.29s. {'retryDelay': '46992s'}"
    minute = "429 RESOURCE_EXHAUSTED. limit: 10, model: m. Please retry in 17.5s. {'retryDelay': '17s'}"
    unknown = "429 RESOURCE_EXHAUSTED. too many requests"
    assert bot.rate_limit_action(zero) == ("skip", 0)
    assert bot.rate_limit_action(daily) == ("skip", 0)
    assert bot.rate_limit_action(minute) == ("retry", 18)
    assert bot.rate_limit_action(unknown) == ("retry", bot.DEFAULT_RETRY_DELAY)
    print("[PASS] rate_limit_action (skip unusable models, retry short waits)")


def test_message_date_str():
    bot = _import_bot()
    # 2026-12-07 23:30 Taiwan time, posted the night before the run.
    assert bot.message_date_str({"timestamp": "2026-12-07T15:30:00+00:00"}) == "2026/12/07"
    assert bot.message_date_str({"timestamp": "2026-12-07T16:30:00+00:00"}) == "2026/12/08"
    print("[PASS] message_date_str uses the message's Taiwan date")


if __name__ == "__main__":
    tests = [
        test_syntax,
        test_imports_and_image_part,
        test_dotenv_import,
        test_is_spoiler,
        test_pick_pending,
        test_rate_limit_action,
        test_message_date_str,
        test_gemini_connectivity,
        test_fetch_flash_models_diagnostic,
        test_fetch_flash_models,
        test_discord_connectivity,
    ]
    failed = 0
    for t in tests:
        try:
            t()
        except Exception as e:
            print(f"[FAIL] {t.__name__}: {e}")
            failed += 1
    if failed:
        print(f"\n{failed} test(s) failed. Fix before pushing.")
        sys.exit(1)
    else:
        print("\nAll tests passed. Safe to push.")
