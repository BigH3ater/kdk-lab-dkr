# house-planner

Furniture-layout planner with a 3D walk-through at `house.kmkdp.com` (kdk-dkr-01,
LAN + Tailscale, Authelia). Service page: [docs/services/house-planner.md](../../docs/services/house-planner.md).

| Path | What |
|---|---|
| `compose.yaml` | `web` (nginx: static + `/api/` proxy) and `api` (Python stdlib + SQLite) |
| `nginx.conf` | nginx server block (single-file mount; `kdk.config-sha` recreates on change) |
| `api/app.py` | the API; `api/catalog.json` is the built-in furniture catalog (inches) |
| `api/tests/` | `python3 -m unittest discover -s stacks/house-planner/api/tests` |
| `static/` | frontend: plain HTML/CSS/ES modules, no build step |
| `static/vendor/three-0.187.0/` | three.js **0.187.0** (`build/three.module.js`, `build/three.core.js`, `examples/jsm/controls/OrbitControls.js`) from https://registry.npmjs.org/three/-/three-0.187.0.tgz, MIT licence (`LICENSE`). To update: replace the directory with the new version's files, rename it and the import map in `index.html` |
| `sample/plan.json` | made-up two-level box house for dev and tests |
| `dev/e2e_check.py` | headless browser check (playwright), instructions in its docstring |

**The real plan never goes in this repo.** It is the owner's export
(`house-planner/plan@1`), copied by hand to `/opt/kdk-lab/house-planner/data/plan.json`.
`.gitignore` blocks `data/` and any `plan.json` outside `sample/`.

Local dev with the sample plan:

```bash
mkdir -p /tmp/hp && cp stacks/house-planner/sample/plan.json /tmp/hp/
HP_DATA_DIR=/tmp/hp HP_STATIC_DIR=stacks/house-planner/static HP_DEV_USER=dev \
  python3 stacks/house-planner/api/app.py   # http://127.0.0.1:8080
```

`HP_DEV_USER` and `HP_STATIC_DIR` are dev-only; compose sets neither.
