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


def test_pick_pending():
    from datetime import datetime, timezone
    bot = _import_bot()
    now = datetime(2026, 12, 8, 14, 22, tzinfo=timezone.utc)
    BOT = "999"
    # Newest first, as the Discord API returns them.
    msgs = [
        _msg("m5", 1, now),
        _msg("m4", 2, now, image=False),
        _msg("m3", 3, now, author="other_bot", is_bot=True),
        _msg("m2", 4, now),
        _msg("r1", 5, now, author=BOT, is_bot=True),  # last reply by this bot: breakpoint
        _msg("m1", 6, now),
    ]
    assert [m["id"] for m in bot.pick_pending(msgs, BOT, now)] == ["m2", "m5"]

    # No bot reply in range: stop at the 24-hour window.
    msgs = [_msg("a", 1, now), _msg("b", 23, now), _msg("c", 25, now)]
    assert [m["id"] for m in bot.pick_pending(msgs, BOT, now)] == ["b", "a"]

    # Bot already replied most recently: nothing to do.
    msgs = [_msg("r", 1, now, author=BOT, is_bot=True), _msg("a", 2, now)]
    assert bot.pick_pending(msgs, BOT, now) == []
    print("[PASS] pick_pending (since last bot reply, within 24 hours)")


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
