---
title: Alerting standards
status: active
tier: infra
tags: [monitoring, prometheus, loki, alertmanager, alerts]
updated: 2026-12-29
---

# Alerting standards

The contract every alert rule in this repo follows, for both engines:

- **metric rules** — Prometheus on [[kdk-mon-01]], `stacks/monitoring/prometheus/rules/*.yml`;
- **log rules** — the Loki ruler on [[kdk-log-01]], `stacks/loki/rules/*.yml`.

Both deliver to the one Alertmanager on kdk-mon-01
(`stacks/monitoring/alertmanager/alertmanager.yml`). This page is the standard;
[Alerting standard (Pushover + email)](../runbooks/pushover-alerts.md) is the
operational runbook (how to add a rule, what to do when one fires) and
[Add a Loki alert rule](../runbooks/add-loki-alert-rule.md) is the log-rule
how-to. When this page and a rule disagree, the rule is wrong.

## 1. Severity — what pages vs. what only records

Every rule carries exactly one `severity`. It decides the transport, nothing
else:

| `severity` | Meaning | Transport |
|---|---|---|
| `critical` | broken or unsafe **now**; act immediately | Pushover (high priority) **and** email |
| `warning` | degraded or suspicious; look soon | Pushover (high priority) |
| `info` | a provenance/app note; expected while you work on X | **email digest only** — not paged |
| `heartbeat` | **one rule only**: `Watchdog`, always firing (dead-man's switch) | none (`blackhole` receiver); `stacks/deadman` on kdk-dkr-03 reads it and pages Pushover directly when it goes missing |

`heartbeat` is not a fourth level for new rules. It exists so the always-firing
`Watchdog` reaches Alertmanager without notifying anyone; see
[Dead-man's switch](../runbooks/pushover-alerts.md#dead-mans-switch).

Rules of thumb:

- **Page (`critical`)** only for loss of a service, a host, the alerting
  pipeline, a security tripwire, or a thermal/UPS event — something worth
  waking up for. Keep the critical set small; every critical competes for
  attention with every other.
- **`warning`** is the default for "a human should look today": a near-full
  disk, a burst of failed logins, an exporter that stopped.
- **`info`** is a record, not an interruption. App notifications and change
  provenance (a user was created, an image was pulled, a stack was hand
  deployed) are `info`. They are **e-mailed as a batched digest** (owner
  decision, 2026-10-30) and never reach Pushover. Keep info rules low-rate or
  rely on the digest grouping — see §7.

## 2. Naming

- `PascalCase`, `<Subject><Condition>`: `ContainerOOMKilled`, `InstanceDown`,
  `TLSCertExpiringSoon`, `AutheliaFailedLoginBurst`, `KomodoManualDeploy`.
- The subject names the thing watched (service, host, app); the condition is
  what went wrong. No host or instance in the name — that belongs in labels.
- One alert name per condition across the fleet; the instance/host/container is
  a label, so `InstanceDown` covers every host.

## 3. Labels

Required on every rule:

| Label | Value | Used for |
|---|---|---|
| `severity` | `critical` \| `warning` \| `info` (`heartbeat` on `Watchdog` only, §1) | routing (§1, §7) |
| `source` | `loki` \| `external-monitor` | routing + provenance; `loki` = ruler on kdk-log-01, `external-monitor` = Prometheus on kdk-mon-01 |
| `scope` | the rule family / file (`containers`, `hosts`, `jellyfin`, `komodo`, …) | grouping, dashboards, inhibition targeting |

Conventions:

- The cAdvisor scrape adds `host`, `stack` and `service` to container series
  (`stacks/monitoring/prometheus/prometheus.yml` `metric_relabel_configs`), so
  container rules get `host`/`service`/`stack` for free — use them in the
  summary and for inhibition.
- Client-keyed log rules derive a single `client` label with the
  `label_format client="{{ if .request_Cf_Connecting_Ip }}…{{ else }}…{{ end }}"`
  pattern, so the Cloudflare client IP (not Traefik's peer) is what you see.
- `kdk_inferred: "true"` marks a rule written against log text **not yet seen
  in this lab**. Promote it (drop the label) once it has fired on a real event,
  or delete it, within 30 days.
- `notify: "phone"` is an **opt-in on an `info` rule only** (it requires
  `severity: info`; it is meaningless and must not be set on warning/critical,
  which already page). It says "this info alert is security-adjacent — ping the
  phone promptly as well as filing it in the e-mail digest". The route (§7)
  sends it to a quiet Pushover (priority -1) with `continue: true` so the digest
  still gets it. Use it sparingly, for low-rate security signals (a 2FA change,
  an admin write, a login from the internet), never for high-rate provenance
  rules like `KomodoManualDeploy`.

## 4. Annotations

Every rule carries:

- **`summary`** — one line, the house format
  `<subject>: <what> (<host/instance>, <actor/client if any>)`. It is the
  Pushover title line and the email subject body.
  Example: `tdarr-node OOM-killed on kdk-dkr-01`.
- **`description`** — one or two sentences: what it means and the first thing to
  check. Name the likely cause when it is known.
- **`runbook`** — a repo-relative path **with an anchor** into
  `docs/runbooks/`, e.g. `docs/runbooks/pushover-alerts.md#containers`. Every
  rule has one; the anchor must exist.

## 5. `for:` defaults

`for:` is how long the condition must hold before the alert fires — it debounces
flaps.

| Rule kind | `for:` | Why |
|---|---|---|
| Host / endpoint reachability (`up == 0`, `probe_success == 0`) | **≥ 5m** (smart-home 3m, `DnsServiceDown` 3m) | ride out a restart or a scrape blip; household DNS down should not wait 5m, and 3m still clears the ~2 min network blip of 2026-12-17 |
| Resource pressure (disk, memory, temp) | 10–30m | slow-moving; a brief spike is not an incident |
| Security tripwire / burst counter (log rules) | `0m` | the count window (`[10m]`) already debounces; catch the first occurrence |
| Point-in-time event (OOM kill, manual deploy) | `0m` | it either happened in the window or it didn't |

Default to **5m** for anything metric-based and reachability-shaped; drop to
`0m` only for log-burst counters and discrete events.

## 6. Inhibition

One incident should be one page. Add an `inhibit_rules` entry when alert B is a
**guaranteed consequence** of alert A, so B is redundant while A fires. Source
and target must share the `equal:` labels (or be targeted by a specific
`alertname`), and never inhibit something that could be an independent fault.

Live examples (`alertmanager.yml`):

- `AlertmanagerDown` inhibits `LokiRulerCannotNotify` and
  `LokiRulerNoAlertmanager` — if the published `:9093` is down, the ruler
  obviously cannot deliver, so that is the same incident; but
  `LokiRulerConfigReloadFailed` (a bad rule file) is **not** inhibited, because
  it is unrelated. It also inhibits `LokiRulerNotificationsDropped` (the ruler
  drops alerts it cannot hand to the missing `:9093`). `LokiRulerCannotNotify`
  and `LokiRulerNoAlertmanager` inhibit `LokiRulerNotificationsDropped` too, so a
  broken log-01 → `:9093` path pages once.
- `InstanceDown` for kdk-log-01 (`instance="10.1.20.21:9100"`; node-external has
  no `host` label) inhibits `LokiDown`: a host down takes Loki with it.
  `LokiDown` waits `7m` against `InstanceDown`'s `5m` so the source is already
  firing; if Loki stays down after the host is back, the inhibit lifts and
  `LokiDown` pages.
- `MonitoringBlackout` (service.yml `availability` group; fires when
  `count(up==0) + count(probe_success==0) >= 10`) inhibits `InstanceDown`,
  `EndpointDown`, `SmartHomeEndpointDown`, `CadvisorDown`, `NetExporterDown`,
  `SmartHomeProbeExporterDown`, `IdracExporterDown`, the Komodo-side
  `KomodoServerUnreachable` / `KomodoServerDockerUnavailable`, the probe-job
  `DnsResolverDown` / `PingTargetDown` / `DeeEncoderDown` and `LokiDown`, so a correlated reachability loss pages **once** instead of 15+ times (the
  2026-10-27 02:10–02:50 blackout, ~18 targets down across 4 hosts/subnets). The
  per-target detail stays visible in the Alertmanager UI. `DnsServiceDown` is
  left out on purpose: kdk-mon-01 resolves through the AdGuard VIPs, so a full
  DNS outage can fire the blackout too and the DNS page is the cause. It is
  delivered only while `.54` (or any resolver) answers: Alertmanager resolves
  Pushover through the AdGuard VIPs alone, so a full AdGuard outage is
  undeliverable until it gets a non-AdGuard fallback resolver (follow-up).
- `DnsServiceDown` inhibits `DnsResolverDown` (household DNS down explains each
  replica failing), and `PingTargetDown` inhibits `IdracExporterDown` with
  `equal: [instance]` (a BMC that does not answer ping cannot be scraped).

Future work: a finer, **per-host** cascade — a host's `InstanceDown` inhibiting
only that host's `EndpointDown` / `CadvisorDown` / `ContainerOOMKilled` — so a
single dead host (below the blackout threshold) is also one page. That needs a
shared `host` label on the probe/host rules first, so it is deferred;
`MonitoringBlackout` covers the fleet-wide case today.

## 7. Routing

Set in `alertmanager.yml`; routing keys on labels, never on rule names:

| Match | Receiver | Transport |
|---|---|---|
| `severity="heartbeat"` (matched first) | `blackhole` | nothing: the `Watchdog` heartbeat, read back by `stacks/deadman` |
| `severity="critical"` | `critical-ops` | Pushover (high) **+** email, 1 h repeat |
| `severity="info", notify="phone"` | `pushover-quiet` (then `continue`) | quiet Pushover (priority -1), 15 s/1 m grouping — then falls through to the info digest |
| `severity="info"` | `email-info` | email only, grouped into a ~6 h digest, 24 h repeat |
| `source="loki"` (the rest → `warning`) | `pushover` | Pushover, per-host grouping, 12 h repeat |
| everything else | `pushover` (default) | Pushover, 4 h repeat |

The `notify="phone"` route is listed **before** the generic `severity="info"`
route and sets `continue: true`, so a security-adjacent info alert pings the
phone within seconds *and* still lands in the e-mail digest.

- **Pushover** gets every page-worthy alert (critical + warning). It is a SaaS
  that shares no failure domain with the lab, so it is the channel that must
  always work. Critical is delivered to **both** Pushover and email, so a mail
  outage never drops a page.
- **Email** goes through the in-lab Proton bridge smarthost (`10.1.20.20:25`,
  STARTTLS, `smtp_auth_password_file`), the same relay Authelia uses. It carries
  criticals (a durable second record) and the info digest.
- Two info rules are high-rate (2026-10-31: `KomodoManualDeploy` ~35/day,
  `RequestAppsContainerChange` ~32/day). The info route groups hard
  (`group_interval: 6h`, `repeat_interval: 24h`) so a busy info rule is one
  digest mail, not a flood. If an info rule is noisier than it is useful, raise
  its threshold or lengthen its window rather than widening the route.

## 8. Testing a rule before it ships

Validate locally with the pinned engine images (same versions the hosts run;
bump these with the compose pin) so "it parses here" means "it parses there".

**Metric rules — syntax:**

**Laptop, repo root**

```sh
docker run --rm -v "$PWD:/w:ro" -w /w --entrypoint promtool prom/prometheus:v3.16.0 check rules stacks/monitoring/prometheus/rules/*.yml   # no-sudo-ok (laptop)
```

**Metric rules — behaviour (unit tests):** test files live in
`stacks/monitoring/prometheus/tests/` — **not** in `rules/`, which Prometheus
globs as `rules/*.yml` and would try to load as rules.

**Laptop, repo root**

```sh
docker run --rm -v "$PWD:/w:ro" -w /w --entrypoint promtool prom/prometheus:v3.16.0 test rules stacks/monitoring/prometheus/tests/*_test.yml   # no-sudo-ok (laptop)
```

**Alertmanager config:**

**Laptop, repo root**

```sh
docker run --rm -v "$PWD/stacks/monitoring/alertmanager:/a:ro" --entrypoint amtool prom/alertmanager:v0.35.1 check-config /a/alertmanager.yml   # no-sudo-ok (laptop)
```

(The secret files — `pushover-*`, `proton-bridge-smtp-password` — are installed
on the host by the monitoring `pre_deploy`, not in git; `amtool check-config`
validates structure and templates without them.)

**Log rules (LogQL):** there is no offline LogQL linter in this repo (the
`grafana/loki` image is distroless and ships no `lokitool`; `-verify-config`
checks the server config, not rule files). Before merging, YAML-parse the
files and check the §3/§4 fields; after the deploy, the live ruler on
kdk-log-01 is the authoritative check, and it exits non-zero on failure:

```sh
# before merge, on the laptop at the repo root: every rule file parses
for f in stacks/loki/rules/*.yml; do python3 -c 'import sys,yaml; yaml.safe_load(open(sys.argv[1]))' "$f" || echo "BAD $f"; done
# after deploy (from kdk-mon-01): the ruler loaded every group and no rule is unhealthy
ssh kdkadmin@10.1.20.30 'curl -sf http://10.1.20.21:3100/prometheus/api/v1/rules' \
  | jq -e '(.data.groups | length) > 0 and ([.data.groups[].rules[] | select(.health != "ok")] | length == 0)'
```

Prefer replaying a new log rule's LogQL over a past window in Grafana Explore
before shipping — a rule on a path regex must be checked against real client
and edge-probe (`kdk-edge-probe/1` UA) traffic first, so it does not page on a
probe or a 403.
