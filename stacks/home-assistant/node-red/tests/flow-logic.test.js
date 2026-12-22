#!/usr/bin/env node
/*
 * Unit tests for the Roborock flow's function-node logic (tab rr_tab_1).
 *
 * Node-RED is not run here. Each function node's `func` body is loaded straight
 * out of flows.json and executed with a mock Node-RED scope (node/msg/flow/global),
 * so the tests exercise the exact source that ships. Run: node flow-logic.test.js
 *
 * Covers the 2026-11-02 restart-resilience / mop-failure changes:
 *   - unavailable/unknown transitions are ignored (trigger config + f_ev_idle)
 *   - a restart with an active run -> interrupted notice, no room stamps
 *   - Wednesday mop due / Thursday catch-up after a failed Wednesday / no double mop
 *   - resume-drop after recharge -> mop gate, no stamping
 *   - every mop-failure path emits exactly one rr_mop_failed notify
 *
 * 2026-11-04 (fix/roborock-mop-catchup-water, after the Tue 11-03 double mop):
 *   - shared rrMopDue rule: Wed unless a mop ran in 48 h; catch-up Thu/Fri only
 *   - f_mopchk needs a 20-min quiet window + robot home; water shortage = failed
 *   - mid-pass water watch (t_mopwater -> f_mopwater -> f_mopfail), one alert
 *   - f_rc: a sweep under 10 min with no progress does not stamp the 12 rooms
 *
 * 2026-11-04 (fix/roborock-dashboard-2, after the robot's own mop routine):
 *   - f_ev_idle: error -> idle is not "Stopped by hand"
 *   - f_track 'job': a robot-started job replaces the last run's final phase
 *
 * 2026-11-07 (feat/roborock-dock-watcher, after zone A could not dock):
 *   - stage dock watcher f_dw: retry once, alert, hold 30 min, continue or cancel
 *
 * 2026-11-12 (feat/roborock-mop-day-mop-only, owner: "Wednesday just mops"):
 *   - f_pre out 2: a mop-due day with a clean dock skips stages 1-4, mop pass only
 *   - dock/water problem on a mop day -> normal vacuum run; non-mop days unchanged
 *
 * 2026-11-18 (fix/roborock-hand-stop-and-mop-steps, owner design interview):
 *   - hand stop (person / robot button / stop / dashboard cancel) cancels the
 *     rest of the run, ends the robot's job, docks it, one quiet note
 *   - Node-RED runs the 7 mop steps itself; nothing presses button.mr_slave_mopping
 *   - rrMopDue = Wednesday only (no Thu/Fri catch-up); rr_last_mop_run only after 7/7
 *   - "Mop all floors" runs the same 7 steps on any day
 *
 * 2026-12-06 (feat/roborock-miss-slave-main-floor): Miss Slave (vacuum.miss_slave)
 * takes the main floor, vacuum only. The mop sections above were removed with
 * the mop nodes; sections M1-M9 cover the new run (order, zones, schedule,
 * ordered-clean fallback, buttons, Vikunja).
 *
 * 2026-12-07 (feat/roborock-carpet-max-deep): carpet rooms (master bedroom,
 * closet, Rachel's office) on fan max + route deep_plus, the rest on balanced +
 * standard, water always off; the closet runs as its own job before the two
 * baths; battery gates 75 % / 45 %. Section M10.
 *
 * 2026-12-18 (feat/rr-office-catchup): office done? by cleaned AREA (< 5 m² =
 * not cleaned, not stamped) instead of wall time, and the 19:30 office catch-up
 * (f_cu, group 10). Section M13.
 */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const FLOWS = path.join(__dirname, "..", "flows.json");
const SETTINGS = path.join(__dirname, "..", "settings.js");
const flows = JSON.parse(fs.readFileSync(FLOWS, "utf8"));
const byId = Object.fromEntries(flows.map((n) => [n.id, n]));
// Rachel's office as its own last job (2026-11-05)
const OFFICE = {
  settle: "9622cf35f026db07", empty: "01106f5dbc94d4f5", collect: "94d58a61d89a1ad3",
  cancel: "ca1916c27f53f848", clean: "81b9a3c1de858b4b", arm: "04fdb2cbff7f4717",
  wait: "207dee7e272ef8ca", done: "00542ec58ae4b642", timeout: "901de950dde3341c",
  evt: "6c199d35c11dfb67", evtDone: "91b1b1f09a52fd7f",
  armBat: "0a16ecfa0db17379", waitBat: "48ec4456670321ea", guardBat: "e51e862e40c73c54",
  batTimeout: "9029a00410cdd730", modeSet: "2ee2d6a013693735", modeSettle: "48ad94fcac20fbaa",
  modeCheck: "767583b46867c07c", modeRetry: "0b65a9ea45b037e3",
};

// ---- tiny assert harness --------------------------------------------------
let passed = 0, failed = 0;
function ok(cond, name) {
  if (cond) { passed++; } else { failed++; console.log("  FAIL:", name); }
}
function eq(a, b, name) { ok(JSON.stringify(a) === JSON.stringify(b), name + ` (got ${JSON.stringify(a)})`); }

// ---- mocks ----------------------------------------------------------------
function mkFlow(init) {
  const s = Object.assign({}, init);
  return { _s: s, get: (k) => s[k], set: (k, v) => { s[k] = v; } };
}
function mkGlobal(states) {
  return { get: (k) => (k === "homeassistant" ? { srv: { states } } : undefined) };
}
const nodeMock = { warn() {}, status() {}, error() {} };

function state(map) {
  const out = {};
  for (const [k, v] of Object.entries(map)) {
    out[k] = typeof v === "object" ? v : { state: String(v) };
  }
  return out;
}

// run a function node's body with the given scope; returns its return value
function run(id, msg, flow, global) {
  const body = byId[id].func;
  const fn = new Function("node", "msg", "flow", "global", "context", "env", "RED", body);
  return fn(nodeMock, msg, flow || mkFlow({}), global || mkGlobal({}), {}, { get() {} }, {});
}

// The ordered segment cleans (s_49, s_R2) are JSONata (dataType jsonata): an
// ordered form with clean_order_mode 1 and a plain fallback. jsonata is not a
// dependency here, so read every "segments": [...] list out of the expression.
function jsonataSegs(id) {
  return [...byId[id].data.matchAll(/"segments": (\[[^\]]*\])/g)].map((m) => JSON.parse(m[1]));
}

// run with a fixed "now" (controls new Date() / Date.now() inside the body)
function withDate(fixedMs, fn) {
  const Real = Date;
  class Fake extends Real {
    constructor(...a) { if (a.length) super(...a); else super(fixedMs); }
    static now() { return fixedMs; }
  }
  global.Date = Fake;
  try { return fn(); } finally { global.Date = Real; }
}

// Wednesday 2026-11-04 09:00 local, and Thursday 2026-11-05 09:00 local
const WED = new Date(2026, 10, 4, 9, 0, 0).getTime();
const THU = new Date(2026, 10, 5, 9, 0, 0).getTime();
const lastMop = (ms) => ({ state: "x", attributes: { timestamp: Math.floor(ms / 1000) } });

// ===========================================================================
console.log("Item 1 -- trigger ignore flags + f_ev_idle");
for (const id of ["t_idle", "t_dock", "t_croom"]) {
  ok(byId[id].ignorePrevStateUnavailable === true, `${id} ignorePrevStateUnavailable`);
  ok(byId[id].ignorePrevStateUnknown === true, `${id} ignorePrevStateUnknown`);
}
ok(!byId["t_86"], "t_86 (water refilled -> Vikunja Fill water) removed: vacuum only since 2026-12-06");
// f_ev_idle (now the hand-stop classifier) is covered in section H below.

console.log("Item 1/3 -- context routed to the file store");
ok(/flow\.get\('rr_run', 'file'\)/.test(byId["f_track"].func), "f_track reads rr_run from file store");
ok(/flow\.set\('rr_run', run, 'file'\)/.test(byId["f_track"].func), "f_track writes rr_run to file store");
ok(fs.readFileSync(SETTINGS, "utf8").includes("file: { module: \"localfilesystem\""), "settings.js defines file store");

console.log("Item 2 -- HA reconnect recovery routing");
{
  const g = mkGlobal(state({ "sensor.miss_slave_status": "charging", "vacuum.miss_slave": "docked" }));
  // active run stuck at zone A (w_42 armed), robot already docked -> output 0
  let f = mkFlow({ rr_run: { active: true, phase: "Master bedroom — zone A" }, rr_pending: "w_42", rr_waitgen: 1 });
  let r = run("f_hareconn", { payload: { event: "states_loaded" } }, f, g);
  ok(r[0] && !r[1] && !r[2] && !r[3], "reconnect zone A -> out0 only");
  ok(f.get("rr_waitgen") === 2 && f.get("rr_pending") === "" && r[0].rr_wgen === 2, "recovery bumps gen + clears pending + stamps msg");
  // second burst event is throttled (reconnAt set) -> no output
  let r2 = run("f_hareconn", { payload: { event: "running" } }, f, g);
  eq(r2, [null, null, null, null, null], "reconnect burst throttled");
  // battery wait before the master bedroom: no dock wait pending, nothing to recover
  f = mkFlow({ rr_run: { active: true, phase: "Dock — emptying, then the master bedroom (battery 50%)" }, rr_pending: "w_Abat", rr_waitgen: 7 });
  eq(run("f_hareconn", { payload: { event: "running" } }, f, g), [null, null, null, null, null], "reconnect during the master bedroom battery wait -> nothing");
  // closet + baths wait pending, robot docked -> out4
  f = mkFlow({ rr_run: { active: true, phase: "Closet and baths (3 rooms)" }, rr_pending: "w_R2", rr_waitgen: 7 });
  r = run("f_hareconn", { payload: { event: "states_loaded" } }, f, g);
  ok(!r[0] && !r[1] && !r[2] && !r[3] && r[4] && r[4].rr_wgen === 8, "reconnect closet + baths -> out4 with bumped gen");
  ok(Array.isArray(run("f_r2done", r[4], f)) && run("f_r2done", r[4], f) !== null, "recovery msg passes f_r2done");
  // main sweep wait pending -> out2
  f = mkFlow({ rr_run: { active: true, phase: "Main floor sweep (6 rooms)" }, rr_pending: "w_54", rr_waitgen: 2 });
  r = run("f_hareconn", { payload: { event: "states_loaded" } }, f, g);
  ok(r[2] && !r[0] && !r[4], "reconnect main sweep -> out2 (d_rc)");
  // robot NOT docked -> no recovery (wait still valid)
  const g2 = mkGlobal(state({ "sensor.miss_slave_status": "segment_cleaning" }));
  f = mkFlow({ rr_run: { active: true, phase: "Master bedroom — zone A" }, rr_pending: "w_42" });
  eq(run("f_hareconn", { payload: { event: "running" } }, f, g2), [null, null, null, null, null], "reconnect not-docked -> nothing");
  // no active run -> nothing
  f = mkFlow({ rr_run: { active: false }, rr_pending: "w_42" });
  eq(run("f_hareconn", { payload: { event: "running" } }, f, g), [null, null, null, null, null], "reconnect inactive -> nothing");
  // non-ready client event -> nothing
  f = mkFlow({ rr_run: { active: true, phase: "Master bedroom — zone A" }, rr_pending: "w_42" });
  eq(run("f_hareconn", { payload: { event: "disconnected" } }, f, g), [null, null, null, null, null], "reconnect disconnected -> nothing");
}

console.log("Item 2 -- stale-wait guard (generation token) after a reconnect recovery");
{
  const g = mkGlobal(state({ "sensor.miss_slave_status": "charging", "vacuum.miss_slave": "docked" }));
  // arm w_42, then recover the run on reconnect
  const f = mkFlow({ rr_run: { active: true, phase: "Master bedroom — zone A" } });
  const armedMsg = {};
  run("arm_42", armedMsg, f);
  ok(f.get("rr_waitgen") === 1 && f.get("rr_pending") === "w_42" && armedMsg.rr_wgen === 1, "arm_42 sets gen+pending+stamp");
  const rec = run("f_hareconn", { payload: { event: "states_loaded" } }, f, g);
  ok(rec[0] && rec[0].rr_wgen === 2, "f_hareconn recovers with bumped gen");
  // the recovery message itself passes the success guard (current gen)
  ok(Array.isArray(run("f_short_A", rec[0], f)), "recovery msg passes f_short_A");
  // (1) the abandoned w_42 success firing LATER is dropped (stale gen)
  eq(run("f_short_A", armedMsg, f), null, "stale w_42 success dropped -> no double advance");
  // (2) the abandoned w_42 timeout firing later is dropped -> no stall/cancel
  eq(run("f_to_w_42", armedMsg, f), null, "stale w_42 timeout dropped -> no spurious cancel");

  // (3) the normal, non-recovered path still works (gen matches)
  const f2 = mkFlow({});
  const okMsg = {};
  run("arm_42", okMsg, f2);
  ok(Array.isArray(run("f_short_A", okMsg, f2)), "normal w_42 success passes");
  ok(f2.get("rr_pending") === "", "guard clears pending on a normal fire");
  const f3 = mkFlow({});
  const toMsg = {};
  run("arm_48", toMsg, f3);
  const to = run("f_to_w_48", toMsg, f3);
  ok(to && to.rr_stage === "Master bedroom zone B" && to.rr_mins === 75, "normal w_48 timeout passes -> stall msg");
}

console.log("Item 3 -- startup check (f_boot) + f_track interrupted (no stamps)");
{
  // no active run
  eq(run("f_boot", {}, mkFlow({ rr_run: { active: false } }), mkGlobal(state({ "sensor.miss_slave_status": "charging" }))),
     [null, null], "f_boot no active run -> nothing");
  // active + not cleaning -> interrupted evt (out0) + rr_restart notify (out1)
  let r = run("f_boot", {}, mkFlow({ rr_run: { active: true, phase: "Main floor sweep (6 rooms)" } }),
              mkGlobal(state({ "sensor.miss_slave_status": "charging", "binary_sensor.miss_slave_cleaning": "off" })));
  ok(r[0] && r[0].rr_evt === "failed" && r[0].rr_phase === "Interrupted by a restart", "f_boot interrupted -> failed evt");
  ok(r[1] && r[1].notify.tag === "rr_restart" && r[1].notify.urgent === false, "f_boot interrupted -> rr_restart notify");
  // active + still cleaning -> notify only, no evt (don't kill a live run)
  r = run("f_boot", {}, mkFlow({ rr_run: { active: true } }),
          mkGlobal(state({ "sensor.miss_slave_status": "segment_cleaning", "binary_sensor.miss_slave_cleaning": "on" })));
  ok(r[0] === null && r[1] && r[1].notify.tag === "rr_restart", "f_boot still-cleaning -> notify only, no evt");
  // states not loaded -> skip
  eq(run("f_boot", {}, mkFlow({ rr_run: { active: true } }), mkGlobal({})), [null, null], "f_boot no states -> skip");

  // f_track 'failed' must stamp NOTHING and clear active
  const f = mkFlow({ rr_run: { active: true, phase: "x", cancelled: false, near: "r" } });
  const tr = run("f_track", { rr_evt: "failed", rr_phase: "Interrupted by a restart" }, f);
  ok(Array.isArray(tr[1]) && tr[1].length === 0, "f_track failed -> no stamp output");
  ok(f.get("rr_run").active === false && f.get("rr_run").cancelled === true, "f_track failed -> run inactive+cancelled");
  // sanity: 'restdone' DOES stamp the 6 sweep rooms (so we know the no-stamp result is meaningful)
  const f2 = mkFlow({ rr_run: { active: true, phase: "x", cancelled: false, near: "" } });
  const tr2 = run("f_track", { rr_evt: "restdone" }, f2);
  ok(tr2[1].length === 1 && Array.isArray(tr2[1][0].payload.stamp) && tr2[1][0].payload.stamp.length === 6 && !tr2[1][0].payload.stamp.some((s) => /rachels_office/.test(s)), "f_track restdone -> 6 room stamps, office not among them");
}

console.log("Item 4b -- f_rcpoll resume / resume-drop");
{
  // resumed on its own -> out0 (back to wait dock rest)
  let r = run("f_rcpoll", {}, mkFlow({}), mkGlobal(state({ "sensor.miss_slave_status": "segment_cleaning" })));
  ok(r[0] && !r[1] && !r[2] && !r[3], "resume detected -> out0");
  // progress reset to 0 while charging -> drop -> out1 (d_55) + out2 notify, NOT a stamp
  r = run("f_rcpoll", {}, mkFlow({}),
          mkGlobal(state({ "sensor.miss_slave_status": "charging", "sensor.miss_slave_cleaning_progress": "0", "sensor.miss_slave_battery": "35" })));
  ok(!r[0] && r[1] && r[2] && !r[3], "resume-drop -> out1(d_55)+out2(notify)");
  ok(r[2].notify.tag === "rr_no_resume" && r[2].notify.urgent === true, "resume-drop notify tag rr_no_resume urgent");
  // still charging, progress>0, battery low -> loop (out3)
  r = run("f_rcpoll", { rr_rc_polls: 3 }, mkFlow({}),
          mkGlobal(state({ "sensor.miss_slave_status": "charging", "sensor.miss_slave_cleaning_progress": "40", "sensor.miss_slave_battery": "55" })));
  ok(!r[0] && !r[1] && !r[2] && r[3], "still charging -> loop (out3)");
  // charged & full for the 5th consecutive poll -> drop
  r = run("f_rcpoll", { rr_rc_full: 4 }, mkFlow({}),
          mkGlobal(state({ "sensor.miss_slave_status": "charging", "sensor.miss_slave_cleaning_progress": "40", "sensor.miss_slave_battery": "97" })));
  ok(r[1] && r[2] && /did not resume/.test(r[2].notify.message), "charged+full 10 min -> drop");
  // 330-min backstop (2026-12-07: 20 -> 80 % takes 174-276 min, the old 150-min cap dropped normal recharges)
  r = run("f_rcpoll", { rr_rc_polls: 74 }, mkFlow({}),
          mkGlobal(state({ "sensor.miss_slave_status": "charging", "sensor.miss_slave_cleaning_progress": "40", "sensor.miss_slave_battery": "60" })));
  ok(r[3] && !r[1], "150 min still charging (60 %) -> keep waiting");
  r = run("f_rcpoll", { rr_rc_polls: 164 }, mkFlow({}),
          mkGlobal(state({ "sensor.miss_slave_status": "charging", "sensor.miss_slave_cleaning_progress": "40", "sensor.miss_slave_battery": "60" })));
  ok(r[1] && r[2] && /within 330 min/.test(r[2].notify.message), "330-min backstop -> drop");
  r = run("f_rcpoll", { rr_rc_full: 4 }, mkFlow({}),
          mkGlobal(state({ "sensor.miss_slave_status": "charging", "sensor.miss_slave_cleaning_progress": "40", "sensor.miss_slave_battery": "86" })));
  ok(r[1] && /past 85%/.test(r[2].notify.message), ">= 85 % and not cleaning for 5 polls -> drop (she resumes at 80 %)");
  r = run("f_rcpoll", { rr_rc_full: 4 }, mkFlow({}),
          mkGlobal(state({ "sensor.miss_slave_status": "charging", "sensor.miss_slave_cleaning_progress": "40", "sensor.miss_slave_battery": "79" })));
  ok(r[3] && r[3].rr_rc_full === 0, "below 85 % -> counter resets, keep waiting");
  // run generation: a cancel + new Daily clean during the recharge must not be taken as "resumed"
  r = run("f_rcpoll", { rr_rc_gen: 3 }, mkFlow({ rr_startgen: 4 }), mkGlobal(state({ "sensor.miss_slave_status": "segment_cleaning" })));
  ok(r.every((x) => x === null), "f_rcpoll: newer run (rr_startgen moved on) -> dropped silently, the new sweep is not 'resumed'");
  r = run("f_rcpoll", { rr_rc_gen: 4 }, mkFlow({ rr_startgen: 4 }), mkGlobal(state({ "sensor.miss_slave_status": "segment_cleaning" })));
  ok(r[0], "f_rcpoll: same run -> resumed");
  {
    const fg = mkFlow({ rr_waitgen: 2, rr_startgen: 6 });
    const m = run("f_rc", { rr_wgen: 2 }, fg, mkGlobal(state({ "sensor.miss_slave_battery": "14", "sensor.miss_slave_cleaning_progress": "50" })));
    ok(m[1] && m[1].rr_rc_gen === 6, "f_rc stamps the run generation on the recharge hand-off");
  }
}

console.log("Wiring -- structural rewires and deletions");
{
  ok(!byId["w_rc"], "w_rc deleted (replaced by d_rcpoll/f_rcpoll)");
  ok(!byId["lo_stop_62"] && !byId["lo_n_mop"], "orphaned link-outs removed");
  eq(byId["f_rc"].wires, [["d_R1s", "f_ev_restdone"], ["d_rcpoll", "lo_tr_rch"], ["d_R1s"], ["lo_n_short"]],
     "f_rc done -> master bedroom stage (+restdone), recharge -> d_rcpoll, short sweep -> d_R1s (no restdone) + notify");
  // the routine-based mop pass is gone (2026-11-18)
  for (const id of ["s_60", "s_61", "arm_62", "w_62", "g_w62", "d_mopchk", "f_mopchk", "w_mopoff", "f_mopoff_to", "f_to_w_62", "s_69", "f_ev_mop"]) {
    ok(!byId[id], `${id} removed (routine mop pass)`);
  }
  ok(!byId["s_29"] && !byId["s_30"] && !byId["f_ev_cxl"] && !byId["lo_tr_cxl"], "old cancel chain removed (f_28 -> f_hstop)");
  // arm nodes spliced before each dock-wait
  eq(byId["s_37"].wires, [["arm_42", "f_ev_za"]], "s_37 -> arm_42 (+f_ev_za)");
  eq(byId["s_43"].wires, [["arm_48", "f_ev_zb"]], "s_43 -> arm_48 (+f_ev_zb)");
  eq(byId["s_49"].wires, [["arm_54", "f_ev_rest"]], "s_49 -> arm_54 (+f_ev_rest)");
  eq(byId["arm_42"].wires, [["w_42"]], "arm_42 -> w_42");
  eq(byId["arm_48"].wires, [["w_48"]], "arm_48 -> w_48");
  eq(byId["arm_54"].wires, [["w_54"]], "arm_54 -> w_54");
  eq(byId["f_rcpoll"].wires, [["arm_54", "f_ev_rest"], ["d_R1s"], ["lo_n_rc"], ["d_rcpoll"]], "f_rcpoll resume re-arms via arm_54, drop -> d_R1s");
  eq(byId["f_hareconn"].wires, [["f_short_A"], ["f_short_B"], ["d_rc"], [OFFICE.done], ["f_r2done"]], "f_hareconn out3 -> office done?, out4 -> closet + baths done?");
  ok(byId["f_hareconn"].outputs === 5, "f_hareconn has 5 outputs");
}


// ===========================================================================
// 2026-11-04: mop catch-up / routine-end / water / short-sweep fixes
const DAY = 864e5;
const at = (d, h, m) => new Date(2026, 10, d, h, m || 0, 0).getTime();   // November 2026, local
console.log("C -- f_rc: a short sweep does not stamp the 11 rooms");
{
  const T = at(3, 9, 25);
  const g = (extra) => mkGlobal(Object.assign(state({ "sensor.miss_slave_battery": "66", "sensor.miss_slave_cleaning_progress": "0" }), extra || {}));
  const rc = (msg, gl) => withDate(T, () => run("f_rc", Object.assign({ rr_wgen: 1 }, msg), mkFlow({ rr_waitgen: 1 }), gl || g()));
  // the 11-03 case: home ~3.5 min after the sweep started, progress 0
  let r = rc({ rr_sweep_t0: T - 210e3 });
  ok(!r[0] && !r[1] && r[2] && r[3], "3.5-min sweep -> out2 (d_55, no restdone) + out3 notify");
  ok(r[3].notify.tag === "rr_sweep_short" && /3\.5 min/.test(r[3].notify.message), "short-sweep notice says how long");
  r = rc({ rr_sweep_t0: T - 75 * 60e3 });
  ok(r[0] && !r[1] && !r[2] && !r[3], "75-min sweep -> done, rooms stamped (out0)");
  r = rc({}, g(state({ "sensor.miss_slave_cleaning_time": "102" })));
  ok(!r[0] && r[2], "no start time on the msg -> falls back to cleaning_time (102 s) -> short");
  r = rc({}, g());
  ok(r[0] && !r[2], "no start time and no cleaning_time -> unchanged behaviour (stamp)");
  r = rc({ rr_sweep_t0: T - 4 * 60e3 }, g(state({ "sensor.miss_slave_battery": "14", "sensor.miss_slave_cleaning_progress": "40" })));
  ok(!r[0] && r[1] && !r[2], "low battery mid-sweep -> recharge path unchanged");
  // arm_54 stamps the sweep start once and keeps it across a resume
  const m = {};
  withDate(T - 60e3, () => run("arm_54", m, mkFlow({})));
  const first = m.rr_sweep_t0;
  withDate(T, () => run("arm_54", m, mkFlow({})));
  ok(first === T - 60e3 && m.rr_sweep_t0 === first, "arm_54 sets rr_sweep_t0 once (kept across a resume)");
  ok(byId["li_notify"].links.includes("lo_n_short") && byId["lo_n_short"].links[0] === "li_notify", "lo_n_short <-> li_notify linked");
}

// ===========================================================================
console.log("D -- robot-started jobs replace a stale phase (error -> idle: see section H)");
{
  // cleaning_2 -> on trigger wiring
  const t = byId["t_jobon"];
  ok(t && t.type === "server-state-changed" && t.entities.entity[0] === "binary_sensor.miss_slave_cleaning" && t.ifState === "on",
     "t_jobon watches cleaning_2 -> on");
  ok(t.ignorePrevStateUnavailable === true && t.ignorePrevStateUnknown === true && t.ignoreCurrentStateUnavailable === true,
     "t_jobon ignores unavailable/unknown");
  ok(t.wires[0][0] === "f_ev_job" && byId["f_ev_job"].wires[0][0] === "f_track", "t_jobon -> f_ev_job -> f_track");
  ok(byId["g_track"].nodes.includes("t_jobon") && byId["g_track"].nodes.includes("f_ev_job"), "new nodes in the tracker group");
  eq(run("f_ev_job", {}).rr_evt, "job", "f_ev_job emits job");
  // no Node-RED run: the stale phase is replaced, near cleared
  const f1 = mkFlow({ rr_run: { active: false, phase: "Stopped by hand — rest of run cancelled", cancelled: true, near: "Bedroom1" } });
  const r1 = run("f_track", { rr_evt: "job" }, f1);
  ok(/outside the daily run/.test(r1[0][0].payload.phase) && r1[0][0].payload.near === "", "job with no run -> phase replaced, near cleared");
  ok(r1[1].length === 0, "job -> no room stamps");
  // second flip (wash visit) writes the same text
  const r1b = run("f_track", { rr_evt: "job" }, f1);
  eq(r1b[0][0].payload.phase, r1[0][0].payload.phase, "repeat job flip -> same phase");
  // inside a Node-RED run: untouched
  const f2 = mkFlow({ rr_run: { active: true, phase: "Main floor sweep (6 rooms)", cancelled: false, near: "" } });
  eq(run("f_track", { rr_evt: "job" }, f2), null, "job during an active run -> ignored");
  eq(f2.get("rr_run").phase, "Main floor sweep (6 rooms)", "active run phase kept");
}

// ===========================================================================
console.log("E -- Rachel's office runs as its own last job (2026-11-05)");
{
  const segs = (id) => JSON.parse(byId[id].data).params[0].segments;
  ok(!jsonataSegs("s_49").flat().includes(8), "main sweep: no office segment");
  eq(segs(OFFICE.clean), [8], "office job: segment 8 only (Miss Slave's map)");
  ok(JSON.parse(byId[OFFICE.clean].data).command === "app_segment_clean", "office job is app_segment_clean");
  ok(byId["cat_mid"].scope.includes(OFFICE.clean), "office job failure -> catch mid-run (alert + cancel)");
  ok(!byId["cat_mid"].scope.includes(OFFICE.empty), "office empty stays best-effort (not caught)");
  // chain: f_rc done -> settle -> empty + collect -> cancel? -> clean -> arm -> wait -> done? -> d_55
  eq(byId[OFFICE.settle].wires, [[OFFICE.empty, OFFICE.collect]], "settle -> empty + collect");
  ok(JSON.parse(byId[OFFICE.empty].data).command === "app_start_collect_dust", "office empty = collect dust");
  eq(byId[OFFICE.collect].wires, [[OFFICE.cancel]], "collect -> cancel?");
  eq(byId[OFFICE.cancel].wires, [[OFFICE.armBat]], "cancel? -> arm battery wait");
  eq(byId[OFFICE.armBat].wires, [[OFFICE.waitBat]], "arm -> wait battery");
  const wb = byId[OFFICE.waitBat];
  ok(wb.type === "ha-wait-until" && wb.entityId === "sensor.miss_slave_battery" && wb.property === "state"
     && wb.comparator === "gte" && wb.value === "45" && wb.valueType === "num" && wb.timeout === "120"
     && wb.timeoutUnits === "minutes" && wb.checkCurrentState === true, "wait battery >=45%, 120 min, checks current state (office on Max + Deep+, 2026-12-07)");
  eq(wb.wires, [[OFFICE.guardBat], [OFFICE.batTimeout]], "battery ok -> guard, timeout -> skip");
  eq(byId[OFFICE.guardBat].wires, [[OFFICE.modeSet]], "guard -> mode: vacuum (O)");
  eq(byId[OFFICE.batTimeout].wires, [["d_55"], ["lo_tr_restd"], ["lo_n_short"]], "battery timeout -> d_55 + tracker + notify (no stall)");
  // mode chain mirrors (R), plus the carpet profile (2026-12-07): set vacuum -> fan max ->
  // route deep_plus -> settle -> check -> one retry (vacuum, fan, route) -> clean
  for (const [o, r] of [["modeSet", "s_mv_R"], ["modeRetry", "s_mv2_R"]]) {
    eq(byId[OFFICE[o]].data, byId[r].data, `${o} same call as ${r}`);
  }
  eq(byId[OFFICE.modeSettle].timeout, byId["d_mv_R"].timeout, "mode settle same timing as (R)");
  eq(byId[OFFICE.modeSet].wires, [["s_fan_O"]], "mode set -> fan");
  eq(byId["s_fan_O"].wires, [["s_rt_O"]], "fan -> route");
  eq(byId["s_rt_O"].wires, [[OFFICE.modeSettle]], "route -> settle");
  eq(byId[OFFICE.modeSettle].wires, [[OFFICE.modeCheck]], "settle -> check");
  eq(byId[OFFICE.modeCheck].wires, [[OFFICE.clean], [OFFICE.modeRetry]], "check -> clean / retry");
  eq(byId[OFFICE.modeRetry].wires, [["s_fan2_O"]], "retry -> fan");
  eq(byId["s_fan2_O"].wires, [["s_rt2_O"]], "fan retry -> route retry");
  eq(byId["s_rt2_O"].wires, [[OFFICE.modeSettle]], "route retry -> settle -> check again");
  ok(/const want = \{fan: 'max', route: 'deep_plus'\}/.test(byId[OFFICE.modeCheck].func), "office check wants max / deep_plus");
  let mc = run(OFFICE.modeCheck, {}, mkFlow({}), mkGlobal(state({ "select.miss_slave_cleaning_mode": "vac_and_mop" })));
  ok(!mc[0] && mc[1], "mode still vac_and_mop -> retry");
  mc = run(OFFICE.modeCheck, {}, mkFlow({}), mkGlobal(state({ "select.miss_slave_cleaning_mode": "vacuum" })));
  ok(mc[0] && !mc[1], "mode vacuum -> clean");
  ok(byId["cat_mid"].scope.includes(OFFICE.modeSet) && byId["cat_mid"].scope.includes(OFFICE.modeRetry), "office mode calls caught like (R)");
  eq(byId[OFFICE.clean].wires, [[OFFICE.arm, OFFICE.evt]], "clean office -> arm + evt office");
  eq(byId[OFFICE.arm].wires, [[OFFICE.wait]], "arm -> wait dock (office)");
  const w = byId[OFFICE.wait];
  ok(w.type === "ha-wait-until" && w.entityId === "sensor.miss_slave_status" && w.value === "charging"
     && w.timeout === "75" && w.checkCurrentState === false, "wait dock (office): charging, 75 min (Deep+), change-only");
  eq(w.wires, [[OFFICE.done], [OFFICE.timeout]], "wait success -> done?, timeout -> timeout fn");
  eq(byId[OFFICE.done].wires, [["d_55", OFFICE.evtDone], ["d_55"], ["lo_n_short"], ["d_srcpoll", "lo_tr_src"]], "done? -> d_55 (+officedone) / d_55 / notify / recharge watcher");
  eq(byId[OFFICE.timeout].wires, [["lo_stop_54"]], "office timeout -> stop");
  eq(byId[OFFICE.evt].wires, [["lo_tr_rest"]], "evt office -> tracker");
  eq(byId[OFFICE.evtDone].wires, [["lo_tr_restd"]], "evt officedone -> tracker");
  const sweep = byId["g_sweep"].nodes;
  ok(Object.values(OFFICE).every((id) => sweep.includes(id)), "office nodes are in group 3");
  // per-room button for the office: segment 8 on Miss Slave's map
  eq(run("f_btn", { topic: "input_button.rr_clean_rachels_office" }).rr_segments, [8], "room button: Rachel's office = segment 8");

  // cancel between stages
  eq(run(OFFICE.cancel, {}, mkFlow({ rr_cancel: true })), null, "cancel? drops when the run is cancelled");
  ok(run(OFFICE.cancel, { a: 1 }, mkFlow({})).a === 1, "cancel? passes otherwise");

  // arm + done guard
  const T = new Date(2026, 10, 5, 10, 0, 0).getTime();
  const f = mkFlow({ rr_waitgen: 4 });
  const m = {};
  withDate(T, () => run(OFFICE.arm, m, f));
  ok(f.get("rr_waitgen") === 5 && f.get("rr_pending") === OFFICE.wait && m.rr_wgen === 5 && m.rr_office_t0 === T,
     "arm: gen bump, pending = office wait, start time on msg");
  let r = withDate(T + 9 * 60e3, () => run(OFFICE.done, Object.assign({}, m), f));
  ok(r[0] && !r[1] && !r[2] && f.get("rr_pending") === "", "9-min office -> done (out0, stamps)");
  r = withDate(T + 60e3, () => run(OFFICE.done, Object.assign({}, m), mkFlow({ rr_waitgen: 5 })));
  ok(!r[0] && r[1] && r[2] && r[2].notify.tag === "rr_office_catchup", "1-min office (area unknown) -> no stamp, run moves on, notice");
  eq(run(OFFICE.done, { rr_wgen: 3 }, mkFlow({ rr_waitgen: 5 })), null, "stale office wait success dropped");
  eq(run(OFFICE.done, { rr_wgen: 5 }, mkFlow({ rr_waitgen: 5, rr_cancel: true })), null, "office done dropped when cancelled");
  ok(run(OFFICE.done, { rr_wgen: 5 }, mkFlow({ rr_waitgen: 5 }))[0], "no start time (reconnect recovery) -> done");
  const to = run(OFFICE.timeout, { rr_wgen: 5 }, mkFlow({ rr_waitgen: 5 }));
  ok(to && to.rr_stage === "Rachel's office (last)" && to.rr_mins === 75, "office timeout -> stall msg");
  eq(run(OFFICE.timeout, { rr_wgen: 4 }, mkFlow({ rr_waitgen: 5 })), null, "stale office timeout dropped");

  // battery gate: generation guard + skip path
  const fb = mkFlow({ rr_waitgen: 7 });
  const bm = {};
  run(OFFICE.armBat, bm, fb);
  ok(fb.get("rr_waitgen") === 8 && fb.get("rr_pending") === OFFICE.waitBat && bm.rr_wgen === 8, "battery arm: gen bump + pending");
  ok(run(OFFICE.guardBat, Object.assign({}, bm), fb).rr_wgen === 8 && fb.get("rr_pending") === "", "battery ok passes guard, clears pending");
  eq(run(OFFICE.guardBat, { rr_wgen: 7 }, mkFlow({ rr_waitgen: 8 })), null, "stale battery success dropped");
  eq(run(OFFICE.guardBat, { rr_wgen: 8 }, mkFlow({ rr_waitgen: 8, rr_cancel: true })), null, "battery ok dropped when cancelled");
  const sk = run(OFFICE.batTimeout, { rr_wgen: 8 }, mkFlow({ rr_waitgen: 8 }));
  ok(sk[0] && sk[1].rr_evt === "officeskip" && sk[2].notify.tag === "rr_office_catchup" && sk[2].notify.urgent === false,
     "battery timeout -> continue + officeskip + notice");
  ok(!("rr_stage" in sk[0]), "battery timeout is not a stall");
  eq(run(OFFICE.batTimeout, { rr_wgen: 7 }, mkFlow({ rr_waitgen: 8 })), null, "stale battery timeout dropped");
  const fs1 = mkFlow({ rr_run: { active: true, phase: "Dock — emptying before Rachel's office", cancelled: false, near: "" } });
  const ts = run("f_track", { rr_evt: "officeskip" }, fs1);
  ok(ts[0][0].payload.phase === "Rachel's office skipped (battery)" && ts[1].length === 0, "officeskip phase, no stamp");
  const gh = mkGlobal(state({ "sensor.miss_slave_status": "charging", "vacuum.miss_slave": "docked" }));
  eq(run("f_hareconn", { payload: { event: "states_loaded" } },
     mkFlow({ rr_run: { active: true, phase: "Dock — emptying before Rachel's office" }, rr_pending: OFFICE.waitBat, rr_waitgen: 8 }), gh),
     [null, null, null, null, null], "reconnect during the battery wait -> nothing (wait re-checks on change)");

  // tracker: phases + the office stamp
  const ft = mkFlow({ rr_run: { active: true, phase: "Closet and baths (3 rooms)", cancelled: false, near: "" } });
  let tr = run("f_track", { rr_evt: "r2done" }, ft);
  eq(tr[0][0].payload.phase, "Dock — emptying before Rachel's office", "r2done phase");
  tr = run("f_track", { rr_evt: "office" }, ft);
  eq(tr[0][0].payload.phase, "Rachel's office (last)", "office phase");
  ok(tr[1].length === 0, "office start stamps nothing");
  tr = run("f_track", { rr_evt: "officedone" }, ft);
  ok(tr[1].length === 1 && tr[1][0].payload.stamp === "input_datetime.rr_last_clean_rachels_office", "officedone stamps the office");
  eq(tr[0][0].payload.phase, "All rooms done", "officedone phase");
  const fc = mkFlow({ rr_run: { active: true, phase: "Rachel's office (last)", cancelled: false, near: "" }, rr_cancel: true });
  ok(run("f_track", { rr_evt: "officedone" }, fc)[1].length === 0, "officedone on a cancelled run stamps nothing");

  // HA reconnect while the office wait is pending -> out4
  const g = mkGlobal(state({ "sensor.miss_slave_status": "charging", "vacuum.miss_slave": "docked" }));
  const fr = mkFlow({ rr_run: { active: true, phase: "Rachel's office (last)" }, rr_pending: OFFICE.wait, rr_waitgen: 5 });
  r = run("f_hareconn", { payload: { event: "states_loaded" } }, fr, g);
  ok(!r[0] && !r[1] && !r[2] && r[3] && r[3].rr_wgen === 6, "reconnect office -> out3 with bumped gen");
  ok(Array.isArray(run(OFFICE.done, r[3], fr)), "recovery msg passes office done?");
  const fr2 = mkFlow({ rr_run: { active: true, phase: "Dock — emptying before Rachel's office" }, rr_pending: "", rr_waitgen: 5 });
  eq(run("f_hareconn", { payload: { event: "states_loaded" } }, fr2, g), [null, null, null, null, null], "reconnect during the empty -> nothing");
}

// ===========================================================================
// 2026-11-07 stage dock watcher (f_dw, group 9), after zone A came home and
// could not dock: 20 min of shuffling beside the dock, the alert only at 40 min.
console.log("Stage dock watcher -- wiring and timings");
{
  const tab = flows.filter((n) => n.z === "rr_tab_1");
  const ids = new Set(flows.map((n) => n.id));
  // every wire / link / group member in the tab points at a node that exists
  for (const n of tab) {
    for (const w of n.wires || []) for (const t of w) ok(ids.has(t), `${n.id} wire -> ${t} exists`);
    for (const t of n.links || []) ok(ids.has(t), `${n.id} link -> ${t} exists`);
    for (const t of n.nodes || []) ok(ids.has(t), `${n.id} member ${t} exists`);
  }
  eq(byId["f_dw"].wires, [["f_short_A"], ["f_short_B"], ["d_rc"], [OFFICE.done], ["s_dw_ret"],
     ["lo_n_dw"], ["lo_tr_dw"], ["lo_stop_dw"], ["f_r2done"]], "f_dw outputs wired (out8 = closet + baths)");
  ok(byId["f_dw"].outputs === 9, "f_dw has 9 outputs");
  eq(byId["t_dw"].wires, [["f_dw"]], "t_dw -> f_dw");
  eq(byId["t_dw"].entities.entity, ["sensor.miss_slave_status"], "t_dw watches the status sensor");
  ok(byId["t_dw"].ignorePrevStateUnavailable && byId["t_dw"].ignoreCurrentStateUnavailable, "t_dw ignores unavailable");
  ok(byId["i_dw"].repeat === "30" && byId["i_dw"].wires[0][0] === "f_dw", "i_dw ticks f_dw every 30 s");
  ok(byId["s_dw_ret"].action === "vacuum.return_to_base", "s_dw_ret = vacuum.return_to_base");
  ok(byId["li_notify"].links.includes("lo_n_dw") && byId["li_tr"].links.includes("lo_tr_dw") &&
     byId["li_stop"].links.includes("lo_stop_dw"), "link-ins list the new link-outs");
  const C = (byId["f_dw"].func.match(/const C = (\{[^}]*\})/) || [])[1];
  eq(C, "{ LEFT_MIN: 3, RETURN_MAX_MIN: 6, RETRY_MIN: 5, HOLD_MIN: 30 }", "dock watcher timings");
  // stage caps (they bound a stage that never comes home). 2026-12-07, Deep+: zone A took 15.2 min
  // and the office 15 min at Balanced; Deep+ covers ~0.47 m2/min vs 1.0 -> ~2.1x = ~32 min + return
  // + a mid-job empty ~ 37 min, so 75 min (2x margin); zone B (9 min) and the closet / baths keep room.
  eq(["w_42", "w_48", "w_54", "w_R2", OFFICE.wait].map((i) => byId[i].timeout), ["75", "75", "150", "60", "75"], "stage caps");
  for (const [to, m] of [["f_to_w_42", 75], ["f_to_w_48", 75], [OFFICE.timeout, 75], ["f_to_w_R2", 60], ["f_to_w_54", 150]]) {
    ok(new RegExp("rr_mins = " + m + ";").test(byId[to].func), `${to}: stall note says ${m} min`);
  }
  for (const id of ["f_to_w_42", "f_to_w_48", "f_to_w_54", "f_to_w_R2", OFFICE.timeout]) {
    ok(byId[id].func.includes("_dw.force = true"), `${id} hands a near-dock timeout to f_dw`);
  }
}

console.log("Stage dock watcher -- behaviour");
{
  const T0 = Date.UTC(2026, 10, 7, 18, 26, 30);
  const M = 60000;
  const S = (status, vac, extra) => mkGlobal(state(Object.assign({
    "sensor.miss_slave_status": status, "vacuum.miss_slave": vac, "sensor.miss_slave_battery": "75",
    "binary_sensor.rr_recharge_pause": "off" }, extra || {})));
  const runFlow = (pend, extra) => mkFlow(Object.assign({
    rr_run: { active: true, phase: "Master bedroom — zone A", cancelled: false }, rr_pending: pend, rr_waitgen: 3 }, extra || {}));
  const dw = (f, g, t) => withDate(t, () => run("f_dw", { payload: "tick" }, f, g));
  const only = (r, i) => r.every((x, j) => (j === i ? x : x === null));

  // 11-07 replay: returning from 18:26:30 and never charging
  let f = runFlow("w_42");
  ok(dw(f, S("returning_home", "returning"), T0).every((x) => x === null), "returning: nothing yet");
  ok(dw(f, S("returning_home", "returning"), T0 + 5.5 * M).every((x) => x === null), "returning 5.5 min: nothing yet");
  let r = dw(f, S("returning_home", "returning"), T0 + 6 * M);
  ok(r[4] && r[6] && r[6].rr_phase === "Docking retry — Master bedroom zone A" && !r[5], "returning 6 min -> one return_to_base + retry phase, no alert yet");
  ok(f.get("rr_waitgen") === 4 && f.get("rr_pending") === "" && f.get("rr_dw").state === "retry", "takeover bumps gen + clears pending");
  eq(run("f_to_w_42", { rr_wgen: 3 }, f), null, "old w_42 timeout dropped after takeover");
  eq(run("f_short_A", { rr_wgen: 3 }, f), null, "old w_42 success dropped after takeover");
  ok(dw(f, S("returning_home", "returning"), T0 + 10.5 * M).every((x) => x === null), "retry 4.5 min: still waiting");
  r = dw(f, S("idle", "idle"), T0 + 11 * M);
  ok(r[5] && r[5].notify.urgent === true && r[5].notify.tag === "rr_dock_failed", "5 min after the retry -> one urgent rr_dock_failed alert");
  ok(r[5].notify.message.startsWith("Roborock could not dock after Master bedroom zone A — needs a hand (battery 75 %)."), "alert text");
  ok(r[6] && r[6].rr_phase === "Could not dock — Master bedroom zone A", "phase Could not dock — <stage>");
  ok(!r[4] && !r[7], "no second retry, no cancel");
  ok(dw(f, S("idle", "idle"), T0 + 30 * M).every((x) => x === null), "holding: no repeat alert");
  // owner re-docks within the hold -> run continues to zone B's path
  r = dw(f, S("charging", "docked"), T0 + 40 * M);
  ok(r[0] && r[0].rr_wgen === 5 && r[5] && r[5].notify.urgent === false && !r[7], "docked in the hold -> continue + back-on-dock note");
  const cont = withDate(T0 + 40 * M, () => run("f_short_A", r[0], mkFlow({ rr_waitgen: 5, rr_zone_t: T0 - 26 * M })));
  ok(Array.isArray(cont) && cont[0], "continue msg passes f_short_A's guard");
  eq(f.get("rr_dw"), { state: "idle" }, "watcher reset after continue");

  // hold runs out -> f_stall cancels with the could-not-dock wording
  f = runFlow("w_48");
  dw(f, S("returning_home", "returning"), T0);
  dw(f, S("idle", "idle"), T0 + 1 * M);
  ok(dw(f, S("idle", "idle"), T0 + 3.5 * M).every((x) => x === null), "idle 2.5 min after the return: nothing yet");
  r = dw(f, S("idle", "idle"), T0 + 4 * M);
  ok(r[4] && r[6].rr_phase === "Docking retry — Master bedroom zone B", "idle 3 min after a return -> retry");
  r = dw(f, S("idle", "idle"), T0 + 9 * M);
  ok(r[5] && r[5].notify.urgent, "alert 8 min after it went idle");
  r = dw(f, S("idle", "idle"), T0 + 39 * M);
  ok(only(r, 7) && r[7].rr_nodock && r[7].rr_stage === "Master bedroom zone B" && r[7].rr_mins === 30, "hold ran out -> stall");
  const sf = mkFlow({});
  const s = run("f_stall", r[7], sf, S("idle", "idle"));
  ok(s[0].notify.tag === "rr_run_failed" && s[0].notify.urgent && /could not dock/.test(s[0].notify.message), "f_stall: rr_run_failed, could-not-dock wording");
  eq(s[1].rr_phase, "Could not dock — Master bedroom zone B", "f_stall phase keeps the could-not-dock text");
  ok(sf.get("rr_cancel") === true, "f_stall cancels the run");
  eq(run("f_stall", { rr_stage: "Main floor sweep", rr_mins: 150 }, mkFlow({}), S("segment_cleaning", "cleaning"))[1].rr_phase,
     "Stalled — Main floor sweep", "plain stall keeps Stalled — <stage>");

  // docked during the retry (before the alert): continue, no notify; office and sweep route right
  f = runFlow(OFFICE.wait);
  dw(f, S("returning_home", "returning"), T0);
  dw(f, S("returning_home", "returning"), T0 + 6 * M);
  r = dw(f, S("charging", "docked"), T0 + 12 * M);
  ok(only(r, 3) && r[3].rr_wgen === 5, "office: docked on the retry -> out3 only, no note");
  f = runFlow("w_54");
  dw(f, S("returning_home", "returning"), T0);
  dw(f, S("returning_home", "returning"), T0 + 6 * M);
  r = dw(f, S("charging", "docked"), T0 + 11 * M);
  ok(only(r, 2), "main sweep: docked on the retry -> out2 (d_rc) only");
  f = runFlow("w_R2");
  dw(f, S("returning_home", "returning"), T0);
  r = dw(f, S("returning_home", "returning"), T0 + 6 * M);
  ok(r[4] && r[6].rr_phase === "Docking retry — Closet and baths", "closet + baths: watched, retry phase names the stage");
  r = dw(f, S("charging", "docked"), T0 + 8 * M);
  ok(only(r, 8) && r[8].rr_wgen === 5, "closet + baths: docked on the retry -> out8 (f_r2done) only");
  ok(Array.isArray(run("f_r2done", r[8], f)), "out8 msg passes f_r2done's guard");

  // normal docking, recharge pause, cleaning again, no run, cancel: no action
  f = runFlow("w_42");
  dw(f, S("returning_home", "returning"), T0);
  ok(dw(f, S("charging", "docked"), T0 + 2 * M).every((x) => x === null) && !f.get("rr_dw").retAt, "normal dock: nothing, return clock cleared");
  f = runFlow("w_54");
  ok(dw(f, S("charging", "docked", { "binary_sensor.rr_recharge_pause": "on" }), T0 + 60 * M).every((x) => x === null), "recharge pause: nothing");
  dw(f, S("returning_home", "returning"), T0);
  dw(f, S("segment_cleaning", "cleaning"), T0 + 1 * M);
  ok(dw(f, S("paused", "paused"), T0 + 20 * M).every((x) => x === null), "paused mid-clean (no return since) -> nothing");
  f = mkFlow({ rr_run: { active: false }, rr_pending: "w_42", rr_waitgen: 3 });
  dw(f, S("returning_home", "returning"), T0);
  ok(dw(f, S("idle", "idle"), T0 + 20 * M).every((x) => x === null), "no active run -> nothing");
  f = runFlow("w_Abat");
  dw(f, S("returning_home", "returning"), T0);
  ok(dw(f, S("idle", "idle"), T0 + 20 * M).every((x) => x === null), "battery wait is not a watched stage");
  f = runFlow("w_42");
  dw(f, S("returning_home", "returning"), T0);
  dw(f, S("returning_home", "returning"), T0 + 6 * M);
  f.set("rr_cancel", true);
  ok(dw(f, S("idle", "idle"), T0 + 16 * M).every((x) => x === null) && f.get("rr_dw").state === "idle", "cancelled during the retry -> silent reset");

  // the stage cap runs out while the robot is near the dock -> hand-off, not a stall
  f = runFlow("w_42");
  dw(f, S("returning_home", "returning"), T0);
  eq(run("f_to_w_42", { rr_wgen: 3 }, f), null, "w_42 timeout near the dock -> no stall");
  ok(f.get("rr_dw").force === true && f.get("rr_pending") === "w_42", "hand-off flag set, wait still pending");
  r = dw(f, S("returning_home", "returning"), T0 + 1 * M);
  ok(r[4] && f.get("rr_dw").state === "retry", "next tick takes over");
  f = runFlow("w_42");
  dw(f, S("zoned_cleaning", "cleaning"), T0);
  ok(run("f_to_w_42", { rr_wgen: 3 }, f).rr_stage === "Master bedroom zone A", "w_42 timeout while still cleaning -> plain stall");

  // the old any-time retry loop (f_dockevt) stands aside during a watched stage
  const ev = { payload: "idle", data: { old_state: { state: "returning" } } };
  eq(run("f_dockevt", ev, runFlow("w_42")), null, "f_dockevt: watched stage -> stands aside");
  // every dock wait f_dw watches must also be in f_dockevt's list (2026-12-06 review: w_R2 was missing)
  for (const w of ["w_48", "w_54", "w_R2", OFFICE.wait]) {
    const fw = runFlow(w);
    eq(run("f_dockevt", ev, fw), null, `f_dockevt: ${w} watched -> stands aside`);
    ok(!fw.get("rr_dock"), `f_dockevt: ${w} -> no own retry loop started`);
  }
  eq(run("f_dockevt", ev, mkFlow({ rr_pending: "", rr_dw: { state: "hold", wid: "w_42" } })), null, "f_dockevt: watcher holding -> stands aside");
  const fo = mkFlow({ rr_pending: "" });
  r = run("f_dockevt", ev, fo);
  ok(r && r[0] && fo.get("rr_dock").busy === true, "f_dockevt: outside a run -> its 3-retry loop as before");
}

// ===========================================================================
// ===========================================================================
// 2026-11-18 (owner design interview): hand stop, Node-RED mop steps, manual mop
const NR = "1da6c199cd2a41b799695107b1bf6de3";      // Node-RED's own HA user (learned by a_uid at runtime)
const PERSON = "603f5da2aaaaaaaaaaaaaaaaaaaaaaaa";   // a household member (shape only)
const LIVE = () => ({ rr_run: { active: true, phase: "Main floor sweep (6 rooms)", cancelled: false, near: "" } });
const chg = (old, nu, uid) => ({ payload: nu, data: { old_state: { state: old }, new_state: { state: nu, context: { id: "c", user_id: uid || null } } } });
const classify = (old, nu, uid, flowExtra, now) => withDate(now || Date.now(),
  () => run("f_ev_idle", chg(old, nu, uid), mkFlow(Object.assign(LIVE(), { rr_nr_uid: NR }, flowExtra || {}))));
const fires = (r) => !!(r && r.rr_src === "hand");

console.log("H1 -- hand-stop classifier (f_ev_idle) fires");
{
  const t = byId["t_idle"];
  ok(t.entities.entity[0] === "vacuum.miss_slave" && t.ifState === "", "t_idle watches every vacuum.miss_slave state change");
  ok(t.outputProperties.some((p) => p.property === "data" && p.valueType === "eventData"), "t_idle outputs msg.data (old/new state + context)");
  eq(t.wires, [["f_ev_idle"]], "t_idle -> f_ev_idle");
  eq(byId["f_ev_idle"].wires, [["f_hstop"]], "f_ev_idle -> f_hstop");
  // (i) a person on the change (HA card, HomeKit, dashboard)
  ok(fires(classify("cleaning", "paused", PERSON)), "(i) cleaning -> paused by a person (HA card pause, 11-14 13:20)");
  ok(fires(classify("paused", "returning", PERSON)), "(i) paused -> returning by a person");
  ok(fires(classify("cleaning", "returning", PERSON)), "(i) cleaning -> returning by a person (11-18 18:09)");
  ok(fires(classify("cleaning", "idle", PERSON)), "(i) cleaning -> idle by a person (11-15 12:11)");
  ok(fires(classify("returning", "idle", PERSON)), "(i) returning -> idle by a person (11-18 18:25 stop)");
  ok(fires(classify("docked", "paused", PERSON)), "(i) pause while docked mid-step");
  // (ii) the robot's own button: paused -> returning / docked with no user
  ok(fires(classify("paused", "returning", null)), "(ii) paused -> returning, no user (robot button, 11-18 17:54)");
  ok(fires(classify("paused", "docked", null)), "(ii) paused -> docked, no user");
  // (iii) a stop -> idle
  ok(fires(classify("cleaning", "idle", null)), "(iii) cleaning -> idle, no user");
  ok(fires(classify("docked", "idle", null)), "(iii) docked -> idle still fires");
  // the own-user id is not learned yet: a user id counts as a person outside the own-command window
  const r = withDate(Date.now(), () => run("f_ev_idle", chg("cleaning", "paused", PERSON), mkFlow(LIVE())));
  ok(fires(r), "rr_nr_uid unknown + no own command -> a user id is a person");
  // every stage of the run is live, e.g. the closet + baths job
  ok(fires(withDate(Date.now(), () => run("f_ev_idle", chg("cleaning", "paused", PERSON),
    mkFlow({ rr_run: { active: true, phase: "Closet and baths (3 rooms)" }, rr_nr_uid: NR })))), "fires during the closet + baths job");
}

console.log("H2 -- hand-stop classifier must not fire");
{
  ok(!fires(classify("cleaning", "error", null)), "cleaning -> error");
  ok(!fires(classify("error", "paused", null)), "error -> paused (robot's own recovery, 11-18 09:52)");
  ok(!fires(classify("paused", "cleaning", null)), "paused -> cleaning (recovery resumes)");
  ok(!fires(classify("error", "idle", null)), "error -> idle (error cleared)");
  ok(!fires(classify("cleaning", "returning", null)), "cleaning -> returning, no user (natural end / recharge / mid-job wash)");
  ok(!fires(classify("returning", "docked", null)), "returning -> docked, no user");
  ok(!fires(classify("returning", "idle", null)), "returning -> idle, no user (gave up docking: group 8 / 9)");
  ok(!fires(classify("docked", "cleaning", NR)), "docked -> cleaning by Node-RED (next stage)");
  ok(!fires(classify("cleaning", "returning", NR)), "Node-RED return_to_base (cancel path)");
  ok(!fires(classify("idle", "returning", NR)), "Node-RED return_to_base from idle (group 8, 11-18 18:47:41)");
  ok(!fires(classify("cleaning", "idle", NR)), "Node-RED's own stop");
  ok(!fires(classify("paused", "returning", null, { rr_dw: { state: "retry" } })), "group 9 dock-watcher retry from paused, no user on the change");
  ok(!fires(classify("paused", "returning", null, { rr_dock: { busy: true } })), "group 8 retry loop busy, no user on the change");
  const T = Date.now();
  ok(!fires(classify("paused", "returning", null, { rr_own_cmd_at: T - 60e3 }, T)), "within 2 min of Node-RED's own command, no user");
  ok(fires(classify("paused", "returning", null, { rr_own_cmd_at: T - 3 * 60e3 }, T)), "own command 3 min ago -> the button counts again");
  ok(!fires(withDate(T, () => run("f_ev_idle", chg("cleaning", "returning", NR), mkFlow(Object.assign(LIVE(), { rr_dock: { busy: true } }))))),
     "rr_nr_uid unknown + group 8 busy -> its user id is Node-RED");
  // no live run: nothing (outside a run, a cancelled run, a second press of the same stop)
  eq(run("f_ev_idle", chg("cleaning", "paused", PERSON), mkFlow({ rr_run: { active: false }, rr_nr_uid: NR })), null, "no run -> nothing");
  eq(run("f_ev_idle", chg("paused", "returning", PERSON), mkFlow(Object.assign(LIVE(), { rr_cancel: true, rr_nr_uid: NR }))), null,
     "already cancelled (second press of the same stop) -> nothing");
  eq(run("f_ev_idle", chg("cleaning", "cleaning", PERSON), mkFlow(Object.assign(LIVE(), { rr_nr_uid: NR }))), null, "attribute-only change -> nothing");
}

console.log("H3 -- f_hstop: cancel, end the job, dock, one quiet note");
{
  const S = (status, vac, cleaning) => mkGlobal(state({ "sensor.miss_slave_status": status, "vacuum.miss_slave": vac,
    "binary_sensor.miss_slave_cleaning": cleaning }));
  ok(byId["f_hstop"].outputs === 5, "f_hstop has 5 outputs");
  eq(byId["f_hstop"].wires, [["s_hs_stop"], ["d_hs"], ["lo_n_hs"], ["w_restore"], ["lo_tr_hs"]], "f_hstop wiring");
  ok(byId["s_hs_stop"].action === "vacuum.stop" && byId["s_hs_ret"].action === "vacuum.return_to_base", "stop + return_to_base calls");
  eq(byId["s_hs_stop"].wires, [["d_hs"]], "stop -> settle 30 s");
  ok(byId["d_hs"].timeout === "30", "d_hs = 30 s");
  eq(byId["d_hs"].wires, [["f_hs_home"]], "d_hs -> f_hs_home");
  eq(byId["f_hs_home"].wires, [["s_hs_stop"], ["s_hs_ret"]], "f_hs_home -> stop again / return_to_base");
  eq(byId["cat_hs"].scope, ["s_hs_stop", "s_hs_ret"], "cat_hs catches the stop and the return");
  eq(byId["cat_hs"].wires, [["d_hs"]], "a failed stop / return loops back via d_hs");
  ok(byId["li_notify"].links.includes("lo_n_hs") && byId["li_tr"].links.includes("lo_tr_hs"), "link-ins list the hand-stop link-outs");
  eq(byId["f_28"].wires, [["f_hstop"]], "dashboard cancel -> f_hstop");
  ok(run("f_28", {}).rr_src === "button", "f_28 marks the dashboard button");

  // mid-step hand stop (robot cleaning): everything cancelled, stop sent, note once
  const f = mkFlow(Object.assign(LIVE(), { rr_waitgen: 5, rr_pending: "w_54" }));
  let o = run("f_hstop", { rr_src: "hand", rr_hand: "person" }, f, S("segment_cleaning", "cleaning", "on"));
  ok(f.get("rr_cancel") === true && f.get("rr_waitgen") === 6 && f.get("rr_pending") === "",
     "cancel flag, wait gen bumped, pending cleared");
  ok(o[0] && !o[1], "job open -> vacuum.stop first");
  ok(o[2] && o[2].notify.urgent === false && o[2].notify.tag === "rr_hand_stop" && o[2].notify.title === "Vacuum: stopped by hand",
     "one quiet rr_hand_stop note");
  ok(/rest of today's run is cancelled/.test(o[2].notify.message) && /Tap Daily clean to restart/.test(o[2].notify.message), "note text");
  ok(o[3] && o[3].payload === "restore", "restore mode once home (w_restore)");
  eq(o[4], { rr_evt: "idle" }, "tracker: Stopped by hand");
  // the run's stale waits are dropped by their existing guards
  eq(run("f_rc", { rr_wgen: 5 }, f), [null, null, null, null], "stale w_54 success dropped after a hand stop");
  eq(run("f_short_A", { rr_wgen: 6 }, f), null, "even a current-gen dock-wait is dropped (rr_cancel)");
  // second event of the same stop sequence: no run is live any more -> no second note
  const fr = mkFlow({ rr_run: { active: false, cancelled: true }, rr_cancel: true });
  o = run("f_hstop", { rr_src: "hand" }, fr, S("returning_home", "returning", "on"));
  ok(!o[2], "second stop of the same sequence -> no second note");
  // already docked with no job open: no stop, straight to the home check
  o = run("f_hstop", { rr_src: "hand" }, mkFlow(LIVE()), S("charging", "docked", "off"));
  ok(!o[0] && o[1], "docked, no job -> no stop, home check only");
  // docked with the job still open (pause + dock, the self-resume case): stop it
  o = run("f_hstop", { rr_src: "hand" }, mkFlow(LIVE()), S("charging", "docked", "on"));
  ok(o[0], "docked with the job open -> stop (it cannot resume by itself)");
  // already returning after the robot button: stop, then return
  o = run("f_hstop", { rr_src: "hand" }, mkFlow(LIVE()), S("returning_home", "returning", "on"));
  ok(o[0], "returning with the job paused -> stop first");
  // dashboard cancel outside a run: dock it, no note
  const fb = mkFlow({ rr_run: { active: false } });
  o = run("f_hstop", { rr_src: "button" }, fb, S("segment_cleaning", "cleaning", "on"));
  ok(o[0] && !o[2] && o[4].rr_evt === "cancel", "cancel button outside a run -> stop + dock, no note, tracker cancel");
  // dashboard cancel during a run: note once
  o = run("f_hstop", { rr_src: "button" }, mkFlow(LIVE()), S("segment_cleaning", "cleaning", "on"));
  ok(o[2] && o[2].notify.urgent === false && o[4].rr_evt === "cancel", "cancel button during a run -> one quiet note");
  ok(!/mop/i.test(byId["f_hstop"].func), "f_hstop: no mop wording or mop state left");
  // tracker phases
  const ft = mkFlow(LIVE());
  run("f_track", { rr_evt: "idle" }, ft);
  ok(ft.get("rr_run").phase === "Stopped by hand — rest of run cancelled" && ft.get("rr_run").active === false, "tracker: stopped by hand");

  // f_hs_home: get it home, safely
  const home = (status, vac, cleaning, msg, fl) => run("f_hs_home", msg || {}, fl || mkFlow({ rr_cancel: true }), S(status, vac, cleaning));
  eq(home("charging", "docked", "off"), [null, null], "docked -> nothing");
  eq(home("washing_the_mop", "docked", "off"), [null, null], "washing on the dock -> nothing");
  eq(home("returning_home", "returning", "off"), [null, null], "heading home with the job ended -> nothing");
  let h = home("idle", "idle", "off");
  ok(!h[0] && h[1], "idle on the floor after the stop -> return_to_base");
  h = home("paused", "paused", "on");
  ok(h[0] && !h[1], "job still open -> stop again");
  eq(home("idle", "idle", "off", { rr_hs_try: 4 }), [null, null], "gives up after 4 tries");
  eq(home("idle", "idle", "off", {}, mkFlow({ rr_cancel: false })), [null, null], "a new run started meanwhile -> nothing");
}

console.log("H4 -- no stage after a cancel");
{
  const cx = () => mkFlow({ rr_cancel: true });
  for (const id of ["f_mv_A", "f_mv_B", "f_mv_R", "f_mv_R2", OFFICE.modeCheck]) {
    eq(run(id, {}, cx(), mkGlobal(state({ "select.miss_slave_cleaning_mode": "vacuum" }))), [null, null], `${id} drops when cancelled (no next stage)`);
  }
  for (const id of ["f_R1c", OFFICE.cancel, "f_47", "f_53"]) {
    eq(run(id, {}, cx()), null, `${id}: no next stage after a cancel`);
  }
  eq(run("g_Abat", { rr_wgen: 1 }, mkFlow({ rr_cancel: true, rr_waitgen: 1 })), null, "master bedroom battery guard drops when cancelled");
  eq(run("f_r2done", { rr_wgen: 1 }, mkFlow({ rr_cancel: true, rr_waitgen: 1 })), null, "closet + baths done? drops when cancelled");
  eq(run("f_ordfb", { error: { source: { id: "s_R2" } } }, cx()), [null, null, null, null, null], "f_ordfb: no resend after a cancel");
  eq(run("f_ordgo", { rr_ord_src: "s_R2", rr_ord_gen: 0 }, cx()), null, "f_ordgo: no ordered retry after a cancel");
}

console.log("H9 -- own HA user is learned, not hard-coded; no catch-up promises left");
{
  ok(byId["a_uid"].type === "ha-api" && byId["a_uid"].protocol === "websocket" && JSON.parse(byId["a_uid"].data).type === "auth/current_user",
     "a_uid asks HA who the Node-RED user is (websocket auth/current_user)");
  ok(byId["i_uid"].once === true && byId["i_uid"].repeat === "3600" && byId["i_uid"].wires[0][0] === "a_uid", "at startup and hourly");
  eq(byId["a_uid"].wires, [["f_uid"]], "a_uid -> f_uid");
  const fu = mkFlow({});
  run("f_uid", { payload: { id: NR, name: "node-red" } }, fu);
  ok(fu.get("rr_nr_uid") === NR, "f_uid stores rr_nr_uid");
  ok(!flows.some((n) => JSON.stringify(n).includes(NR)), "Node-RED's user id is not hard-coded anywhere in flows.json");
  // user-facing wording: no catch-up promises
  const msgs = flows.filter((n) => n.func).map((n) => [n.id, (n.func.match(/(['"])(?:(?!\1)[^\\]|\\.)*\1/g) || []).join(" ")]);
  const promises = msgs.filter(([, s]) => /catch-up mop runs|Thursday|Friday/.test(s)).map(([id]) => id);
  eq(promises, [], "no user-facing message promises a Thu/Fri catch-up");
  ok(!/mop|Wednesday/i.test(byId["f_stall"].func) && !/mop|Wednesday/i.test(byId["f_fail"].func), "stall / fail notes: no mop wording (vacuum only)");
  const s = run("f_stall", { rr_stage: "Main floor sweep", rr_mins: 150 }, mkFlow({ rr_mop_pending: true }), mkGlobal(state({ "sensor.miss_slave_status": "charging" })));
  ok(/Main floor sweep did not finish within 150 min\. Vacuum is charging\. The rest of today's run is cancelled\.$/.test(s[0].notify.message), "f_stall message, no mop note");
  // flows.json stays secret-free
  ok(!/Bearer\s+[A-Za-z0-9._-]{20,}|eyJ[A-Za-z0-9_-]{20,}\./.test(fs.readFileSync(FLOWS, "utf8")), "no bearer token / JWT in flows.json");
  eq([...new Set(flows.filter((n) => n.z).map((n) => n.z))], ["rr_tab_1"], "single tab");
}

console.log("H10 -- hand stop from a vacuum service call (f_hcall: HomeKit has no user id)");
{
  const ev = byId["ev_vaccall"];
  ok(ev.type === "server-events" && ev.eventType === "call_service" && JSON.parse(ev.eventData).domain === "vacuum",
     "ev_vaccall listens to call_service, domain vacuum");
  ok(ev.outputProperties.some((p) => p.property === "payload" && p.valueType === "eventData"), "ev_vaccall payload = whole event (incl. context)");
  eq(ev.wires, [["f_hcall"]], "ev_vaccall -> f_hcall");
  eq(byId["f_hcall"].wires, [["f_hstop"]], "f_hcall -> f_hstop (same handler)");
  ok(byId["g_track"].nodes.includes("ev_vaccall") && byId["g_track"].nodes.includes("f_hcall"), "new nodes in the tracker group");
  // HA call_service event as server-events delivers it (eventData)
  const call = (service, sd, uid, target) => ({ payload: { event_type: "call_service",
    event: Object.assign({ domain: "vacuum", service, service_data: sd || {} }, target ? { target } : {}),
    context: { id: "c", parent_id: null, user_id: uid === undefined ? null : uid } } });
  const E = { entity_id: "vacuum.miss_slave" };
  const hc = (m, extra, now) => withDate(now || Date.now(), () => run("f_hcall", m, mkFlow(Object.assign(LIVE(), { rr_nr_uid: NR }, extra || {}))));
  ok(fires(hc(call("return_to_base", E, null))), "return_to_base with no user (HomeKit 'off') -> hand stop");
  ok(fires(hc(call("turn_off", E, null))), "turn_off with no user -> hand stop");
  ok(fires(hc(call("stop", E, PERSON))), "stop by a person -> hand stop");
  ok(fires(hc(call("pause", E, PERSON))), "pause by a person -> hand stop");
  for (const c of ["app_stop", "app_pause", "app_charge"]) {
    ok(fires(hc(call("send_command", Object.assign({ command: c }, E), null))), `send_command ${c} with no user -> hand stop`);
  }
  ok(fires(hc(call("return_to_base", { entity_id: ["vacuum.other", "vacuum.miss_slave"] }, null))), "list-form entity_id -> hand stop");
  ok(fires(hc(call("return_to_base", {}, null, { entity_id: ["vacuum.miss_slave"] }))), "entity in target (list) -> hand stop");
  ok(fires(hc(call("return_to_base", {}, null, { entity_id: "vacuum.miss_slave" }))), "entity in target (string) -> hand stop");
  ok(fires(hc(call("return_to_base", { entity_id: "all" }, null))), "entity_id all -> hand stop");
  // ignored
  eq(hc(call("return_to_base", E, NR)), null, "Node-RED's own call (rr_nr_uid) -> ignored");
  eq(hc(call("stop", E, NR), { rr_own_cmd_at: 0 }), null, "Node-RED's own stop, no window -> still ignored (uid)");
  const T = Date.now();
  eq(withDate(T, () => run("f_hcall", call("return_to_base", E, NR), mkFlow(Object.assign(LIVE(), { rr_own_cmd_at: T - 30e3 })))), null,
     "rr_nr_uid unknown + inside the own-command window -> ignored");
  eq(withDate(T, () => run("f_hcall", call("return_to_base", E, NR), mkFlow(Object.assign(LIVE(), { rr_dw: { state: "retry" } })))), null,
     "rr_nr_uid unknown + group 9 retry -> ignored");
  ok(fires(withDate(T, () => run("f_hcall", call("return_to_base", E, null), mkFlow(Object.assign(LIVE(), { rr_own_cmd_at: T - 3 * 60e3 }))))),
     "rr_nr_uid unknown + outside the window -> hand stop");
  eq(hc(call("return_to_base", { entity_id: "vacuum.other" }, null)), null, "other entity -> ignored");
  eq(hc(call("start", E, null)), null, "start -> ignored");
  eq(hc(call("send_command", Object.assign({ command: "app_segment_clean" }, E), null)), null, "send_command app_segment_clean -> ignored");
  eq(hc(Object.assign(call("return_to_base", E, null), {})).rr_src, "hand", "sanity");
  const other = call("return_to_base", E, null); other.payload.event.domain = "light";
  eq(hc(other), null, "other domain -> ignored");
  eq(run("f_hcall", call("return_to_base", E, null), mkFlow({ rr_run: { active: false }, rr_nr_uid: NR })), null, "no live run -> ignored");
  eq(run("f_hcall", call("return_to_base", E, null), mkFlow(Object.assign(LIVE(), { rr_cancel: true, rr_nr_uid: NR }))), null,
     "run already cancelled (first hit wins) -> ignored, one note per stop");
  // HomeKit return during a stage: the cancel reaches the stage wait before the dock does
  const f = mkFlow(Object.assign(LIVE(), { rr_nr_uid: NR, rr_waitgen: 3, rr_pending: "w_42" }));
  const m = run("f_hcall", call("return_to_base", E, null), f);
  const o = run("f_hstop", m, f, mkGlobal(state({ "sensor.miss_slave_status": "returning_home", "vacuum.miss_slave": "returning",
    "binary_sensor.miss_slave_cleaning": "on" })));
  ok(o[0] && o[2] && o[2].notify.urgent === false, "HomeKit return mid-stage -> stop + one quiet note");
  eq(run("f_short_A", { rr_wgen: 3 }, f), null, "zone A dock-wait then dropped (no next stage)");
  // the later state change of the same stop finds the run cancelled -> no second note
  ok(!fires(run("f_ev_idle", chg("cleaning", "returning", null), f)), "state change of the same stop -> nothing more");

  // every Node-RED stop / return stamps rr_own_cmd_at before the call
  eq(byId["d_dock"].wires, [["f_own_dock"]], "group 8: d_dock -> f_own_dock");
  eq(byId["f_own_dock"].wires, [["s_dock"]], "f_own_dock -> s_dock");
  const fo = mkFlow({});
  withDate(T, () => run("f_own_dock", {}, fo));
  ok(fo.get("rr_own_cmd_at") === T, "group 8 stamps rr_own_cmd_at");
  ok(/flow\.set\('rr_own_cmd_at', now\);[^\n]*\no\[4\] = \{payload: 'return_to_base'\};/.test(byId["f_dw"].func), "group 9 stamps rr_own_cmd_at before return_to_base");
  const fh = mkFlow(LIVE());
  withDate(T, () => run("f_hstop", { rr_src: "hand" }, fh, mkGlobal(state({ "vacuum.miss_slave": "cleaning" }))));
  ok(fh.get("rr_own_cmd_at") === T, "f_hstop stamps rr_own_cmd_at");
  const fh2 = mkFlow({ rr_cancel: true });
  withDate(T, () => run("f_hs_home", {}, fh2, mkGlobal(state({ "vacuum.miss_slave": "idle", "sensor.miss_slave_status": "idle" }))));
  ok(fh2.get("rr_own_cmd_at") === T, "f_hs_home stamps rr_own_cmd_at");
  // every Node-RED stop / pause / return / turn_off call is fed by a stamping node
  const stampers = new Set(["f_hstop", "f_hs_home", "f_own_dock", "f_dw", "d_hs", "s_hs_stop"]);
  const calls = flows.filter((n) => n.type === "api-call-service" && /^vacuum\.(stop|pause|return_to_base|turn_off)$/.test(n.action));
  for (const c of calls) {
    const feeders = flows.filter((n) => (n.wires || []).some((w) => w.includes(c.id))).map((n) => n.id);
    ok(feeders.length && feeders.every((id) => stampers.has(id)), `${c.id} (${c.action}) is fed only by own-command stampers (${feeders})`);
  }
  // no HA automation / script in this repo calls these vacuum services.
  // Dashboards are skipped (2026-12-06, #652's Mr Slave "Dock" button): a tap is a
  // person acting, the call carries their user id, so f_hcall rightly reads it as a
  // hand stop -- only automation/script calls (no user) would be misread.
  const cfg = path.join(__dirname, "..", "..", "config");
  const walk = (d) => fs.readdirSync(d, { withFileTypes: true }).flatMap((e) => e.isDirectory() ? walk(path.join(d, e.name)) : [path.join(d, e.name)]);
  const offenders = walk(cfg).filter((p) => /\.ya?ml$/.test(p))
    .filter((p) => !path.relative(cfg, p).split(path.sep).includes("dashboards"))
    .filter((p) => /vacuum\.(stop|pause|return_to_base|turn_off)\b|app_(stop|pause|charge)/.test(fs.readFileSync(p, "utf8")));
  eq(offenders, [], "no HA automation/script (dashboards excluded) calls vacuum stop/pause/return/turn_off");
}

// ===========================================================================
// 2026-11-19: group 8 never ran (t_dock passed no msg.data, so old_state was
// always undefined). t_dock now passes the event like t_idle; f_dockevt stands
// aside for a person's stop and while a hand stop is being handled.
console.log("I -- group 8 dock retry (f_dockevt)");
{
  eq(byId["t_dock"].outputProperties, byId["t_idle"].outputProperties, "t_dock passes payload + msg.data like t_idle");
  const T = at(18, 15);
  const de = (old, nu, uid, init, now) => {
    const f = mkFlow(Object.assign({ rr_pending: "", rr_nr_uid: NR }, init || {}));
    return { f, r: withDate(now || T, () => run("f_dockevt", chg(old, nu, uid), f)) };
  };
  let { f, r } = de("returning", "idle", null);
  ok(r && r[0] && f.get("rr_dock").busy === true, "returning -> idle, no user -> retry loop starts");
  ({ f, r } = de("returning", "idle", NR));
  ok(r && r[0] && f.get("rr_dock").busy === true, "returning -> idle with Node-RED's user -> retry loop starts");
  ({ f, r } = de("returning", "idle", PERSON));
  ok(r === null && !f.get("rr_dock"), "returning -> idle by a person -> no retry");
  ({ f, r } = de("returning", "idle", PERSON, { rr_nr_uid: "" }));
  ok(r === null && !f.get("rr_dock"), "rr_nr_uid unknown, user on the change, no own command -> person, no retry");
  ({ f, r } = de("returning", "idle", PERSON, { rr_nr_uid: "", rr_own_cmd_at: T - 30e3 }));
  ok(r && r[0], "rr_nr_uid unknown, user within the own-command window, no hand stop -> own, retry");
  ({ f, r } = de("returning", "idle", null, { rr_cancel: true, rr_own_cmd_at: T - 30e3 }));
  ok(r === null && !f.get("rr_dock"), "during a hand stop (rr_cancel + own command < 2 min) -> no competing retry");
  ({ f, r } = de("returning", "idle", null, { rr_cancel: true, rr_own_cmd_at: T - 10 * 60e3 }));
  ok(r && r[0], "rr_cancel left over from an old hand stop (own command 10 min ago) -> retry");
  ({ f, r } = de("cleaning", "idle", null));
  ok(r === null && !f.get("rr_dock"), "cleaning -> idle (a stop, e.g. f_hstop's own) -> not a failed dock");
  ({ f, r } = de("returning", "idle", null, { rr_dock: { busy: true, n: 1, alerted: false } }));
  ok(r === null && f.get("rr_dock").n === 1, "loop already running -> not restarted");
  ({ f, r } = de("returning", "idle", null, { rr_pending: "w_54" }));
  ok(r === null && !f.get("rr_dock"), "watched stage -> left to the stage dock watcher (f_dw)");
  ({ f, r } = de("returning", "docked", null, { rr_dock: { busy: true, n: 2, alerted: false } }));
  ok(r && !r[0] && !r[1] && r[2] && f.get("rr_dock").busy === false && f.get("rr_dock").n === 0, "docked mid-loop -> reset, no note");
  ({ f, r } = de("returning", "docked", null, { rr_dock: { busy: false, n: 4, alerted: true } }));
  ok(r && r[1] && r[1].notify.urgent === false && f.get("rr_dock").alerted === false, "docked after the alert -> reset + back-on-dock note");
  ({ f, r } = de("returning", "docked", null));
  eq(r, null, "docked with no loop -> nothing");

  // end to end: f_hstop stops a robot that is heading home (jobOpen includes
  // returning) -> returning -> idle with Node-RED's user right after -> no retry
  const fh = mkFlow(Object.assign(LIVE(), { rr_nr_uid: NR, rr_pending: "" }));
  const o = withDate(T, () => run("f_hstop", { rr_src: "hand" }, fh, mkGlobal(state({ "vacuum.miss_slave": "returning",
    "sensor.miss_slave_status": "returning_home" }))));
  ok(o[0], "f_hstop on a returning robot sends vacuum.stop");
  eq(withDate(T + 5e3, () => run("f_dockevt", chg("returning", "idle", NR), fh)), null, "its returning -> idle -> group 8 stands aside");
  ok(!fh.get("rr_dock"), "no group 8 loop state");
}

// ===========================================================================
// 2026-12-06 (feat/vacuum-schedule-pause, owner: one toggle for guests + vacation)
console.log("P -- schedule pause (input_boolean.rr_schedules_paused)");
{
  for (const id of ["i_31", "i_32"]) {
    eq(byId[id].wires, [["f_pause", "f_nx"]], `${id} -> f_pause (gate) + f_nx`);
  }
  eq(byId["f_pause"].wires, [["f_34"]], "f_pause -> f_34 (reset retry -> start)");
  ok(!byId["t_33"].wires.flat().includes("f_pause"), "Daily Clean button (t_33) bypasses the pause");
  const msg = { payload: 1 };
  eq(run("f_pause", msg, mkFlow({}), mkGlobal(state({ "input_boolean.rr_schedules_paused": "on" }))), null,
    "paused -> scheduled run dropped");
  for (const v of ["off", "unknown", "unavailable"]) {
    ok(run("f_pause", msg, mkFlow({}), mkGlobal(state({ "input_boolean.rr_schedules_paused": v }))) === msg,
      `state ${v} -> run goes ahead`);
  }
  ok(run("f_pause", msg, mkFlow({}), mkGlobal({})) === msg, "helper missing -> run goes ahead");
}

// ===========================================================================
// 2026-12-06 (feat/roborock-miss-slave-main-floor): the main floor moves from
// Mr Slave (vacuum.mr_slave, now in the basement) to Miss Slave
// (vacuum.miss_slave, Qrevo Edge 3 Pro). Vacuum only, new map, new room order.
console.log("M1 -- Miss Slave drives the main floor; Mr Slave only keeps his Vikunja resets");
{
  const MR_KEEP = ["s_89", "s_91", "s_92", "s_93", "s_95"];
  const mr = flows.filter((n) => /mr_slave/.test(JSON.stringify(n))).map((n) => n.id).sort();
  eq(mr, [...MR_KEEP].sort(), "only Mr Slave's consumable-reset presses mention mr_slave");
  for (const id of MR_KEEP) ok(byId[id].action === "button.press" && /button\.mr_slave_/.test(byId[id].data), `${id} presses a Mr Slave button`);
  const calls = flows.filter((n) => n.type === "api-call-service" && /^vacuum\./.test(n.action) || (n.data && /"entity_id": "vacuum\./.test(n.data)));
  ok(calls.length > 10 && calls.every((n) => !/vacuum\.(?!miss_slave)[a-z_0-9]+/.test(n.data || "")), "every vacuum call targets vacuum.miss_slave");
  for (const id of ["t_idle", "t_dock"]) eq(byId[id].entities.entity, ["vacuum.miss_slave"], `${id} watches vacuum.miss_slave`);
  eq(byId["t_croom"].entities.entity, ["sensor.miss_slave_current_room"], "t_croom watches her current room");
  eq(byId["t_jobon"].entities.entity, ["binary_sensor.miss_slave_cleaning"], "t_jobon watches her cleaning sensor");
  for (const id of ["w_42", "w_48", "w_54", "w_R2", OFFICE.wait]) eq(byId[id].entityId, "sensor.miss_slave_status", `${id} waits on her status`);
  for (const id of [OFFICE.waitBat, "w_Abat"]) eq(byId[id].entityId, "sensor.miss_slave_battery", `${id} waits on her battery`);
  ok(/const ENT = 'vacuum\.miss_slave';/.test(byId["f_hcall"].func), "f_hcall only treats calls on vacuum.miss_slave as a hand stop (Mr Slave's calls never cancel her run)");
  const E = { entity_id: "vacuum.mr_slave" };
  const call = { payload: { event: { domain: "vacuum", service: "return_to_base", service_data: E }, context: { user_id: null } } };
  eq(run("f_hcall", call, mkFlow(Object.assign(LIVE(), { rr_nr_uid: NR }))), null, "a return_to_base on Mr Slave does not stop her run");
}

console.log("M2 -- vacuum only: no mop day, mop steps, water watch or mop helpers");
{
  const gone = ["f_58", "w_mopbat", "lo_mop", "li_mop", "f_59", "s_63", "f_64", "s_65", "s_66", "f_mopfail", "lo_n_mopfail",
    "f_mopbat_to", "t_mopwater", "f_mopwater", "lo_tr_mop", "f_mstep", "s_mc1", "s_mc2", "s_mc3", "s_mseg", "d_mstep",
    "f_mstepchk", "cat_mstep", "f_mretry", "d_mretry", "t_68", "f_mopman", "lo_mop_man", "lo_tr_man",
    "t_86", "f_vk3", "h_vk2", "f_vk4", "h_vk3", "s_94"];
  for (const id of gone) ok(!byId[id], `${id} removed`);
  const txt = JSON.stringify(flows);
  for (const s of ["rr_last_mop_run", "rr_next_mop", "rr_mop_all_floors", "water_shortage", "set_water_box_custom_mode",
                   "set_mop_mode", "start_wash_then_charge", "button.mr_slave_mopping", "tasks/46", "rrMopDue"]) {
    ok(!txt.includes(s), `no ${s} left in flows.json`);
  }
  // select writes (2026-12-07): cleaning mode only ever vacuum; the mop ROUTE select
  // (select.miss_slave_mop_mode: the path the robot drives, no water) only standard /
  // deep_plus; nothing writes the water (mop intensity) select at all.
  const sel = flows.filter((n) => n.action === "select.select_option");
  const ent = (n) => (n.data.match(/"entity_id": "([^"]+)"/) || [])[1];
  const modes = sel.filter((n) => ent(n) === "select.miss_slave_cleaning_mode");
  ok(modes.length >= 10 && modes.every((n) => n.dataType === "json" && JSON.parse(n.data).option === "vacuum"),
     "every cleaning-mode call sets select.miss_slave_cleaning_mode to vacuum");
  const routes = sel.filter((n) => ent(n) === "select.miss_slave_mop_mode");
  ok(routes.length === 9 && routes.every((n) => [...n.data.matchAll(/"(\w+)"/g)].map((m) => m[1])
       .filter((w) => !["entity_id", "option", "closet", "baths", "select"].includes(w) && !/^select\./.test(w))
       .every((w) => ["standard", "deep_plus"].includes(w))), "route writes only standard / deep_plus");
  eq(sel.filter((n) => !["select.miss_slave_cleaning_mode", "select.miss_slave_mop_mode"].includes(ent(n))).map((n) => n.id), [],
     "no other select is written (never the mop intensity / water)");
  ok(!/mop_intensity|water_box|set_clean_motor_mode|set_custom_mode/.test(JSON.stringify(flows.filter((n) => n.type === "api-call-service"))),
     "no raw water / motor-mode command and no intensity write in any service call");
  const fans = flows.filter((n) => n.action === "vacuum.set_fan_speed");
  ok(fans.length === 9 && fans.every((n) => /"entity_id": "vacuum\.miss_slave"/.test(n.data)
       && [...n.data.matchAll(/"(\w+)"/g)].map((m) => m[1]).filter((w) => !["entity_id", "fan_speed", "closet", "baths"].includes(w) && !/^vacuum\./.test(w))
       .every((w) => ["max", "balanced"].includes(w))), "fan writes: Miss Slave only, max or balanced");
  eq(byId["d_57"].wires, [["f_endmode", "f_ev_done"]], "end of run: final empty -> (robot not cleaning?) vacuum mode AND evt done side by side (no mop gate)");
  eq(byId["f_endmode"].wires, [["s_67"]], "f_endmode -> s_67");
  eq(byId["s_67"].wires, [[]], "s_67 (end-of-run mode set) is a leaf: a failed call can't leave the run active");
  eq(byId["f_pre"].outputs, 2, "f_pre: 2 outputs (no mop-only route)");
  eq(byId["f_pre"].wires, [["lo_R", "f_ev_start"], ["lo_n_pre"]], "f_pre -> main sweep + start evt / preflight note");
  const pre = (st) => run("f_pre", { a: 1 }, mkFlow({}), mkGlobal(state(st)));
  let r = pre({ "sensor.miss_slave_dock_dock_error": "water_empty", "binary_sensor.miss_slave_dock_clean_water_box": "on", "vacuum.miss_slave": "docked" });
  ok(r[0] && r[0].a === 1 && r[1] === null, "dry dock (water_empty, no clean tank) is not a problem: no note");
  r = pre({ "sensor.miss_slave_dock_dock_error": "duct_blockage", "vacuum.miss_slave": "docked" });
  ok(r[0] && r[1] && /dock reports duct blockage/.test(r[1].notify.message) && !/mop/i.test(r[1].notify.message), "real dock error -> note, run still starts");
  r = pre({ "vacuum.miss_slave": "error", "sensor.miss_slave_vacuum_error": "main_brush_jammed" });
  ok(r[0] && /robot error main brush jammed/.test(r[1].notify.message), "robot error -> note");
  eq(run("f_35", { b: 2 }, mkFlow({ rr_cancel: true, rr_pending: "w_42" })).b, 2, "f_35 passes the msg");
  // a hand stop during the 120 s start-retry wait (f_39 -> d_40 -> f_35) cancels the retry
  {
    const fr = mkFlow({ rr_daily_retry: 0 });
    const m0 = run("f_35", { a: 1, rr_noorder: true }, fr);
    ok(fr.get("rr_cancel") === false && fr.get("rr_startgen") === 1 && !("rr_noorder" in m0), "fresh start: cancel cleared, startgen 1, ordered clean again");
    const t = run("f_39", Object.assign({}, m0), fr);
    ok(t[0] && t[0].rr_retry_gen === 1, "f_39 stamps the start generation on the retry");
    eq(byId["d_40"].wires, [["f_35"]], "retry wait -> f_35");
    fr.set("rr_cancel", true);                                    // f_hstop during the wait
    eq(run("f_35", Object.assign({}, t[0]), fr), null, "hand stop during the retry wait -> retry dropped");
    ok(fr.get("rr_cancel") === true, "and the cancel stays");
    const fr2 = mkFlow({ rr_startgen: 1 });
    const t2 = run("f_39", { a: 1 }, fr2)[0];
    run("f_35", { a: 2 }, fr2);                                   // someone pressed Daily clean meanwhile
    eq(run("f_35", Object.assign({}, t2), fr2), null, "newer start during the wait -> old retry dropped");
    const fr3 = mkFlow({ rr_startgen: 4 });
    const t3 = run("f_39", { a: 3, rr_noorder: true }, fr3)[0];
    const m3 = run("f_35", t3, fr3);
    ok(m3 && m3.a === 3 && !("rr_noorder" in m3) && fr3.get("rr_cancel") === false, "plain retry (no stop) still restarts, ordered again");
  }
}

console.log("M3 -- schedule: weekdays 08:00, weekends 09:00, through the pause gate");
{
  eq(byId["i_31"].crontab, "0 8 * * 1-5", "i_31 weekdays 08:00");
  eq(byId["i_32"].crontab, "0 9 * * 0,6", "i_32 weekends 09:00");
  ok(!("d" in byId["i_31"]) && !("d" in byId["i_32"]), "both schedule injects enabled");
  ok(byId["f_pause"] && byId["f_pause"].wires[0][0] === "f_34", "pause gate kept in front of the start");
  eq(byId["t_33"].wires, [["f_34"], []], "Daily Clean button still bypasses the pause");
  const nx = (d, h, m) => withDate(new Date(2026, 11, d, h, m || 0).getTime(), () => run("f_nx", {}))[0][0].payload;
  const loc = (p) => { const t = new Date(p.ts * 1000); return [t.getDate(), t.getHours(), t.getMinutes()]; };
  eq(loc(nx(7, 7, 0)), [7, 8, 0], "Mon 07:00 -> Mon 08:00");
  eq(loc(nx(7, 8, 30)), [8, 8, 0], "Mon 08:30 -> Tue 08:00");
  eq(loc(nx(11, 9, 0)), [12, 9, 0], "Fri 09:00 -> Sat 09:00");
  eq(loc(nx(12, 10, 0)), [13, 9, 0], "Sat 10:00 -> Sun 09:00");
  eq(loc(nx(13, 9, 30)), [14, 8, 0], "Sun 09:30 -> Mon 08:00");
  eq(nx(7, 7, 0).ent, "input_datetime.rr_next_run", "stamps rr_next_run");
  eq(withDate(new Date(2026, 11, 7, 7).getTime(), () => run("f_nx", {}))[0].length, 1, "one stamp (no next-mop)");
}

console.log("M4 -- room order: five jobs, ordered segments, office last");
{
  // the run: main sweep -> master bedroom A -> dump -> B -> closet + baths -> office
  eq(jsonataSegs("s_49"), [[12, 10, 11, 3, 7, 5], [12, 10, 11, 3, 7, 5]], "main sweep: laundry, garage, half bath, kitchen, living (+entry), hall");
  eq(jsonataSegs("s_R2"), [[2], [1, 9], [1, 9]], "closet + baths stage: closet alone (part 1), then master bath, full bath (part 2)");
  for (const id of ["s_49", "s_R2"]) {
    ok(byId[id].dataType === "jsonata", `${id} is JSONata (ordered form + plain fallback)`);
    ok(/\$\$\.rr_noorder = true \? \{"segments": \[[\d, ]+\], "repeat": 1\} : \{"segments": \[[\d, ]+\], "repeat": 1, "clean_order_mode": 1\}\)?\]\}$/.test(byId[id].data.replace(/ : \$error\([^)]*\)/, "")),
       `${id}: clean_order_mode 1 unless rr_noorder`);
    ok(/"command": "app_segment_clean"/.test(byId[id].data) && /"entity_id": "vacuum\.miss_slave"/.test(byId[id].data), `${id}: app_segment_clean on Miss Slave`);
  }
  const all = [...jsonataSegs("s_49")[0], 4, ...jsonataSegs("s_R2")[0], ...jsonataSegs("s_R2")[1], ...JSON.parse(byId[OFFICE.clean].data).params[0].segments];
  eq(all, [12, 10, 11, 3, 7, 5, 4, 2, 1, 9, 8], "whole run in the owner's order, every segment once");
  ok(!all.includes(6), "no segment 6 (Spare Bedroom 1 is not on her map)");
  // stage chain
  eq(byId["f_pre"].wires[0][0], "lo_R", "start -> main sweep");
  eq(byId["lo_R"].links, ["li_R"], "lo_R -> li_R");
  eq(byId["li_R"].wires, [["s_mv_R"]], "main sweep sets vacuum mode first");
  eq(byId["f_mv_R"].wires, [["s_49"], ["s_mv2_R"]], "mode check -> sweep / retry");
  eq(byId["s_49"].wires, [["arm_54", "f_ev_rest"]], "sweep -> arm (rest) + evt");
  eq(byId["f_rc"].wires[0], ["d_R1s", "f_ev_restdone"], "sweep done -> settle + restdone");
  eq(byId["d_R1s"].wires, [["s_R1e", "d_R1c"]], "settle -> empty + collect");
  ok(JSON.parse(byId["s_R1e"].data).command === "app_start_collect_dust", "dust-bin empty after the sweep");
  eq(byId["d_R1c"].wires, [["f_R1c"]], "collect -> cancel?");
  eq(byId["f_R1c"].wires, [["arm_Abat"]], "cancel? -> battery gate");
  eq(byId["arm_Abat"].wires, [["w_Abat"]], "arm -> wait battery");
  const wb = byId["w_Abat"];
  ok(wb.comparator === "gte" && wb.value === "75" && wb.valueType === "num" && wb.timeout === "120" && wb.timeoutUnits === "minutes"
     && wb.checkCurrentState === true, "master bedroom gate: battery >= 75 % (Max + Deep+, 2026-12-07), 120 min, checks current state");
  eq(wb.wires, [["g_Abat"], ["f_Abat_to"]], "battery ok -> guard, timeout -> stop");
  eq(byId["g_Abat"].wires, [["lo_runA"]], "guard -> master bedroom");
  eq(byId["lo_runA"].links, ["li_runA"], "lo_runA -> li_runA");
  eq(byId["li_runA"].wires, [["s_36"]], "zone A sets vacuum mode first");
  eq(byId["s_37"].wires, [["arm_42", "f_ev_za"]], "zone A -> arm + evt zoneA");
  eq(byId["f_short_A"].wires, [["d_44"], ["lo_n_shA"], ["d_srcpoll", "lo_tr_src"]], "zone A done -> settle / note / recharge watcher");
  eq(byId["d_44"].wires, [["s_45", "d_46"]], "settle -> empty (A) + collect");
  ok(JSON.parse(byId["s_45"].data).command === "app_start_collect_dust", "dust-bin empty between the two master bedroom halves");
  eq(byId["f_47"].wires, [["lo_zB"]], "-> zone B");
  eq(byId["f_short_B"].wires, [["d_50", "f_ev_zbdone"], ["lo_n_shB"], ["d_srcpoll", "lo_tr_src"]], "zone B done -> settle / note / recharge watcher");
  eq(byId["d_50"].wires, [["s_51", "d_52"]], "settle -> empty (B) + collect");
  eq(byId["f_53"].wires, [["lo_R2"]], "-> closet + baths (no gate: owner decided on two gates)");
  for (const id of ["arm_Cbat", "w_Cbat", "g_Cbat", "f_Cbat_to"]) ok(!byId[id], `${id} not in the flow`);
  eq(byId["lo_R2"].links, ["li_R2"], "lo_R2 -> li_R2");
  eq(byId["li_R2"].wires, [["f_r2part"]], "closet + baths: stage part first");
  eq(byId["f_r2part"].wires, [["s_mv_R2"]], "then vacuum mode");
  eq(byId["s_mv_R2"].data, byId["s_mv_R"].data, "same mode call as the sweep");
  eq(byId["f_mv_R2"].wires, [["s_R2"], ["s_mv2_R2"]], "mode check -> clean / retry");
  eq(byId["s_mv_R2"].wires, [["s_fan_C"]], "vacuum -> fan");
  eq(byId["s_fan_C"].wires, [["s_rt_C"]], "fan -> route");
  eq(byId["s_rt_C"].wires, [["d_mv_R2"]], "route -> settle");
  eq(byId["d_mv_R2"].wires, [["f_mv_R2"]], "settle -> check");
  eq(byId["s_mv2_R2"].wires, [["s_fan2_C"]], "retry -> fan");
  eq(byId["s_fan2_C"].wires, [["s_rt2_C"]], "fan retry -> route retry");
  eq(byId["s_rt2_C"].wires, [["d_mv_R2"]], "route retry -> settle -> check again");
  eq(byId["s_R2"].wires, [["arm_R2", "f_ev_r2"]], "clean -> arm + evt r2");
  eq(byId["arm_R2"].wires, [["w_R2"]], "arm -> wait dock (closet + baths)");
  ok(byId["w_R2"].value === "charging" && byId["w_R2"].checkCurrentState === false, "wait dock: charging, change-only");
  eq(byId["w_R2"].wires, [["f_r2done"], ["f_to_w_R2"]], "wait -> done? / timeout");
  eq(byId["f_r2done"].wires, [[OFFICE.settle, "f_ev_r2done"], [OFFICE.settle], ["lo_n_short"], ["d_C2s", "f_ev_r2done"], ["d_C2s"], ["d_srcpoll", "lo_tr_src"]],
     "baths done -> office stage (+r2done); closet done -> closet empty, then the baths (+r2done)");
  eq(byId["d_C2s"].wires, [["s_C2e", "d_C2c"]], "closet settle -> empty + collect");
  ok(JSON.parse(byId["s_C2e"].data).command === "app_start_collect_dust", "dust-bin empty between the closet and the baths");
  eq(byId["d_C2c"].wires, [["f_C2c"]], "collect -> cancel?");
  eq(byId["f_C2c"].wires, [["f_r2part"]], "cancel? -> part 2 (baths)");
  ok(!byId["cat_mid"].scope.includes("s_C2e"), "closet empty stays best-effort");
  eq(byId["f_to_w_R2"].wires, [["lo_stop_R2"]], "timeout -> stop");
  ok(byId["li_stop"].links.includes("lo_stop_R2"), "li_stop lists the closet + baths stop");
  ok(!byId["lo_stop_Abat"] && !byId["li_stop"].links.includes("lo_stop_Abat"), "no stop link for the master bedroom battery gate (it continues)");
  // every stage f_dw watches is one f_dockevt stands aside for
  const STG = [...byId["f_dw"].func.match(/const STAGES = \{([^}]*)\}/)[1].matchAll(/^\s*'?(\w+)'?:/gm)].map((m) => m[1]);
  const WAT = byId["f_dockevt"].func.match(/const _watched = \[([^\]]*)\]/)[1].replace(/'/g, "").split(/,\s*/);
  ok(STG.length >= 5 && STG.every((k) => WAT.includes(k)), `f_dockevt watched list covers every f_dw stage (${STG.join(", ")})`);
  eq(byId[OFFICE.done].wires, [["d_55", OFFICE.evtDone], ["d_55"], ["lo_n_short"], ["d_srcpoll", "lo_tr_src"]], "office last -> final empty");
  // catches: the first robot command retries the start; later commands cancel
  eq(byId["cat_38"].scope, ["s_mv_R", "s_mv2_R"], "start retry covers the first mode calls");
  for (const id of ["s_36", "s_mv2_A", "s_37", "s_mv_B", "s_mv2_B", "s_43", "s_mv_R2", "s_mv2_R2", OFFICE.modeSet, OFFICE.modeRetry, OFFICE.clean,
    "s_fan_A", "s_rt_A", "s_fan2_A", "s_rt2_A", "s_fan_B", "s_rt_B", "s_fan2_B", "s_rt2_B",
    "s_fan_C", "s_rt_C", "s_fan2_C", "s_rt2_C", "s_fan_O", "s_rt_O", "s_fan2_O", "s_rt2_O"]) {
    ok(byId["cat_mid"].scope.includes(id), `${id} failure -> catch mid-run (alert + cancel)`);
  }
  ok(!byId["cat_mid"].scope.includes("s_49") && !byId["cat_mid"].scope.includes("s_R2"), "ordered cleans are caught by cat_ord, not cat_mid");
  eq(byId["cat_ord"].scope, ["s_49", "s_R2"], "cat_ord covers the two ordered cleans");
  eq(byId["cat_ord"].wires, [["f_ordfb"]], "cat_ord -> f_ordfb");
  eq(byId["f_ordfb"].wires, [["s_49"], ["s_R2"], ["d_ord"], ["f_39"], ["f_fail"]], "f_ordfb: resend / 30 s wait / start retry / fail");
  ok(!byId["cat_mid"].scope.includes("s_R1e") && !byId["cat_mid"].scope.includes("s_45"), "dust-bin empties stay best-effort");
}

console.log("M5 -- ordered clean failed: 30 s, ordered once more, then plain once, then the normal path");
{
  // HA wraps every Roborock command error as "Error while calling <command>"
  // (HomeAssistantError, translation command_failed): a refusal of
  // clean_order_mode and a dropped connection read the same. The Node-RED HA
  // node puts that text (sometimes prefixed) in msg.error.message.
  const HA_TEXTS = ["Error while calling app_segment_clean", "Error while calling vacuum.send_command",
    "HomeAssistantError: Error while calling app_segment_clean", "Call-service error. Error while calling app_segment_clean"];
  const err = (src, m, extra) => Object.assign({ error: { message: m || HA_TEXTS[0], source: { id: src, name: src } }, rr_wgen: 1 }, extra || {});
  const NONE = [null, null, null, null, null];
  eq(byId["f_ordfb"].wires, [["s_49"], ["s_R2"], ["d_ord"], ["f_39"], ["f_fail"]], "f_ordfb outputs: resend s_49 / s_R2, 30 s wait, start retry, fail");
  ok(byId["d_ord"].type === "delay" && byId["d_ord"].timeout === "30" && byId["d_ord"].timeoutUnits === "seconds", "d_ord waits 30 s");
  eq(byId["d_ord"].wires, [["f_ordgo"]], "d_ord -> f_ordgo");
  eq(byId["f_ordgo"].wires, [["s_49"], ["s_R2"]], "f_ordgo -> back to the ordered call that failed");
  ok(!/REFUSED|test\(why\)/.test(byId["f_ordfb"].func), "no dependence on the error text");

  for (const [src, k, normal, label] of [["s_49", 0, 3, "f_39 start retry"], ["s_R2", 1, 4, "f_fail"]]) {
    for (const text of HA_TEXTS) {
      const f = mkFlow({ rr_startgen: 3 });
      // 1st failure: never plain straight away, wait 30 s and retry ordered
      let r = run("f_ordfb", err(src, text, src === "s_R2" ? { rr_r2_part: "baths" } : {}), f);
      ok(r[2] && r.filter(Boolean).length === 1 && r[2].rr_ordtry === 1 && r[2].rr_noorder !== true && !r[2].error && r[2].rr_ord_gen === 3,
         `${src} "${text}": 1st failure -> 30 s wait, still ordered`);
      // after the wait: ordered retry on the same node
      const g = run("f_ordgo", r[2], f);
      ok(g[k] && g[1 - k] === null && g[k].rr_noorder !== true, `${src}: after 30 s -> ordered retry on ${src}`);
      // transient then success: the msg simply carries on, still ordered (nothing else to assert: no plain form sent)
      // 2nd failure: plain once
      r = run("f_ordfb", Object.assign(g[k], { error: { message: text, source: { id: src } } }), f);
      ok(r[k] && r.filter(Boolean).length === 1 && r[k].rr_noorder === true && !r[k].error, `${src}: ordered failed twice -> plain once`);
      // plain fails too: the normal path
      r = run("f_ordfb", Object.assign(r[k], { error: { message: text, source: { id: src } } }), f);
      ok(r[normal] && r.filter(Boolean).length === 1, `${src}: plain failed too -> ${label}`);
    }
  }
  // hand stop / newer start during the 30 s wait -> dropped
  {
    const f = mkFlow({ rr_startgen: 5 });
    const w = run("f_ordfb", err("s_49"), f)[2];
    f.set("rr_cancel", true);
    eq(run("f_ordgo", Object.assign({}, w), f), null, "hand stop during the 30 s wait -> ordered retry dropped");
    const f2 = mkFlow({ rr_startgen: 5 });
    const w2 = run("f_ordfb", err("s_R2", null, { rr_r2_part: "baths" }), f2)[2];
    f2.set("rr_startgen", 6);
    eq(run("f_ordgo", Object.assign({}, w2), f2), null, "newer start during the 30 s wait -> ordered retry dropped");
    eq(run("f_ordfb", err("s_49"), mkFlow({ rr_cancel: true })), NONE, "failure after a cancel -> nothing");
  }
  // unknown source -> f_fail
  let r = run("f_ordfb", err("x"), mkFlow({}));
  ok(r[4] && r.filter(Boolean).length === 1, "unknown source -> f_fail");
  // the closet (part 1) is a plain single-room clean: no ordered ladder; a missing part is never guessed
  r = run("f_ordfb", err("s_R2", null, { rr_r2_part: "closet" }), mkFlow({}));
  ok(r[4] && r.filter(Boolean).length === 1, "closet clean failed -> f_fail at once (no 30 s / plain resends)");
  r = run("f_ordfb", err("s_R2"), mkFlow({}));
  ok(r[4] && r.filter(Boolean).length === 1, "s_R2 failed with no part -> f_fail (no baths guess)");
  // per stage: a sweep that needed the plain form (or one ordered retry) does not carry that into closet + baths or the next run
  const gm = mkGlobal(state({ "select.miss_slave_cleaning_mode": "vacuum" }));
  r = run("f_mv_R2", { rr_noorder: true, rr_ordtry: 1, x: 1 }, mkFlow({}), gm);
  ok(r[0] && r[0].x === 1 && !("rr_noorder" in r[0]) && !("rr_ordtry" in r[0]), "f_mv_R2 clears rr_noorder + rr_ordtry");
  const m35 = run("f_35", { rr_noorder: true, rr_ordtry: 1 }, mkFlow({}));
  ok(!("rr_noorder" in m35) && !("rr_ordtry" in m35), "f_35 clears rr_noorder + rr_ordtry");
  {
    // s_R2's first failure after a sweep that went plain: back to the 30 s ordered retry, not straight to f_fail
    const f = mkFlow({ rr_startgen: 1 });
    const fromSweep = run("f_mv_R2", { rr_noorder: true, rr_ordtry: 1, rr_r2_part: "baths" }, f, gm)[0];
    r = run("f_ordfb", Object.assign(fromSweep, { error: { message: HA_TEXTS[0], source: { id: "s_R2" } } }), f);
    ok(r[2] && r[2].rr_ordtry === 1, "closet + baths starts its own ordered-retry ladder");
  }
  // f_39 counts the start retries (bounded at 8)
  const t = run("f_39", {}, mkFlow({ rr_daily_retry: 8 }));
  ok(!t[0] && t[1], "f_39 gives up after 8 start retries");
}

console.log("M6 -- master bedroom: two zones on Miss Slave's map, dump between them");
{
  const z = (id) => JSON.parse(byId[id].data);
  eq(z("s_37").params, [[11100, 18760, 13170, 23250, 1]], "zone A = west half of room 4");
  eq(z("s_43").params, [[13170, 18760, 15240, 23250, 1]], "zone B = east half of room 4");
  ok(z("s_37").command === "app_zoned_clean" && z("s_43").command === "app_zoned_clean", "zones are app_zoned_clean");
  ok(z("s_37").params[0][2] === z("s_43").params[0][0], "halves meet at x 13170, no gap");
  eq(run("f_ev_za", {}).rr_evt, "zoneA", "f_ev_za emits zoneA");
  // battery gate timeout (owner 2026-12-06): carry on with the master bedroom;
  // the robot recharge-resumes by itself mid-job. Never a stall.
  const fA = mkFlow({ rr_waitgen: 2, rr_pending: "w_Abat" });
  let r = run("f_Abat_to", { rr_wgen: 2, k: 7 }, fA);
  ok(r && r.k === 7 && !("rr_stage" in r) && fA.get("rr_pending") === "" && !fA.get("rr_cancel"), "battery timeout -> continue (no stall msg, run not cancelled)");
  eq(byId["f_Abat_to"].wires, [["lo_runA"]], "battery timeout -> master bedroom zone A (same as battery ok)");
  eq(byId["g_Abat"].wires, [["lo_runA"]], "battery ok -> master bedroom zone A");
  ok(/recharge/.test(byId["f_Abat_to"].func) && /75%/.test(byId["f_Abat_to"].func), "f_Abat_to explains why it continues");
  eq(run("f_Abat_to", { rr_wgen: 2 }, mkFlow({ rr_waitgen: 2, rr_cancel: true })), null, "battery timeout after a cancel -> nothing");
  // f_stall still uses rr_why when a stage passes one
  const s = run("f_stall", { rr_stage: "X", rr_mins: 5, rr_why: "Custom why." }, mkFlow({}), mkGlobal(state({ "sensor.miss_slave_status": "charging" })));
  ok(/^Custom why\. Vacuum is charging\./.test(s[0].notify.message), "f_stall uses rr_why");
  eq(run("f_Abat_to", { rr_wgen: 1 }, mkFlow({ rr_waitgen: 2 })), null, "stale battery timeout dropped");
  const fa = mkFlow({ rr_waitgen: 3 });
  const m = {};
  run("arm_Abat", m, fa);
  ok(fa.get("rr_pending") === "w_Abat" && m.rr_wgen === 4, "arm_Abat: pending w_Abat + gen");
  ok(run("g_Abat", m, fa) === m && fa.get("rr_pending") === "", "battery ok -> on to zone A");
}

console.log("M7 -- closet + baths stage and the tracker");
{
  const T = new Date(2026, 11, 7, 10, 0).getTime();
  const f = mkFlow({ rr_waitgen: 4 });
  const m = {};
  withDate(T, () => run("arm_R2", m, f));
  ok(f.get("rr_pending") === "w_R2" && m.rr_wgen === 5 && m.rr_r2_t0 === T, "arm_R2: pending, gen, start time");
  let r = withDate(T + 12 * 60e3, () => run("f_r2done", Object.assign({}, m), f));
  ok(r[0] && !r[1] && !r[2] && f.get("rr_pending") === "", "12-min job -> done (stamps)");
  r = withDate(T + 60e3, () => run("f_r2done", Object.assign({}, m), mkFlow({ rr_waitgen: 5 })));
  ok(!r[0] && r[1] && r[2].notify.tag === "rr_short_zone", "1-min job -> no stamp, run moves on, notice");
  eq(run("f_r2done", { rr_wgen: 3 }, mkFlow({ rr_waitgen: 5 })), null, "stale success dropped");
  const to = run("f_to_w_R2", { rr_wgen: 5 }, mkFlow({ rr_waitgen: 5 }));
  ok(to && to.rr_stage === "Closet and baths" && to.rr_mins === 60, "timeout -> stall msg");
  // tracker
  const ft = mkFlow({ rr_run: { active: false } });
  let tr = run("f_track", { rr_evt: "start" }, ft);
  eq(tr[0][0].payload.phase, "Main floor sweep (6 rooms)", "start phase");
  tr = run("f_track", { rr_evt: "restdone" }, ft);
  eq(tr[1][0].payload.stamp, ["laundry_room", "garage", "half_bath", "kitchen", "living_room", "hallway"].map((k) => "input_datetime.rr_last_clean_" + k),
     "restdone stamps the 6 sweep rooms");
  tr = run("f_track", { rr_evt: "zoneA" }, ft);
  eq(tr[0][0].payload.phase, "Master bedroom — zone A", "zoneA phase");
  tr = run("f_track", { rr_evt: "zbdone" }, ft);
  eq(tr[1][0].payload.stamp, "input_datetime.rr_last_clean_master_bedroom", "zbdone stamps the master bedroom");
  tr = run("f_track", { rr_evt: "r2", rr_r2_part: "closet" }, ft);
  eq(tr[0][0].payload.phase, "Closet and baths — master closet (carpet)", "r2 phase (closet)");
  tr = run("f_track", { rr_evt: "r2done", rr_r2_part: "closet" }, ft);
  eq(tr[1][0].payload.stamp, ["input_datetime.rr_last_clean_master_closet"], "r2done (closet) stamps the closet only");
  eq(tr[0][0].payload.phase, "Dock — emptying before the master bath and full bath", "closet done phase");
  tr = run("f_track", { rr_evt: "r2", rr_r2_part: "baths" }, ft);
  eq(tr[0][0].payload.phase, "Closet and baths — master bath and full bath", "r2 phase (baths)");
  tr = run("f_track", { rr_evt: "r2done", rr_r2_part: "baths" }, ft);
  eq(tr[1][0].payload.stamp, ["master_bathroom", "full_bath"].map((k) => "input_datetime.rr_last_clean_" + k),
     "r2done (baths) stamps master bath, full bath");
  // a recovered r2done (dock watcher / HA reconnect) carries no part: the tracker reads flow rr_r2_part
  ft.set("rr_r2_part", "closet");
  tr = run("f_track", { rr_evt: "r2done" }, ft);
  eq(tr[1][0].payload.stamp, ["input_datetime.rr_last_clean_master_closet"], "r2done without msg part -> flow part (closet)");
  const all = JSON.stringify(byId["f_track"].func);
  ok(!/bedroom_1'|front_door_entry/.test(all), "no Spare Bedroom 1 / Front Door Entry stamps");
  eq(run("f_ev_r2", {}).rr_evt, "r2", "f_ev_r2");
  eq(run("f_ev_r2done", {}).rr_evt, "r2done", "f_ev_r2done");
  eq(byId["f_ev_r2"].wires, [["lo_tr_rest"]], "evt r2 -> tracker");
  eq(byId["f_ev_r2done"].wires, [["lo_tr_restd"]], "evt r2done -> tracker");
}

console.log("M8 -- room buttons: vacuum mode, then the room's segment on her map");
{
  const BTN = { laundry_room: 12, garage: 10, half_bath: 11, kitchen: 3, living_room: 7, hallway: 5,
    master_bedroom: 4, master_closet: 2, master_bathroom: 1, full_bath: 9, rachels_office: 8 };
  const trig = flows.filter((n) => n.type === "server-state-changed" && /^input_button\.rr_clean_/.test(n.entities.entity[0]) && n.id !== "t_room");
  eq(trig.map((n) => n.entities.entity[0].replace("input_button.rr_clean_", "")).sort(), Object.keys(BTN).sort(), "one trigger per remaining room button");
  for (const t of trig) eq(t.wires, [["f_btn"], []], `${t.id} -> f_btn`);
  for (const [k, seg] of Object.entries(BTN)) {
    eq(run("f_btn", { topic: "input_button.rr_clean_" + k }).rr_segments, [seg], `${k} -> segment ${seg}`);
  }
  eq(run("f_btn", { topic: "input_button.rr_clean_bedroom_1" }), null, "Spare Bedroom 1 has no segment");
  eq(run("f_btn", { topic: "input_button.rr_clean_front_door_entry" }), null, "Front Door Entry button removed (living room covers the entry)");
  eq(byId["f_btn"].wires, [["s_btnmode"]], "f_btn -> vacuum mode");
  eq(byId["s_btnmode"].data, byId["s_mv_R"].data, "button mode = select vacuum");
  eq(byId["s_btnmode"].wires, [["s_btnfan"]], "mode -> fan");
  eq(byId["s_btnfan"].wires, [["s_btnrt"]], "fan -> route");
  eq(byId["s_btnrt"].wires, [["d_btn"]], "route -> settle");
  eq(byId["d_btn"].wires, [["s_btnseg"]], "settle -> clean");
  ok(byId["s_btnseg"].dataType === "jsonata" && /"segments": \$\$\.rr_segments/.test(byId["s_btnseg"].data), "clean uses msg.rr_segments");
  eq(byId["t_room"].entities.entity.slice().sort(), Object.keys(BTN).map((k) => "input_button.rr_clean_" + k).sort(), "stamp trigger lists the 11 buttons");
  for (const id of ["t_5", "s_6", "t_21", "s_22"]) ok(!byId[id], `${id} removed`);
}

console.log("M9 -- Vikunja chores: Mr Slave kept, Miss Slave added, 46/48 gone");
{
  const vk = byId["f_vk2"];
  ok(/const MAP = \{42:0, 43:1, 44:2, 47:3, 92:4, 94:5, 95:6, 96:7, 97:8\};/.test(vk.func), "MAP: Mr 42/43/44/47, Miss 92/94/95/96/97");
  ok(!/\b(46|48|93|45):/.test(vk.func.match(/const MAP = \{[^}]*\}/)[0]), "46, 48 (deleted), 93 bag and 45 tray (no counter) unmapped");
  eq(vk.outputs, 9, "9 outputs");
  const press = (ids) => ids.map((i) => JSON.parse(byId[i].data).entity_id);
  const W = vk.wires;
  eq(press(W[0]), ["button.mr_slave_reset_side_brush_consumable", "button.mr_slave_reset_main_brush_consumable"], "42 -> Mr side + main brush");
  eq(press(W[1]), ["button.mr_slave_dock_reset_strainer_consumable"], "43 -> Mr dock strainer");
  eq(press(W[2]), ["button.mr_slave_reset_sensor_consumable"], "44 -> Mr sensors");
  eq(press(W[3]), ["button.mr_slave_reset_air_filter_consumable"], "47 -> Mr filter");
  eq(press(W[4]), ["button.miss_slave_reset_sensor_consumable"], "92 -> Miss sensors");
  eq(press(W[5]), ["button.miss_slave_reset_air_filter_consumable"], "94 -> Miss filter");
  eq(press(W[6]), ["button.miss_slave_dock_reset_strainer_consumable"], "95 -> Miss dock strainer");
  eq(press(W[7]), ["button.miss_slave_reset_side_brush_consumable"], "96 -> Miss side brush");
  eq(press(W[8]), ["button.miss_slave_reset_main_brush_consumable"], "97 -> Miss main brush");
  // behaviour: first poll learns, a done_at change presses that robot's reset
  const f = mkFlow({});
  const T = (id, d) => ({ id, title: "t" + id, done_at: d });
  eq(run("f_vk2", { payload: [T(92, "a"), T(42, "a"), T(93, "a")] }, f), null, "first poll only learns done_at");
  const r = run("f_vk2", { payload: [T(92, "2026-12-07T08:00:00Z"), T(42, "a"), T(93, "2026-12-07T08:00:00Z")] }, f);
  ok(r[4] && r[4].payload.task === 92 && r.filter(Boolean).length === 1, "Miss Slave sensors done -> only out4; 93 (bag) presses nothing");
  eq(run("f_vk2", { payload: [T(97, "0001-01-01T00:00:00Z")] }, mkFlow({ vik_done_97: "x" })), null, "reopened (zero done_at) -> nothing");
}
console.log("M10 -- carpet on Max + Deep+, hard floor on Balanced + Standard, water always off (2026-12-07)");
{
  const vac = (fan, route, mode) => mkGlobal(state({
    "select.miss_slave_cleaning_mode": mode || "vacuum",
    "vacuum.miss_slave": { state: "docked", attributes: { fan_speed: fan } },
    "select.miss_slave_mop_mode": route,
  }));
  // carpet stages: vacuum first (water off), then fan max + route deep_plus, verified before the job
  const CARPET = { A: ["s_36", "d_mv_A", "f_mv_A", "s_mv2_A", "s_37"], B: ["s_mv_B", "d_mv_B", "f_mv_B", "s_mv2_B", "s_43"],
    O: [OFFICE.modeSet, OFFICE.modeSettle, OFFICE.modeCheck, OFFICE.modeRetry, OFFICE.clean] };
  for (const [t, [mode, settle, check, retry, job]] of Object.entries(CARPET)) {
    eq(byId[mode].wires, [[`s_fan_${t}`]], `${t}: vacuum -> fan`);
    eq(JSON.parse(byId[`s_fan_${t}`].data), { entity_id: "vacuum.miss_slave", fan_speed: "max" }, `${t}: fan max`);
    eq(byId[`s_fan_${t}`].wires, [[`s_rt_${t}`]], `${t}: fan -> route`);
    eq(JSON.parse(byId[`s_rt_${t}`].data), { entity_id: "select.miss_slave_mop_mode", option: "deep_plus" }, `${t}: route deep_plus`);
    eq(byId[`s_rt_${t}`].wires, [[settle]], `${t}: route -> settle`);
    eq(byId[settle].wires, [[check]], `${t}: settle -> check`);
    eq(byId[check].wires, [[job], [retry]], `${t}: check -> job / retry`);
    eq(byId[retry].wires, [[`s_fan2_${t}`]], `${t}: retry vacuum -> fan`);
    eq(byId[`s_fan2_${t}`].data, byId[`s_fan_${t}`].data, `${t}: retry fan = fan`);
    eq(byId[`s_rt2_${t}`].data, byId[`s_rt_${t}`].data, `${t}: retry route = route`);
    eq(byId[`s_fan2_${t}`].wires, [[`s_rt2_${t}`]], `${t}: retry fan -> route`);
    eq(byId[`s_rt2_${t}`].wires, [[settle]], `${t}: retry route -> settle -> check again`);
    let r = run(check, {}, mkFlow({}), vac("max", "deep_plus"));
    ok(r[0] && !r[1], `${t}: vacuum + max + deep_plus -> job`);
    r = run(check, {}, mkFlow({}), vac("balanced", "standard"));
    ok(!r[0] && r[1], `${t}: still balanced / standard (guard reset after the dock flip) -> retry`);
    r = run(check, {}, mkFlow({}), vac("max", "deep_plus", "unknown"));
    ok(!r[0] && r[1], `${t}: custom preset (mode unknown) -> retry`);
    r = run(check, {}, mkFlow({}), vac("max", "standard"));
    ok(!r[0] && r[1], `${t}: route not deep_plus -> retry`);
    r = run(check, {}, mkFlow({}), mkGlobal(state({ "select.miss_slave_cleaning_mode": "vacuum" })));
    ok(r[0] && !r[1], `${t}: fan / route not in HA states -> job (as before)`);
    eq(run(check, {}, mkFlow({ rr_cancel: true }), vac("max", "deep_plus")), [null, null], `${t}: cancelled -> nothing`);
  }
  // hard floor: the sweep's vacuum write IS Balanced + water off + Standard (python-roborock
  // VACUUM -> fan 102, water 200, route 300); the check makes sure the robot took it
  eq(byId["s_mv_R"].wires, [["d_mv_R"]], "sweep: vacuum write = balanced / standard, no extra fan / route calls");
  let r = run("f_mv_R", {}, mkFlow({}), vac("balanced", "standard"));
  ok(r[0] && !r[1], "sweep: balanced / standard -> go");
  r = run("f_mv_R", {}, mkFlow({}), vac("max", "deep_plus"));
  ok(!r[0] && r[1], "sweep: still on the carpet profile -> retry (vacuum again)");
  // closet / baths stage: part decides the profile and the segments
  const f = mkFlow({});
  const m1 = run("f_r2part", { rr_r2_t0: 1 }, f);
  ok(m1.rr_r2_part === "closet" && f.get("rr_r2_part") === "closet", "entry from zone B -> part 1 closet");
  r = run("f_mv_R2", Object.assign({ rr_noorder: true, rr_ordtry: 1 }, m1), mkFlow({}), vac("max", "deep_plus"));
  ok(r[0] && !("rr_noorder" in r[0]) && !("rr_ordtry" in r[0]), "closet: max / deep_plus -> go; per-stage order flags cleared");
  r = run("f_mv_R2", Object.assign({}, m1), mkFlow({}), vac("balanced", "standard"));
  ok(!r[0] && r[1], "closet on balanced -> retry");
  ok(/\$\$\.rr_r2_part = "closet" \? "max" : \$\$\.rr_r2_part = "baths" \? "balanced" : \$error\(/.test(byId["s_fan_C"].data) && byId["s_fan_C"].dataType === "jsonata", "C fan: max for the closet, balanced for the baths");
  ok(/\$\$\.rr_r2_part = "closet" \? "deep_plus" : \$\$\.rr_r2_part = "baths" \? "standard" : \$error\(/.test(byId["s_rt_C"].data) && byId["s_rt_C"].dataType === "jsonata", "C route: deep_plus for the closet, standard for the baths");
  eq(byId["s_fan2_C"].data, byId["s_fan_C"].data, "C retry fan = fan");
  eq(byId["s_rt2_C"].data, byId["s_rt_C"].data, "C retry route = route");
  ok(byId["s_R2"].data.startsWith('{"entity_id": "vacuum.miss_slave", "command": "app_segment_clean", "params": [$$.rr_r2_part = "closet" ? {"segments": [2], "repeat": 1} : '),
     "closet alone, plain (one room, no order needed)");
  // closet done -> stamp closet, empty, then the baths; baths done -> office
  const T = new Date(2026, 11, 7, 10, 0).getTime();
  f.set("rr_waitgen", 1);
  const armed = withDate(T, () => run("arm_R2", Object.assign({}, m1), f));
  r = withDate(T + 9 * 60e3, () => run("f_r2done", Object.assign({}, armed), f));
  ok(r[3] && !r[0] && !r[1] && !r[2] && !r[4] && r[3].rr_r2_part === "closet", "closet done -> out3 (closet empty, then baths)");
  const c = run("f_C2c", Object.assign({}, r[3]), f);
  ok(c && c.rr_r2_next === "baths" && !("rr_r2_t0" in c), "after the closet empty -> part 2");
  eq(run("f_C2c", {}, mkFlow({ rr_cancel: true })), null, "closet empty after a cancel -> nothing");
  const m2 = run("f_r2part", c, f);
  ok(m2.rr_r2_part === "baths" && f.get("rr_r2_part") === "baths" && !("rr_r2_next" in m2), "part 2 = baths");
  r = run("f_mv_R2", Object.assign({}, m2), mkFlow({}), vac("balanced", "standard"));
  ok(r[0], "baths: balanced / standard -> go");
  r = run("f_mv_R2", Object.assign({}, m2), mkFlow({}), vac("max", "deep_plus"));
  ok(!r[0] && r[1], "baths still on the closet's max / deep_plus -> retry");
  const armed2 = withDate(T + 12 * 60e3, () => run("arm_R2", Object.assign({}, m2), f));
  r = withDate(T + 25 * 60e3, () => run("f_r2done", Object.assign({}, armed2), f));
  ok(r[0] && !r[3] && r[0].rr_r2_part === "baths", "baths done -> out0 (office)");
  // short jobs: no stamp, a note, the run moves on
  f.set("rr_r2_part", "closet");
  const a3 = withDate(T, () => run("arm_R2", {}, f));
  r = withDate(T + 60e3, () => run("f_r2done", Object.assign({}, a3), f));
  ok(!r[0] && !r[1] && !r[3] && r[4] && /master closet ended early/.test(r[2].notify.title) && /master bath and full bath/.test(r[2].notify.message),
     "closet back in 1 min -> no stamp, note, on to the baths");
  f.set("rr_r2_part", "baths");
  const a4 = withDate(T, () => run("arm_R2", {}, f));
  r = withDate(T + 60e3, () => run("f_r2done", Object.assign({}, a4), f));
  ok(r[1] && !r[4] && /Rachel's office/.test(r[2].notify.message), "baths back in 1 min -> no stamp, note, on to the office");
  // recovery msgs (dock watcher / HA reconnect) carry no part: the flow part decides
  r = run("f_r2done", { rr_wgen: 9 }, mkFlow({ rr_waitgen: 9, rr_r2_part: "closet" }));
  ok(r[3] && r[3].rr_r2_part === "closet", "recovered closet -> closet path");
  r = run("f_r2done", { rr_wgen: 9 }, mkFlow({ rr_waitgen: 9 }));
  ok(r[0], "recovered with no part (a run from before this change) -> baths path (office next)");
  // HA reconnect recovers either part through the same w_R2 output
  for (const ph of ["Closet and baths — master closet (carpet)", "Closet and baths — master bath and full bath"]) {
    const fr = mkFlow({ rr_run: { active: true, phase: ph }, rr_pending: "w_R2", rr_waitgen: 7 });
    const o = run("f_hareconn", { payload: { event: "states_loaded" } }, fr, mkGlobal(state({ "sensor.miss_slave_status": "charging" })));
    ok(o[4] && o.filter(Boolean).length === 1, `HA reconnect during "${ph}" -> out4 (f_r2done)`);
  }
  // room buttons: carpet rooms max / deep_plus, the rest balanced / standard
  const CARPET_ROOMS = ["master_bedroom", "master_closet", "rachels_office"];
  for (const k of ["laundry_room", "garage", "half_bath", "kitchen", "living_room", "hallway", "master_bedroom",
                   "master_closet", "master_bathroom", "full_bath", "rachels_office"]) {
    const b = run("f_btn", { topic: "input_button.rr_clean_" + k });
    const want = CARPET_ROOMS.includes(k) ? ["max", "deep_plus"] : ["balanced", "standard"];
    eq([b.rr_fan, b.rr_route], want, `button ${k}: ${want.join(" / ")}`);
  }
  ok(byId["s_btnfan"].data === '{"entity_id": "vacuum.miss_slave", "fan_speed": $$.rr_fan}' && byId["s_btnfan"].dataType === "jsonata", "button fan from msg.rr_fan");
  ok(byId["s_btnrt"].data === '{"entity_id": "select.miss_slave_mop_mode", "option": $$.rr_route}' && byId["s_btnrt"].dataType === "jsonata", "button route from msg.rr_route");
  eq(JSON.parse(byId["s_btnmode"].data), { entity_id: "select.miss_slave_cleaning_mode", option: "vacuum" }, "button: vacuum (water off) before fan / route");
  // battery gates (2026-12-07): master bedroom 75 % (continue on timeout), office 45 % / 120 min (skip)
  const sk = run(OFFICE.batTimeout, { rr_wgen: 1 }, mkFlow({ rr_waitgen: 1 }));
  ok(sk[0] && sk[1].rr_evt === "officeskip" && /45% within 120 min/.test(sk[2].notify.message), "office skip note names 45% / 120 min");
  ok(/≥75%/.test(byId["w_Abat"].name) && /≥45%/.test(byId[OFFICE.waitBat].name), "gate node names match their values");
  const fA = mkFlow({ rr_waitgen: 2, rr_pending: "w_Abat" });
  ok(run("f_Abat_to", { rr_wgen: 2 }, fA) && !fA.get("rr_cancel"), "master bedroom gate still continues on timeout");
  eq(run("f_track", { rr_evt: "zbdone" }, mkFlow({ rr_run: { active: true, phase: "x", cancelled: false, near: "" } }))[0][0].payload.phase,
     "Dock — emptying before the closet and baths", "zbdone phase");
}

console.log("M11 -- review fixes: mid-job recharge, retry re-check, stage caps, closet nits (2026-12-07)");
{
  const G = (st) => mkGlobal(state(st));
  const LOW = { "sensor.miss_slave_battery": "18", "sensor.miss_slave_cleaning_progress": "40", "sensor.miss_slave_status": "charging" };
  const DONE = { "sensor.miss_slave_battery": "35", "sensor.miss_slave_cleaning_progress": "0", "sensor.miss_slave_status": "charging" };
  // S1: each non-sweep dock handler tells a recharge dock from the job end
  const H = [["f_short_A", "A", 2, 3, {}], ["f_short_B", "B", 2, 3, {}], ["f_r2done", "C", 5, 6, { rr_r2_part: "closet" }], [OFFICE.done, "O", 3, 4, {}]];
  for (const [id, stg, idx, n, fl] of H) {
    eq(byId[id].outputs, n, `${id}: ${n} outputs`);
    eq(byId[id].wires[idx], ["d_srcpoll", "lo_tr_src"], `${id} out${idx} -> recharge watcher + tracker`);
    const f = mkFlow(Object.assign({ rr_waitgen: 4, rr_pending: "x" }, fl));
    let r = run(id, { rr_wgen: 4 }, f, G(LOW));
    ok(r[idx] && r.filter(Boolean).length === 1 && r[idx].rr_rc_stage === stg && r[idx].rr_evt === "recharge" && f.get("rr_pending") === "",
       `${id}: docked at 18 % with 40 % done -> recharge watcher only (no stamp, no next job)`);
    r = run(id, { rr_wgen: 4, ["rr_rc_" + stg]: 2 }, mkFlow(Object.assign({ rr_waitgen: 4 }, fl)), G(LOW));
    ok(r && !r[idx], `${id}: third low dock in one stage -> treated as done (bounded, like f_rc)`);
    r = run(id, { rr_wgen: 4 }, mkFlow(Object.assign({ rr_waitgen: 4 }, fl)), G(DONE));
    ok(r && !r[idx], `${id}: progress 0 at the dock -> job end, not a recharge`);
    r = run(id, { rr_wgen: 4 }, mkFlow(Object.assign({ rr_waitgen: 4 }, fl)), G(Object.assign({}, LOW, { "sensor.miss_slave_battery": "21" })));
    ok(r && !r[idx], `${id}: 21 % -> not a recharge`);
  }
  eq(byId["d_srcpoll"].timeout + byId["d_srcpoll"].timeoutUnits, "2minutes", "watcher polls every 2 min");
  eq(byId["d_srcpoll"].wires, [["f_srcpoll"]], "poll -> f_srcpoll");
  eq(byId["f_srcpoll"].wires, [["arm_42", "f_ev_za"], ["arm_48", "f_ev_zb"], ["arm_R2", "f_ev_r2"], [OFFICE.arm, OFFICE.evt],
    ["d_44"], ["d_50"], ["d_C2s"], [OFFICE.settle], ["d_55"], ["lo_n_src"], ["d_srcpoll"],
    ["f_short_A"], ["f_short_B"], ["f_r2done"], [OFFICE.done]], "f_srcpoll outputs");
  ok(byId["li_notify"].links.includes("lo_n_src") && byId["li_tr"].links.includes("lo_tr_src"), "watcher links registered");
  const poll = (m, st, fl) => run("f_srcpoll", m, mkFlow(fl || {}), G(st));
  const CLEAN = (s) => ({ "sensor.miss_slave_status": s, "sensor.miss_slave_battery": "80", "sensor.miss_slave_cleaning_progress": "40" });
  for (const [stg, i, s] of [["A", 0, "zoned_cleaning"], ["B", 1, "zoned_cleaning"], ["C", 2, "segment_cleaning"], ["O", 3, "segment_cleaning"]]) {
    const r = poll({ rr_rc_gen: 0, rr_rc_stage: stg }, CLEAN(s));
    ok(r[i] && r.filter(Boolean).length === 1 && r[i].rr_resumed === true, `${stg}: resumed -> re-arm its dock wait (out${i})`);
  }
  let r = poll({ rr_rc_gen: 0, rr_rc_stage: "A", rr_rc_polls: 3 }, LOW);
  ok(r[10] && r.filter(Boolean).length === 1 && r[10].rr_rc_polls === 4, "still charging -> poll again");
  const fA = mkFlow({});
  r = run("f_srcpoll", { rr_rc_gen: 0, rr_rc_stage: "A" }, fA, G(DONE));
  ok(r[4] && r[9] && r.filter(Boolean).length === 2 && fA.get("rr_mbr_short") === true && r[9].notify.urgent === true,
     "A: progress reset -> on to zone B, bedroom not stamped, urgent note");
  r = poll({ rr_rc_gen: 0, rr_rc_stage: "B", rr_rc_full: 4 }, { "sensor.miss_slave_status": "charging", "sensor.miss_slave_battery": "100", "sensor.miss_slave_cleaning_progress": "40" });
  ok(r[5] && r[9] && r.filter(Boolean).length === 2, "B: charged full ~10 min, no resume -> d_50 without zbdone");
  r = poll({ rr_rc_gen: 0, rr_rc_stage: "C", rr_r2_part: "closet", rr_rc_polls: 164 }, LOW);
  ok(r[6] && /master closet/.test(r[9].notify.message), "closet: 330 min, no resume -> closet empty, then the baths");
  r = poll({ rr_rc_gen: 0, rr_rc_stage: "C", rr_r2_part: "baths" }, DONE);
  ok(r[7] && r.filter(Boolean).length === 2, "baths: no resume -> office stage, baths not stamped");
  r = poll({ rr_rc_gen: 0, rr_rc_stage: "O" }, DONE);
  ok(r[8] && r.filter(Boolean).length === 2, "office: no resume -> final empty, office not stamped");
  ok(poll({ rr_rc_gen: 0, rr_rc_stage: "A" }, CLEAN("zoned_cleaning"), { rr_cancel: true }).every((x) => x === null), "cancelled -> watcher stops");
  // resumed tail: the re-armed wait's short-job check is skipped (arm resets t0)
  const fr = mkFlow({ rr_waitgen: 8, rr_r2_part: "baths" });
  const T = new Date(2026, 11, 7, 12, 0).getTime();
  const am = withDate(T, () => run("arm_R2", { rr_resumed: true }, fr));
  r = withDate(T + 60e3, () => run("f_r2done", am, fr, G(DONE)));
  ok(r[0] && !r[2], "baths: 1-min tail after a resume -> done and stamped, no 'ended early' note");
  const fo = mkFlow({ rr_waitgen: 1 });
  const ao = withDate(T, () => run(OFFICE.arm, { rr_resumed: true }, fo));
  r = withDate(T + 60e3, () => run(OFFICE.done, ao, fo, G(DONE)));
  ok(r[0] && !r[2], "office: short tail after a resume -> done");
  ok(!("rr_resumed" in run(OFFICE.cancel, { rr_resumed: true }, mkFlow({}))), "office stage entry clears rr_resumed");
  ok(!("rr_resumed" in run("f_r2part", { rr_resumed: true }, mkFlow({}))), "closet / baths entry clears rr_resumed");
  // tracker phase keeps the stage name (f_hareconn matches on it)
  const ft = mkFlow({ rr_run: { active: true, phase: "x", cancelled: false, near: "" }, rr_r2_part: "closet" });
  for (const [stg, ph] of [["A", "Master bedroom — zone A — recharging"], ["B", "Master bedroom — zone B — recharging"],
                           ["C", "Closet and baths — master closet — recharging"], ["O", "Rachel's office (last) — recharging"]]) {
    ok(run("f_track", { rr_evt: "recharge", rr_rc_stage: stg }, ft)[0][0].payload.phase.startsWith(ph), `tracker: ${ph}`);
  }
  ok(run("f_track", { rr_evt: "recharge" }, ft)[0][0].payload.phase === "Main sweep — recharging, resumes at 80%", "sweep recharge phase unchanged");
  // s_67 end-of-run write never lands on a cleaning robot
  ok(run("f_endmode", { a: 1 }, mkFlow({}), G({ "sensor.miss_slave_status": "charging", "vacuum.miss_slave": "docked" })), "docked -> end-of-run vacuum write");
  eq(run("f_endmode", { a: 1 }, mkFlow({}), G({ "sensor.miss_slave_status": "segment_cleaning", "vacuum.miss_slave": "cleaning" })), null, "cleaning -> write skipped");
  // S3: the retry path settles and re-checks, at most 2 retries, then starts anyway
  const off = mkGlobal(state({ "select.miss_slave_cleaning_mode": "vacuum", "vacuum.miss_slave": { state: "docked", attributes: { fan_speed: "balanced" } },
    "select.miss_slave_mop_mode": "standard" }));
  for (const id of ["f_mv_A", "f_mv_B", OFFICE.modeCheck]) {
    let m = run(id, {}, mkFlow({}), off);
    ok(!m[0] && m[1].rr_mvtry === 1, `${id}: off -> retry 1`);
    m = run(id, m[1], mkFlow({}), off);
    ok(!m[0] && m[1].rr_mvtry === 2, `${id}: still off after the retry's settle -> retry 2 (late guard write caught)`);
    m = run(id, m[1], mkFlow({}), off);
    ok(m[0] && !m[1] && !("rr_mvtry" in m[0]), `${id}: still off after 2 retries -> start anyway, counter cleared`);
  }
  let m = run("f_mv_R2", { rr_r2_part: "closet", rr_mvtry: 1 }, mkFlow({}), vacOk());
  ok(m[0] && !("rr_mvtry" in m[0]), "check passes -> counter cleared for the next stage");
  function vacOk() { return mkGlobal(state({ "select.miss_slave_cleaning_mode": "vacuum", "vacuum.miss_slave": { state: "docked", attributes: { fan_speed: "max" } }, "select.miss_slave_mop_mode": "deep_plus" })); }
  eq(byId["s_mv2_R"].wires, [["d_mv_R"]], "sweep retry -> settle -> check again");
  // f_C2c: hand stop or a newer start drops part 2
  const fc = mkFlow({ rr_startgen: 4 });
  run("f_r2part", {}, fc);
  ok(fc.get("rr_r2_gen") === 4 && run("f_C2c", {}, fc).rr_r2_next === "baths", "same run -> baths");
  fc.set("rr_startgen", 5);
  eq(run("f_C2c", {}, fc), null, "newer start during the closet empty -> dropped");
  ok(/\$\$\.rr_r2_part = "baths" \? .*: \$error\(/.test(byId["s_R2"].data), "s_R2: no part -> error (cat_ord -> f_ordfb -> f_fail), never a guessed baths job");
}

console.log("M12 -- second review: recharge watcher drop rule, run generation, finished tail (2026-12-08)");
{
  const NOW = new Date(2026, 11, 8, 12, 0).getTime();
  const S = (st, batt, prog, lcMs, endMs) => mkGlobal({
    "sensor.miss_slave_status": { state: st, last_changed: new Date(lcMs === undefined ? NOW - 3600e3 : lcMs).toISOString() },
    "sensor.miss_slave_battery": { state: String(batt) }, "sensor.miss_slave_cleaning_progress": { state: String(prog) },
    "sensor.miss_slave_last_clean_end": { state: new Date(endMs === undefined ? NOW - 60e3 : endMs).toISOString() } });
  const P = (m, g, fl) => withDate(NOW, () => run("f_srcpoll", Object.assign({ rr_rc_gen: 0, rr_rc_at: NOW - 120e3 }, m), mkFlow(fl || {}), g));
  // handlers stamp the generation and the hand-off time
  const LOW = mkGlobal(state({ "sensor.miss_slave_battery": "18", "sensor.miss_slave_cleaning_progress": "40", "sensor.miss_slave_status": "charging" }));
  for (const [id, idx, fl] of [["f_short_A", 2, {}], ["f_short_B", 2, {}], ["f_r2done", 5, { rr_r2_part: "baths" }], [OFFICE.done, 3, {}]]) {
    const r = withDate(NOW, () => run(id, { rr_wgen: 1 }, mkFlow(Object.assign({ rr_waitgen: 1, rr_startgen: 7 }, fl)), LOW));
    ok(r[idx].rr_rc_gen === 7 && r[idx].rr_rc_at === NOW, `${id}: hand-off carries rr_startgen + time`);
  }
  // a normal recharge is not dropped: 20 -> 80 % can take 276 min
  let r = P({ rr_rc_stage: "A", rr_rc_polls: 130 }, S("charging", 70, 40));
  ok(r[10] && r.filter(Boolean).length === 1, "260 min in, 70 %, still charging -> keep waiting (no false rr_no_resume)");
  r = P({ rr_rc_stage: "A", rr_rc_polls: 164 }, S("charging", 70, 40));
  ok(r[4] && /330 min/.test(r[9].notify.message), "330-min backstop -> drop");
  r = P({ rr_rc_stage: "B", rr_rc_full: 4 }, S("charging", 86, 40));
  ok(r[5] && /past 85%/.test(r[9].notify.message), ">= 85 % and not cleaning for 5 polls -> no resume");
  r = P({ rr_rc_stage: "B", rr_rc_full: 4 }, S("charging", 82, 40));
  ok(r[10] && r[10].rr_rc_full === 0, "82 % (she resumes at 80 %, give her time) -> keep waiting, counter reset");
  // run generation
  r = P({ rr_rc_stage: "A", rr_rc_gen: 3 }, S("zoned_cleaning", 80, 10), { rr_startgen: 4 });
  ok(r.every((x) => x === null), "cancel + new Daily clean during the recharge -> old poll dropped, new run untouched");
  r = P({ rr_rc_stage: "A", rr_rc_gen: 4 }, S("zoned_cleaning", 80, 10), { rr_startgen: 4 });
  ok(r[0], "same run -> resumed");
  // resumed tail finished between two polls
  for (const [stg, i, fl] of [["A", 11, {}], ["B", 12, {}], ["C", 13, { rr_r2_part: "baths" }], ["O", 14, {}]]) {
    r = P({ rr_rc_stage: stg }, S("charging", 74, 0, NOW - 30e3), Object.assign({ rr_waitgen: 9 }, fl));
    ok(r[i] && r.filter(Boolean).length === 1 && r[i].rr_resumed === true && r[i].rr_wgen === 9, `${stg}: docked, progress 0, status changed since the last poll -> done handler (out${i})`);
  }
  r = P({ rr_rc_stage: "A", rr_rc_at: NOW - 120e3 }, S("charging", 30, 0, NOW - 30e3, NOW - 3 * 3600e3));
  ok(r[4] && r[9] && r.filter(Boolean).length === 2,
     "first poll: dock arrival moved the status but no clean record after the hand-off -> dropped + rr_no_resume (not stamped)");
  {
    const m = { rr_rc_gen: 0, rr_rc_stage: "A", rr_rc_at: NOW - 120e3 };
    const r1 = withDate(NOW, () => run("f_srcpoll", m, mkFlow({}), S("charging", 30, 40, NOW - 30e3, NOW - 3 * 3600e3)));
    ok(r1[10] && r1[10].rr_rc_t0 === NOW - 120e3 && r1[10].rr_rc_at === NOW, "the hand-off time is kept in rr_rc_t0 while rr_rc_at moves");
    const r2 = withDate(NOW + 120e3, () => run("f_srcpoll", Object.assign({}, r1[10]), mkFlow({}), S("charging", 74, 0, NOW + 60e3, NOW - 200e3)));
    ok(r2[4] && r2[9], "clean end before the hand-off (the job before) -> not a finished tail");
    const r3 = withDate(NOW + 120e3, () => run("f_srcpoll", Object.assign({}, r1[10]), mkFlow({}), S("charging", 74, 0, NOW + 60e3, NOW + 50e3)));
    ok(r3[11] && !r3[9], "clean end after the hand-off -> finished tail");
  }
  r = P({ rr_rc_stage: "A" }, S("charging", 74, 0, NOW - 3600e3));
  ok(r[4] && r[9], "progress 0 with no status change since the last poll -> resume flag cleared, dropped");
  r = P({ rr_rc_stage: "A" }, S("charging_complete", 100, 0, NOW - 30e3));
  ok(r[4] && r[9], "charging_complete at 100 % with progress 0 -> dropped, not a finished tail");
  // the finished-tail msg passes the done handler and is stamped
  {
    const fl = mkFlow({ rr_waitgen: 9, rr_r2_part: "baths" });
    const fin = P({ rr_rc_stage: "C", rr_r2_part: "baths" }, S("charging", 74, 0, NOW - 30e3), { rr_waitgen: 9 })[13];
    const d = run("f_r2done", fin, fl, mkGlobal(state({ "sensor.miss_slave_battery": "74", "sensor.miss_slave_cleaning_progress": "0" })));
    ok(d[0] && !d[2], "finished baths tail -> done (stamped), no short note");
  }
  // resume lets f_hareconn recover this phase again
  {
    const fl = mkFlow({ rr_run: { active: true, phase: "Master bedroom — zone A", recoveredPhase: "Master bedroom — zone A" } });
    withDate(NOW, () => run("f_srcpoll", { rr_rc_gen: 0, rr_rc_stage: "A" }, fl, S("zoned_cleaning", 80, 30)));
    eq(fl.get("rr_run").recoveredPhase, "", "f_srcpoll resume clears recoveredPhase");
    const fs = mkFlow({ rr_run: { active: true, phase: "Main floor sweep (6 rooms)", recoveredPhase: "Main floor sweep (6 rooms)" } });
    run("f_rcpoll", { rr_rc_gen: 0 }, fs, mkGlobal(state({ "sensor.miss_slave_status": "segment_cleaning" })));
    eq(fs.get("rr_run").recoveredPhase, "", "f_rcpoll resume clears recoveredPhase");
  }
  // closet and baths count recharges separately
  ok(!("rr_rc_C" in run("f_r2part", { rr_rc_C: 2, rr_r2_next: "baths" }, mkFlow({}))), "f_r2part resets the closet/baths recharge counter");
}

// ===========================================================================
// 2026-12-18 (feat/rr-office-catchup): the office door is often closed; such a
// job reports 0.0 m² after ~1.4 min, goes home, and the 2-min wall-time check
// (home ~3 min after the start) stamped it cleaned. office done? now goes by
// sensor.miss_slave_cleaning_area (< 5 m² = not cleaned) and a 19:30 catch-up
// (f_cu, group 10) runs the office alone once. Any hand stop cancels that
// day's catch-up (owner, 2026-12-18).
console.log("M13 -- office by area + 19:30 office catch-up (2026-12-18)");
{
  const CU = { due: "i_cu", tick: "i_cutick", fn: "f_cu", tr: "lo_tr_cu", n: "lo_n_cu", g: "g_cu" };
  // ---- wiring
  ok(byId[CU.due].type === "inject" && byId[CU.due].crontab === "30 19 * * *" && byId[CU.due].payload === "due"
     && !("d" in byId[CU.due]), "i_cu: every day 19:30, payload due, enabled");
  ok(byId[CU.tick].repeat === "60" && byId[CU.tick].once === true && byId[CU.tick].payload === "tick", "i_cutick: 60 s tick, also at startup");
  eq(byId[CU.due].wires, [[CU.fn]], "i_cu -> f_cu");
  eq(byId[CU.tick].wires, [[CU.fn]], "i_cutick -> f_cu");
  ok(byId[CU.fn].outputs === 3, "f_cu has 3 outputs");
  eq(byId[CU.fn].wires, [[CU.tr], [OFFICE.modeSet], [CU.n]], "f_cu -> tracker / office stage at mode: vacuum (O) / notify");
  ok(byId["li_tr"].links.includes(CU.tr) && byId["li_notify"].links.includes(CU.n), "link-ins list the catch-up link-outs");
  ok(byId[CU.tr].links[0] === "li_tr" && byId[CU.n].links[0] === "li_notify", "catch-up link-outs point at tracker / notify");
  ok(Object.values(CU).filter((id) => id !== CU.g).every((id) => byId[CU.g].nodes.includes(id) && byId[id].g === CU.g),
     "catch-up nodes in group 10");
  ok(byId["cat_mid"].scope.includes(OFFICE.modeSet) && byId["cat_mid"].scope.includes(OFFICE.clean),
     "a failed catch-up command is caught like the daily office stage (cat_mid)");
  ok(!byId["i_31"].wires.flat().includes(CU.fn) && !byId["i_32"].wires.flat().includes(CU.fn), "daily schedule wiring unchanged");

  // ---- f_cu decisions
  const DAY = (h, m) => new Date(2026, 11, 18, h, m, 0).getTime();
  const YDAY = Math.floor(new Date(2026, 11, 17, 10, 10).getTime() / 1000);
  const TODAY = Math.floor(DAY(10, 30) / 1000);
  const office = (ts) => ({ state: "x", attributes: { timestamp: ts } });
  const S = (o) => mkGlobal(state(Object.assign({
    "sensor.miss_slave_status": "charging", "vacuum.miss_slave": "docked", "sensor.miss_slave_battery": "100",
    "binary_sensor.rr_job_active": "off", "binary_sensor.miss_slave_cleaning": "off",
    "input_boolean.rr_schedules_paused": "off", "input_datetime.rr_last_clean_rachels_office": office(YDAY),
  }, o || {})));
  const cu = (payload, fl, g, t) => withDate(t || DAY(19, 30), () => run(CU.fn, { payload }, fl, g || S()));
  const none = (r) => Array.isArray(r) && r.every((x) => x === null);

  // ready at 19:30: start (a morning stall left rr_cancel set)
  let fl = mkFlow({ rr_cancel: true, rr_startgen: 4, rr_pending: "x", rr_run: { active: false, phase: "Stalled — Rachel's office (last)", cancelled: true } });
  let r = cu("due", fl);
  ok(r[0] && r[0].rr_evt === "catchup" && r[1] && !r[2], "19:30, docked, 100 %, office not cleaned today -> start (tracker + office stage)");
  ok(fl.get("rr_cancel") === false && fl.get("rr_startgen") === 5 && fl.get("rr_pending") === "", "start: fresh run generation, rr_cancel cleared");
  ok(fl.get("rr_cu").state === "running" && fl.get("rr_cu").day === "2026-12-18", "rr_cu: running today");
  ok(none(cu("tick", fl, S(), DAY(19, 31))), "one attempt per day: the tick does nothing after the start");
  ok(none(cu("due", fl, S(), DAY(19, 30))), "a second 19:30 trigger the same day does nothing");
  // the next day is a new day
  fl.set("rr_run", { active: false, phase: "Complete" });
  ok(cu("due", fl, S(), new Date(2026, 11, 19, 19, 30).getTime())[1], "next day: a new attempt");

  // not needed / paused
  fl = mkFlow({});
  ok(none(cu("due", fl, S({ "input_datetime.rr_last_clean_rachels_office": office(TODAY) }))) && fl.get("rr_cu").state === "not needed",
     "office stamped today -> no catch-up");
  fl = mkFlow({});
  ok(none(cu("due", fl, S({ "input_boolean.rr_schedules_paused": "on" }))) && fl.get("rr_cu").state === "paused", "schedules paused -> no catch-up");
  ok(none(cu("tick", fl, S(), DAY(19, 40))), "paused at 19:30 stays off for the day, even if unpaused later");
  fl = mkFlow({});
  ok(none(cu("due", fl, S({ "sensor.miss_slave_battery": "30" }))) && fl.get("rr_cu").state === "wait", "battery 30 % -> wait");
  ok(none(cu("tick", fl, S({ "input_boolean.rr_schedules_paused": "on" }), DAY(19, 45))) && fl.get("rr_cu").state === "paused",
     "paused while waiting -> dropped");
  fl = mkFlow({});
  cu("due", fl, S({ "sensor.miss_slave_battery": "30" }));
  ok(none(cu("tick", fl, S({ "input_datetime.rr_last_clean_rachels_office": office(Math.floor(DAY(19, 50) / 1000)) }), DAY(19, 51)))
     && fl.get("rr_cu").state === "not needed", "room button pressed while waiting -> dropped");

  // waiting: battery, not docked, busy, live run, HA not loaded
  for (const [o, name, extra] of [
    [{ "sensor.miss_slave_battery": "44" }, "battery 44 %", {}],
    [{ "sensor.miss_slave_status": "charger_disconnected", "vacuum.miss_slave": "idle" }, "off the dock", {}],
    [{ "sensor.miss_slave_status": "charger_disconnected", "vacuum.miss_slave": "idle", "binary_sensor.rr_job_active": "on" }, "off the dock, stalled job open", {}],
    [{ "binary_sensor.rr_job_active": "on" }, "job open (rr_job_active)", {}],
    [{ "binary_sensor.miss_slave_cleaning": "on" }, "robot cleaning", {}],
    [{}, "a Node-RED run is live", { rr_run: { active: true, cancelled: false, phase: "Main floor sweep (6 rooms)" } }],
  ]) {
    fl = mkFlow(extra);
    ok(none(cu("due", fl, S(o))) && fl.get("rr_cu").state === "wait", `19:30 ${name} -> waits`);
    ok(none(cu("tick", fl, S(o), DAY(20, 59))) && fl.get("rr_cu").state === "wait", `20:59 ${name} -> still waiting, no notice`);
  }
  fl = mkFlow({});
  cu("due", fl, S({ "sensor.miss_slave_battery": "30" }));
  r = cu("tick", fl, S({ "sensor.miss_slave_battery": "45" }), DAY(20, 10));
  ok(r[0] && r[1], "charged to 45 % at 20:10 -> starts");
  fl = mkFlow({});
  cu("due", fl, S({ "sensor.miss_slave_status": "charger_disconnected", "vacuum.miss_slave": "idle", "sensor.miss_slave_battery": "20" }));
  r = cu("tick", fl, S({ "sensor.miss_slave_status": "charger_disconnected", "vacuum.miss_slave": "idle", "sensor.miss_slave_battery": "20" }), DAY(21, 0));
  ok(!r[0] && !r[1] && r[2] && r[2].notify.urgent === false && r[2].notify.tag === "rr_office_catchup"
     && /not on the dock \(charger disconnected\)/.test(r[2].notify.message) && /21:00/.test(r[2].notify.message),
     "21:00 still off the dock -> skipped, one quiet notice with the reason");
  ok(fl.get("rr_cu").state === "skipped" && none(cu("tick", fl, S(), DAY(21, 1))), "after the skip: nothing more today");
  fl = mkFlow({});
  const OFFJOB = { "sensor.miss_slave_status": "charger_disconnected", "vacuum.miss_slave": "idle", "binary_sensor.rr_job_active": "on",
    "binary_sensor.miss_slave_cleaning": "on", "sensor.miss_slave_battery": "20" };
  cu("due", fl, S(OFFJOB));
  r = cu("tick", fl, S(OFFJOB), DAY(21, 0));
  ok(/not on the dock/.test(r[2].notify.message) && !/busy/.test(r[2].notify.message), "off the dock with a stalled job open -> reason is 'not on the dock'");
  // double-start guard: a hard crash within the 30 s flush can lose rr_cu 'running'
  const begun = (h, m) => ({ "sensor.miss_slave_last_clean_begin": new Date(DAY(h, m)).toISOString() });
  fl = mkFlow({ rr_cu: { day: "2026-12-18", state: "wait" } });
  ok(none(cu("tick", fl, S(begun(19, 31)), DAY(19, 58))) && fl.get("rr_cu").state === "robot ran",
     "a robot job began after 19:30 (lost 'running' after a crash) -> no second start");
  fl = mkFlow({});
  ok(none(cu("tick", fl, S(begun(19, 31)), DAY(19, 58))) && fl.get("rr_cu").state === "robot ran", "...also when rr_cu was lost entirely");
  ok(cu("due", mkFlow({}), S(begun(10, 7)))[1], "the morning's job (before 19:30) does not block the catch-up");
  ok(cu("due", mkFlow({}), S({ "sensor.miss_slave_last_clean_begin": "unknown" }))[1], "clean record unknown -> starts");
  fl = mkFlow({});
  cu("due", fl, mkGlobal({}));
  ok(fl.get("rr_cu").state === "wait" && none(cu("tick", fl, mkGlobal({}), DAY(19, 31))), "HA states not loaded -> keeps waiting");
  ok(cu("tick", fl, S(), DAY(19, 32))[1], "...then starts once they are");
  ok(none(cu("tick", mkFlow({}), S(), DAY(19, 29))), "a tick before 19:30 with nothing due does nothing");
  ok(none(cu("tick", mkFlow({}), S(), DAY(21, 0))), "a tick from 21:00 with nothing due does nothing");
  fl = mkFlow({});
  r = cu("tick", fl, S(), DAY(19, 42));
  ok(r[0] && r[1] && fl.get("rr_cu").late === true && fl.get("rr_cu").state === "running",
     "19:30 trigger missed (Node-RED down): the first tick in 19:30-21:00 acts as the trigger");
  fl = mkFlow({});
  ok(none(cu("tick", fl, S({ "sensor.miss_slave_battery": "30" }), DAY(19, 42))) && fl.get("rr_cu").state === "wait",
     "missed trigger, battery low -> waits like the 19:30 trigger");
  fl = mkFlow({ rr_cu: { day: "2026-12-18", state: "cancelled" } });
  ok(none(cu("tick", fl, S(), DAY(19, 42))) && fl.get("rr_cu").state === "cancelled", "a cancelled day is not re-armed by the tick");
  ok(none(cu("tick", mkFlow({ rr_cu: { day: "2026-12-17", state: "wait" } }), S(), DAY(8, 0))), "yesterday's wait is not carried over");

  // the started msg passes the office profile check (rr_cancel was reset)
  fl = mkFlow({ rr_cancel: true });
  r = cu("due", fl);
  const prof = mkGlobal(state({ "select.miss_slave_cleaning_mode": "vacuum", "select.miss_slave_mop_mode": "deep_plus",
    "vacuum.miss_slave": { state: "docked", attributes: { fan_speed: "max" } } }));
  ok(run(OFFICE.modeCheck, r[1], fl, prof)[0], "catch-up msg -> max + deep_plus check -> clean segment 8");
  eq(byId[OFFICE.clean].wires, [[OFFICE.arm, OFFICE.evt]], "same clean / arm / evt chain as the daily office stage");
  ok(/"segments": \[8\]/.test(byId[OFFICE.clean].data), "segment 8 only");

  // ---- office done? by area
  const T0 = new Date(2026, 11, 1, 10, 4, 9).getTime();   // office job sent 10:04:09
  const A = (area, changedMs, o) => mkGlobal(state(Object.assign({
    "sensor.miss_slave_battery": "37", "sensor.miss_slave_cleaning_progress": "0", "sensor.miss_slave_status": "charging",
    "sensor.miss_slave_cleaning_area": { state: String(area), last_changed: new Date(changedMs).toISOString() },
  }, o || {})));
  const done = (msg, fl, g, t) => withDate(t, () => run(OFFICE.done, msg, fl, g));
  const m0 = () => ({ rr_wgen: 5, rr_office_t0: T0 });
  // closed-door replay (recorder): 0.0 m² reported 37 s in, home 2.9 min after the start (the old check stamped it)
  fl = mkFlow({ rr_waitgen: 5 });
  r = done(m0(), fl, A("0.0", T0 + 37e3), T0 + 176e3);
  ok(!r[0] && r[1] && r[2] && !r[3], "closed-door replay: 0.0 m² after 2.9 min -> not stamped, run moves on (d_55), notice");
  ok(r[2].notify.urgent === false && r[2].notify.tag === "rr_office_catchup" && /0\.0 m²/.test(r[2].notify.message)
     && /retried at 19:30/.test(r[2].notify.message) && /not cleaned/.test(r[2].notify.title) && /door may have been closed/.test(r[2].notify.message),
     "notice: quiet, not cleaned, the door may have been closed, the 19:30 retry");
  r = done(m0(), mkFlow({ rr_waitgen: 5 }), A("8.5", T0 + 14 * 60e3), T0 + 16 * 60e3);
  ok(r[0] && !r[1] && !r[2], "8.5 m² in 16 min -> stamped, no notice");
  ok(done(m0(), mkFlow({ rr_waitgen: 5 }), A("4.9", T0 + 60e3), T0 + 9 * 60e3)[1], "4.9 m² -> not cleaned");
  ok(done(m0(), mkFlow({ rr_waitgen: 5 }), A("5.0", T0 + 60e3), T0 + 9 * 60e3)[0], "5.0 m² -> cleaned");
  r = done(m0(), mkFlow({ rr_waitgen: 5 }), A("4.0", T0 + 7 * 60e3), T0 + 9 * 60e3);
  ok(r[1] && !r[0] && /4\.0 m² cleaned, needs 5/.test(r[2].notify.message) && !/door/.test(r[2].notify.message),
     "part-clean 4.0 m² (hand stop) -> not cleaned, no door wording");
  ok(done(m0(), mkFlow({ rr_waitgen: 5 }), A("2.1", T0 + 7 * 60e3), T0 + 9 * 60e3)[1], "part-clean 2.1 m² (robot error) -> not cleaned");
  ok(done(m0(), mkFlow({ rr_waitgen: 5 }), A("9.0", T0 - 60e3), T0 + 100e3)[1],
     "area unchanged since before the job (the baths' 9.0) -> not cleaned");
  ok(done(m0(), mkFlow({ rr_waitgen: 5 }), A("unknown", T0), T0 + 9 * 60e3)[0], "area unknown, 9 min -> done (old rule)");
  ok(done(m0(), mkFlow({ rr_waitgen: 5 }), A("unavailable", T0), T0 + 60e3)[1], "area unknown, 1 min -> not cleaned (old rule)");
  ok(done({ rr_wgen: 5 }, mkFlow({ rr_waitgen: 5 }), A("0.0", T0), T0 + 9 * 60e3)[1], "no start time (reconnect / dock watcher), 0.0 m² -> not cleaned");
  ok(done({ rr_wgen: 5 }, mkFlow({ rr_waitgen: 5 }), A("8.6", T0), T0 + 9 * 60e3)[0], "no start time, 8.6 m² -> done");
  ok(done({ rr_wgen: 5, rr_office_t0: T0, rr_resumed: true }, mkFlow({ rr_waitgen: 5 }), A("6.0", T0 - 60e3), T0 + 60e3)[0],
     "resumed after a recharge: no t0, the job's area counts");
  r = done(m0(), mkFlow({ rr_waitgen: 5 }), A("0.0", T0, { "sensor.miss_slave_battery": "15", "sensor.miss_slave_cleaning_progress": "50" }), T0 + 20 * 60e3);
  ok(r[3] && !r[0] && !r[1], "mid-job recharge still goes to the recharge watcher first");
  // retry wording on the daily run
  const msgOf = (fl, g, t) => done(m0(), fl, g, t)[2].notify.message;
  ok(/Schedules are paused, so there is no retry today/.test(msgOf(mkFlow({ rr_waitgen: 5 }), A("0.0", T0 + 37e3, { "input_boolean.rr_schedules_paused": "on" }), T0 + 176e3)),
     "paused -> says no retry today");
  const late = new Date(2026, 11, 1, 19, 40).getTime();
  ok(/once Miss Slave is docked and charged/.test(msgOf(mkFlow({ rr_waitgen: 5, rr_cu: { day: "2026-12-01", state: "wait" } }), A("0.0", late - 60e3), late)),
     "after 19:30 with the catch-up waiting -> says it runs when ready");
  ok(/no retry left today/.test(msgOf(mkFlow({ rr_waitgen: 5, rr_cu: { day: "2026-12-01", state: "skipped" } }), A("0.0", late - 60e3), late)),
     "catch-up used today -> no retry left");
  ok(/cancelled by a hand stop/.test(msgOf(mkFlow({ rr_waitgen: 5, rr_cu: { day: "2026-12-01", state: "cancelled" } }), A("0.0", late - 60e3), late)),
     "catch-up cancelled by a hand stop -> says so");
  // on the catch-up
  const fcu = () => mkFlow({ rr_waitgen: 5, rr_run: { active: true, cancelled: false, phase: "Rachel's office (catch-up)", catchup: true } });
  r = done(m0(), fcu(), A("0.0", T0 + 37e3), T0 + 176e3);
  ok(!r[0] && r[1] && /still not cleaned/.test(r[2].notify.title) && /Skipped today/.test(r[2].notify.message)
     && !/19:30/.test(r[2].notify.message) && r[2].notify.tag === "rr_office_catchup" && r[2].notify.urgent === false,
     "catch-up 0.0 m² -> no stamp, one 'still not cleaned, skipped today' notice");
  // the headline evening: the morning already left 0.0, the catch-up reports 0.0 again (no state change, last_changed before t0)
  r = done(m0(), fcu(), A("0.0", T0 - 9 * 3600e3), T0 + 176e3);
  ok(!r[0] && r[1] && /still not cleaned/.test(r[2].notify.title) && /\(0\.0 m² cleaned/.test(r[2].notify.message),
     "catch-up 0.0 m² unchanged since the morning -> the area is named, not 'no area reported'");
  r = done(m0(), fcu(), A("8.6", T0 + 15 * 60e3), T0 + 17 * 60e3);
  ok(r[0] && !r[1] && r[2] && r[2].notify.message === "clear_notification" && r[2].notify.tag === "rr_office_catchup",
     "catch-up cleaned -> stamped (out0) and the morning notice cleared");
  ok(/"message": \$\$\.notify\.message/.test(byId["s_notify"].data), "s_notify passes the message through (clear_notification)");

  // ---- tracker
  const ft = mkFlow({ rr_run: { active: false, phase: "Complete", cancelled: false, near: "" }, rr_cancel: false });
  let tr = run("f_track", { rr_evt: "catchup" }, ft);
  ok(ft.get("rr_run").active && ft.get("rr_run").catchup && tr[0][0].payload.phase === "Rachel's office (catch-up)" && tr[1].length === 0,
     "catchup: live run, phase, no stamp");
  eq(run("f_track", { rr_evt: "job" }, ft), null, "the robot starting the catch-up job is not 'outside the daily run'");
  tr = run("f_track", { rr_evt: "office" }, ft);
  eq(tr[0][0].payload.phase, "Rachel's office (catch-up)", "office event keeps the catch-up phase");
  ok(run("f_track", { rr_evt: "recharge", rr_rc_stage: "O" }, ft)[0][0].payload.phase.startsWith("Rachel's office (catch-up) — recharging"),
     "recharge phase names the catch-up");
  tr = run("f_track", { rr_evt: "officedone" }, ft);
  ok(tr[1].length === 1 && tr[1][0].payload.stamp === "input_datetime.rr_last_clean_rachels_office", "catch-up officedone stamps the office");
  eq(tr[0][0].payload.phase, "Rachel's office done (catch-up)", "catch-up done phase");
  tr = run("f_track", { rr_evt: "done" }, ft);
  ok(tr[0][0].payload.phase === "Complete" && !ft.get("rr_run").active, "final empty -> Complete, run over");
  run("f_track", { rr_evt: "start" }, ft);
  ok(!ft.get("rr_run").catchup, "the next daily start clears the catch-up flag");
  const fd = mkFlow({ rr_run: { active: true, phase: "Rachel's office (last)", cancelled: false, near: "" } });
  eq(run("f_track", { rr_evt: "office" }, fd)[0][0].payload.phase, "Rachel's office (last)", "daily office phase unchanged");
  eq(run("f_track", { rr_evt: "officedone" }, fd)[0][0].payload.phase, "All rooms done", "daily officedone phase unchanged");

  // ---- hand stop
  const live = { active: true, cancelled: false, phase: "Rachel's office (catch-up)", catchup: true };
  const ctxUser = { user_id: "person-1" };
  const ev = { data: { old_state: { state: "cleaning" }, new_state: { state: "idle", context: ctxUser } } };
  ok(run("f_ev_idle", ev, mkFlow({ rr_run: live, rr_nr_uid: "nr" })), "a person stopping the catch-up is a hand stop");
  fl = mkFlow({ rr_run: Object.assign({}, live), rr_waitgen: 9, rr_cu: { day: "2026-12-18", state: "running" } });
  r = withDate(DAY(19, 40), () => run("f_hstop", { rr_src: "hand" }, fl, mkGlobal(state({ "vacuum.miss_slave": "cleaning", "sensor.miss_slave_status": "segment_cleaning" }))));
  ok(fl.get("rr_cancel") === true && fl.get("rr_waitgen") === 10 && r[0] && r[2] && /evening retry of Rachel's office is cancelled/.test(r[2].notify.message),
     "hand stop of the catch-up: cancel, end the job, dock, catch-up wording");
  ok(fl.get("rr_cu").state === "cancelled" && none(cu("tick", fl, S(), DAY(19, 45))), "a stopped catch-up is cancelled, not retried");
  // owner, 2026-12-18: a hand stop of the MORNING run cancels that day's 19:30 retry
  fl = mkFlow({ rr_run: { active: true, cancelled: false, phase: "Main floor sweep (6 rooms)" }, rr_cu: { day: "2026-12-17", state: "skipped" } });
  r = withDate(DAY(9, 0), () => run("f_hstop", { rr_src: "hand" }, fl, mkGlobal({})));
  ok(/rest of today's run is cancelled/.test(r[2].notify.message) && /19:30 retry of Rachel's office/.test(r[2].notify.message)
     && /Tap Daily clean to restart/.test(r[2].notify.message), "daily hand-stop note names the cancelled 19:30 retry");
  ok(fl.get("rr_cu").day === "2026-12-18" && fl.get("rr_cu").state === "cancelled" && fl.get("rr_cu").by === "hand",
     "morning hand stop -> today's rr_cu cancelled");
  ok(none(cu("due", fl, S(), DAY(19, 30))) && none(cu("tick", fl, S(), DAY(19, 31))), "...so 19:30 does not run the office");
  fl = mkFlow({ rr_run: { active: false, phase: "Complete" } });
  r = withDate(DAY(11, 0), () => run("f_hstop", { rr_src: "button" }, fl, mkGlobal(state({ "vacuum.miss_slave": "docked", "sensor.miss_slave_status": "charging" }))));
  ok(fl.get("rr_cu").state === "cancelled" && fl.get("rr_cu").by === "button" && !r[2], "dashboard cancel button (no run) -> today's retry cancelled, no note");
  fl = mkFlow({ rr_run: { active: false, phase: "Complete" }, rr_cu: { day: "2026-12-18", state: "wait" } });
  r = withDate(DAY(19, 35), () => run("f_hstop", { rr_src: "button" }, fl, mkGlobal(state({ "vacuum.miss_slave": "docked", "sensor.miss_slave_status": "charging" }))));
  ok(fl.get("rr_cu").state === "cancelled" && r[2] && r[2].notify.tag === "rr_office_catchup" && r[2].notify.urgent === false
     && /Office retry at 19:30 cancelled \(hand stop\)/.test(r[2].notify.message),
     "cancel button while the catch-up waits -> dropped for today, one quiet 'retry cancelled' notice");
  ok(none(cu("tick", fl, S(), DAY(19, 45))), "...and the tick does not start it");
  // reviewer round 2: say so when a promised retry will not happen
  const btn = (fl, t) => withDate(t, () => run("f_hstop", { rr_src: "button" }, fl, mkGlobal(state({ "vacuum.miss_slave": "docked", "sensor.miss_slave_status": "charging" }))));
  fl = mkFlow({ rr_run: { active: false, phase: "Complete" }, rr_cu_promise: "2026-12-18" });
  r = btn(fl, DAY(12, 0));
  ok(r[2] && /Office retry at 19:30 cancelled/.test(r[2].notify.message) && fl.get("rr_cu").state === "cancelled",
     "cancel button after a promised retry (no run) -> one quiet notice");
  ok(!btn(fl, DAY(12, 5))[2], "a second press finds nothing pending -> no notice");
  ok(!btn(mkFlow({ rr_run: { active: false }, rr_cu_promise: "2026-12-17" }), DAY(12, 0))[2], "yesterday's promise -> no notice");
  ok(!btn(mkFlow({ rr_run: { active: false }, rr_cu: { day: "2026-12-18", state: "skipped" }, rr_cu_promise: "2026-12-18" }), DAY(21, 5))[2],
     "retry already decided (skipped) -> no notice");
  r = withDate(DAY(9, 0), () => run("f_hstop", { rr_src: "hand" }, mkFlow({ rr_run: { active: true, cancelled: false, phase: "x" }, rr_cu_promise: "2026-12-18" }), mkGlobal({})));
  ok(r[2].notify.tag === "rr_hand_stop", "live run: only the hand-stop note (it names the cancelled retry)");
  // the promise marker
  const fp = mkFlow({ rr_waitgen: 5 });
  done(m0(), fp, A("0.0", T0 + 37e3), T0 + 176e3);
  ok(fp.get("rr_cu_promise") === "2026-12-01", "office not cleaned before 19:30 -> retry promised (marker)");
  const fpp = mkFlow({ rr_waitgen: 5 });
  done(m0(), fpp, A("0.0", T0 + 37e3, { "input_boolean.rr_schedules_paused": "on" }), T0 + 176e3);
  ok(fpp.get("rr_cu_promise") === undefined, "paused -> no retry promised");
  const fpc = mkFlow({ rr_waitgen: 5, rr_cu: { day: "2026-12-01", state: "cancelled" } });
  done(m0(), fpc, A("0.0", late - 60e3), late);
  ok(fpc.get("rr_cu_promise") === undefined, "retry cancelled -> no promise");
  const fpb = mkFlow({ rr_waitgen: 3 });
  withDate(DAY(12, 0), () => run(OFFICE.batTimeout, { rr_wgen: 3 }, fpb, mkGlobal({})));
  ok(fpb.get("rr_cu_promise") === "2026-12-18", "battery skip -> retry promised (marker)");
  // robot ran after 19:30 on a promised day -> one quiet notice
  fl = mkFlow({ rr_cu: { day: "2026-12-18", state: "wait" }, rr_cu_promise: "2026-12-18" });
  r = cu("tick", fl, S({ "sensor.miss_slave_last_clean_begin": new Date(DAY(19, 31)).toISOString() }), DAY(19, 58));
  ok(r[2] && !r[0] && !r[1] && r[2].notify.tag === "rr_office_catchup" && r[2].notify.urgent === false
     && /Office retry skipped today: Miss Slave already ran a job after 19:30/.test(r[2].notify.message) && fl.get("rr_cu").state === "robot ran",
     "robot ran after 19:30, retry promised -> one quiet notice");
  ok(none(cu("tick", fl, S({ "sensor.miss_slave_last_clean_begin": new Date(DAY(19, 31)).toISOString() }), DAY(19, 59))), "...only once");

  // ---- HA reconnect + dock watcher during the catch-up
  const gdock = mkGlobal(state({ "sensor.miss_slave_status": "charging", "vacuum.miss_slave": "docked" }));
  fl = mkFlow({ rr_run: Object.assign({}, live), rr_pending: OFFICE.wait, rr_waitgen: 5 });
  r = run("f_hareconn", { payload: { event: "states_loaded" } }, fl, gdock);
  ok(!r[0] && !r[1] && !r[2] && r[3] && r[3].rr_wgen === 6 && !r[4], "reconnect during the catch-up office wait -> office done?");
  fl = mkFlow({ rr_run: { active: true, cancelled: false, phase: "Rachel's office (catch-up) — recharging, resumes at 80%", catchup: true }, rr_pending: "", rr_waitgen: 5 });
  eq(run("f_hareconn", { payload: { event: "states_loaded" } }, fl, gdock), [null, null, null, null, null], "reconnect while recharging -> nothing");
  const NOWW = DAY(19, 50);
  fl = mkFlow({ rr_run: Object.assign({}, live), rr_pending: OFFICE.wait, rr_waitgen: 7,
    rr_dw: { state: "watch", wid: OFFICE.wait, gen: 7, retAt: NOWW - 7 * 60e3 } });
  r = withDate(NOWW, () => run("f_dw", {}, fl, mkGlobal(state({ "sensor.miss_slave_status": "returning_home", "vacuum.miss_slave": "returning" }))));
  ok(r[4] && r[6] && r[6].rr_phase === "Docking retry — Rachel's office (catch-up)", "dock watcher covers the catch-up office wait, catch-up name");
  const gaway = mkGlobal(state({ "sensor.miss_slave_status": "idle", "vacuum.miss_slave": "idle", "sensor.miss_slave_battery": "30" }));
  fl = mkFlow({ rr_run: Object.assign({}, live), rr_waitgen: 8, rr_dw: { state: "retry", wid: OFFICE.wait, t: NOWW - 6 * 60e3 } });
  r = withDate(NOWW, () => run("f_dw", {}, fl, gaway));
  ok(/could not dock after Rachel's office \(catch-up\)/.test(r[5].notify.message) && /the office catch-up is cancelled/.test(r[5].notify.message)
     && !/today's run/.test(r[5].notify.message), "could-not-dock alert: catch-up wording");
  fl = mkFlow({ rr_run: Object.assign({}, live), rr_waitgen: 8, rr_dw: { state: "hold", wid: OFFICE.wait, t: NOWW - 60e3 } });
  r = withDate(NOWW, () => run("f_dw", {}, fl, gdock));
  ok(r[3] && /the office catch-up carries on/.test(r[5].notify.message), "back on the dock: catch-up wording");
  fl = mkFlow({ rr_run: { active: true, cancelled: false, phase: "Rachel's office (last)" }, rr_waitgen: 8, rr_dw: { state: "hold", wid: OFFICE.wait, t: NOWW - 60e3 } });
  r = withDate(NOWW, () => run("f_dw", {}, fl, gdock));
  ok(/the daily run carries on/.test(r[5].notify.message), "daily dock-watcher wording unchanged");
  r = run(OFFICE.timeout, { rr_wgen: 5 }, mkFlow({ rr_waitgen: 5, rr_run: Object.assign({}, live) }));
  ok(r.rr_stage === "Rachel's office (catch-up)", "office stage cap on the catch-up names the catch-up");

  // ---- stall / restart wording
  r = run("f_stall", { rr_stage: "Rachel's office (last)", rr_mins: 75 }, mkFlow({ rr_run: Object.assign({}, live) }), mkGlobal({}));
  ok(/office catch-up stopped/.test(r[0].notify.title) && /not marked cleaned/.test(r[0].notify.message), "stall on the catch-up: its own wording");
  r = run("f_stall", { rr_stage: "Main floor sweep", rr_mins: 120 }, mkFlow({ rr_run: { active: true } }), mkGlobal({}));
  ok(/daily clean stopped/.test(r[0].notify.title), "daily stall wording unchanged");
  r = run("f_boot", {}, mkFlow({ rr_run: Object.assign({}, live) }), mkGlobal(state({ "sensor.miss_slave_status": "charging", "vacuum.miss_slave": "docked" })));
  ok(r[0].rr_evt === "failed" && /Clean Rachel's Office/.test(r[1].notify.message), "restart during the catch-up: interrupted, office wording");
  r = run("f_boot", {}, mkFlow({ rr_run: Object.assign({}, live) }), mkGlobal(state({ "sensor.miss_slave_status": "segment_cleaning", "vacuum.miss_slave": "cleaning" })));
  ok(/Clean Rachel's Office after it docks/.test(r[1].notify.message) && !/Daily clean/.test(r[1].notify.message), "restart while the catch-up is still cleaning: office wording");
  r = run("f_boot", {}, mkFlow({ rr_run: { active: true, phase: "Main floor sweep (6 rooms)" } }), mkGlobal(state({ "sensor.miss_slave_status": "segment_cleaning", "vacuum.miss_slave": "cleaning" })));
  ok(/Tap Daily clean after it docks/.test(r[1].notify.message), "daily restart wording unchanged");

  // ---- battery-gate skip names the evening retry
  const sk = withDate(new Date(2026, 11, 18, 12, 0).getTime(), () => run(OFFICE.batTimeout, { rr_wgen: 3 }, mkFlow({ rr_waitgen: 3 }), mkGlobal({})));
  ok(/retried at 19:30/.test(sk[2].notify.message) && sk[2].notify.tag === "rr_office_catchup", "battery skip: 19:30 retry named, shared tag");
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
