// Tests for the Komodo `deploy-failures` action (komodo/resources.toml).
//
// Same approach as deploy-changed.test.mjs: the action's file_contents is read
// straight out of resources.toml; the plain-JS decision block is evaluated on
// its own, and the whole action runs against a mock `komodo` client.
//
// Run: node --test komodo/tests/   (CI: .github/workflows/komodo-actions.yml)
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, writeFileSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const toml = readFileSync(join(here, "..", "resources.toml"), "utf8");

function actionSource(name) {
  const at = toml.indexOf(`[[action]]\ntags = ["kdk-lab"]\nname = "${name}"`);
  assert.ok(at >= 0, `action ${name} not found in resources.toml`);
  const open = toml.indexOf("file_contents = '''\n", at) + "file_contents = '''\n".length;
  const close = toml.indexOf("\n'''", open);
  return toml.slice(open, close);
}
const SRC = actionSource("deploy-failures");

const BEGIN = "// ---- decision logic:", END = "// ---- end decision logic ----";
assert.ok(SRC.includes(BEGIN) && SRC.includes(END), "decision-logic markers missing");
// The block reads ALERTER from the preamble; give it the same value.
const pre = SRC.slice(0, SRC.indexOf(BEGIN));
const block = SRC.slice(SRC.indexOf(BEGIN), SRC.indexOf(END));
const L = new Function(`${pre}\n${block}\nreturn { failedDeploys, alertFor, ALERTER, LOOKBACK_MS };`)();

const NOW = 1_800_000_000_000;
const MIN = 60_000;
const PROCEDURE = "000000000000000000000001";
const ACTION = "000000000000000000000002";
const SYNC = "000000000000000000000005";
const upd = (over = {}) => ({
  id: "u", operation: "DeployStack", success: false, status: "Complete",
  operator: ACTION, target: { type: "Stack", id: "s-media" }, start_ts: NOW - 5 * MIN, ...over,
});

const on = (id, over = {}) => upd({ target: { type: "Stack", id }, ...over });

test("failedDeploys keeps finished, failed, Action-run deploys inside the lookback", () => {
  const keep = on("s-media");
  const got = L.failedDeploys([
    keep,
    on("s-a", { operator: PROCEDURE }),           // fails its Procedure -> ProcedureFailed
    on("s-b", { operator: SYNC }),                // fails RunSync; no RunSync finished since
    on("s-c", { status: "InProgress" }),          // not finished yet
    on("s-d", { success: true }),                 // did not fail
    on("s-e", { operation: "RestartStack" }),     // other operation
    on("s-f", { start_ts: NOW - 46 * MIN }),      // started before the 45 min lookback
    upd({ target: { type: "Deployment", id: "d" } }),
    null,
  ], NOW, L.LOOKBACK_MS);
  assert.deepEqual(got, [keep]);
  assert.deepEqual(L.failedDeploys(undefined, NOW, L.LOOKBACK_MS), []);
});

test("only the NEWEST finished deploy per stack counts", () => {
  // failure, then a fixing success: not reported
  assert.deepEqual(L.failedDeploys([
    on("s-x", { success: true, start_ts: NOW - 3 * MIN }),
    on("s-x", { success: false, start_ts: NOW - 20 * MIN }),
  ], NOW, L.LOOKBACK_MS), []);
  // success, then a failure: reported (the newest one)
  const bad = on("s-y", { success: false, start_ts: NOW - 3 * MIN });
  assert.deepEqual(L.failedDeploys([
    on("s-y", { success: true, start_ts: NOW - 20 * MIN }),
    bad,
  ], NOW, L.LOOKBACK_MS), [bad]);
  // a newer deploy still running does not hide or clear the last finished one
  assert.deepEqual(L.failedDeploys([
    on("s-z", { status: "InProgress", success: false, start_ts: NOW - 1 * MIN }),
    on("s-z", { success: false, start_ts: NOW - 4 * MIN }),
  ], NOW, L.LOOKBACK_MS).length, 1);
});

// RunSync Updates (the action reads them with ListUpdates operation RunSync).
const sync = (over = {}) => ({
  id: "r", operation: "RunSync", success: true, status: "Complete",
  operator: PROCEDURE, target: { type: "ResourceSync", id: "kdk-lab-dkr" }, start_ts: NOW - 1 * MIN, ...over,
});

test("a failed sync deploy is reported only once a LATER RunSync finished without retrying it", () => {
  const bad = on("s-silo", { operator: SYNC, start_ts: NOW - 23 * MIN });
  const parent = sync({ start_ts: NOW - 23 * MIN - 2000 });     // the RunSync that queued it
  // its own RunSync started before it: never counts, green or not (2.3.x left it green)
  assert.deepEqual(L.failedDeploys([bad], NOW, L.LOOKBACK_MS, [parent]), []);
  assert.deepEqual(L.failedDeploys([bad], NOW, L.LOOKBACK_MS, []), []);
  // next tick's RunSync retried it and failed again: the retry is the newest (its parent is red)
  assert.deepEqual(L.failedDeploys([on("s-silo", { operator: SYNC, start_ts: NOW - 8 * MIN + 2000 }), bad],
    NOW, L.LOOKBACK_MS, [sync({ start_ts: NOW - 8 * MIN, success: false }), parent]), []);
  // next tick's RunSync red for ANOTHER stack and did not retry this one: reported
  assert.deepEqual(L.failedDeploys([bad], NOW, L.LOOKBACK_MS,
    [sync({ start_ts: NOW - 8 * MIN, success: false }), parent]), [bad]);
  // next tick's RunSync still running: not yet
  assert.deepEqual(L.failedDeploys([bad], NOW, L.LOOKBACK_MS,
    [sync({ start_ts: NOW - 1 * MIN, status: "InProgress", success: false }), parent]), []);
  // next tick's RunSync green and the failure is still the newest deploy: reported
  assert.deepEqual(L.failedDeploys([bad], NOW, L.LOOKBACK_MS,
    [sync({ start_ts: NOW - 8 * MIN }), parent]), [bad]);
  // ... unless a later deploy (that sync's retry, deploy-changed, a hand deploy) fixed it
  assert.deepEqual(L.failedDeploys([on("s-silo", { success: true, start_ts: NOW - 8 * MIN + 2000 }), bad],
    NOW, L.LOOKBACK_MS, [sync({ start_ts: NOW - 8 * MIN }), parent]), []);
  // a later RunSync does not uncover a Procedure-stage failure (it fails its Procedure)
  assert.deepEqual(L.failedDeploys([on("s-dns-reconcile", { operator: PROCEDURE, start_ts: NOW - 23 * MIN })],
    NOW, L.LOOKBACK_MS, [sync({ start_ts: NOW - 8 * MIN })]), []);
  // non-RunSync or malformed entries in the sync list are ignored
  assert.deepEqual(L.failedDeploys([bad], NOW, L.LOOKBACK_MS,
    [sync({ start_ts: NOW - 8 * MIN, operation: "RunProcedure" }), sync({ start_ts: undefined }), null]), []);
});

test("live 2026-12 cases: midnight flaps and per-tick failures stay silent, an unretried one pages", () => {
  const T = NOW - 30 * MIN, at = (m) => T + m * MIN;
  const dns = (m, over) => on("s-dns-reconcile", { start_ts: at(m), ...over });
  // run the decision as the action would at each of its slots after T (T+8, +23, +38)
  const slots = (deploys, syncs) => [8, 23, 38].map((m) =>
    L.failedDeploys(deploys.filter((u) => u.start_ts <= at(m)), at(m), L.LOOKBACK_MS,
      syncs.filter((s) => s.start_ts <= at(m))).map((u) => u.target.id));
  // 2.3.x midnight (12-28 00:00Z): sync deploy fails, the dns stage's deploy 13s later works
  assert.deepEqual(slots(
    [dns(0, { operator: SYNC }), dns(0.22, { operator: PROCEDURE, success: true }),
     dns(15, { operator: SYNC, success: true }), dns(15.22, { operator: PROCEDURE, success: true })],
    [sync({ start_ts: at(0) - 2000 }), sync({ start_ts: at(15) - 2000 })]), [[], [], []]);
  // 2.4.0 midnight: the failed sync deploy fails RunSync (no dns stage), next tick's retry works
  assert.deepEqual(slots(
    [dns(0, { operator: SYNC }), dns(15, { operator: SYNC, success: true })],
    [sync({ start_ts: at(0) - 2000, success: false }), sync({ start_ts: at(15) - 2000 })]), [[], [], []]);
  // hermes (12-29): retried and failing every tick, every RunSync red -> KomodoRunFailed only
  const h = (m) => on("s-hermes", { operator: SYNC, start_ts: at(m) });
  assert.deepEqual(slots([h(0), h(15), h(30)],
    [0, 15, 30].map((m) => sync({ start_ts: at(m) - 2000, success: false }))), [[], [], []]);
  // observability-agent-dmz01 (12-29 04:45Z): failed, never retried, the next syncs green
  assert.deepEqual(slots([on("s-obs", { operator: SYNC, start_ts: at(0) })],
    [sync({ start_ts: at(0) - 2000, success: false }), sync({ start_ts: at(15) - 2000 }), sync({ start_ts: at(30) - 2000 })]),
    [[], ["s-obs"], ["s-obs"]]);
});

test("a hand deploy (a user id as operator) is reported too", () => {
  assert.equal(L.failedDeploys([upd({ operator: "6aa40f000000000000000abc" })], NOW, L.LOOKBACK_MS).length, 1);
});

test("alertFor sends the stack name only, to the one alerter, as WARNING", () => {
  assert.deepEqual(L.alertFor("media"), {
    level: "WARNING",
    message: "DeployStack failed: media",
    details: "Open the stack's latest Update in Komodo for the reason.",
    alerters: ["loki-komodo-alerts"],
  });
  // The Loki rule KomodoDeployFailed extracts the stack with this pattern.
  assert.match(L.alertFor("grocery-weekly").message, /^DeployStack failed: [A-Za-z0-9_.-]+$/);
  // The alerter name must be the [[alerter]] declared in resources.toml.
  assert.ok(toml.includes(`[[alerter]]\ntags = ["kdk-lab"]\nname = "${L.ALERTER}"`));
});

// ---- the whole action against a mock client ----
const dir = mkdtempSync(join(tmpdir(), "deploy-failures-"));
const mod = join(dir, "action.mts");
writeFileSync(mod, `export default async function (komodo: any, console: any) {\n${SRC}\n}\n`);
const run = (await import(pathToFileURL(mod).href)).default;

function world(updates, { undelivered = [], throwing = [], syncs = [] } = {}) {
  const calls = [], logs = [];
  const komodo = {
    async read(m, p) {
      calls.push(["read", m, p]);
      if (m === "ListUpdates" && p.query.operation === "DeployStack") return { updates, next_page: null };
      if (m === "ListUpdates" && p.query.operation === "RunSync") return { updates: syncs, next_page: null };
      if (m === "GetStack") {
        if (p.stack === "s-gone") throw new Error("not found");
        return { name: p.stack.replace(/^s-/, "") };
      }
      throw new Error(`unexpected read ${m}`);
    },
    async write(m) { calls.push(["write", m]); throw new Error(`unexpected write ${m}`); },
    async execute(m) { calls.push(["execute-nowait", m]); throw new Error("use execute_and_poll"); },
    async execute_and_poll(m, p) {
      calls.push(["execute", m, p]);
      if (throwing.some((n) => p.message.endsWith(`: ${n}`))) throw new Error("403 forbidden");
      return { success: !undelivered.some((n) => p.message.endsWith(`: ${n}`)) };
    },
  };
  return { komodo, calls, logs, console: { log: (s) => logs.push(String(s)) } };
}

test("one SendAlert per failed stack, deduplicated, no variable writes", async () => {
  const now = Date.now();
  const w = world([
    upd({ start_ts: now - 2 * MIN }),
    upd({ start_ts: now - 9 * MIN }),                                   // same stack again
    upd({ start_ts: now - 3 * MIN, target: { type: "Stack", id: "s-grocery-weekly" } }),
    upd({ start_ts: now - 3 * MIN, operator: PROCEDURE, target: { type: "Stack", id: "s-dns-reconcile" } }),
    upd({ start_ts: now - 4 * MIN, target: { type: "Stack", id: "s-gone" } }),   // GetStack fails -> id
  ]);
  await run(w.komodo, w.console);
  const lists = w.calls.filter((c) => c[1] === "ListUpdates").map((c) => c[2]);
  assert.deepEqual(lists, [
    { query: { operation: "DeployStack" }, page: 0 },
    { query: { operation: "RunSync" }, page: 0 },
  ]);
  const sent = w.calls.filter((c) => c[0] === "execute").map((c) => [c[1], c[2].message]);
  assert.deepEqual(sent, [
    ["SendAlert", "DeployStack failed: media"],
    ["SendAlert", "DeployStack failed: grocery-weekly"],
    ["SendAlert", "DeployStack failed: s-gone"],
  ]);
  assert.equal(w.calls.filter((c) => c[0] === "write").length, 0);
  assert.match(w.logs.at(-1), /alerted: media, grocery-weekly, s-gone/);
});

test("nothing failed: no alert, one summary line", async () => {
  const w = world([]);
  await run(w.komodo, w.console);
  assert.equal(w.calls.filter((c) => c[0] === "execute").length, 0);
  assert.match(w.logs.at(-1), /0 failed deploy\(s\) in 45 min; alerted: none/);
});

test("a SendAlert that was not delivered fails the action (ActionFailed), after trying every stack", async () => {
  const now = Date.now();
  const w = world([
    upd({ start_ts: now - 2 * MIN }),
    upd({ start_ts: now - 3 * MIN, target: { type: "Stack", id: "s-grocery-weekly" } }),
  ], { undelivered: ["media"] });
  await assert.rejects(run(w.komodo, w.console), /SendAlert did not deliver for: media/);
  assert.equal(w.calls.filter((c) => c[0] === "execute").length, 2);
});

test("a SendAlert that throws for one stack: the others are still sent, then the action fails", async () => {
  const now = Date.now();
  const w = world([
    upd({ start_ts: now - 2 * MIN }),
    upd({ start_ts: now - 3 * MIN, target: { type: "Stack", id: "s-grocery-weekly" } }),
    upd({ start_ts: now - 4 * MIN, target: { type: "Stack", id: "s-hermes" } }),
  ], { throwing: ["media"] });
  await assert.rejects(run(w.komodo, w.console), /SendAlert did not deliver for: media \(Error: 403 forbidden\)/);
  const sent = w.calls.filter((c) => c[0] === "execute").map((c) => c[2].message);
  assert.deepEqual(sent, ["DeployStack failed: media", "DeployStack failed: grocery-weekly", "DeployStack failed: hermes"]);
});

test("a deploy fixed by a later deploy is not reported by the action", async () => {
  const now = Date.now();
  const w = world([
    upd({ start_ts: now - 2 * MIN, success: true }),      // newest: fixed
    upd({ start_ts: now - 20 * MIN }),                    // older failure
  ]);
  await run(w.komodo, w.console);
  assert.equal(w.calls.filter((c) => c[0] === "execute").length, 0);
  const list = w.calls.find((c) => c[1] === "ListUpdates");
  assert.deepEqual(list[2], { query: { operation: "DeployStack" }, page: 0 });
});

test("a failed sync deploy the next RunSync did not retry is sent; one retried every tick is not", async () => {
  const now = Date.now();
  // hermes is retried and fails on every tick (each RunSync red); silo failed
  // once, 23 min ago, and the red RunSync since did not retry it
  const w = world([
    upd({ start_ts: now - 23 * MIN, operator: SYNC, target: { type: "Stack", id: "s-silo" } }),
    upd({ start_ts: now - 23 * MIN, operator: SYNC, target: { type: "Stack", id: "s-hermes" } }),
    upd({ start_ts: now - 8 * MIN, operator: SYNC, target: { type: "Stack", id: "s-hermes" } }),
  ], { syncs: [
    sync({ start_ts: now - 8 * MIN - 2000, success: false }),
    sync({ start_ts: now - 23 * MIN - 2000, success: false }),
  ] });
  await run(w.komodo, w.console);
  assert.deepEqual(w.calls.filter((c) => c[0] === "execute").map((c) => c[2].message), ["DeployStack failed: silo"]);
  const g = world([
    upd({ start_ts: now - 23 * MIN, operator: SYNC, target: { type: "Stack", id: "s-silo" } }),
  ], { syncs: [sync({ start_ts: now - 8 * MIN }), sync({ start_ts: now - 23 * MIN - 2000, success: false })] });
  await run(g.komodo, g.console);
  assert.deepEqual(g.calls.filter((c) => c[0] === "execute").map((c) => c[2].message), ["DeployStack failed: silo"]);
});
