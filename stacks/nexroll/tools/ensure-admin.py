#!/usr/bin/env python3
"""Make sure NeXroll has its admin account, so its own login is on.

NeXroll's first registered account becomes admin and turns login on; until
then /auth/register is open to anything that can reach nexroll:9393 (every
container on proxy-dmz). Komodo's post_deploy runs this inside the container
straight after every deploy, with the admin password on stdin (op inject from
1Password, never on a command line):

    op inject -i admin.tpl | docker exec -i nexroll python3 /tools/ensure-admin.py

- no account yet: register `admin` from 127.0.0.1 with the password on stdin
- accounts exist: register nothing
Either way it then requires auth_enabled = true and exits 1 otherwise, so the
deploy fails (and Komodo alerts) while NeXroll's login is off. The password is
never printed. Stdlib only.
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:9393"
USERNAME = "admin"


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

    if not status.get("auth_enabled"):
        print("ensure-admin: FAIL NeXroll login is OFF (turn it back on in NeXroll's settings); every proxy-dmz "
              "container can change NeXroll until it is back on", file=sys.stderr)
        return 1
    print("ensure-admin: ok, auth_enabled=true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
