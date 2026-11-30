---
title: Wizarr
host: kdk-dkr-dmz-01
stack: wizarr
tier: dmz
status: live
storage: yes
secrets: [wizarr-ldap, lldap-admin, jellyfin]
updated: 2026-11-07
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
| Image | `kdk/wizarr:v2026.10.1-kdk2`, built on the host from `ghcr.io/wizarrrr/wizarr:v2026.10.1@sha256:08f2c6de534ec7d36d39a4f55b7c5c379021ca881dc519c702aad0ddafbdc67a` + one LDAP patch ([Local image (patched)](#local-image-patched)); lldap create needs ≥ 2026.10.0 (sends cn/sn, lowercases uids) |
| Deploy | Komodo stack `wizarr` (git-linked, `run_build = true`, `auto_pull = false`) on kdk-dkr-dmz-01 |
| Storage | `/mnt/appdata/wizarr` → `/data/database` (sqlite `database.db` + `secrets.json` + `sessions/`, ~6.6 MB) |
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
| lldap create fails on invite | Wizarr < 2026.10.0 (no cn/sn, mixed-case uid) | image is `v2026.10.1`; check Wizarr logs for the lldap error |
| Invitee sees "Failed to create LDAP user: That username is already taken" | the uid already exists in lldap; the patch refused it and changed nothing | expected: they pick another name. `ssh kdkadmin@192.168.191.20 'sudo docker logs wizarr 2>&1 \| grep "Refusing LDAP create"'` shows the DN |
| Komodo deploy fails at the build step | a base-image bump changed the patched code (`apply.py`: "expected the old lines exactly once") | the old container keeps running; re-base the patch ([Local image (patched)](#local-image-patched)) |
| 530/502 from the tunnel | CF public hostname missing/origin-server-name wrong | add `wizarr.kmkdp.com` → `https://traefik:8443` (the `tunnel` entrypoint; only the `wizarr-public` router listens there, admin paths 404 off-LAN), TLS origin server name = `wizarr.kmkdp.com` |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | [[dmz-proxy]] + Cloudflare tunnel | ingress + public access |
| Needs | [[identity]] (Authelia + lldap) | admin ForwardAuth; invite-created directory accounts |
| Needs | [[jellyfin]] | the media server invites grant access to |
| Needed by | [[jellyfin]], [[seerr]] | new household users (via `wizarr-sync`) |

## Observability

No dashboard and no blackbox probe yet (add `/j/TEST` 200 + `/admin` 302 when published); the `wizarr-sync` run pages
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
| `stacks/wizarr/Dockerfile` + `patches/` | upstream pin (`FROM`), the LDAP patch and its zero-fuzz applier |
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
| Service account DN | `uid=wizarr,ou=people,dc=kmkdp,dc=com` (member of **`lldap_admin`** since 2026-10-29, because lldap's `lldap_password_manager` cannot create users; password `op://kdk-cluster/wizarr-ldap/password`). An admin bind can rewrite any account, which is why the local patch stops invites touching existing entries |
| User base DN / filter / attrs | `ou=people,dc=kmkdp,dc=com` · `(uid={username})` · `uid` · `mail` · object class `person` |
| Group base DN / class / member attr | `ou=groups,dc=kmkdp,dc=com` · `groupOfUniqueNames` · `uniqueMember` |
| Admin LDAP bind | off (Wizarr admin stays local) |

**Group caveat:** Wizarr never adds the new user to a group, so the Jellyfin LDAP plugin
(members of `jellyfin-users` only) and the group-based Authelia rules reject them until
they are added. This is now reconciled automatically by `wizarr-sync` (below) — no manual
`users.kmkdp.com` step.

## Local image (patched)

**Why.** Upstream `LDAPClient.create_user()` (`app/services/ldap/client.py`, v2026.10.1)
looks up the invitee's DN and, if it already exists, calls `_update_existing_user()`:
the entry's `mail` is replaced and its password reset (RFC 3062) to what the invitee
typed. Our bind is `lldap_admin`, so anyone with a valid invite code could reset any
directory password by typing that username on the join form (security review
2026-11-07, finding F1, in the vault).

**What the patch does.** `stacks/wizarr/patches/0001-refuse-existing-ldap-user.patch`
changes that one branch: it logs `Refusing LDAP create: <dn> already exists (left
unchanged)` at WARNING and returns `(False, "That username is already taken")`. Both
callers stop on it: the invite flow shows "Failed to create LDAP user: That username is
already taken" before any Jellyfin account is made, and the admin "link to LDAP, create
in LDAP" action fails rather than setting a random password on the existing account.
`_update_existing_user()` stays in the file, unused, so the diff stays small. The
`WizarrLdapExistingUserTouched` Loki alert (`stacks/loki/rules/wizarr.yml`) now means
"the patch is missing": the lines it matches can no longer be logged.

**Build.** `stacks/wizarr/Dockerfile` is `FROM` the upstream digest pin, runs
`apk upgrade --no-cache` as root (Alpine fixes upstream has not shipped yet; added
2026-11-30 for brotli-libs CVE-2026-111497, tag `-kdk2`), copies `patches/` in and
runs `patches/apply.py` (the Alpine image has no `patch` or `git`).
The upgrade layer is cached on the host: a plain redeploy, a comment edit or a tag
bump alone does not re-run it. To pull new Alpine fixes, bump `ARG APK_REFRESH` in the
Dockerfile (and the `-kdkN` tag in compose + the Image row); a `FROM` bump or a builder
prune also re-runs it. The build needs `dl-cdn.alpinelinux.org` (DMZ egress,
[network](../network.md)).
Python wheels in `/app/.venv` are not upgraded: `uv run --frozen` re-syncs them to
upstream's `uv.lock` at start. **Owner decision 2026-11-30:** the remaining Python
criticals (`brotli` 1.2.0 CVE-2026-111497, `certifi` GHSA-6q48-6c7w-9gw2) are accepted
until upstream ships a release; no lockfile overrides at build time.
The applier is zero-fuzz: every hunk's old lines must occur exactly once or the build
exits non-zero. Komodo builds it on deploy (`run_build = true`, `auto_pull = false`)
and tags it `kdk/wizarr:v2026.10.1-kdk2`; user, entrypoint and command are upstream's.
`stacks/wizarr/tests/test_patch.py` (CI: `wizarr-patch` workflow) applies the patch to
a byte-for-byte copy of the upstream file and checks the pins agree.

**Upgrade.** Renovate bumps the `FROM` line (dmz patch group); `kdk/**` tags are not
looked up. The bump PR is red in CI until the compose tag (`kdk/wizarr:<new>-kdk1`) and
the Image row above move with it; that is the cue to re-check the patch:

1. Copy the new upstream file into `stacks/wizarr/tests/fixtures/` (rename it for the
   new version, update `FIXTURE_SHA256` in the test). Read it from the new image:
   ```bash
   ssh kdkadmin@192.168.191.20 'sudo docker run --rm --entrypoint cat ghcr.io/wizarrrr/wizarr:<new-tag> /app/app/services/ldap/client.py' > client_<new-tag>.py
   ```
2. If upstream fixed the issue, drop the patch and go back to `image:` (rollback below).
   Otherwise re-base the hunk (`diff -u` old/new copies), run the stack test, push.
3. If the build step fails on the host instead, the old container keeps running; the
   applier's message names the hunk that no longer matches.

**Rollback** (re-opens F1: only with trusted-recipient invites). In
`stacks/wizarr/compose.yaml` replace the `build:` block and the `kdk/` tag with
`image: ghcr.io/wizarrrr/wizarr:v2026.10.1@sha256:08f2c6de534ec7d36d39a4f55b7c5c379021ca881dc519c702aad0ddafbdc67a`,
drop `auto_pull = false` / `run_build = true` from the `wizarr` stack in
`komodo/resources.toml`, merge, and deploy. Check what is running:
```bash
ssh kdkadmin@192.168.191.20 'sudo docker inspect wizarr --format "{{.Config.Image}}"'
ssh kdkadmin@192.168.191.20 'sudo docker exec wizarr grep -n "already taken" /app/app/services/ldap/client.py'
```

**Upstream issue (owner files it; paste as is).**

> **Title:** LDAP: invite flow overwrites mail and password of an existing directory user
>
> **Version:** v2026.10.1 (same code on `main` as of 2026-11-07)
>
> **Where:** `app/services/ldap/client.py`, `LDAPClient.create_user()`. After
> `build_user_dn(username)` it runs a BASE search on that DN, and `if conn.entries:` it
> returns `self._update_existing_user(conn, user_dn, email, password)`.
> `_update_existing_user()` does a `MODIFY_REPLACE` of the email attribute and then
> `conn.extend.standard.modify_password(user_dn, None, password)`.
>
> **Effect:** on an invitation with "create LDAP user" enabled, the username, email and
> password come from the public join form. If the username matches an existing
> directory entry, that entry's email and password are replaced with the invitee's
> values. With LLDAP the service account has to be in `lldap_admin` to create users at
> all, so this succeeds for every account, administrators included: anyone holding a
> valid invite code can take over any directory account. The same path is used by the
> "link to LDAP / create in LDAP" user action (`app/services/ldap/user_sync.py`), which
> sets a random password on the existing entry.
>
> **Suggested fix:** when the DN already exists, return an error ("username already
> taken") and do not modify the entry. If updating an existing entry is a wanted
> feature, make it an explicit admin-side option, never reachable from the invite flow.
> We carry that change as a local patch: in the `if conn.entries:` branch, log a
> warning and return `(False, "That username is already taken")`.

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
> `is_ldap_user=1`, minus `EXCLUDE_USERS` (`admin,wizarr,jellyfin-bind`). Wizarr's own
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
| `jellyfin` → `api-key` (kdk-cluster) | `wizarr-sync` sets the Jellyfin LDAP provider + invitee policy | 🟢 self-service | regenerate in Jellyfin → Dashboard → API Keys, update 1P |

## User Guide

Admin: open `wizarr.kmkdp.com` (Authelia + Wizarr login), create an invite, send the
`/j/<CODE>` link. The invitee opens the link, sets a username/password, and is onboarded
to Jellyfin; within ~15 min `wizarr-sync` grants them LDAP/SSO login, applies the invitee policy
(3 sessions, lockout after 10 failed logins) and gives them a Seerr account.
Once synced, invitees sign in to the Jellyfin web UI either with **Sign in with SSO** (Authelia, `jellyfin-users`) or with the username/password they chose (LDAP); TVs and phone apps use Quick Connect or that password. See [[jellyfin]] § SSO.
