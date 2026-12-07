"""Headless browser check for house-planner (dev only; not part of the image).

Serve the app locally first, e.g. with the synthetic sample plan:
  mkdir -p /tmp/hp && cp stacks/house-planner/sample/plan.json /tmp/hp/
  HP_DATA_DIR=/tmp/hp HP_STATIC_DIR=stacks/house-planner/static HP_PORT=8091 \
    python3 stacks/house-planner/api/app.py &
Then:
  uv run --with playwright python stacks/house-planner/dev/e2e_check.py http://127.0.0.1:8091 /tmp/hp-shots
(`uv run --with playwright playwright install chromium` once.) Exit 1 on any failed check.
Screenshots go to the out dir; never point it inside the repo when the plan is real.
"""
import json
import sys
import time

from playwright.sync_api import sync_playwright

BASE, OUT = sys.argv[1].rstrip("/"), sys.argv[2]
SIZES = {"laptop": (1440, 900), "phone": (390, 844)}
JACOB = {"Remote-User": "jmack", "Remote-Name": "Jacob"}
RACH = {"Remote-User": "rach", "Remote-Name": "Rachel"}
fails = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


def new_page(browser, size, headers, phone):
    ctx = browser.new_context(viewport={"width": size[0], "height": size[1]}, extra_http_headers=headers,
                              has_touch=phone, is_mobile=phone, device_scale_factor=2 if phone else 1)
    page = ctx.new_page()
    page.on("pageerror", lambda e: fails.append(f"page error: {e}") or print("FAIL page error:", e))
    return ctx, page


def fresh_layout(page, name):
    page.goto(BASE + "/")
    page.wait_for_selector("body.ready", timeout=15000)
    lid = page.evaluate("""async n => { const r = await fetch('/api/layouts', {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({name: n, items: []})});
        const j = await r.json(); localStorage.setItem('hp.layout', j.id); return j.id; }""", name)
    page.reload()
    page.wait_for_selector("body.ready", timeout=15000)
    return lid


def wait_state(page, text, timeout=6000):
    page.wait_for_function("t => document.getElementById('save-state').textContent === t", arg=text,
                           timeout=timeout)


def history(page):
    return page.evaluate("async () => (await (await fetch(`/api/layouts/${hpApp.layout.id}/history`)).json()).history")


def canvas_colours(page):
    return page.evaluate("""() => { const c = document.querySelector('#gl-wrap canvas');
      const t = document.createElement('canvas'); t.width = 64; t.height = 64;
      const x = t.getContext('2d'); x.drawImage(c, 0, 0, 64, 64);
      const d = x.getImageData(0, 0, 64, 64).data; const s = new Set();
      for (let i = 0; i < d.length; i += 4) s.add((d[i] >> 4) + ',' + (d[i+1] >> 4) + ',' + (d[i+2] >> 4));
      return s.size; }""")


def add(page, phone, key):
    if phone:
        page.click("#add-btn")
    page.click(f'.pal[data-key="{key}"]')


def run(browser, label, size):
    phone = label == "phone"
    ctx, page = new_page(browser, size, JACOB, phone)
    lid = fresh_layout(page, f"e2e {label} {int(time.time())}")
    for key in ("sofa", "coffee-table", "bed-queen"):
        add(page, phone, key)
        if phone:
            page.click("#edit .sheet-close")
    n = page.evaluate("hpApp.items().length")
    check(n == 3, f"[{label}] added 3 items (got {n})")
    # move the bed (added last, drawn on top): drag its body in the SVG
    uid = page.evaluate("hpApp.items()[2].uid")
    before = page.evaluate("[hpApp.items()[2].x, hpApp.items()[2].y]")
    box = page.locator(f'[data-uid="{uid}"] .body').first.bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    if phone:
        # touch drag via pointer events (playwright has no touch-move primitive)
        page.evaluate("""([u, x, y]) => { const el = document.querySelector(`[data-uid="${u}"] .body`);
          const svg = document.getElementById('plan');
          const ev = (t, cx, cy, tgt) => tgt.dispatchEvent(new PointerEvent(t, {bubbles: true, pointerId: 7,
            pointerType: 'touch', clientX: cx, clientY: cy, isPrimary: true}));
          ev('pointerdown', x, y, el);
          for (let i = 1; i <= 5; i++) ev('pointermove', x - 8 * i, y - 6 * i, svg);
          ev('pointerup', x - 40, y - 30, svg); }""", [uid, cx, cy])
    else:
        page.mouse.move(cx, cy)
        page.mouse.down()
        page.mouse.move(cx - 60, cy - 40, steps=8)
        page.mouse.up()
    after = page.evaluate("[hpApp.items()[2].x, hpApp.items()[2].y]")
    check(after != before, f"[{label}] dragged item moved {before} -> {after}")
    page.evaluate(f"hpApp.select('{uid}')")
    if phone:
        page.click("#rot-r")
    else:
        page.keyboard.press("r")
    rot = page.evaluate("hpApp.items()[2].rot_deg")
    check(rot == 345, f"[{label}] rotate 15 deg (rot_deg={rot})")
    check(page.locator("#edit").is_visible(), f"[{label}] edit panel visible for selection")
    page.screenshot(path=f"{OUT}/{label}-2d-selected.png")
    page.click("#save-btn")
    wait_state(page, "Saved (restore point)")
    page.reload()
    page.wait_for_selector("body.ready", timeout=15000)
    got = page.evaluate("hpApp.items().map(i => [i.catalog_key, i.x, i.y, i.rot_deg])")
    check(len(got) == 3 and got[2][1:3] == after and got[2][3] == 345,
          f"[{label}] reload finds the 3 items with the move + rotation")
    page.screenshot(path=f"{OUT}/{label}-2d.png")
    # restore point: the autosave gets there first, then Save still keeps a checkpoint
    add(page, phone, "side-table")
    wait_state(page, "Saved")
    h = history(page)
    v = page.evaluate("hpApp.layout.version")
    check(h[0]["kind"] == "auto", f"[{label}] autosave wrote an auto revision ({h[0]['kind']})")
    page.click("#save-btn")
    wait_state(page, "Saved (restore point)")
    h2 = history(page)
    check(h2[0]["kind"] == "save" and h2[0]["rev"] == h[0]["rev"] and len(h2) == len(h)
          and page.evaluate("hpApp.layout.version") == v,
          f"[{label}] Save on a clean layout promotes the autosave to a restore point (rev {h2[0]['rev']})")
    page.click("#rot-r")
    wait_state(page, "Saved")
    h3 = history(page)
    check([r["kind"] for r in h3[:2]] == ["auto", "save"] and h3[1]["rev"] == h2[0]["rev"],
          f"[{label}] the next autosave starts a new revision above the restore point")
    if phone:
        page.click("#edit .sheet-close")
    # 3D dollhouse
    page.click('.tabs button[data-tab="3d"]')
    page.wait_for_function("hpApp.v3d && hpApp.v3d.visible", timeout=15000)
    page.wait_for_timeout(1200)
    blank = canvas_colours(page)
    check(blank > 8, f"[{label}] 3D canvas renders ({blank} colour buckets)")
    page.screenshot(path=f"{OUT}/{label}-3d-dollhouse.png")
    # context lost (GPU reset): help panel, then "Try again" builds a fresh view
    page.evaluate("hpApp.v3d.renderer.getContext().getExtension('WEBGL_lose_context').loseContext()")
    page.wait_for_selector("#gl-wrap .gl-help", timeout=5000)
    check(page.evaluate("hpApp.v3d === null") and page.is_hidden("#orbit-btn"),
          f"[{label}] context loss shows the help panel and drops the view")
    page.click("#gl-retry")
    page.wait_for_function("hpApp.v3d && hpApp.v3d.visible", timeout=15000)
    page.wait_for_timeout(1000)
    n = page.locator("#gl-wrap canvas").count()
    blank = canvas_colours(page)
    check(n == 1 and blank > 8, f"[{label}] Try again re-creates the renderer ({n} canvas, {blank} colour buckets)")
    page.check("#cut-chk")
    page.wait_for_timeout(500)
    page.screenshot(path=f"{OUT}/{label}-3d-cut.png")
    # walk mode
    page.click("#walk-btn")
    page.wait_for_timeout(400)
    p0 = page.evaluate("hpApp.v3d.walk.pos.slice()")
    if phone:
        page.evaluate("""() => { const c = document.querySelector('#gl-wrap canvas'); const r = c.getBoundingClientRect();
          const ev = (t, x, y) => c.dispatchEvent(new PointerEvent(t, {bubbles: true, pointerId: 9, pointerType: 'touch', clientX: x, clientY: y}));
          const x = r.left + r.width * 0.25, y = r.top + r.height * 0.7; ev('pointerdown', x, y); ev('pointermove', x, y - 45);
          window.__joyEnd = () => ev('pointerup', x, y - 45); }""")
        page.wait_for_timeout(1500)
        page.evaluate("window.__joyEnd()")
    else:
        page.keyboard.down("w")
        page.wait_for_timeout(1500)
        page.keyboard.up("w")
    p1 = page.evaluate("hpApp.v3d.walk.pos.slice()")
    check(p1 != p0, f"[{label}] walk moves {p0} -> {p1}")
    page.screenshot(path=f"{OUT}/{label}-3d-walk.png")
    # walls block: keep walking forward for a long time; we must stay inside the walls' extent
    if not phone:
        page.keyboard.down("Shift")
        page.keyboard.down("w")
        page.wait_for_timeout(5000)
        page.keyboard.up("w")
        page.keyboard.up("Shift")
        p2 = page.evaluate("hpApp.v3d.walk.pos.slice()")
        bb = page.evaluate("""() => { const lv = hpApp.view().levels, w = hpApp.plan.walls.filter(w => lv.includes(w.level));
          const xs = w.flatMap(w => [w.p0[0], w.p1[0]]), ys = w.flatMap(w => [w.p0[1], w.p1[1]]);
          return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]; }""")
        inside = bb[0] < p2[0] < bb[2] and bb[1] < p2[1] < bb[3]
        check(inside, f"[{label}] walls stop a 5 s run: ended at {p2[0]:.0f},{p2[1]:.0f} inside the walls' box {bb}")
        page.screenshot(path=f"{OUT}/{label}-3d-walk-wall.png")
    ctx.close()
    return lid


def save_errors(browser):
    """Client clamps to the api's limits; a 4xx stops autosave with the reason; 404 offers a copy."""
    ctx, a = new_page(browser, SIZES["laptop"], JACOB, False)
    fresh_layout(a, f"e2e errors {int(time.time())}")
    a.click('.pal[data-key="sofa"]')
    a.fill('#edit-form input[name="w"]', "5000")
    a.press('#edit-form input[name="w"]', "Tab")
    w = a.evaluate("hpApp.items()[0].w")
    check(w == 2000, f"width 5000 is clamped to the api's max (w={w})")
    a.click("#save-btn")
    wait_state(a, "Saved (restore point)")
    # 4xx (not 409/404): banner with the server's message, no retry loop
    puts = []
    a.route("**/api/layouts/*", lambda route: (puts.append(1), route.fulfill(
        status=400, content_type="application/json", body='{"error": "w out of range"}'))
        if route.request.method == "PUT" else route.continue_())
    a.click('.pal[data-key="armchair"]')
    a.wait_for_selector("#banner:not([hidden])", timeout=6000)
    text = a.inner_text("#banner")
    a.wait_for_timeout(11000)   # longer than the 10 s network-error retry
    check("w out of range" in text and len(puts) == 1,
          f"4xx shows the server message and does not retry ({len(puts)} PUT): {text[:60]!r}")
    a.screenshot(path=f"{OUT}/save-error-banner.png")
    a.unroute("**/api/layouts/*")
    # the next edit saves again and clears the banner
    a.click('.pal[data-key="side-table"]')
    a.wait_for_function("document.getElementById('save-state').textContent === 'Saved'", timeout=6000)
    check(a.is_hidden("#banner"), "next successful save clears the error banner")
    # 404: the layout was deleted by the other person
    lid = a.evaluate("hpApp.layout.id")
    a.evaluate("lid => fetch('/api/layouts/' + lid, {method: 'DELETE'})", lid)
    a.click('.pal[data-key="desk"]')
    a.wait_for_selector("#banner:not([hidden])", timeout=6000)
    text = a.inner_text("#banner")
    check("was deleted" in text, f"404 shows the deleted banner: {text[:60]!r}")
    a.click("text=Save mine as a copy")
    a.wait_for_function("hpApp.layout.name.endsWith('(my copy)')", timeout=5000)
    check(a.evaluate("hpApp.items().length") == 4 and a.evaluate("hpApp.layout.id") != lid,
          "save as copy after a delete keeps my 4 items")
    ctx.close()


def conflict(browser, lid):
    """Two people edit the same layout: the stale save gets the 409 banner, autosave stops."""
    ca, a = new_page(browser, SIZES["laptop"], JACOB, False)
    cb, b = new_page(browser, SIZES["laptop"], RACH, False)
    for p in (a, b):
        p.goto(BASE + "/")
        p.evaluate(f"localStorage.setItem('hp.layout', '{lid}')")
        p.reload()
        p.wait_for_selector("body.ready", timeout=15000)
    n0 = a.evaluate("hpApp.items().length")
    b.click('.pal[data-key="armchair"]')
    b.click("#save-btn")
    wait_state(b, "Saved (restore point)")
    a.click('.pal[data-key="dining-chair"]')
    a.click("#save-btn")
    a.wait_for_selector("#banner:not([hidden])", timeout=5000)
    text = a.inner_text("#banner")
    check("Rachel saved a newer version" in text, f"409 banner names the other person: {text[:70]!r}")
    v = a.evaluate("hpApp.layout.version")
    a.click('.pal[data-key="side-table"]')
    a.wait_for_timeout(2600)
    check(a.evaluate("hpApp.layout.version") == v and a.inner_text("#save-state") == "Not saved",
          "autosave stops after a 409")
    a.screenshot(path=f"{OUT}/conflict-banner.png")
    a.click("text=Save mine as a copy")
    a.wait_for_function("hpApp.layout.name.endsWith('(my copy)')", timeout=5000)
    check(a.evaluate("hpApp.items().length") == n0 + 2, "save as copy keeps my items")
    ca.close(); cb.close()


NO_WEBGL = """(() => { const orig = HTMLCanvasElement.prototype.getContext;
  HTMLCanvasElement.prototype.getContext = function (type, ...rest) {
    return /webgl/i.test(String(type)) ? null : orig.call(this, type, ...rest); }; })();"""


def no_webgl(browser, label, size):
    """A browser without WebGL: 3D shows the help panel, everything else keeps working."""
    phone = label == "phone"
    ctx, page = new_page(browser, size, JACOB, phone)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    ctx.add_init_script(NO_WEBGL)
    fresh_layout(page, f"e2e no-webgl {label} {int(time.time())}")
    tab = page.locator('.tabs button[data-tab="3d"]')
    check("WebGL" in (tab.get_attribute("title") or "") and tab.is_visible(),
          f"[{label} no-webgl] 3D tab stays, tooltip says why: {tab.get_attribute('title')!r}")
    tab.click()
    page.wait_for_selector("#gl-wrap .gl-help", timeout=5000)
    text = page.inner_text("#gl-wrap .gl-help")
    href = page.get_attribute("#gl-wrap .gl-help a[href]", "href")
    check("WebGL 2" in text and "Try again" in text and href == "https://get.webgl.org/webgl2/",
          f"[{label} no-webgl] help panel shows")
    check(page.is_hidden("#orbit-btn"), f"[{label} no-webgl] 3D toolbar hidden")
    page.screenshot(path=f"{OUT}/{label}-no-webgl.png")
    page.click("#gl-retry")
    page.wait_for_timeout(300)
    check(page.is_visible("#gl-wrap .gl-help"), f"[{label} no-webgl] Try again keeps the panel")
    page.click('.tabs button[data-tab="plan"]')
    add(page, phone, "sofa")
    if phone:
        page.click("#edit .sheet-close")
    wait_state(page, "Saved")
    page.click("#save-btn")
    wait_state(page, "Saved (restore point)")
    check(history(page)[0]["kind"] == "save", f"[{label} no-webgl] 2D edit + Save work")
    page.click('.tabs button[data-tab="shop"]')
    check("Sofa" in page.inner_text("#shop-table"), f"[{label} no-webgl] Shopping lists the item")
    page.click('.tabs button[data-tab="3d"]')
    page.wait_for_selector("#gl-wrap .gl-help", timeout=5000)
    page.reload()
    page.wait_for_selector("body.ready", timeout=15000)
    check(page.evaluate("hpApp.items().length") == 1, f"[{label} no-webgl] reload keeps the item")
    check(not errors, f"[{label} no-webgl] no uncaught errors {errors}")
    ctx.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch(args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
    lid = None
    for label, size in SIZES.items():
        lid = run(browser, label, size)
        no_webgl(browser, label, size)
    conflict(browser, lid)
    save_errors(browser)
    browser.close()

print(json.dumps({"failures": fails}, indent=1))
sys.exit(1 if fails else 0)
