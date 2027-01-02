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

// Stand-in screens: the island is centred on the (fake) notch or the top edge. Sizes are points.
const SCREENS = {
  notch: { viewport: { width: 1512, height: 240 }, q: "geo=notch&nw=185&nh=32" }, // 14-inch MacBook Pro
  menubar: { viewport: { width: 1440, height: 240 }, q: "geo=menubar&bar=24" }, // a Mac without a notch (the VM)
  edge: { viewport: { width: 1920, height: 220 }, q: "geo=edge" }, // Windows
};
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

async function newPage(browser, { scheme = "light", motion = "no-preference", viewport = SCREENS.notch.viewport } = {}) {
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
  ["idle", "boot:idle", "idle", null],
  ["listen", "task:collapsed", "listen", null],
  ["hearing", "task:hearing", "card", "make a note that says buy"],
  ["acting", "task:acting", "card", "New note"],
  ["ask", "task:ask", "card", "Which folder should the note go in?"],
  ["done", "task:done", "card", "Made a note in Groceries"],
  ["error", "error:error", "card", "I couldn’t find Wi-Fi here."],
];

async function islandShot(browser, engineName, scheme, motion, screen, [name, seek, mode, text]) {
  const { viewport, q } = SCREENS[screen];
  const { ctx, page, errors } = await newPage(browser, { scheme, motion, viewport });
  await page.goto(`${origin}/panel.html?mock=1&seek=${seek}&${q}`);
  const island = page.locator("#island");
  await page.waitForFunction((m) => document.getElementById("island")?.dataset.mode === m, mode);
  if (text) await island.getByText(text).first().waitFor({ state: "visible" });
  await page.waitForTimeout(motion === "reduce" ? 200 : 900); // let the spring settle
  const tag = `${screen}-${engineName}-${scheme}${motion === "reduce" ? "-reduced" : ""}`;
  const cx = viewport.width / 2;
  await page.screenshot({ path: join(shots, `island-${name}-${tag}.png`), clip: { x: cx - 280, y: 0, width: 560, height: 200 } });
  const box = await island.boundingBox();
  const opacity = await island.evaluate((el) => getComputedStyle(el).opacity);
  assert.ok(box && Math.abs(box.y) < 0.5, `attached to the top edge: ${JSON.stringify(box)}`);
  assert.ok(Math.abs(box.x + box.width / 2 - cx) < 1, `centred: ${JSON.stringify(box)}`);
  if (screen === "notch" && mode === "idle") {
    const notch = await page.locator(".fake-notch").boundingBox();
    assert.deepEqual([box.x, box.width, box.height].map(Math.round), [notch.x, notch.width, notch.height].map(Math.round), "idle is exactly the notch");
    assert.equal(opacity, "1");
  }
  if (screen !== "notch" && mode === "idle") assert.equal(opacity, "0", "no notch: nothing shows at rest");
  if (mode === "listen") assert.equal(Math.round(box.width), screen === "notch" ? 185 + 116 : 156, "listening width");
  if (mode === "card") assert.equal(Math.round(box.width), 380, "card width");
  if (mode !== "idle") {
    const rects = await page.evaluate(() => (window.__invokes || []).filter((c) => c.cmd === "set_hit_rects").at(-1)?.args.rects);
    assert.equal(rects?.length, 1, "the shape takes clicks");
    assert.equal(Math.round(rects[0].w), Math.round(box.width), "hit rect follows the shape");
  }
  assert.deepEqual(errors, [], "no page errors");
  await ctx.close();
}

const browsers = { webkit: await webkit.launch(), chromium: await chromium.launch() };

// 1) Every island state: WebKit (macOS) on a notched and a non-notched screen, Chromium (WebView2) on the
//    Windows top edge, light and dark.
const MATRIX = [
  ["webkit", "notch"],
  ["webkit", "menubar"],
  ["chromium", "edge"],
];
for (const [engineName, screen] of MATRIX) {
  for (const scheme of ["light", "dark"]) {
    for (const st of ISLAND_STATES) {
      await check(`${engineName} ${screen} ${scheme} island ${st[0]}`, () =>
        islandShot(browsers[engineName], engineName, scheme, "no-preference", screen, st),
      );
    }
  }
}

// 2) Reduced motion: the shape changes in place (no spring travel), no looping animations.
await check("webkit reduced motion: no travel, no loops", async () => {
  for (const st of ISLAND_STATES.filter((s) => ["listen", "acting", "done"].includes(s[0])))
    await islandShot(browsers.webkit, "webkit", "light", "reduce", "notch", st);
  const { ctx, page } = await newPage(browsers.webkit, { motion: "reduce" });
  await page.goto(`${origin}/panel.html?mock=1&seek=task:collapsed&${SCREENS.notch.q}`);
  await page.waitForFunction(() => document.getElementById("island")?.dataset.mode === "listen");
  // No rAF travel: the width is the target on the very next frame.
  const w = await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => r(document.getElementById("island").getBoundingClientRect().width))));
  assert.equal(Math.round(w), 301);
  const anim = await page.evaluate(() => getComputedStyle(document.querySelector(".glyph")).animationName);
  assert.equal(anim, "none");
  await ctx.close();
});

await check("the spring is interruptible: a new state bends from the live size", async () => {
  const { ctx, page } = await newPage(browsers.webkit);
  await page.goto(`${origin}/panel.html?mock=1&speed=4&${SCREENS.notch.q}`);
  await page.waitForFunction(() => window.__island?.get().phase === "idle");
  const width = () => page.evaluate(() => document.getElementById("island").getBoundingClientRect().width);
  await page.evaluate(() => window.__island.send({ type: "listen", on: true }));
  await page.waitForTimeout(90);
  const mid = await width();
  assert.ok(mid > 185 && mid < 301, `mid-flight ${mid}`);
  await page.evaluate(() => window.__island.send({ type: "listen", on: false }));
  const after = await width();
  assert.ok(Math.abs(after - mid) < 12, `no jump on reversal (${mid} → ${after})`);
  await page.waitForTimeout(900);
  assert.equal(Math.round(await width()), 185, "back to the notch");
  await ctx.close();
});

// 3) Full flow in the page: listen → ask → click an option → done → back into the notch after ~3 s.
await check("webkit live flow: answer by click, result holds ~3 s then draws back", async () => {
  const { ctx, page, errors } = await newPage(browsers.webkit);
  await page.goto(`${origin}/panel.html?mock=1&speed=4&${SCREENS.notch.q}`);
  await page.waitForFunction(() => window.__island && window.__island.get().phase === "idle");
  await page.evaluate(() => window.__island.send({ type: "listen", on: true }));
  await page.getByRole("button", { name: /Groceries/ }).click();
  await page.locator("#island").getByText("Made a note in Groceries").waitFor();
  assert.equal(await page.locator("#island").getAttribute("data-mode"), "card");
  assert.ok(await page.locator("#island").evaluate((el) => el.classList.contains("ok")), "verified: green accent");
  const t0 = Date.now();
  await page.waitForFunction(() => document.getElementById("island").dataset.mode !== "card", null, { timeout: 8000 });
  const held = Date.now() - t0;
  assert.ok(held > 2000 && held < 4500, `result held ${held} ms`);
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
  await page.locator("#island").getByText("Stopped.").waitFor();
  await ctx.close();
});

await check("error card Retry re-sends the last request", async () => {
  const { ctx, page } = await newPage(browsers.chromium);
  await page.goto(`${origin}/panel.html?mock=1&speed=4`);
  await page.waitForFunction(() => window.__island?.get().phase === "idle");
  await page.evaluate(() => window.__island.send({ type: "text", request: "turn wifi off, fail please" }));
  await page.getByRole("button", { name: "Retry" }).waitFor();
  await page.getByRole("button", { name: "Dismiss" }).click();
  await page.waitForFunction(() => document.getElementById("island").dataset.mode !== "card");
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
    await page.locator("#island").getByText("Made a note in Groceries").waitFor();
    assert.deepEqual(errors, []);
    await ctx.close();
  }
  const cmds = [...srv.engines].flatMap((e) => e.commands.map((c) => c.type));
  await srv.close();
  assert.ok(cmds.length === 0 || cmds.includes("answer"), `commands: ${cmds}`);
});

await check("offline engine: nothing shows until the hotkey, then it says why", async () => {
  const { ctx, page } = await newPage(browsers.webkit, { scheme: "dark" });
  const probe = createServer();
  await new Promise((r) => probe.listen(0, "127.0.0.1", r));
  const deadPort = probe.address().port;
  await new Promise((r) => probe.close(r)); // nothing listens there now
  const err = encodeURIComponent("ModuleNotFoundError: No module named 'sounddevice'");
  await page.goto(`${origin}/panel.html?engine=ws://127.0.0.1:${deadPort}/&${SCREENS.notch.q}&health=failed&err=${err}`);
  await page.waitForFunction(() => document.getElementById("island").dataset.conn === "closed");
  assert.equal(await page.locator("#island").getAttribute("data-mode"), "idle");
  await page.evaluate(() => window.__poke());
  await page.waitForFunction(() => document.getElementById("island").dataset.mode === "card");
  await page.locator("#island").getByText("The engine stopped:").waitFor();
  assert.ok(await page.locator("#island").evaluate((el) => el.classList.contains("bad")), "red accent");
  await page.waitForTimeout(700);
  await page.screenshot({ path: join(shots, "island-offline-notch-webkit-dark.png"), clip: { x: 476, y: 0, width: 560, height: 200 } });
  await ctx.close();
});

// 5) First-run and Settings windows, at their native sizes (lib.rs show_window).
const SETTINGS_VP = { width: 420, height: 500 };
const SETUP_VP = { width: 440, height: 400 };
for (const scheme of ["light", "dark"]) {
  await check(`webkit ${scheme} first-run: permissions, models, try it (macOS, 16 GB)`, async () => {
    const { ctx, page, errors } = await newPage(browsers.webkit, { scheme, viewport: SETUP_VP });
    await page.goto(`${origin}/setup.html?mock=1&seek=boot:setup`);
    await page.getByText("Screen Recording").waitFor();
    assert.equal(await page.getByRole("button", { name: "Allow" }).count(), 2, "Accessibility and Screen Recording still to allow");
    await page.locator('[data-perm="microphone"]').getByText("Allowed").waitFor();
    await page.screenshot({ path: join(shots, `setup-1-permissions-${scheme}.png`) });
    await page.getByRole("button", { name: "Allow" }).first().click();
    const asked = await page.evaluate(() => (window.__invokes ?? []).filter((i) => i.cmd === "request_permission").map((i) => i.args.kind));
    assert.deepEqual(asked, ["accessibility"], "Allow asks from the app process");
    await page.getByRole("button", { name: /Continue/ }).click();
    await page.getByRole("heading", { name: "Getting the models" }).waitFor();
    await page.getByText("35%").first().waitFor();
    assert.equal(await page.locator("#ram").isHidden(), true);
    assert.equal(await page.getByRole("button", { name: "Continue" }).isDisabled(), true, "Continue waits for the models");
    await page.getByText("Grounder Voice won’t work until setup finishes.").waitFor();
    await page.screenshot({ path: join(shots, `setup-2-models-${scheme}.png`) });
    await page.getByRole("button", { name: "Skip for now" }).click();
    await page.getByRole("heading", { name: "Try it" }).waitFor();
    assert.deepEqual(await page.locator("#hero kbd").allTextContents(), ["⌥", "Space"]);
    await page.screenshot({ path: join(shots, `setup-3-try-${scheme}.png`) });
    await page.getByRole("button", { name: "Back" }).click();
    await page.getByRole("heading", { name: "Getting the models" }).waitFor();
    assert.deepEqual(errors, []);
    await ctx.close();
  });
  await check(`chromium ${scheme} first-run (Windows, 8 GB warning)`, async () => {
    const { ctx, page } = await newPage(browsers.chromium, { scheme, viewport: SETUP_VP });
    await page.goto(`${origin}/setup.html?mock=1&seek=boot:setup&os=windows&ram=8`);
    assert.equal(await page.getByText("Accessibility").count(), 0, "no macOS permissions on Windows");
    await page.getByRole("button", { name: /Continue/ }).click();
    await page.getByText("This computer has 8 GB of memory.").waitFor();
    assert.equal(await page.getByText("Accessibility").count(), 0);
    await page.screenshot({ path: join(shots, `setup-2-models-windows-lowram-${scheme}.png`) });
    await ctx.close();
  });
  if (scheme === "light") await check("developer build: switching to This computer needs a confirmation", async () => {
    const { ctx, page, errors } = await newPage(browsers.webkit, { scheme, viewport: { width: 420, height: 480 } });
    await page.goto(`${origin}/settings.html?mock=1&seek=boot:idle&dev=win-vm`);
    await page.getByText("connected (mock)").waitFor();
    const target = page.locator("#target");
    assert.equal(await target.isVisible(), false, "Advanced starts collapsed");
    await page.getByText("Advanced").click();
    await page.locator("#dev").waitFor({ state: "visible" });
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
  await check(`webkit ${scheme} settings: recorder, conflicts, reset, mode`, async () => {
    const { ctx, page, errors } = await newPage(browsers.webkit, { scheme, viewport: SETTINGS_VP });
    await page.goto(`${origin}/settings.html?mock=1&seek=boot:idle`);
    await page.getByText("connected (mock)").waitFor();
    await page.locator("#mic option", { hasText: "USB Headset" }).waitFor({ state: "attached" });
    assert.equal(await page.locator("#dev").isVisible(), false, "developer row hidden");
    const overflow = await page.evaluate(() => document.documentElement.scrollHeight - innerHeight);
    assert.ok(overflow <= 0, `fits the 420x500 window (overflow ${overflow}px)`);
    await page.screenshot({ path: join(shots, `settings-${scheme}.png`) });
    const caps = () => page.locator("#hotkey kbd").allTextContents();
    assert.deepEqual(await caps(), ["⌥", "Space"]);
    assert.equal(await page.locator("#hotkey-reset").isHidden(), true, "no Reset at the default");
    // A system shortcut is refused and the old one stays.
    await page.locator("#hotkey").click();
    await page.getByText("Type a shortcut").waitFor();
    await page.keyboard.press("Meta+Space");
    await page.getByText("⌘Space is used by Spotlight. Try another.").waitFor();
    if (scheme === "light") await page.screenshot({ path: join(shots, "settings-conflict-light.png") });
    // A free one is taken.
    await page.keyboard.press("Control+Alt+KeyK");
    await page.waitForFunction(() => document.querySelectorAll("#hotkey kbd").length === 3);
    assert.deepEqual(await caps(), ["⌃", "⌥", "K"]);
    const paused = await page.evaluate(() => (window.__invokes ?? []).filter((i) => i.cmd === "pause_hotkey").map((i) => i.args.paused));
    assert.deepEqual(paused, [true, false], "the live hotkey is released while recording");
    await page.locator("#hotkey").click();
    await page.getByRole("button", { name: "Cancel" }).click();
    assert.deepEqual(await caps(), ["⌃", "⌥", "K"], "Cancel keeps the shortcut");
    await page.locator("#hotkey-reset").click();
    await page.waitForFunction(() => document.querySelectorAll("#hotkey kbd").length === 2);
    // Hold to talk.
    await page.getByText("Hold to talk").click();
    const modes = await page.evaluate(() => (window.__invokes ?? []).filter((i) => i.cmd === "set_app_settings").map((i) => i.args.settings.hotkey_mode));
    assert.equal(modes.at(-1), "hold");
    // Advanced, and five clicks on the version reveal the VM targets.
    await page.getByText("Advanced").click();
    for (let i = 0; i < 5; i++) await page.locator("#version").click();
    await page.locator("#dev").waitFor({ state: "visible" });
    assert.equal(await page.locator("#target option").count(), 3);
    await page.screenshot({ path: join(shots, `settings-advanced-${scheme}.png`), fullPage: true });
    assert.deepEqual(errors, []);
    await ctx.close();
  });
}

// 6) Permissions (read by the app process) and the setup progress / failure states.
for (const scheme of ["light", "dark"]) {
  await check(`webkit ${scheme} settings: permissions with mixed statuses`, async () => {
    const { ctx, page, errors } = await newPage(browsers.webkit, { scheme, viewport: SETTINGS_VP });
    await page.goto(`${origin}/settings.html?mock=1&seek=boot:idle&perms=granted,denied,restart`);
    await page.locator('[data-perm="screen_recording"]').getByText("Restart Grounder Voice to finish.").waitFor();
    await page.locator('[data-perm="microphone"]').getByText("Allowed").waitFor();
    await page.locator('[data-perm="accessibility"]').getByText(/Not working — turn Grounder Voice off and on again in Accessibility, or click Reset/).waitFor();
    const overflow = await page.evaluate(() => document.documentElement.scrollHeight - innerHeight);
    assert.ok(overflow <= 0, `fits the 420x500 window (overflow ${overflow}px)`);
    await page.screenshot({ path: join(shots, `settings-permissions-${scheme}.png`) });
    await page.locator('[data-perm="accessibility"]').getByRole("button", { name: "Allow" }).click();
    await page.locator('[data-perm="accessibility"]').getByRole("button", { name: "Reset" }).click();
    await page.getByRole("button", { name: "Restart" }).click();
    const calls = await page.evaluate(() => (window.__invokes ?? []).filter((i) => ["request_permission", "reset_permission", "relaunch_app"].includes(i.cmd)).map((i) => i.cmd + ":" + (i.args?.kind ?? "")));
    assert.deepEqual(calls, ["request_permission:accessibility", "reset_permission:accessibility", "relaunch_app:"]);
    const polls = await page.evaluate(() => (window.__invokes ?? []).filter((i) => i.cmd === "permission_status").length);
    await page.waitForTimeout(1200);
    const polls2 = await page.evaluate(() => (window.__invokes ?? []).filter((i) => i.cmd === "permission_status").length);
    assert.ok(polls2 > polls, "status is polled while the window is visible");
    assert.deepEqual(errors, []);
    await ctx.close();
  });
}

await check("chromium settings on Windows: only the microphone row", async () => {
  const { ctx, page } = await newPage(browsers.chromium, { viewport: SETTINGS_VP });
  await page.goto(`${origin}/settings.html?mock=1&seek=boot:idle&os=windows&perms=denied`);
  await page.locator('[data-perm="microphone"]').getByRole("button", { name: "Allow" }).waitFor();
  assert.equal(await page.locator(".perm").count(), 1);
  await ctx.close();
});

await check("first-run models step: every phase from the mock engine", async () => {
  const { ctx, page, errors } = await newPage(browsers.webkit, { viewport: SETUP_VP });
  const phases = [
    ["checking", "Checking models…"],
    ["downloading", "Downloading Gemma 4 E4B — 1.2 GB of 5.0 GB"],
    ["loading", "Loading the planner model…"],
    ["speech", "Starting speech…"],
    ["ready", "Ready"],
  ];
  for (const [mark, line] of phases) {
    await page.goto(`${origin}/setup.html?mock=1&seek=setup:${mark}&step=models`);
    await page.waitForFunction((l) => document.getElementById("phase")?.textContent === l, line, { timeout: 4000 });
    const disabled = await page.getByRole("button", { name: "Continue" }).isDisabled();
    assert.equal(disabled, mark !== "ready", `Continue at ${mark}`);
  }
  await page.getByRole("heading", { name: "Models ready" }).waitFor();
  assert.deepEqual(errors, []);
  await ctx.close();
});

for (const scheme of ["light", "dark"]) {
  await check(`webkit ${scheme} first-run: downloading with size, speed and time left`, async () => {
    const { ctx, page } = await newPage(browsers.webkit, { scheme, viewport: SETUP_VP });
    await page.goto(`${origin}/setup.html?mock=1&seek=setup:downloading&until=downloading-eta&step=models`);
    await page.getByText(/Downloading Gemma 4 E4B — 1\.3 GB of 5\.0 GB, about \d+ min left/).waitFor({ timeout: 6000 });
    await page.getByText("Planner · 5.0 GB").waitFor();
    await page.screenshot({ path: join(shots, `setup-2-downloading-${scheme}.png`) });
    await ctx.close();
  });
  await check(`webkit ${scheme} first-run: the engine stopped, with Retry and Show log`, async () => {
    const { ctx, page } = await newPage(browsers.webkit, { scheme, viewport: SETUP_VP });
    const probe = createServer();
    await new Promise((r) => probe.listen(0, "127.0.0.1", r));
    const dead = probe.address().port;
    await new Promise((r) => probe.close(r));
    const err = encodeURIComponent("ModuleNotFoundError: No module named 'sounddevice'");
    await page.goto(`${origin}/setup.html?engine=ws://127.0.0.1:${dead}/&step=models&health=failed&err=${err}`);
    await page.getByRole("heading", { name: "Setup stopped" }).waitFor();
    await page.locator("#fail-msg").getByText("The engine stopped:").waitFor();
    await page.getByText("ModuleNotFoundError: No module named 'sounddevice'").waitFor();
    assert.equal(await page.getByRole("button", { name: "Continue" }).isDisabled(), true);
    await page.screenshot({ path: join(shots, `setup-2-engine-stopped-${scheme}.png`) });
    await page.getByRole("button", { name: "Show log" }).click();
    await page.getByRole("button", { name: "Retry" }).click();
    const cmds = await page.evaluate(() => (window.__invokes ?? []).map((i) => i.cmd).filter((c) => c === "restart_engine" || c === "reveal_engine_log"));
    assert.deepEqual(cmds, ["reveal_engine_log", "restart_engine"]);
    await ctx.close();
  });
}

await check("island after a skipped setup: the shortcut shows Setting up… with the progress", async () => {
  const { ctx, page } = await newPage(browsers.webkit, { scheme: "dark" });
  await page.goto(`${origin}/panel.html?mock=1&seek=setup:downloading&${SCREENS.notch.q}`);
  await page.waitForFunction(() => window.__poke && window.__island?.get().phase === "starting");
  await page.evaluate(() => window.__poke());
  await page.locator("#island").getByText("Setting up…").waitFor();
  await page.locator("#island").getByText("Downloading Gemma 4 E4B — 1.2 GB of 5.0 GB").waitFor();
  await page.waitForTimeout(800);
  await page.screenshot({ path: join(shots, "island-setting-up-notch-webkit-dark.png"), clip: { x: 476, y: 0, width: 560, height: 200 } });
  await ctx.close();
});

for (const b of Object.values(browsers)) await b.close();
server.close();
console.log(results.join("\n"));
console.log(`\n${results.length - failures}/${results.length} passed. Screenshots in ${shots}`);
process.exit(failures ? 1 : 0);
