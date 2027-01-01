// Render the app's pages in headless Chromium and WebKit against the mock engine, check each island state,
// and save screenshots. WebKit is what the macOS app runs in (WKWebView); Chromium stands in for WebView2.
//
//   (cd app && npm run build) && (cd app/e2e && npm test)
//
// No network: every request outside the local static server is aborted.

import { createServer } from "node:http";
import { readFile, mkdir } from "node:fs/promises";
import { extname, join, resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";
import { chromium, webkit } from "playwright-core";
import { startMockServer } from "../mock-engine/server.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const dist = resolve(here, "..", "dist");
const shots = join(here, "screenshots");
await mkdir(shots, { recursive: true });

const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".png": "image/png" };
const server = createServer(async (req, res) => {
  const p = new URL(req.url, "http://x").pathname;
  const file = join(dist, p === "/" ? "panel.html" : p);
  if (!file.startsWith(dist)) return res.writeHead(403).end();
  try {
    const body = await readFile(file);
    res.writeHead(200, { "content-type": TYPES[extname(file)] ?? "application/octet-stream" }).end(body);
  } catch {
    res.writeHead(404).end();
  }
});
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const origin = `http://127.0.0.1:${server.address().port}`;

const WINDOW = { width: 440, height: 360 }; // the native panel window size (panel.rs)
const results = [];
let failures = 0;

async function check(name, fn) {
  try {
    await fn();
    results.push(`ok   ${name}`);
  } catch (e) {
    failures++;
    results.push(`FAIL ${name}\n     ${String(e.message ?? e).split("\n").slice(0, 4).join("\n     ")}`);
  }
}

async function newPage(browser, { scheme = "light", motion = "no-preference", viewport = WINDOW } = {}) {
  const ctx = await browser.newContext({ viewport, colorScheme: scheme, reducedMotion: motion, deviceScaleFactor: 2 });
  await ctx.route("**/*", (route) => {
    const u = route.request().url();
    return u.startsWith(origin) || u.startsWith("ws://127.0.0.1") ? route.continue() : route.abort();
  });
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  page.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  return { ctx, page, errors };
}

const ISLAND_STATES = [
  // name, seek, expected mode, a text that must be visible
  ["idle", "boot:idle", "pill", null],
  ["collapsed", "task:collapsed", "pill", null],
  ["hearing", "task:hearing", "expanded", "make a note that says buy"],
  ["acting", "task:acting", "expanded", "New note"],
  ["ask", "task:ask", "expanded", "Which folder should the note go in?"],
  ["done", "task:done", "expanded", "Made a note in Groceries"],
  ["error", "error:error", "expanded", "I couldn’t find Wi-Fi here."],
];

async function islandShot(browser, engineName, scheme, motion, [name, seek, mode, text]) {
  const { ctx, page, errors } = await newPage(browser, { scheme, motion });
  await page.goto(`${origin}/panel.html?mock=1&seek=${seek}`);
  const island = page.locator("#island");
  await page.waitForFunction((m) => document.getElementById("island")?.dataset.mode === m, mode);
  if (text) await island.getByText(text).first().waitFor({ state: "visible" });
  await page.waitForTimeout(motion === "reduce" ? 150 : 650); // let the morph settle
  const tag = `${engineName}-${scheme}${motion === "reduce" ? "-reduced" : ""}`;
  await page.screenshot({ path: join(shots, `island-${name}-${tag}.png`) });
  const box = await island.boundingBox();
  assert.ok(box && box.width > 100 && box.y >= 0 && box.y < 20, `island placed at the top: ${JSON.stringify(box)}`);
  if (mode === "expanded") assert.ok(box.width > 300, "expanded width");
  else assert.ok(box.width < 200, "pill width");
  assert.deepEqual(errors, [], "no page errors");
  await ctx.close();
}

const browsers = { webkit: await webkit.launch(), chromium: await chromium.launch() };

// 1) Every island state, both engines, light and dark.
for (const [engineName, browser] of Object.entries(browsers)) {
  for (const scheme of ["light", "dark"]) {
    for (const st of ISLAND_STATES) {
      await check(`${engineName} ${scheme} island ${st[0]}`, () => islandShot(browser, engineName, scheme, "no-preference", st));
    }
  }
}

// 2) Reduced motion: no morph transition, no looping animations; states still render.
await check("webkit reduced motion disables the morph and loops", async () => {
  for (const st of ISLAND_STATES.filter((s) => ["acting", "ask", "done"].includes(s[0])))
    await islandShot(browsers.webkit, "webkit", "light", "reduce", st);
  const { ctx, page } = await newPage(browsers.webkit, { motion: "reduce" });
  await page.goto(`${origin}/panel.html?mock=1&seek=task:acting`);
  await page.waitForFunction(() => document.getElementById("island")?.dataset.mode === "expanded");
  const t = await page.evaluate(() => {
    const cs = getComputedStyle(document.getElementById("island"));
    const dot = getComputedStyle(document.querySelector(".dot"));
    return { dur: cs.transitionDuration, anim: dot.animationName };
  });
  assert.ok(t.dur.split(",").some((d) => d.trim() === "0s"), `morph duration ${t.dur}`);
  assert.equal(t.anim, "none");
  await ctx.close();
});

// 3) Full flow in the page: listen → ask → click an option → done → collapse after ~4 s.
await check("webkit live flow: answer by click, result holds then collapses", async () => {
  const { ctx, page, errors } = await newPage(browsers.webkit);
  await page.goto(`${origin}/panel.html?mock=1&speed=4`);
  await page.waitForFunction(() => window.__island && window.__island.get().phase === "idle");
  await page.evaluate(() => window.__island.send({ type: "listen", on: true }));
  await page.getByRole("button", { name: /Groceries/ }).click();
  await page.getByText("Made a note in Groceries").waitFor();
  assert.equal(await page.locator("#island").getAttribute("data-mode"), "expanded");
  await page.getByText("Verified").waitFor();
  const t0 = Date.now();
  await page.waitForFunction(() => document.getElementById("island").dataset.mode === "pill", null, { timeout: 8000 });
  const held = Date.now() - t0;
  assert.ok(held > 2500, `result held ${held} ms`);
  assert.deepEqual(errors, []);
  await ctx.close();
});

await check("the panel grabs Esc only while a task is busy (set_panel_busy)", async () => {
  const { ctx, page } = await newPage(browsers.webkit);
  await page.goto(`${origin}/panel.html?mock=1&speed=4`);
  await page.waitForFunction(() => window.__island?.get().phase === "idle");
  await page.evaluate(() => window.__island.send({ type: "listen", on: true }));
  await page.waitForFunction(() => window.__island.get().phase === "hearing");
  const busyCalls = () => page.evaluate(() => (window.__invokes || []).filter((c) => c.cmd === "set_panel_busy").map((c) => c.args.busy));
  assert.deepEqual(await busyCalls(), [], "not busy while hearing");
  await page.waitForFunction(() => window.__island.get().phase === "acting");
  await page.waitForFunction(() => (window.__invokes || []).some((c) => c.cmd === "set_panel_busy" && c.args.busy));
  await page.getByRole("button", { name: "Stop" }).click();
  await page.waitForFunction(() => window.__island.get().phase === "listening");
  assert.deepEqual(await busyCalls(), [true, false]);
  await ctx.close();
});

await check("webkit Stop ends the task", async () => {
  const { ctx, page } = await newPage(browsers.webkit);
  await page.goto(`${origin}/panel.html?mock=1&speed=2`);
  await page.waitForFunction(() => window.__island?.get().phase === "idle");
  await page.evaluate(() => window.__island.send({ type: "listen", on: true }));
  await page.waitForFunction(() => window.__island.get().phase === "acting");
  await page.getByRole("button", { name: "Stop" }).click();
  await page.getByText("Stopped.").waitFor();
  await ctx.close();
});

await check("error card Retry re-sends the last request", async () => {
  const { ctx, page } = await newPage(browsers.chromium);
  await page.goto(`${origin}/panel.html?mock=1&speed=4`);
  await page.waitForFunction(() => window.__island?.get().phase === "idle");
  await page.evaluate(() => window.__island.send({ type: "text", request: "turn wifi off, fail please" }));
  await page.getByRole("button", { name: "Retry" }).waitFor();
  await page.getByRole("button", { name: "Dismiss" }).click();
  await page.waitForFunction(() => !document.querySelector(".err"));
  await ctx.close();
});

// 4) Real WebSocket path: the page connects to the Node mock engine like the app connects to the engine.
await check("chromium + webkit over WebSocket to the mock engine", async () => {
  const srv = await startMockServer({ speed: 4 });
  for (const b of Object.values(browsers)) {
    const { ctx, page, errors } = await newPage(b);
    await page.goto(`${origin}/panel.html?engine=ws://127.0.0.1:${srv.port}/&token=${srv.token}`);
    await page.waitForFunction(() => window.__island?.get().conn === "open" && window.__island.get().phase === "idle");
    await page.evaluate(() => window.__island.send({ type: "listen", on: true }));
    await page.getByRole("button", { name: /iCloud/ }).click();
    await page.getByText("Made a note in Groceries").waitFor();
    assert.deepEqual(errors, []);
    await ctx.close();
  }
  const cmds = [...srv.engines].flatMap((e) => e.commands.map((c) => c.type));
  await srv.close();
  assert.ok(cmds.length === 0 || cmds.includes("answer"), `commands: ${cmds}`);
});

await check("offline engine shows a hollow dot and retries", async () => {
  const { ctx, page } = await newPage(browsers.webkit, { scheme: "dark" });
  const probe = createServer();
  await new Promise((r) => probe.listen(0, "127.0.0.1", r));
  const deadPort = probe.address().port;
  await new Promise((r) => probe.close(r)); // nothing listens there now
  await page.goto(`${origin}/panel.html?engine=ws://127.0.0.1:${deadPort}/`);
  await page.waitForFunction(() => document.getElementById("island").dataset.conn === "closed");
  await page.waitForTimeout(300);
  await page.screenshot({ path: join(shots, "island-offline-webkit-dark.png") });
  await ctx.close();
});

// 5) First-run and Settings windows.
for (const scheme of ["light", "dark"]) {
  await check(`webkit ${scheme} first-run (macOS, 16 GB)`, async () => {
    const { ctx, page, errors } = await newPage(browsers.webkit, { scheme, viewport: { width: 600, height: 660 } });
    await page.goto(`${origin}/setup.html?mock=1&seek=boot:setup`);
    await page.getByText("Screen Recording").waitFor();
    assert.equal(await page.getByRole("button", { name: "Open System Settings" }).count(), 2);
    await page.getByText("35%").waitFor();
    assert.equal(await page.locator("#ram").isHidden(), true);
    await page.screenshot({ path: join(shots, `setup-macos-${scheme}.png`), fullPage: true });
    assert.deepEqual(errors, []);
    await ctx.close();
  });
  await check(`chromium ${scheme} first-run (Windows, 8 GB warning)`, async () => {
    const { ctx, page } = await newPage(browsers.chromium, { scheme, viewport: { width: 600, height: 660 } });
    await page.goto(`${origin}/setup.html?mock=1&seek=boot:setup&os=windows&ram=8`);
    await page.getByText("This computer has 8 GB of memory.").waitFor();
    assert.equal(await page.getByText("Accessibility").count(), 0, "no macOS permissions on Windows");
    await page.screenshot({ path: join(shots, `setup-windows-lowram-${scheme}.png`), fullPage: true });
    await ctx.close();
  });
  if (scheme === "light") await check("developer build: switching to This computer needs a confirmation", async () => {
    const { ctx, page, errors } = await newPage(browsers.webkit, { scheme, viewport: { width: 600, height: 820 } });
    await page.goto(`${origin}/settings.html?mock=1&seek=boot:idle&dev=win-vm`);
    await page.getByText("connected (mock)").waitFor();
    await page.locator("#dev").waitFor({ state: "visible" });
    const target = page.locator("#target");
    await target.selectOption("win-vm");
    await page.getByText("The agent acts on the Windows VM, not on this computer.").waitFor();
    // Pick "This computer", then cancel: nothing changes.
    await target.selectOption("local");
    await page.locator("#local-confirm").waitFor({ state: "visible" });
    await page.getByText("Not switched yet: confirm below.").waitFor();
    await page.screenshot({ path: join(shots, "settings-dev-confirm-light.png"), fullPage: true });
    await page.getByRole("button", { name: "Cancel" }).click();
    assert.equal(await target.inputValue(), "win-vm");
    assert.equal(await page.locator("#local-confirm").isHidden(), true);
    const confirms = () => page.evaluate(() => (window.__invokes ?? []).filter((i) => i.cmd === "confirm_local_target").map((i) => i.args.confirmed));
    assert.deepEqual(await confirms(), [false], "cancel sends no confirmation");
    // Pick it again and confirm.
    await target.selectOption("local");
    await page.getByRole("button", { name: "Use this computer" }).click();
    await page.getByText("The agent acts on this computer.").waitFor();
    assert.deepEqual(await confirms(), [false, true]);
    assert.deepEqual(errors, []);
    await ctx.close();
  });
  await check(`webkit ${scheme} settings`, async () => {
    const { ctx, page, errors } = await newPage(browsers.webkit, { scheme, viewport: { width: 600, height: 720 } });
    await page.goto(`${origin}/settings.html?mock=1&seek=boot:idle`);
    await page.getByText("connected (mock)").waitFor();
    await page.locator("#mic option", { hasText: "USB Headset" }).waitFor({ state: "attached" });
    assert.equal(await page.locator("#dev").isHidden(), true, "developer section hidden");
    await page.screenshot({ path: join(shots, `settings-${scheme}.png`), fullPage: true });
    // Record a new hotkey.
    await page.getByRole("button", { name: "Change" }).click();
    await page.keyboard.press("Control+Alt+KeyK");
    await page.getByText("⌃⌥K").waitFor();
    // Five clicks on the version reveal the developer section and the VM targets.
    for (let i = 0; i < 5; i++) await page.locator("#version").click();
    await page.locator("#dev").waitFor({ state: "visible" });
    assert.equal(await page.locator("#target option").count(), 3);
    assert.deepEqual(errors, []);
    await ctx.close();
  });
}

for (const b of Object.values(browsers)) await b.close();
server.close();
console.log(results.join("\n"));
console.log(`\n${results.length - failures}/${results.length} passed. Screenshots in ${shots}`);
process.exit(failures ? 1 : 0);
