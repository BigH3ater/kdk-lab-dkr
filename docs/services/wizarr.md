---
title: Wizarr
host: kdk-dkr-dmz-01
stack: wizarr
tier: dmz
status: live
storage: yes
secrets: [wizarr-ldap, lldap-admin, jellyfin-api-wizarr, jellyfin-api-wizarr-sync]
updated: 2026-12-29
tags: [homelab/stack, tier/dmz, status/live]
---

# Wizarr (wizarr.kmkdp.com)

Jellyfin invite manager: issues `https://wizarr.kmkdp.com/j/<CODE>` links, and on an
accepted invite creates an **lldap** account (`uid=<name>,ou=people,dc=kmkdp,dc=com`)
plus a **Jellyfin** account, then runs the invitee through the onboarding wizard.
Internet-facing via the Cloudflare tunnel, with **path-scoped public exposure**: only
the invitee paths are reachable without auth; the admin portal is behind Authelia.

**Related:** [[kdk-dkr-dmz-01]] · [[dmz-proxy]] · [[identity]] · [[jellyfin]] · [[seerr]] · [[media]]

## At a glance

| Field | Value |
|---|---|
| Purpose | Jellyfin invites + onboarding; creates lldap + Jellyfin accounts |
| Status | 🟢 Live — invitee paths open; admin = Authelia login only (`DISABLE_BUILTIN_AUTH=true`, group `wizarr-admin`, 2FA); Wizarr's native OIDC is still "Planned" upstream (V4) |
| Host | [[kdk-dkr-dmz-01]] (192.168.191.20) |
| Endpoint | `https://wizarr.kmkdp.com` (public invitee paths; admin behind Authelia) |
| Image | `kdk/wizarr:v2026.12.2-kdk1`, built on the host from `ghcr.io/wizarrrr/wizarr:v2026.12.2@sha256:078d754c15b2f0ea64c0930884e7c183da81df7a104d84e2d9029902805dacef` + an `apk upgrade` ([Local image](#local-image)); lldap create needs ≥ 2026.10.0 (sends cn/sn, lowercases uids), the existing-user refusal ≥ 2026.12.0 |
| Deploy | Komodo stack `wizarr` (git-linked, `run_build = true`, `auto_pull = false`) on kdk-dkr-dmz-01 |
| Storage | `/mnt/appdata/wizarr` → `/data/database` (sqlite `database.db` + `secrets.json` + `sessions/`, ~2.2 MB) |
| Blast radius | No new invites / onboarding; existing Jellyfin/Seerr users unaffected |

## Public-path allowlist (why these paths are open)

The DMZ Traefik splits `wizarr.kmkdp.com` into two routers sharing one service
(port 5690). The **public** router matches `Host` **and** the invitee-path allowlist
below (no auth, priority 100); the **admin** router matches `Host` only (ForwardAuth →
Authelia, priority 1) and so catches everything else. Higher priority wins, so an
allowlisted path skips auth and every other path is forced through `sso.kmkdp.com`.

Allowlist (Traefik `PathRegexp`, matches the **path only** — query strings are
irrelevant to Traefik, so the Authelia-doc `([/?].*)?` forms are reduced to `(/.*)?`):

| Regex | Covers |
|---|---|
| `^/j(/.*)?$` | invite links `/j/<CODE>` (and `/j/<CODE>/password`) |
| `^/join(/.*)?$` | enter-invite-code page + POST join |
| `^/invitation/process(/.*)?$` | invitation processing POST |
| `^/plex/callback(/.*)?$` | Plex OAuth callback (harmless; this is a Jellyfin server) |
| `^/wizard(/.*)?$` | onboarding wizard |
| `^/reset/.+$` | password-reset links (`/reset/<code>`) |
| `^/static(/.*)?$` | JS/CSS/PWA manifest + icons |
| `^/image-proxy(/.*)?$` | poster/image proxy |
| `^/cinema-posters(/.*)?$` | onboarding poster wall |
| `^/favicon\.ico$` | favicon |

Source: Wizarr's SSO docs (`docs.wizarr.dev/using-wizarr/single-sign-on-sso`),
cross-checked against the public blueprint (`wizarrrr/wizarr`,
`app/blueprints/public/routes.py`). **Never** allowlisted:

- **`/login`** — with `DISABLE_BUILTIN_AUTH=true` whoever reaches it is signed in as
  admin, so it must never be on the public router. We run `DISABLE_BUILTIN_AUTH=true`
  behind Authelia (group `wizarr-admin`, 2FA): the Authelia login is the admin login (second
  layer) **and** keep `/login` behind Authelia.
- **`/api`** — invitations don't need it; keeping it private avoids exposing the API docs.
- **`/setup`** — first-run setup is treated as **admin-only** here (behind Authelia),
  not public.

In the compose file every regex anchor `$` is written `$$` because docker compose
interpolates a lone `$`; `docker compose config` shows the single `$` that Traefik
receives.

## Verify

```bash
curl -sI https://wizarr.kmkdp.com/j/TEST      # 200/302 from Wizarr (invite path, no SSO)
curl -sI https://wizarr.kmkdp.com/admin       # 302 -> sso.kmkdp.com (Authelia)
curl -sI https://wizarr.kmkdp.com/login       # 302 -> sso.kmkdp.com
curl -sI 'https://wizarr.kmkdp.com/api/users' # 302 -> sso.kmkdp.com
```
Komodo shows `wizarr` **Deployed / running** on kdk-dkr-dmz-01; `wizarr.kmkdp.com`
resolves to `192.168.191.20` (derived by `dns-reconcile` from the Host() label + the
stack's server — moving the stack moved the record).

## Troubleshooting

| Problem | Cause | Command to validate |
|---|---|---|
| Invite link 302s to SSO | path not in the public allowlist (or admin router won priority) | `docker inspect wizarr` labels — public router priority `100`, rule has the `PathRegexp` for `/j` |
| Admin portal reachable without login | public allowlist too broad / forwardauth missing | admin router has `middlewares=wizarr-auth` → `http://authelia:9091/api/authz/forward-auth` |
| Invited user cannot log in via LDAP/SSO | invite not yet reconciled (no jellyfin-users group / default Jellyfin provider / not in Seerr) | wait for the next `:07/:22/:37/:52` `wizarr-sync` run, or run the Procedure now |
| lldap create fails on invite | Wizarr < 2026.10.0 (no cn/sn, mixed-case uid) | image is `v2026.12.2`; check Wizarr logs for the lldap error |
| Invitee sees "This username is already taken. Choose another username." | the name already exists in lldap (any branch under the user base, any letter case); Wizarr refused it and changed nothing | expected: they pick another name. A refusal inside `create_user()` (race with the pre-check) logs the DN: `ssh kdkadmin@192.168.191.20 'sudo docker logs wizarr 2>&1 \| grep "Not creating LDAP user"'` |
| Komodo deploy fails at the build step | a base-image bump changed upstream's LDAP client (the Dockerfile's `sha256sum -c` of `client.py` against the reviewed fixture), or `apk upgrade` could not reach `dl-cdn.alpinelinux.org` | the old container keeps running; see [Local image](#local-image) |
| Invitees get "Too many attempts. Wait N seconds" (429) | Wizarr's own rate limits (on since v2026.12.0) count every visitor as Traefik's IP while `TRUST_PROXY_HEADERS` is unset: 20/min per route on `/join`, `/invitation/process`, `/j/<code>/password`, 50/min on `/j/<code>`, 10/min on `/reset/<code>`, shared by everyone | wait for the window; `ssh kdkadmin@192.168.191.20 'sudo docker logs wizarr 2>&1 \| grep -c TRUST_PROXY_HEADERS'` shows the shared-IP warning; see the PR #712 owner decision |
| Log: `WARNING ❌ Failed to fetch manifest from https://update.wizarr.dev ... NameResolutionError` (at start and every 24 h) | expected: both Wizarr networks are `internal`, so the container has no egress and Docker's DNS does not resolve outside names (posture W7). The update check (`app/tasks/update_check.py`) is always scheduled, its URL is hardcoded and no env var turns it off; the only loss is the in-app "update available" notice (Renovate covers updates) | `ssh kdkadmin@192.168.191.20 'sudo docker network inspect wizarr-ingress identity_ldap --format "{{.Name}} internal={{.Internal}}"'`; do not add egress for it |
| 530/502 from the tunnel | CF public hostname missing/origin-server-name wrong | add `wizarr.kmkdp.com` → `https://traefik:8443` (the `tunnel` entrypoint; only the `wizarr-public` router listens there, admin paths 404 off-LAN), TLS origin server name = `wizarr.kmkdp.com` |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | [[dmz-proxy]] + Cloudflare tunnel | ingress + public access |
| Needs | [[identity]] (Authelia + lldap) | admin ForwardAuth; invite-created directory accounts |
| Needs | [[jellyfin]] | the media server invites grant access to |
| Needed by | [[jellyfin]], [[seerr]] | new household users (via `wizarr-sync`) |

## Observability

No dashboard. kdk-mon-01 probes `https://wizarr.kmkdp.com/favicon.ico` (the `wizarr-public` router, no Authelia; strict 2xx), so a dead app pages `EndpointDown`; the `wizarr-sync` run pages
Pushover on error (and on any change it made).

## Architecture

Single container on `proxy-dmz` (port 5690) and the internal `identity_ldap` network, where
`lldap.kmkdp.com` resolves to lldap for LDAPS :6360 (since 2026-10-28; lldap is no longer on
`proxy-dmz`, and [[identity]] creates the network, so deploy identity first). The DMZ Traefik host-routes two routers to
it: `wizarr-public` (invitee allowlist, no auth, priority 100) and `wizarr-admin`
(ForwardAuth → `authelia:9091`, priority 1). `DISABLE_BUILTIN_AUTH=true`: the Authelia login is Wizarr's
own admin login as a second layer behind Authelia. Data on `/mnt/appdata/wizarr`.

## Configuration

| Path / setting | What it is |
|---|---|
| `stacks/wizarr/compose.yaml` | local build + tag, volume, both Traefik routers + `wizarr-auth` middleware |
| `stacks/wizarr/Dockerfile` | upstream pin (`FROM`), the `apk upgrade` layer and the build-time check of upstream's LDAP fix |
| `DISABLE_BUILTIN_AUTH=true` | proxy SSO: Authelia (group `wizarr-admin`, 2FA) is the admin login; Wizarr runs on the Traefik-only `wizarr-ingress` network so nothing else can reach `/login` |
| Wizarr → Settings → LDAP | stored in Wizarr's DB (not git); see the table below |
| `stacks/wizarr-sync/` | the invite-reconcile one-shot (below) |

### Wizarr → LLDAP (invites create directory accounts)

Wizarr creates the **lldap user** on an accepted invite, then the Jellyfin account.
Settings → LDAP (stored in Wizarr's own DB, not in git):

| Field | Value |
|---|---|
| Server URL | `ldaps://lldap.kmkdp.com:6360` (Use TLS on, Verify certificate **on**: LE wildcard; name via the `identity_ldap` network alias) |
| Base DN | `dc=kmkdp,dc=com` |
| Service account DN | `uid=wizarr,ou=people,dc=kmkdp,dc=com` (member of **`lldap_admin`** since 2026-10-29, because lldap's `lldap_password_manager` cannot create users; password `op://kdk-cluster/wizarr-ldap/password`). An admin bind can rewrite any account, which is why the image must keep upstream's refusal of existing entries (≥ 2026.12.0, checked at build) |
| User base DN / filter / attrs | `ou=people,dc=kmkdp,dc=com` · `(uid={username})` · `uid` · `mail` · object class `person` |
| Group base DN / class / member attr | `ou=groups,dc=kmkdp,dc=com` · `groupOfUniqueNames` · `uniqueMember` |
| Admin LDAP bind | off (Wizarr admin stays local) |

**Group caveat:** Wizarr never adds the new user to a group, so the Jellyfin LDAP plugin
(members of `jellyfin-users` only) and the group-based Authelia rules reject them until
they are added. This is now reconciled automatically by `wizarr-sync` (below) — no manual
`users.kmkdp.com` step.

## Local image

**Why it is a local build.** Until v2026.12.0, upstream `LDAPClient.create_user()`
(`app/services/ldap/client.py`) looked up the invitee's DN and, if it already existed,
called `_update_existing_user()`: the entry's `mail` was replaced and its password reset
(RFC 3062) to what the invitee typed. Our bind is `lldap_admin`, so anyone with a valid
invite code could reset any directory password (security review 2026-11-07, finding
F1, in the vault). The lab carried a local patch (`patches/0001`) from 2026-11-07 to
2026-12-28. Upstream fixed the same thing in v2026.12.0
([GHSA-6hqr-cjjg-c9v7](https://github.com/wizarrrr/wizarr/security/advisories/GHSA-6hqr-cjjg-c9v7)),
so the patch was dropped at v2026.12.2. The build stays local for the `apk upgrade`
layer below.

**Upstream's fix (what the build checks).** `create_user()` now calls
`_existing_user_dn()`, which searches the whole user base (SUBTREE) for the username
attribute and the login filter, as typed and in lowercase. On a hit it logs `Not
creating LDAP user <name>: entry <dn> already exists` at WARNING and returns `False`;
`_update_existing_user()` is gone. The invite flow checks the name before that and shows
"This username is already taken. Choose another username." before any Jellyfin account
is made. The admin "link to LDAP, create in LDAP" action (`user_sync.py`) refuses an
existing entry too, rather than setting a random password on it. The
`WizarrLdapExistingUserTouched` Loki alert (`stacks/loki/rules/wizarr.yml`, critical) is
the tripwire: it matches that WARNING refusal line. `create_user()` has two callers, the
invite flow (`InvitationLDAPHandler`) and `user_sync.convert_user_to_ldap`, and both search
for the name first, so the line means the pre-check was raced or bypassed and nothing was
changed. Two benign paths still page: the invite pre-check fails open on an LDAP search
error (`Cannot look up LDAP user` just before), and a double submit of one invite form
(the second request is refused). The rule still matches the two pre-v2026.12.0 update lines, should a
build bring that path back. Wizarr runs at its default `LOG_LEVEL=WARNING`, so its own
INFO line "Created LDAP user with password" never reaches Loki; `WizarrLdapUserCreated`
reads lldap's log of the LDAP add instead. Raising Wizarr to INFO is not an option: its
INFO lines carry invite codes, password-reset tokens and invitee e-mails.

**Build.** `stacks/wizarr/Dockerfile` is `FROM` the upstream digest pin and runs
`apk upgrade --no-cache` as root (Alpine fixes upstream has not shipped yet; added
2026-11-30 for brotli-libs, still needed on v2026.12.2: Trivy 2026-12-28 found 17
fixable HIGH in busybox, ssl_client, libssl3/libcrypto3 and sqlite-libs, all fixed by
the upgrade). It then runs `sha256sum -c` on the shipped `client.py` against the hash
of the reviewed fixture (`tests/fixtures/client_<version>.py`), so the image carries
exactly the upstream code that was read for F1, or the build exits non-zero.
The upgrade layer is cached on the host: a plain redeploy, a comment edit or a tag
bump alone does not re-run it. To pull new Alpine fixes, bump `ARG APK_REFRESH` in the
Dockerfile (and the `-kdkN` tag in compose + the Image row); a `FROM` bump or a builder
prune also re-runs it. The build needs `dl-cdn.alpinelinux.org` (DMZ egress,
[network](../network.md)).
Python wheels in `/app/.venv` are not upgraded: `uv run --frozen` re-syncs them to
upstream's `uv.lock` at start. The Python criticals the owner accepted on 2026-11-30
(`brotli`, `certifi`) are fixed upstream in v2026.12.x (Trivy 2026-12-28: no CRITICAL
in the venv). The HIGH findings left are in pip's own vendored copies under
`/usr/local/lib/python3.13/site-packages/pip/_vendor` (msgpack, urllib3, setuptools),
not in the app's venv. No lockfile overrides at build time.
Komodo builds it on deploy (`run_build = true`, `auto_pull = false`) and tags it
`kdk/wizarr:v2026.12.2-kdk1`; user, entrypoint and command are upstream's.
`stacks/wizarr/tests/test_image.py` (CI: `wizarr-patch` workflow) reads a byte-for-byte
copy of the upstream `client.py`, named for the `FROM` version, checks that
`create_user()` still refuses existing entries, that the Dockerfile's hash is the
fixture's, and that the pins agree.

**Upgrade.** Renovate bumps the `FROM` line (dmz patch group); `kdk/**` tags are not
looked up. The bump PR is red in CI until the fixture for the new version, the compose
tag (`kdk/wizarr:<new>-kdk1`) and the Image row above move with it; that is the cue to
re-read upstream's LDAP create path:

1. Copy the new upstream file into `stacks/wizarr/tests/fixtures/client_<new-tag>.py`
   (delete the old one). Put its `sha256sum` in **both** `FIXTURE_SHA256` in the test and
   the `sha256sum -c` line of the Dockerfile (the test fails if they differ). Read it
   from the new image:
   ```bash
   ssh kdkadmin@192.168.191.20 'sudo docker run --rm --entrypoint cat ghcr.io/wizarrrr/wizarr:<new-tag> /app/app/services/ldap/client.py' > client_<new-tag>.py
   ```
2. `diff -u` the old and new copies around `create_user()`, run the stack test, push.
   If upstream brought the overwrite back, the test and the build fail: carry a patch
   again (git history of `stacks/wizarr/patches/`, removed 2026-12-28).
3. Check the release notes for database migrations: the entrypoint runs `flask db
   upgrade` at start. Note the old release's Alembic head (the newest
   `migrations/versions/*.py` `revision` of the running image) for the rollback, and
   take a copy of `/mnt/appdata/wizarr` before the merge, since the next sync may
   redeploy: `sudo docker stop wizarr`, copy the directory to a target that does not
   exist yet (`cp -a` into an existing one nests the copy), then **`sudo docker start
   wizarr` straight away, even if the copy failed** (deploy-changed skips a stack whose
   state is stopped, so a merge while it is stopped would not deploy).

**Rollback** (v2026.12.2 → v2026.10.1). The old entrypoint runs `flask db upgrade` and
exits on an unknown Alembic revision (`Can't locate revision identified by
'20261221_admin_whats_new_seen'`), so the schema must go back first. Every revision
v2026.12.x added has a `downgrade()`; `20261011_ldap_user_sync_filter` is v2026.10.1's
head. Downgrade with the **new** image, then revert:
```bash
ssh kdkadmin@192.168.191.20 'sudo docker stop wizarr'
ssh kdkadmin@192.168.191.20 'sudo docker run --rm -e PUID=1000 -e PGID=1000 -e FLASK_SKIP_SCHEDULER=true -v /mnt/appdata/wizarr:/data/database kdk/wizarr:v2026.12.2-kdk1 uv run --frozen --no-dev flask db downgrade 20261011_ldap_user_sync_filter'
```
The entrypoint drops to PUID/PGID and runs a no-op `flask db upgrade` before the
downgrade. Then revert the PR and deploy `kdk/wizarr:v2026.10.1-kdk2` by hand (Komodo →
Stacks → `wizarr` → Deploy): deploy-changed skips a stopped stack. Komodo rebuilds
it (`run_build`): if the host's build cache was pruned, that needs the old base from
ghcr.io and `dl-cdn.alpinelinux.org`. The downgrade keeps users and invites; it drops
the v2026.12 columns and puts an empty legacy `admin_password` row back (harmless with
`DISABLE_BUILTIN_AUTH`); the scrubbed artwork URLs stay scrubbed. Tested 2026-12-28 only
on a near-empty scratch DB (old image healthy afterwards).
Restore the pre-merge copy **only if the downgrade fails**: it loses every invite
accepted after the upgrade (their Wizarr `user` / `invitation_user` rows go, while the
lldap and Jellyfin accounts stay, so `wizarr-sync` never finishes them). To restore:
stop the stack, delete the current `database.db-wal` and `-shm` (a newer WAL next to an
older database can corrupt it), put the copied directory back, deploy the old tag.
Going back below v2026.12.0 also needs the old patch, which the revert restores.
Check what is running:
```bash
ssh kdkadmin@192.168.191.20 'sudo docker inspect wizarr --format "{{.Config.Image}}"'
ssh kdkadmin@192.168.191.20 'sudo docker exec wizarr sha256sum /app/app/services/ldap/client.py'   # bf4ea414f23c... on v2026.12.2
```

## Invitee guide (wizard steps)
The pages an invitee sees after accepting live in Wizarr's database; their source text
is `stacks/wizarr/wizard-steps/jellyfin/*.md` (welcome, sign-in at sso with 2FA, the
approved apps per device with the server address, password reset via sso, "more to come"
placeholders for Seerr / Libreseerr / Audiobookshelf, tips). Load and bundle them per
`stacks/wizarr/wizard-steps/README.md`; attach the `household` bundle to every invite.

## Automation: wizarr-sync

`stacks/wizarr-sync/` is an idempotent one-shot (python:3.12-alpine, stdlib only) run by
the `wizarr-sync` Komodo Procedure every 15 min (`:07,:22,:37,:52` America/Chicago) on
kdk-dkr-dmz-01. For every Wizarr `user` row with `is_ldap_user=1` it:

1. **lldap** — ensures membership in `jellyfin-users` (via GraphQL `addUserToGroup`), and
   nothing else. (lldap admin password `op://kdk-cluster/lldap-admin/password`.)
2. **Jellyfin** — sets `AuthenticationProviderId` to the LDAP plugin
   (`Jellyfin.Plugin.LDAP_Auth.LdapAuthenticationProviderPlugin`) and the standard
   invitee policy below, in one full `POST /Users/{id}/Policy` round-trip that is sent
   only when a field differs (one log line per changed field). An account with
   `IsAdministrator=true` is skipped outright, never demoted. (API key `op://kdk-cluster/jellyfin-api-wizarr-sync/api-key` — a dedicated per-consumer Jellyfin key, App=`wizarr-sync`.)
3. **Seerr** — if no Seerr user has that Jellyfin user id, calls
   `POST /api/v1/user/import-from-jellyfin` `{"jellyfinUserIds":[id]}`. (Seerr API key read
   read-only from `/mnt/appdata/jellyseerr/settings.json` `main.apiKey`.)

**Invitee policy** (`INVITEE_POLICY` in `sync.py`; source: vault
`10.Homelab/Security/jellyfin-invitee-policy-and-plugins-2026-10-30.md`). Jellyfin's
defaults leave lockout off, sessions unlimited and the first three toggles on:

| Field | Value | Why it is set |
|---|---|---|
| `LoginAttemptsBeforeLockout` | `10` | Jellyfin default is no lockout |
| `MaxActiveSessions` | `3` | default `0` = unlimited |
| `EnableSyncTranscoding` | `false` | default on |
| `EnableMediaConversion` | `false` | default on |
| `EnableSharedDeviceControl` | `false` | default on |
| `EnableRemoteAccess` | `true` | Wizarr default; asserted |
| `EnableContentDownloading` | `false` | Wizarr default; asserted |
| `EnableContentDeletion` | `false` | Wizarr default; asserted |
| `EnableRemoteControlOfOtherUsers` | `false` | Wizarr default; asserted |
| `EnableLiveTvManagement` | `false` | Wizarr default; asserted |

`EnablePublicSharing`, library access and the playback/transcoding toggles are left as
they are. To change the standard, edit `INVITEE_POLICY` and its tests
(`stacks/wizarr-sync/tests`, CI workflow `wizarr-sync`); the next run reconciles every
invitee. A hand change to one of these fields on an invitee is put back within 15 min.

No other groups and no other policy fields. The Wizarr sqlite is mounted read-only; it is
WAL mode, so the one-shot copies `database.db` + `-wal` + `-shm` into a writable tmp dir
and opens the copy (a `?mode=ro` connection fails on a read-only WAL directory). It
reaches `lldap:17170` on `identity_default` and
`jellyfin:8096` / `seerr:5055` on `proxy-dmz`. One log line per action; `DRY_RUN=1`
reports without changing anything; Pushover summary only when something changed or
errored (creds `/etc/kdk/pushover.env`); exits 1 on errors.


> [!warning] Which users the sync touches
> Only users that came through a Wizarr **invitation** (`user` JOIN `invitation_user`) with
> `is_ldap_user=1`, minus `EXCLUDE_USERS` (`admin,wizarr,jellyfin-bind,authelia-bind`). Wizarr's own
> "Sync all LDAP users" button imports *every* directory account into its `user` table with
> the LDAP flag set and no invitation link; the first run (2026-10-27) selected those and
> refused them at the Jellyfin step. The join is what keeps service accounts out.

**Server URL on the DMZ:** kdk-dkr-dmz-01 resolves with public DNS (1.1.1.1/9.9.9.9), so
`https://jellyfin.kmkdp.com` only works there while Jellyfin is published on the tunnel.
Wizarr's media server is therefore `http://jellyfin:8096` (container name on `proxy-dmz`)
and the wizard's **External URL** is `https://jellyfin.kmkdp.com` for what invitees see.

## Secret Rotation

| Secret (1P item) | Used for | Class | Rotate live? |
|---|---|---|---|
| `wizarr-ldap` (kdk-cluster) | Wizarr's lldap service account (invite creates) | 🟢 self-service | rotate in lldap + Wizarr Settings → LDAP |
| `lldap-admin` (kdk-cluster) | `wizarr-sync` GraphQL (add to jellyfin-users) | 🔴 identity core | rotate carefully; shared with Authelia/lldap |
| `jellyfin-api-wizarr` → `api-key` (kdk-cluster) | Wizarr's own media-server key (invite creates the Jellyfin account, library scan); stored in Wizarr's sqlite `media_server` table, not in a host file | 🟢 self-service | mint a new key in Jellyfin → Dashboard → API Keys, update 1P in the same step, set it in Wizarr → Settings → Servers (or the DB with the container stopped), check Settings → Servers connects, then revoke the old key |
| `jellyfin-api-wizarr-sync` → `api-key` (kdk-cluster) | `wizarr-sync` sets the Jellyfin LDAP provider + invitee policy (App=`wizarr-sync`) | 🟢 self-service | mint a new key in Jellyfin → Dashboard → API Keys (app name `wizarr-sync-<date>`) and update the 1P item in the same step; the next 15-min run re-renders `.env` from `.env.tpl` (`pre_deploy` `op inject`); after it, `ssh kdkadmin@192.168.191.20 'sudo docker inspect wizarr-sync --format "{{.State.ExitCode}}"'` must print `0`; then revoke the old key |

## User Guide

Admin: open `wizarr.kmkdp.com` (Authelia + Wizarr login), create an invite, send the
`/j/<CODE>` link. The invitee opens the link, sets a username/password, and is onboarded
to Jellyfin; within ~15 min `wizarr-sync` grants them LDAP/SSO login, applies the invitee policy
(3 sessions, lockout after 10 failed logins) and gives them a Seerr account.
Once synced, invitees sign in to the Jellyfin web UI either with **Sign in with SSO** (Authelia, `jellyfin-users`) or with the username/password they chose (LDAP); TVs and phone apps use Quick Connect or that password. See [[jellyfin]] § SSO.
