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

- [Network & addresses](network.md)
- [Runbooks](runbooks/index.md) — deploy a hardened service, add an alert or a Loki rule, rotate a secret, Renovate PRs, post-merge validation, security alerts, DEE VM, Tdarr
- Processes: [Komodo GitOps](komodo-gitops.md) · [Backups](backups.md)
- [Reference](reference/index.md): [compose hardening baseline](reference/compose-baseline.md), [Docker IPAM plan](reference/docker-ipam.md)
- Hosts: [kdk-dkr-01](hosts/kdk-dkr-01.md) · [kdk-dkr-dmz-01](hosts/kdk-dkr-dmz-01.md) · [kdk-dkr-02](hosts/kdk-dkr-02.md) · [kdk-dkr-03](hosts/kdk-dkr-03.md) · [kdk-dkr-04](hosts/kdk-dkr-04.md) (building) · [kdk-mon-01](hosts/kdk-mon-01.md) · [kdk-log-01](hosts/kdk-log-01.md)
- Infrastructure hosts: [kdk-hyp-01](hosts/kdk-hyp-01.md) (Proxmox) · [kdk-nas-01](hosts/kdk-nas-01.md) (TrueNAS) · [kdk-dee-01](hosts/kdk-dee-01.md) (Windows DEE VM)
- Services: see the [services index](services/index.md)
- [Backlog & TODOs](backlog.md) (last reviewed 2026-09-15; the live task list is in the vault)
