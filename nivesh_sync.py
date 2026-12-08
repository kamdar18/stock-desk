"""
Dhan token Nivesh (trade-pilot) mathi aapoaap le che ane /etc/stockdesk/env ma muke che.

Nivesh e j server par chale che ane Dhan token ne pote taazu rakhe che (encrypted SQLite).
Aa script root tarike cron thi dar 30 minute chale che — tamare token paste karvo nahi pade.
Rit e j che je nifty_analyzer/nivesh_token.py vapre che.

Haath thi:  /opt/stockdesk/venv/bin/python /opt/stockdesk/nivesh_sync.py
"""
import glob
import os
import pwd
import sqlite3
import sys
from datetime import datetime

ENV_FILE = "/etc/stockdesk/env"
NIVESH_ENV = os.environ.get("NIVESH_ENV", "/root/trade-pilot/backend/.env")
NIVESH_DB = os.environ.get("NIVESH_DB", "/root/trade-pilot/backend/data/dev.sqlite3")


def locate():
    env, db = NIVESH_ENV, NIVESH_DB
    if not os.path.exists(db):
        found = sorted(glob.glob("/root/*/backend/data/*.sqlite3") + glob.glob("/opt/*/backend/data/*.sqlite3"))
        if found:
            db = found[0]
            env = os.path.join(os.path.dirname(os.path.dirname(db)), ".env")
    return env, db


def encryption_key(env_path):
    key = None
    if os.path.exists(env_path):
        for line in open(env_path, encoding="utf-8"):
            line = line.strip()
            if line.startswith("TOKEN_ENCRYPTION_KEY="):
                key = line.split("=", 1)[1].strip().strip('"').strip("'")
    return bytes.fromhex(key or "0123456789abcdef" * 4)   # Nivesh no default


def decrypt(payload, key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    prefix, iv, tag, data = payload.split(":")
    if prefix != "gcm":
        raise ValueError("Nivesh token format olkhayu nahi")
    return AESGCM(key).decrypt(bytes.fromhex(iv), bytes.fromhex(data) + bytes.fromhex(tag), None).decode()


def read_token():
    env, db = locate()
    if not os.path.exists(db):
        raise FileNotFoundError(f"Nivesh database na malyo ({db})")
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
    try:
        row = con.execute(
            "SELECT client_id, encrypted_access_token, token_expires_at FROM broker_accounts "
            "WHERE broker='DHAN' AND is_active=1 AND encrypted_access_token != '' "
            "ORDER BY updated_at DESC LIMIT 1").fetchone()
    finally:
        con.close()
    if not row:
        raise RuntimeError("Nivesh ma koi chalu Dhan account nathi (Nivesh app ma Dhan connect karo).")
    cid, enc, exp = row
    return str(cid), decrypt(enc, encryption_key(env)), exp


def read_env():
    d = {}
    if os.path.exists(ENV_FILE):
        for line in open(ENV_FILE, encoding="utf-8"):
            if "=" in line:
                k, v = line.rstrip("\n").split("=", 1)
                d[k] = v
    return d


def write_env(d):
    tmp = ENV_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("".join(f"{k}={v}\n" for k, v in d.items()))
    os.chmod(tmp, 0o600)
    try:
        u = pwd.getpwnam("stock")
        os.chown(tmp, u.pw_uid, u.pw_gid)
    except KeyError:
        pass
    os.replace(tmp, ENV_FILE)


def main():
    try:
        cid, tok, exp = read_token()
    except Exception as e:
        print(f"Nivesh token NA malyu: {e}")
        return 1
    d = read_env()
    if d.get("DHAN_ACCESS_TOKEN") == tok and d.get("DHAN_CLIENT_ID") == cid:
        print(f"Token pehle thi taazu che (Nivesh expiry {exp}).")
        return 0
    d["DHAN_CLIENT_ID"], d["DHAN_ACCESS_TOKEN"] = cid, tok
    d["TOKEN_UPDATED"] = f"{datetime.now():%Y-%m-%d %H:%M} (Nivesh thi aapoaap, expiry {exp})"
    write_env(d)
    print(f"Dhan token Nivesh mathi set thayu: client {cid[:3]}***, expiry {exp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
