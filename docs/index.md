---
title: kdk-lab
---
# kdk-lab

Komodo-managed Docker Compose homelab. One page per host and service.
Operations dashboard: [komodo.kmkdp.com](https://komodo.kmkdp.com) (Authelia SSO, then Komodo login).

Security posture reports are kept in the Obsidian vault (`10.Homelab/Security/`) and are never committed: this repo is public (`docs/security/` is git-ignored).

## Public repo: no personal data

Personal data (trip place names, `places.tsv` place/time lists, GPS tracks, photos with GPS
EXIF, financial figures, and anything that locates the household: town/city/state names,
delivery routes, home coordinates, the public WAN address) stays in the vault or on the NAS,
never in a commit, a PR or an issue. Use neutral placeholders in docs (`<YYYY-MM-place>`,
"the first trip run", "home town", example coordinates `0.0, 0.0`). Code that needs a
location reads it from the host: HA `!secret` keys in `/config/secrets.yaml`, or an
op-injected `.env` variable (the kitchen forecast: `kdk-cluster/dashboard-forecast-point`).

The `privacy-guard` workflow (`scripts/privacy-guard.py`) enforces it on every PR and push
to `main`: private terms from the `PRIVATE_TERMS` Actions secret (whole word, any case, in
tracked files, paths, commit messages and the PR title/body; a hit prints only file:line and
"private term #n"), no `places.tsv` / `*-places.tsv` / `.gpx` / `.kml` / `.kmz`, nothing under
`insta360-upload/` outside `docs/`, and no image with GPS EXIF. Without the secret the term
check warns and is skipped.

Owner hand step (once, and after each change to the list): create a Secure Note
`privacy-guard-terms` in the `kdk-cluster` vault with one term per line in the note body
(1Password app, or `op item create` as below; the app keeps the terms out of shell
history), then load it into the secret:

```sh
op item create --category 'Secure Note' --vault kdk-cluster --title privacy-guard-terms 'notesPlain=<term one>
<term two>'
op read 'op://kdk-cluster/privacy-guard-terms/notesPlain' | gh secret set PRIVATE_TERMS -R BigH3ater/kdk-lab-dkr
```

## Docs checks

The `docs-checks` workflow runs on every PR and push to `main`. Each check is a stdlib
Python script; run the same commands from the repo root before pushing:

```sh
python3 scripts/mermaid-lint.py docs            # Mermaid labels that blank a diagram
python3 scripts/docs-index-check.py docs        # every page listed by its index
python3 scripts/docs-sudo-check.py docs         # host docker commands written with sudo
python3 scripts/docs-wikilink-check.py docs     # no dead [[wikilinks]]
python3 scripts/docs-frontmatter-check.py docs  # title:, updated: on services/hosts, status tag
python3 scripts/docs-image-drift-check.py .     # Image rows match the stacks/ pins
uv run --with pytest==8.4.2 python -m pytest scripts/tests/test_docs_checks.py scripts/tests/test_vault_lint.py scripts/tests/test_vault_lint_job.py
```

Image drift: write images in a service page's `Image`/`Images` row as backticked
`repo:tag`, with the repo spelled exactly as the stack does (`docker.io/wger/server`, not
`wger/server`); the tag must equal the one pinned in the page's stack (compose `image:`
or Dockerfile `FROM`). Renovate bumps these rows itself (the `customManagers` entry in
`renovate.json`) in the same branch as the compose bump, so its PRs stay green; a
file-scoped `packageRules` entry that names a stack must also name its service page. On PRs (not Renovate's) a warning, never a failure,
names any service page whose stack changed while its `updated:` did not
(`scripts/docs-stack-updated-check.py BASE HEAD`).

`scripts/vault-lint.py <vault>` lints the vault's homelab notes and prints counts only
(`--json` for Loki). Its `--list` option prints note names: local terminal only, never
in CI or logs. The daily `vault-lint` job ([service page](services/vault-lint.md)) runs
the counts mode on the synced vault and pushes one line to Loki.

- [Network & addresses](network.md)
- [Runbooks](runbooks/index.md) — deploy a hardened service, add an alert or a Loki rule, rotate a secret, Renovate PRs, post-merge validation, security alerts, DEE VM, Tdarr
- Processes: [Komodo GitOps](komodo-gitops.md) · [Backups](backups.md)
- [Reference](reference/index.md): [compose hardening baseline](reference/compose-baseline.md), [Docker IPAM plan](reference/docker-ipam.md)
- Hosts: [kdk-dkr-01](hosts/kdk-dkr-01.md) · [kdk-dkr-dmz-01](hosts/kdk-dkr-dmz-01.md) · [kdk-dkr-02](hosts/kdk-dkr-02.md) · [kdk-dkr-03](hosts/kdk-dkr-03.md) · [kdk-dkr-04](hosts/kdk-dkr-04.md) · [kdk-mon-01](hosts/kdk-mon-01.md) · [kdk-log-01](hosts/kdk-log-01.md)
- Infrastructure hosts: [kdk-hyp-01](hosts/kdk-hyp-01.md) (Proxmox) · [kdk-nas-01](hosts/kdk-nas-01.md) (TrueNAS) · [kdk-dee-01](hosts/kdk-dee-01.md) (Windows DEE VM)
- Cloud hosts: [kdk-exit-01](hosts/kdk-exit-01.md) (Oracle Cloud, Tailscale exit node; planned)
- Services: see the [services index](services/index.md)
- [Backlog & TODOs](backlog.md) (last reviewed 2026-12-06; the live task list is in the vault)
