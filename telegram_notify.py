"""Telegram messages for StockDesk (paper trading alerts and the weekly report).

The bot token and chat id are read from the server's env file (/etc/stockdesk/env) or the process
environment: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (a channel like @mychannel, or -100...).
They are never written to logs. Nothing here places orders.

    python telegram_notify.py test     # sends one test message
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import requests

ENV_FILE = Path(os.getenv("STOCKDESK_ENV", "/etc/stockdesk/env"))


def read_env_file(path: Path | None = None) -> dict:
    """KEY=value lines of the server env file (read fresh each call, the Dhan token changes)."""
    p = path or ENV_FILE
    out = {}
    try:
        for line in p.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    except OSError:
        pass
    return out


def setting(name: str, env: dict | None = None) -> str:
    return (os.getenv(name) or (env if env is not None else read_env_file()).get(name, "")).strip()


def configured(env: dict | None = None) -> bool:
    env = env if env is not None else read_env_file()
    return bool(setting("TELEGRAM_BOT_TOKEN", env) and setting("TELEGRAM_CHAT_ID", env))


def send(text: str, env: dict | None = None, session=None) -> tuple[bool, str]:
    """Send one plain-text message. Returns (ok, short error). The token never appears in the error."""
    env = env if env is not None else read_env_file()
    token, chat = setting("TELEGRAM_BOT_TOKEN", env), setting("TELEGRAM_CHAT_ID", env)
    if not token or not chat:
        return False, "Telegram not set up (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)"
    http = session or requests
    try:
        r = http.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=15,
                      data={"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"})
    except Exception as e:                      # requests errors can contain the URL, so only the type
        return False, f"Telegram not reachable ({type(e).__name__})"
    try:
        j = r.json()
    except ValueError:
        j = {}
    if r.status_code == 200 and j.get("ok"):
        return True, ""
    return False, f"Telegram HTTP {r.status_code}: {str(j.get('description', ''))[:120]}".replace(token, "***")


def inr(x, signed: bool = False) -> str:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return "-"
    s = f"₹{abs(v):,.0f}" if abs(v) >= 100 else f"₹{abs(v):,.2f}"
    if v < 0:
        return "-" + s
    return ("+" + s) if signed and v > 0 else s


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        ok, err = send("StockDesk test message: Telegram alerts are working.")
        print("Sent." if ok else f"Not sent: {err}")
        sys.exit(0 if ok else 1)
    print(__doc__)
