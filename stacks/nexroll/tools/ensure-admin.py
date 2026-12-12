#!/usr/bin/env python3
"""Make sure NeXroll has its admin account, so its own login is on.

NeXroll's first registered account becomes admin and turns login on; until
then /auth/register is open to anything that can reach nexroll:9393 (every
container on proxy-dmz). Komodo's post_deploy runs this inside the container
straight after every deploy, with the admin password on stdin (op inject from
1Password, never on a command line):

    op inject -i admin.tpl | docker exec -i nexroll python3 /tools/ensure-admin.py

- no account yet: register `admin` from 127.0.0.1 with the password on stdin
- accounts exist: register nothing, but prove the existing admin is ours
Then, either way, it requires (exit 1 otherwise):
  - /auth/status: auth_enabled true and allow_registration false
  - users table (nexroll.db opened read-only): the admin-role users are exactly
    {admin}, and admin's `user_registered` audit row came from 127.0.0.1 (this
    script). A container that raced post_deploy to /auth/register fails this.
It never logs in to check the password: NeXroll locks an account after failed
logins, so a 1Password/NeXroll mismatch would lock the admin out.

A failure fails the Komodo deploy (the Update shows it red). Nothing alerts on a
failed deploy today, so check the Update after each deploy (docs/services/nexroll.md).
The password is never printed. Stdlib only.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:9393"
USERNAME = "admin"
DB = "file:/data/nexroll.db?mode=ro"


def call(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as err:
        try:
            detail = json.loads(err.read() or b"{}")
        except ValueError:
            detail = {}
        return err.code, detail


def main() -> int:
    password = sys.stdin.read().strip()   # read it all first: op inject must not hit a closed pipe
    for _ in range(45):                    # up to ~90 s for uvicorn to come up
        try:
            if call("GET", "/health")[0] == 200:
                break
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(2)
    else:
        print("ensure-admin: NeXroll did not answer /health within 90 s", file=sys.stderr)
        return 1

    _, status = call("GET", "/auth/status")
    if not status.get("users_exist"):
        if len(password) < 8:
            print("ensure-admin: no admin yet and no usable password on stdin", file=sys.stderr)
            return 1
        code, body = call("POST", "/auth/register", {"username": USERNAME, "password": password})
        if code != 200:
            print(f"ensure-admin: register failed ({code}): {body.get('detail', body)}", file=sys.stderr)
            return 1
        print(f"ensure-admin: registered '{USERNAME}' as {body.get('user', {}).get('role')}")
        _, status = call("GET", "/auth/status")
    else:
        print("ensure-admin: an account already exists, nothing registered")

    problems = []
    if not status.get("auth_enabled"):
        problems.append("NeXroll login is OFF (turn it back on in NeXroll's settings); every "
                        "proxy-dmz container can change NeXroll until it is back on")
    if status.get("allow_registration"):
        problems.append("open registration is ON: anyone reaching nexroll:9393 can make an account")
    problems += check_accounts()
    if problems:
        for p in problems:
            print(f"ensure-admin: FAIL {p}", file=sys.stderr)
        return 1
    print("ensure-admin: ok, auth_enabled=true, registration closed, sole admin 'admin' registered from 127.0.0.1")
    return 0


def check_accounts() -> list[str]:
    """Admin-role users are exactly {admin}, and admin was registered from 127.0.0.1."""
    try:
        con = sqlite3.connect(DB, uri=True, timeout=10)
        try:
            admins = {r[0] for r in con.execute("SELECT username FROM users WHERE role = 'admin'")}
            origins = [r[0] for r in con.execute(
                "SELECT ip_address FROM auth_audit_logs WHERE event_type = 'user_registered' "
                "AND username = ? ORDER BY id", (USERNAME,))]
        finally:
            con.close()
    except sqlite3.Error as err:
        return [f"cannot read /data/nexroll.db read-only: {err}"]
    problems = []
    if admins != {USERNAME}:
        problems.append(f"admin-role accounts are {sorted(admins)}, expected ['{USERNAME}'] "
                        "(an account this script did not create may hold admin)")
    if not origins or any(ip != "127.0.0.1" for ip in origins):
        problems.append(f"'{USERNAME}' was registered from {origins or 'nowhere on record'}, "
                        "not 127.0.0.1 (this script)")
    return problems

if __name__ == "__main__":
    sys.exit(main())
