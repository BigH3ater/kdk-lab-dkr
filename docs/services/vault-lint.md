---
title: vault-lint — daily count-only lint of the vault's homelab notes
host: kdk-dkr-01
stack: vault-lint
tier: infra
status: live
storage: no
secrets: []
updated: 2026-12-06
tags: [homelab/stack, tier/infra, status/live]
---

# vault-lint — daily count-only lint of the vault's homelab notes

Daily one-shot that runs `scripts/vault-lint.py --json` against the headless-synced Obsidian vault and writes **one line of integer counts** to Loki: stale or undated ELI5 notes, open and overdue homelab tasks, dead wikilinks, incomplete security reports. The vault is private, so no note name, path, title or task text ever leaves the container; `--list` (names) is for a local terminal only.

**Related:** [[observability]] · [[kdk-dkr-01]] · [[docs]]

## At a glance

| Field | Value |
|---|---|
| Runs | daily 07:27 America/Chicago, procedure `vault-lint` → stack `vault-lint` (deploy=false, destroy_before_deploy) on [[kdk-dkr-01]] |
| Image | `python:3.12.16-alpine`, uid 1000, read-only rootfs, no caps, 256 MB |
| Input | `/opt/kdk-lab/obsidian/vault` → `/vault:ro`; `scripts/vault-lint.py` and `stacks/vault-lint/run.py` from the repo clone |
| Output | Loki `{job="vault-lint", host="kdk-dkr-01"}`, one JSON line per run (`status`, `today` + the twelve counts in the script's docstring), same line on stdout |
| Network | default bridge, only for the push to Loki on 10.1.20.21:3100 (the push predates the host Alloy listing exited containers on 2026-12-29; the Alloy copy is `{job="docker", container="vault-lint"}`, the rules read `{job="vault-lint"}`) |
| Exit | 0 ok (findings are a metric, not a failure) · 3 vault missing/empty · 4 lint script failed · 5 Loki push failed |
| Blast radius | none: reads the vault read-only, writes only Loki |

Empty-vault guard: the run fails (exit 3, Loki line `status="vault_empty"` with no counts) unless `10.Homelab/` holds at least one note outside `Reference/`. docs-to-vault recreates `Reference/` on an empty vault, so the folder existing proves nothing.

## Verify

```bash
# Komodo -> Procedures -> vault-lint -> Run, then:
ssh kdkadmin@10.1.20.20 'sudo docker inspect -f "{{.State.ExitCode}}" vault-lint'   # 0
# From mon-01 (the laptop cannot reach Loki directly):
ssh kdkadmin@10.1.20.30 "curl -sG http://10.1.20.21:3100/loki/api/v1/query_range --data-urlencode 'query={job=\"vault-lint\"}' --data-urlencode 'since=24h' --data-urlencode 'limit=1' | head -c 600"
# Local, repo root, counts only:
python3 scripts/vault-lint.py ~/Documents/kodiak-codex --json
```

LogQL (Grafana → Explore → Loki):

```logql
# latest counts
{job="vault-lint"} | json | status="ok"
# overdue homelab tasks over time
max by (host) (max_over_time({job="vault-lint"} | json | status="ok" | unwrap tasks_overdue [1d]))
# runs that found no vault (should be empty)
{job="vault-lint"} | json | status!="ok"
```

## Alerts

Loki ruler rules in `stacks/loki/rules/vault-lint.yml` (group `vault-lint`, `scope: vault-lint`, both `warning` → Pushover). They read only the `status` field; counts never alert, and the alert text carries no note names.

| Rule | Fires when | First check |
|---|---|---|
| `VaultLintFailed` | a line in the last 2 h has `status != "ok"` (`vault_empty` or `lint_error`); one notification per bad run, resolves ~2 h later | the Troubleshooting row for the status in the alert |
| `VaultLintMissing` | no `{job="vault-lint"}` line at all for 26 h (missed daily run or exit 5), held 1 h | Komodo → Procedures → vault-lint run history; `docker logs vault-lint` on kdk-dkr-01 |

The job has pushed daily since 2026-12-05, so `VaultLintMissing` does not fire just because the job is new. Check the ruler loaded them:

```bash
ssh kdkadmin@10.1.20.30 'curl -s http://10.1.20.21:3100/loki/api/v1/rules' | grep -A2 'name: vault-lint'
```

## Troubleshooting

| Problem | Cause | Command to validate |
|---|---|---|
| Exit 3, `status="vault_empty"` | obsidian-headless not syncing, or the vault dir was wiped/recreated empty | `ssh kdkadmin@10.1.20.20 'find /opt/kdk-lab/obsidian/vault/10.Homelab -name "*.md" -not -path "*/Reference/*" \| wc -l'` |
| Exit 4, `status="lint_error"` | the lint script crashed or printed a non-integer count (stderr is never echoed, by design) | run `python3 scripts/vault-lint.py <vault> --json` locally on a vault copy |
| Exit 5 | Loki push failed; the line is only in `docker logs vault-lint` | `curl -s http://10.1.20.21:3100/ready` from dkr-01 |
| No line in Loki (`VaultLintMissing`) | procedure did not run, or exit 5 | Komodo → Procedures → vault-lint → last run; `docker logs vault-lint` on kdk-dkr-01 |

## Dependencies

| Direction | Thing | What breaks without it |
|---|---|---|
| Needs | obsidian-headless (the synced vault on dkr-01), Loki on kdk-log-01 | exit 3 / exit 5 |
| Needed by | weekly review (vault hygiene counts) | stale notes and overdue tasks go unseen |

## Configuration

| Path / setting | What it is |
|---|---|
| `stacks/vault-lint/run.py` | wrapper: empty-vault guard, rebuilds the line from integer keys only, Loki push |
| `scripts/vault-lint.py` | the checks and their definitions (docstring) |
| `VAULT_SECTION` (10.Homelab) | section folder linted |
| `LOKI_URL`, `NODE_NAME` | push target and `host` label |

Follow-up: a Grafana panel (stat row from the LogQL above) in `stacks/monitoring/grafana/dashboards/`.

## Rollback

Delete `stacks/vault-lint/` and the `vault-lint` stack + procedure blocks in `komodo/resources.toml`, then delete the stack and procedure in the Komodo UI (the sync does not prune) and `sudo docker rm vault-lint` on kdk-dkr-01. Nothing else to undo: the job writes nothing but Loki lines.
