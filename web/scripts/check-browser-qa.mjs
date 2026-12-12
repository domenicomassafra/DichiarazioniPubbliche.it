import assert from "node:assert/strict";
import { assertAtlasReadingPath } from "./check-atlas-browser.mjs";
import { assertSourceReader } from "./check-browser-source-349.mjs";
import { checkExploreKindRadios } from "./check-browser-explore-radio.mjs";
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { mkdir, mkdtemp, readFile, readdir, rm, stat, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";

// Browser QA uses the selected build, never a shared previous artifact.
const root = path.resolve(process.env.DP_BROWSER_DIST || "dist");
const chromeBin = process.env.CHROME_BIN || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const screenshotRoot = path.join(tmpdir(), "dichiarazioni-pubbliche-browser-qa");
const dp422CaptureDir = process.env.DP422_CAPTURE_DIR;
const umamiScriptPath = process.env.DP_UMAMI_SCRIPT_PATH;
const umamiScript = umamiScriptPath ? await readFile(umamiScriptPath) : null;
const umamiPayloads = [];

const mime = new Map([
  [".html", "text/html; charset=utf-8"],
  [".js", "text/javascript; charset=utf-8"],
  [".css", "text/css; charset=utf-8"],
  [".json", "application/json; charset=utf-8"],
  [".woff2", "font/woff2"],
  [".svg", "image/svg+xml"],
]);

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function exists(file) {
  try {
    await stat(file);
    return true;
  } catch {
    return false;
  }
}

async function walk(dir) {
  const out = [];
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) out.push(...await walk(full));
    else out.push(full);
  }
  return out;
}

function routeFor(file) {
  const rel = path.relative(root, file).replaceAll("\\", "/");
  if (rel === "index.html") return "/";
  return `/${rel.replace(/index\.html$/, "")}`;
}

async function startStaticServer() {
  const server = createServer(async (req, res) => {
    try {
      const url = new URL(req.url || "/", "http://127.0.0.1");
      let pathname = decodeURIComponent(url.pathname);
      if (req.method === "GET" && pathname === "/__umami_privacy_probe__/") {
        const html = `<!doctype html><html><head><title>Umami privacy probe</title></head><body><main>Local analytics privacy test</main><script defer src="/__umami/script.js" data-website-id="e12c1b81-1786-42c7-a0ce-7e53a5ec0669" data-exclude-search="true" data-exclude-hash="true"></script></body></html>`;
        res.writeHead(200, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" });
        res.end(html);
        return;
      }
      if (req.method === "GET" && pathname === "/__umami/script.js" && umamiScript) {
        res.writeHead(200, { "content-type": "text/javascript; charset=utf-8", "cache-control": "no-store" });
        res.end(umamiScript);
        return;
      }
      if (req.method === "POST" && pathname === "/__umami/api/send" && umamiScript) {
        let body = "";
        for await (const chunk of req) body += chunk;
        umamiPayloads.push(JSON.parse(body));
        res.writeHead(200, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
        res.end(JSON.stringify({ cache: null }));
        return;
      }
      if (pathname.endsWith("/")) pathname += "index.html";
      const resolved = path.resolve(root, `.${pathname}`);
      if (!resolved.startsWith(root + path.sep) && resolved !== root) {
        res.writeHead(403).end();
        return;
      }
      const body = await readFile(resolved);
      const type = mime.get(path.extname(resolved)) || "application/octet-stream";
      res.writeHead(200, { "content-type": type, "cache-control": "no-store" });
      res.end(body);
    } catch {
      res.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
      res.end("not found");
    }
  });
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", resolve);
  });
  const address = server.address();
  assert(address && typeof address === "object");
  return { server, origin: `http://127.0.0.1:${address.port}` };
}

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    this.listeners = new Map();
    ws.addEventListener("message", (event) => {
      const message = JSON.parse(String(event.data));
      if (message.id) {
        const pending = this.pending.get(message.id);
        if (!pending) return;
        this.pending.delete(message.id);
        if (message.error) pending.reject(new Error(`${pending.method}: ${message.error.message}`));
        else pending.resolve(message.result ?? {});
        return;
      }
      for (const listener of this.listeners.get(message.method) ?? []) listener(message.params ?? {});
    });
  }

  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject, method });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  on(method, listener) {
    const listeners = this.listeners.get(method) ?? [];
    listeners.push(listener);
    this.listeners.set(method, listeners);
  }

  async evaluate(expression) {
    const result = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text || "browser evaluation failed");
    return result.result?.value;
  }
}

async function connectCdp(wsUrl) {
  const ws = new WebSocket(wsUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, { once: true });
    ws.addEventListener("error", reject, { once: true });
  });
  return new Cdp(ws);
}

async function launchChrome(origin, { scale = 1, zoomFactor = 1 } = {}) {
  const profile = await mkdtemp(path.join(tmpdir(), "dp-chrome-"));
  if (zoomFactor !== 1) {
    const zoomLevel = Math.log(zoomFactor) / Math.log(1.2);
    const hostname = new URL(origin).hostname;
    const defaultProfile = path.join(profile, "Default");
    await mkdir(defaultProfile, { recursive: true });
    await writeFile(
      path.join(defaultProfile, "Preferences"),
      JSON.stringify({
        partition: {
          per_host_zoom_levels: {
            x: {
              [hostname]: { zoom_level: zoomLevel },
            },
          },
        },
      }),
    );
  }
  const args = [
    "--headless=new",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--remote-debugging-port=0",
    `--user-data-dir=${profile}`,
    "--window-size=1280,900",
    ...(scale === 1 ? [] : [`--force-device-scale-factor=${scale}`]),
    `${origin}/esplora/`,
  ];
  const child = spawn(chromeBin, args, { stdio: ["ignore", "ignore", "pipe"] });
  const stderrChunks = [];
  child.stderr?.on("data", (chunk) => {
    const text = String(chunk);
    stderrChunks.push(text);
    if (stderrChunks.length > 20) stderrChunks.shift();
  });

  async function cleanup() {
    if (child.exitCode === null && !child.killed) child.kill("SIGTERM");
    await Promise.race([
      new Promise((resolve) => child.once("exit", resolve)),
      sleep(1500),
    ]);
    if (child.exitCode === null) child.kill("SIGKILL");
    for (let attempt = 0; attempt < 40; attempt += 1) {
      try {
        await rm(profile, { recursive: true, force: true });
        return;
      } catch (error) {
        if (attempt === 39) throw error;
        await sleep(50);
      }
    }
  }

  try {
    const activePort = path.join(profile, "DevToolsActivePort");
    for (let attempt = 0; attempt < 300 && !(await exists(activePort)); attempt += 1) {
      if (child.exitCode !== null) {
        throw new Error(`Chrome exited before DevTools was ready (exit ${child.exitCode})`);
      }
      await sleep(50);
    }
    assert(await exists(activePort), "Chrome did not expose DevToolsActivePort within 15 seconds");
    const [port] = (await readFile(activePort, "utf8")).trim().split("\n");
    let target;
    for (let attempt = 0; attempt < 200; attempt += 1) {
      if (child.exitCode !== null) {
        throw new Error(`Chrome exited before a page target was ready (exit ${child.exitCode})`);
      }
      try {
        const targets = await fetch(`http://127.0.0.1:${port}/json/list`).then((response) => response.json());
        target = targets.find((item) => item.type === "page" && item.url.startsWith(origin)) ?? targets.find((item) => item.type === "page");
        if (target?.webSocketDebuggerUrl) break;
      } catch {
        // Chrome can expose the port just before the target list is ready.
      }
      await sleep(50);
    }
    assert(target?.webSocketDebuggerUrl, "Chrome page target unavailable within 10 seconds");
    const cdp = await connectCdp(target.webSocketDebuggerUrl);
    await Promise.all([
      cdp.send("Page.enable"),
      cdp.send("Runtime.enable"),
      cdp.send("Network.enable"),
      cdp.send("Accessibility.enable"),
    ]);
    return {
      child,
      cdp,
      profile,
      async close() {
        // Chrome can close the DevTools transport before answering Browser.close.
        // Always release the child/profile and WebSocket so CI terminates.
        try { await Promise.race([cdp.send("Browser.close"), sleep(750)]); } catch {}
        finally {
          cdp.ws.close();
          await cleanup();
        }
      },
    };
  } catch (error) {
    const stderr = stderrChunks.join("").trim();
    await cleanup();
    const detail = stderr ? `\nChrome stderr:\n${stderr.slice(-4000)}` : "";
    throw new Error(`${error.message}${detail}`, { cause: error });
  }
}

async function waitFor(cdp, expression, message, timeoutMs = 6000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (await cdp.evaluate(expression)) return;
    await sleep(50);
  }
  throw new Error(message);
}

async function navigate(cdp, url) {
  await cdp.send("Page.navigate", { url });
  await waitFor(cdp, "document.readyState === 'complete'", `page did not load: ${url}`);
}

async function key(cdp, keyName, { modifiers = 0, code = keyName, keyCode = 0, text = "" } = {}) {
  const base = {
    key: keyName,
    code,
    modifiers,
    windowsVirtualKeyCode: keyCode,
    ...(text ? { text, unmodifiedText: text } : {}),
  };
  await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", ...base });
  await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", ...base });
}

function axValue(node, field) {
  return node[field]?.value ?? "";
}

async function screenshot(cdp, name) {
  await rm(screenshotRoot, { recursive: true, force: true }).catch(() => {});
  const shot = await cdp.send("Page.captureScreenshot", { format: "png", fromSurface: true });
  const output = path.join(tmpdir(), `dp-${name}.png`);
  await writeFile(output, Buffer.from(shot.data, "base64"));
  return output;
}

async function dp422Screenshot(cdp, family, variant) {
  if (!dp422CaptureDir) return null;
  await mkdir(dp422CaptureDir, { recursive: true });
  const shot = await cdp.send("Page.captureScreenshot", { format: "png", fromSurface: true });
  const output = path.join(dp422CaptureDir, `${family}-${variant}.png`);
  await writeFile(output, Buffer.from(shot.data, "base64"));
  return output;
}

const { server, origin } = await startStaticServer();
const externalRequests = [];
const canonicalFiles = (await walk(root)).filter((file) => file.endsWith("index.html"));
const routes = canonicalFiles.map(routeFor).filter((route) => !route.startsWith("/studio/"));
const searchIndex = JSON.parse(await readFile(path.join(root, "search-index.v1.json"), "utf8"));
assert(Array.isArray(searchIndex.records), "search index records must be an array");
const correctedRecords = searchIndex.records.filter((record) =>
  record.kind === "finding" && (record.has_corrections || record.has_rights_of_reply)
);
const browser = await launchChrome(origin);
browser.cdp.on("Network.requestWillBeSent", ({ request }) => {
  if (!request?.url || request.url.startsWith("data:") || request.url.startsWith("blob:")) return;
  if (!request.url.startsWith(origin)) externalRequests.push(request.url);
});

async function runBrowserChecks() {
try {
  const { cdp } = browser;
  let umamiPrivacyProof = null;
  if (umamiScript) {
    const referrerOverride = await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
      source: `Object.defineProperty(Document.prototype, "referrer", { configurable: true, get: () => "https://referrer.example.test/origin?query=synthetic-referrer-query#synthetic-referrer-hash" });`,
    });
    await navigate(cdp,
      `${origin}/__umami_privacy_probe__/?q=synthetic-current-query&tipo=synthetic-current-filter#synthetic-current-hash`,
    );
    await cdp.send("Page.removeScriptToEvaluateOnNewDocument", { identifier: referrerOverride.identifier });
    await waitFor(cdp, "Boolean(window.umami)", "installed Umami script did not initialize in the local browser probe");
    const payloadDeadline = Date.now() + 6000;
    while (umamiPayloads.length === 0 && Date.now() < payloadDeadline) await sleep(50);
    assert(umamiPayloads.length > 0, "installed Umami script sent no pageview payload to the local probe");
    const serializedPayloads = JSON.stringify(umamiPayloads);
    for (const sentinel of [
      "synthetic-current-query", "synthetic-current-filter", "synthetic-current-hash",
      "synthetic-referrer-query", "synthetic-referrer-hash",
    ]) {
      assert.equal(serializedPayloads.includes(sentinel), false,
        `installed Umami payload leaked synthetic URL/referrer component: ${sentinel}`);
    }
    const firstPayload = umamiPayloads[0].payload;
    assert(firstPayload?.url, "Umami pageview payload omitted the current page URL");
    assert(firstPayload?.referrer, "Umami pageview payload omitted the synthetic referrer");
    assert.equal(new URL(firstPayload.url).search, "", "Umami current page URL retained search parameters");
    assert.equal(new URL(firstPayload.url).hash, "", "Umami current page URL retained its fragment");
    assert.equal(new URL(firstPayload.referrer).search, "", "Umami referrer retained search parameters");
    assert.equal(new URL(firstPayload.referrer).hash, "", "Umami referrer retained its fragment");
    umamiPrivacyProof = {
      status: "PASS",
      implementation: "installed Umami script.js",
      payloads_captured_locally: umamiPayloads.length,
      current_url: firstPayload.url,
      referrer: firstPayload.referrer,
      synthetic_query_filter_hash_values_absent: true,
    };
  }
  // Approved-empty has no React search controls.
  // Verify the static launch in Chrome.
  if (searchIndex.records.length === 0) {
    const checked = [];
    const screenshots = {};
    await cdp.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
    for (const width of [1280, 390, 320]) {
      await cdp.send("Emulation.setDeviceMetricsOverride", { width, height: 840, deviceScaleFactor: 1, mobile: width < 500 });
      for (const route of ["/", "/esplora/", "/metodo/", "/correzioni/", "/dati/", "/progetto/"]) {
        await navigate(cdp, `${origin}${route}`);
        const state = await cdp.evaluate(`({
          viewport: innerWidth, scrollWidth: document.documentElement.scrollWidth,
          heading: document.querySelector('main h1')?.textContent ?? '',
          headings: document.querySelectorAll('main h1').length,
          mainCount: document.querySelectorAll('main').length,
          demo: /garlasco|ambiente dimostrativo|finding-demo/i.test(document.body.innerText),
          reducedMotion: matchMedia('(prefers-reduced-motion: reduce)').matches,
          canonical: document.querySelector('link[rel="canonical"]')?.getAttribute('href'),
          navigation: [...document.querySelectorAll('header a')].filter(a => a.getAttribute('href')?.startsWith('/')).map(a => a.getAttribute('href'))
        })`);
        assert.equal(state.viewport, width, `${route}: viewport mismatch`);
        assert(state.scrollWidth <= width + 1, `${route} ${width}px: horizontal overflow ${state.scrollWidth}`);
        assert.equal(state.mainCount, 1, `${route}: expected one main landmark`);
        assert.equal(state.headings, 1, `${route}: expected one primary heading`);
        assert(state.heading.trim().length > 0, `${route}: page h1 missing`);
        assert.equal(state.reducedMotion, true, `${route}: reduced-motion preference was lost`);
        assert.equal(state.canonical, `https://dichiarazionipubbliche.it${route}`, `${route}: canonical URL mismatch`);
        assert.equal(state.demo, false, `${route}: demo or forbidden topic visible`);
        if (route === "/esplora/") {
          assert.equal(await cdp.evaluate("!!document.querySelector('.launch-empty-state')"), true, "approved empty state missing");
          assert.equal(await cdp.evaluate("!!document.querySelector('.claim-row')"), false, "phantom public row on empty state");
        }
        if (route === "/") {
          assert.equal(await cdp.evaluate("!!document.querySelector('.home-launch-status')"), true, "launch readiness status missing");
          assert.equal(await cdp.evaluate("!!document.querySelector('.home-recent .claim-row')"), false, "phantom recent finding");
        }
        if (width === 1280 && route === "/") screenshots.homeDesktop = await screenshot(cdp, "launch-home-desktop");
        if (width === 390 && route === "/esplora/") screenshots.exploreMobile = await screenshot(cdp, "launch-explore-mobile");
        checked.push(`${route}@${width}`);
      }
    }
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 390, height: 840, deviceScaleFactor: 1, mobile: true });
    await navigate(cdp, `${origin}/esplora/`);
    const axNodes = (await cdp.send("Accessibility.getFullAXTree")).nodes;
    assert(axNodes.some((node) => axValue(node, "role") === "heading" && axValue(node, "name") === "Non ci sono ancora record pubblicati."), "empty state is not exposed as an accessibility heading");
    assert(axNodes.some((node) => axValue(node, "role") === "navigation" && axValue(node, "name") === "Informazioni sul progetto"), "empty-state links lack a named navigation landmark");
    await cdp.evaluate("document.querySelector('.launch-empty-links a[href=\"/metodo/\"]').focus()");
    assert.equal(await cdp.evaluate("document.activeElement?.getAttribute('href')"), "/metodo/", "empty-state link is not keyboard focusable");
    await key(cdp, "Tab", { code: "Tab", keyCode: 9 });
    assert.equal(await cdp.evaluate("document.activeElement?.getAttribute('href')"), "/progetto/", "empty-state link order is not keyboard accessible");
    await key(cdp, "Tab", { code: "Tab", keyCode: 9, modifiers: 8 });
    assert.equal(await cdp.evaluate("document.activeElement?.getAttribute('href')"), "/metodo/", "reverse keyboard tab order failed in empty state");
    await key(cdp, "Enter", { code: "Enter", keyCode: 13, text: "\r" });
    await waitFor(cdp, "location.pathname === '/metodo/'", "empty-state keyboard navigation failed");

    await navigate(cdp, `${origin}/esplora/`);
    await cdp.send("Emulation.setEmulatedVisionDeficiency", { type: "achromatopsia" });
    screenshots.exploreGrayscale = await screenshot(cdp, "launch-explore-grayscale");
    await cdp.send("Emulation.setEmulatedVisionDeficiency", { type: "none" });
    await cdp.send("Emulation.clearDeviceMetricsOverride");

    // Check true 200% browser zoom, beyond viewport emulation.
    const zoomBrowser = await launchChrome(origin, { zoomFactor: 2 });
    zoomBrowser.cdp.on("Network.requestWillBeSent", ({ request }) => {
      if (!request?.url || request.url.startsWith("data:") || request.url.startsWith("blob:")) return;
      if (!request.url.startsWith(origin)) externalRequests.push(request.url);
    });
    const zoomed = [];
    try {
      for (const route of ["/", "/esplora/", "/metodo/", "/correzioni/", "/dati/", "/progetto/"]) {
        await navigate(zoomBrowser.cdp, `${origin}${route}`);
        const metrics = await zoomBrowser.cdp.evaluate(`({
          viewport: innerWidth,
          outerWidth,
          devicePixelRatio,
          visualScale: visualViewport.scale,
          scrollWidth: document.documentElement.scrollWidth,
          headings: document.querySelectorAll('main h1').length
        })`);
        assert.equal(metrics.outerWidth, 1280, `${route}: unexpected physical browser width at 200% zoom`);
        assert.equal(metrics.viewport, 640, `${route}: browser zoom did not halve CSS viewport`);
        assert.equal(metrics.devicePixelRatio, 2, `${route}: browser zoom did not double devicePixelRatio`);
        assert.equal(metrics.visualScale, 1, `${route}: browser zoom was replaced by pinch scaling`);
        assert(metrics.scrollWidth <= metrics.viewport + 1, `${route}: overflow at real 200% browser zoom`);
        assert.equal(metrics.headings, 1, `${route}: primary heading missing at 200% zoom`);
        await dp422Screenshot(zoomBrowser.cdp, `launch-${route === "/" ? "home" : route.split("/")[1]}`, "zoom200");
        zoomed.push(route);
      }
    } finally {
      await zoomBrowser.close();
    }
    assert.deepEqual(externalRequests, [], "empty public launch requested an external provider");
    console.log(JSON.stringify({ status: "PASS", state: "empty-public-projection", pages: checked.length, actual_zoom_200_pages: zoomed.length, keyboard_navigation: "PASS", grayscale: "CHECKED", reduced_motion: "PASS", screenshots, external_requests: externalRequests.length, umami_privacy_consumer: umamiPrivacyProof }, null, 2));
    return;
  }
  await navigate(cdp, `${origin}/esplora/`);
  await waitFor(cdp, "document.querySelector('.results-count')?.textContent?.includes('risultat')", "Explore did not hydrate");
  const correctionHistoryHref = await cdp.evaluate("document.querySelector('.claim-row-meta a')?.getAttribute('href') ?? ''");
  if (correctedRecords.length > 0) {
    assert.match(correctionHistoryHref, /^\/dichiarazioni\/[^#]+\/#storia$/, "Explore correction indicator must link to version history");
  } else {
    assert.equal(correctionHistoryHref, "", "empty approved snapshot rendered a correction-history result link");
  }

  const ax = (await cdp.send("Accessibility.getFullAXTree")).nodes;
  assert(ax.some((node) => ["searchbox", "textbox"].includes(axValue(node, "role")) && axValue(node, "name") === "Cerca nel record pubblico"), "search control missing from accessibility tree");
  assert(ax.some((node) => axValue(node, "role") === "radiogroup" && axValue(node, "name") === "Tipo di record"), "record-type radiogroup missing from accessibility tree");
  assert(ax.some((node) => axValue(node, "role") === "button" && axValue(node, "name").startsWith("Filtri")), "filter button missing from accessibility tree");
  assert.deepEqual(await cdp.evaluate(`({
    status: document.querySelector('.results-count')?.getAttribute('role'),
    atomic: document.querySelector('.results-count')?.getAttribute('aria-atomic'),
    target: document.querySelector('.filter-row .filter-button')?.getAttribute('aria-controls'),
    expanded: document.querySelector('.filter-row .filter-button')?.getAttribute('aria-expanded'),
  })`), {
    status: "status",
    atomic: "true",
    target: "explore-filter-dialog",
    expanded: "false",
  }, "Explore count and initial filter state must be exposed to assistive technologies");

  const allRecords = searchIndex.records.length;
  assert.equal(await cdp.evaluate("document.querySelectorAll('.explore-row').length"), allRecords,
    "default Explore list differs from the approved search index");
  assert.equal(await cdp.evaluate("document.querySelector('.results-count[aria-live=polite]')?.textContent.trim()"),
    `${allRecords} risultati`, "initial announced result count does not match the visible list");
  // Removing the focused, conditional clear button must not strand keyboard
  // users on <body> after React unmounts it.
  await cdp.evaluate("document.querySelector('#client-search').focus()");
  await cdp.send("Input.insertText", { text: "ricerca temporanea" });
  await waitFor(cdp, "document.querySelector('[aria-label=\"Pulisci ricerca\"]') !== null", "search clear affordance did not render");
  await key(cdp, "Tab", { code: "Tab", keyCode: 9 });
  assert.equal(await cdp.evaluate("document.activeElement?.getAttribute('aria-label')"),
    "Pulisci ricerca", "keyboard focus did not reach search clear button");
  await key(cdp, " ", { code: "Space", keyCode: 32, text: " " });
  await waitFor(cdp, "document.querySelector('#client-search')?.value === ''", "clear button failed to reset search");
  assert.equal(await cdp.evaluate("document.activeElement?.id"), "client-search",
    "clear button unmount lost keyboard focus instead of returning to search");
  assert.equal(await cdp.evaluate("document.querySelector('[aria-label=\"Pulisci ricerca\"]')"), null,
    "search clear button must disappear after clearing");
  await waitFor(cdp, "!new URLSearchParams(location.search).has('q')", "search-clear URL state was not restored");
  await waitFor(cdp, `document.querySelector('.results-count')?.textContent?.trim() === '${allRecords} risultati'`,
    "search count did not recover after clear");
  await checkExploreKindRadios({ cdp, key, waitFor, searchIndex, routes });

  // DP-439: no Topic membership may be inferred from a mention or private roster.
  const facetFinding = searchIndex.records.find((record) =>
    record.kind === "finding" && record.person_id && record.topic_ids?.length > 0
  );
  if (facetFinding) {
    const facetTopic = facetFinding.topic_ids[0];
    const facetQuery = new URLSearchParams({ persona: facetFinding.person_id, tema: facetTopic });
    await navigate(cdp, origin + "/esplora/?" + facetQuery.toString());
    const expectedIntersection = searchIndex.records.filter((record) =>
      record.kind === "finding" && record.person_id === facetFinding.person_id &&
      record.topic_ids?.includes(facetTopic)
    ).map((record) => record.route).sort();
    await waitFor(
      cdp,
      "document.querySelectorAll('.explore-row').length === " + expectedIntersection.length,
      "Person × Topic intersection did not hydrate",
    );
    const visibleIntersection = await cdp.evaluate(
      "[...document.querySelectorAll('.explore-row .claim-row-claim')].map(link => link.getAttribute('href')).sort()"
    );
    assert.deepEqual(visibleIntersection, expectedIntersection,
      "Person × Topic browser results differ from approved public-index membership");
    await cdp.evaluate("document.querySelector('.filter-button').click()");
    await waitFor(cdp, "document.querySelector('dialog')?.open === true", "facet dialog did not open");
    const selected = await cdp.evaluate("({person: document.querySelector('select[aria-label=\"Filtra dichiarazioni per persona pubblica\"]')?.value, topic: document.querySelector('select[aria-label=\"Filtra dichiarazioni per tema pubblico\"]')?.value})");
    assert.deepEqual(selected, { person: facetFinding.person_id, topic: facetTopic },
      "URL did not restore both public-only facet selections");
    await key(cdp, "Escape", { code: "Escape", keyCode: 27 });
    assert.match(await cdp.evaluate("location.search"), /persona=/);
    assert.match(await cdp.evaluate("location.search"), /tema=/);
  }

  await cdp.evaluate("document.querySelector('.filter-button').focus()");
  await key(cdp, "Enter", { code: "Enter", keyCode: 13, text: "\r" });
  await waitFor(cdp, "document.querySelector('dialog')?.open === true", "filter dialog did not open from keyboard");
  assert.equal(await cdp.evaluate("document.querySelector('dialog').contains(document.activeElement)"), true, "dialog did not receive focus");
  await waitFor(cdp, "document.querySelector('.filter-row .filter-button')?.getAttribute('aria-expanded') === 'true'", "filter button did not expose expanded state");
  await key(cdp, "Escape", { code: "Escape", keyCode: 27 });
  await waitFor(cdp, "document.querySelector('dialog')?.open === false", "Escape did not close filter dialog");
  await waitFor(cdp, "document.querySelector('.filter-row .filter-button')?.getAttribute('aria-expanded') === 'false'", "Escape did not reset filter expanded state");
  assert.equal(await cdp.evaluate("document.activeElement?.classList.contains('filter-button')"), true, "dialog close did not restore focus");
  // Reopening immediately after a keyboard dismissal must not let a late
  // close event mark the visibly open dialog as collapsed.
  await key(cdp, "Enter", { code: "Enter", keyCode: 13, text: "\r" });
  await waitFor(cdp, "document.querySelector('dialog')?.open === true", "filter dialog did not reopen");
  await waitFor(cdp, "document.querySelector('.filter-row .filter-button')?.getAttribute('aria-expanded') === 'true'", "reopened dialog was announced collapsed");
  // HTMLDialogElement.close() queues a native `close` event. Reopen in the
  // same JavaScript task, before that event can reach React's onClose handler:
  // the old handler incorrectly collapsed the reopened dialog and stole focus.
  const lateCloseRace = await cdp.evaluate(`(() => {
    const dialog = document.querySelector('#explore-filter-dialog');
    const trigger = document.querySelector('.filter-row .filter-button');
    const observed = { events: 0, wasOpenOnDelivery: false };
    window.__dp429LateCloseRace = observed;
    dialog.addEventListener('close', () => {
      observed.events += 1;
      observed.wasOpenOnDelivery = dialog.open;
    }, { once: true });
    dialog.close();
    trigger.click(); // React openFilters(), while the native close is queued.
    return { reopened: dialog.open, closeDeliveredBeforeReopen: observed.events !== 0 };
  })()`);
  assert.deepEqual(lateCloseRace, { reopened: true, closeDeliveredBeforeReopen: false },
    "filter dialog race did not reopen before the native close event");
  await waitFor(cdp, "window.__dp429LateCloseRace?.events === 1", "queued dialog close event did not arrive after reopen");
  assert.equal(await cdp.evaluate("window.__dp429LateCloseRace.wasOpenOnDelivery"), true,
    "dialog was not open when the delayed close event was delivered");
  await cdp.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))");
  assert.deepEqual(await cdp.evaluate(`({
    open: document.querySelector('#explore-filter-dialog').open,
    expanded: document.querySelector('.filter-row .filter-button').getAttribute('aria-expanded'),
    focusInside: document.querySelector('#explore-filter-dialog').contains(document.activeElement),
  })`), { open: true, expanded: "true", focusInside: true },
  "late close event collapsed reopened filter disclosure or moved focus outside modal");
  await key(cdp, "Escape", { code: "Escape", keyCode: 27 });
  await waitFor(cdp, "document.querySelector('dialog')?.open === false", "reopened dialog did not close");

  // The reset control inside the active-chip group unmounts after clearing
  // every filter. Keyboard focus must land on the stable filter trigger.
  await navigate(cdp, `${origin}/esplora/?q=ricerca%20precisa&esito=SUPPORTED&tipo=finding`);
  await waitFor(cdp, "document.querySelectorAll('[data-active-filter]').length === 2", "active filter chips did not restore from the URL");
  await cdp.evaluate("[...document.querySelectorAll('.explore-active-filters button')].find(button => button.textContent.trim() === 'Azzera tutti i filtri').focus()");
  await key(cdp, "Enter", { code: "Enter", keyCode: 13, text: "\r" });
  await waitFor(cdp, "document.querySelector('.explore-active-filters') === null", "reset did not clear active filter chips");
  assert.equal(await cdp.evaluate("document.activeElement?.classList.contains('filter-button')"), true,
    "reset-chip group unmounted and stranded keyboard focus instead of returning it to Filtri");
  assert.equal(await cdp.evaluate("new URLSearchParams(location.search).get('q')"), "ricerca precisa",
    "resetting filters must preserve the original query");
  assert.equal(await cdp.evaluate("new URLSearchParams(location.search).has('tipo') || new URLSearchParams(location.search).has('esito')"), false,
    "resetting filters did not clear active URL filters");

  // The named typo belongs to the explicit local fixture. Real approved
  // projections may have entirely different vocabulary; their browser QA
  // must not require a fictional Statement to be present.
  if (searchIndex.records.some(record => record.kind === "finding" && record.id === "finding:demo:maintenance")) {
    // Public-only spelling suggestions are opt-in. Neither hydration nor a
    // viewport change may rewrite the exact query or drop URL facets.
    const typedTypo = "  manutenzine  ";
    const typoParams = new URLSearchParams({ q: typedTypo, tipo: "finding", esito: "SUPPORTED" });
    for (const viewport of [
      { label: "desktop", width: 1280, height: 850, mobile: false },
      { label: "reflow", width: 640, height: 450, mobile: false },
      { label: "phone", width: 375, height: 812, mobile: true },
    ]) {
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: viewport.width, height: viewport.height, deviceScaleFactor: 1, mobile: viewport.mobile,
      });
      await navigate(cdp, `${origin}/esplora/?${typoParams}`);
      await waitFor(cdp, "Boolean(document.querySelector('[data-search-suggestion]'))", `${viewport.label}: typo suggestion missing`);
      const offered = await cdp.evaluate(`(() => ({
        input: document.querySelector('#client-search').value,
        urlQuery: new URLSearchParams(location.search).get('q'),
        urlType: new URLSearchParams(location.search).get('tipo'),
        urlOutcome: new URLSearchParams(location.search).get('esito'),
        labels: [...document.querySelectorAll('[data-search-suggestion]')].map(button => button.textContent.trim()),
        widths: [innerWidth, document.documentElement.scrollWidth],
        heights: [...document.querySelectorAll('[data-search-suggestion]')].map(button => button.getBoundingClientRect().height),
      }))()`);
      assert.equal(offered.input, typedTypo, `${viewport.label}: hydration corrected the original query`);
      assert.equal(offered.urlQuery, typedTypo, `${viewport.label}: share URL lost whitespace`);
      assert.equal(offered.urlType, "finding", `${viewport.label}: type facet was lost`);
      assert.equal(offered.urlOutcome, "SUPPORTED", `${viewport.label}: public outcome facet was lost`);
      assert(offered.labels.some(label => label.includes("manutenzione")), `${viewport.label}: approved typo correction not offered`);
      assert(offered.labels.length <= 4, `${viewport.label}: suggestions are unbounded`);
      assert(offered.widths[1] <= offered.widths[0] + 1, `${viewport.label}: suggestion caused horizontal page overflow`);
      assert(offered.heights.every(height => height >= 44), `${viewport.label}: suggestion tap target too small`);
      await cdp.evaluate("[...document.querySelectorAll('[data-search-suggestion]')].find(button => button.textContent.includes('manutenzione')).focus()");
      await key(cdp, "Enter", { code: "Enter", keyCode: 13, text: "\r" });
      await waitFor(cdp, "document.querySelector('#client-search')?.value === '  manutenzione  '", `${viewport.label}: explicit correction failed`);
      await waitFor(cdp, "document.querySelectorAll('.explore-row').length > 0", `${viewport.label}: corrected public results missing`);
      assert.equal(await cdp.evaluate("document.activeElement?.id"), "client-search", `${viewport.label}: suggestion did not restore search focus`);
      assert.equal(await cdp.evaluate("new URLSearchParams(location.search).get('q')"), "  manutenzione  ", `${viewport.label}: explicit correction URL missing`);
      assert.equal(await cdp.evaluate("new URLSearchParams(location.search).get('esito')"), "SUPPORTED", `${viewport.label}: correction dropped outcome facet`);
      assert.equal(await cdp.evaluate("new URLSearchParams(location.search).get('tipo')"), "finding", `${viewport.label}: correction dropped type facet`);
      assert.equal(await cdp.evaluate("[...document.querySelectorAll('.explore-row .claim-row-claim')].every(link => link.getAttribute('href').startsWith('/dichiarazioni/'))"), true,
        `${viewport.label}: corrected result left the approved Statement routes`);
    }
    await cdp.send("Emulation.clearDeviceMetricsOverride");
  }

  await navigate(cdp, `${origin}/esplora/?q=nessunrisultatoimpossibile`);
  await waitFor(cdp, "Boolean(document.querySelector('[data-state=empty]'))", "no-match state missing");
  const emptyCopy = await cdp.evaluate("document.querySelector('[data-state=empty]')?.textContent");
  assert.match(emptyCopy, /Nessun record pubblico corrisponde/);
  assert.match(emptyCopy, /Azzera ricerca e filtri/);
  await cdp.evaluate("document.querySelector('[data-state=empty] button').focus()");
  await key(cdp, "Enter", { code: "Enter", keyCode: 13, text: "\r" });
  await waitFor(cdp, "document.querySelector('[data-state=empty]') === null", "no-match reset failed to restore results");
  assert.equal(await cdp.evaluate("document.activeElement?.id"), "client-search",
    "no-match reset unmounted the focused button instead of returning focus to search");
  await waitFor(cdp, "new URLSearchParams(location.search).has('q') === false", "no-match reset did not clear the URL query");

  const overlong = "x".repeat(201);
  await navigate(cdp, `${origin}/esplora/?q=${overlong}`);
  await waitFor(cdp, "Boolean(document.querySelector('[role=alert]'))", "overlong query alert missing");
  assert.match(await cdp.evaluate("document.querySelector('[role=alert]')?.textContent"), /Ricerca troppo lunga/);
  assert.equal(await cdp.evaluate("document.querySelector('.results-count[role=status][aria-atomic=true]')?.textContent.trim()"), "Ricerca non eseguita",
    "an unexecuted query must not be announced as zero results");
  const alertAx = (await cdp.send("Accessibility.getFullAXTree")).nodes;
  assert(alertAx.some((node) => axValue(node, "role") === "alert"), "overlong validation is absent from accessibility tree");

  await navigate(cdp, `${origin}/esplora/`);
  await waitFor(cdp, "document.querySelector('.results-count')?.textContent?.includes('risultat')", "Explore did not restore empty-query results");
  assert.match(await cdp.evaluate("document.querySelector('.results-count')?.textContent"), /^\d+ risultat/);

  await cdp.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
  assert.equal(await cdp.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches"), true, "reduced-motion emulation not observed");
  await cdp.evaluate("document.querySelector('.filter-button').click()");
  await waitFor(cdp, "document.querySelector('dialog')?.open === true", "dialog did not open under reduced motion");
  const motion = await cdp.evaluate(`(() => {
    const style = getComputedStyle(document.querySelector('dialog'));
    return { animationName: style.animationName, animationDuration: style.animationDuration, transitionDuration: style.transitionDuration };
  })()`);
  assert(motion.animationName === "none" || parseFloat(motion.animationDuration) <= 0.001, `reduced-motion animation still active: ${JSON.stringify(motion)}`);
  await key(cdp, "Escape", { code: "Escape", keyCode: 27 });

  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 640, height: 450, deviceScaleFactor: 1, mobile: false });
  await navigate(cdp, `${origin}/esplora/`);
  await waitFor(cdp, "document.querySelector('.results-count')?.textContent?.includes('risultat')", "Explore did not hydrate at 200%-equivalent reflow viewport");
  const reflow = await cdp.evaluate(`({
    viewport: innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
    filterHeight: document.querySelector('.filter-button').getBoundingClientRect().height,
    searchWidth: document.querySelector('#client-search').getBoundingClientRect().width
  })`);
  assert.equal(reflow.viewport, 640);
  assert(reflow.scrollWidth <= reflow.viewport + 1, `200%-equivalent reflow has horizontal page overflow: ${JSON.stringify(reflow)}`);
  assert(reflow.filterHeight >= 44, `filter target below 44px: ${reflow.filterHeight}`);
  assert(reflow.searchWidth > 0, "search input disappeared in reflow viewport");

  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 375, height: 812, deviceScaleFactor: 1, mobile: true });
  await navigate(cdp, `${origin}/esplora/`);
  await waitFor(cdp, "document.querySelector('.results-count')?.textContent?.includes('risultat')", "Explore did not hydrate on phone viewport");
  const phone = await cdp.evaluate(`({
    viewport: innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
    filterHeight: document.querySelector('.filter-button').getBoundingClientRect().height
  })`);
  assert(phone.scrollWidth <= phone.viewport + 1, `phone viewport has horizontal page overflow: ${JSON.stringify(phone)}`);
  assert(phone.filterHeight >= 44, `phone filter target below 44px: ${phone.filterHeight}`);
  const mobileShot = await screenshot(cdp, "explore-mobile");

  await cdp.send("Emulation.clearDeviceMetricsOverride");
  const legacyPrefixes = ["/fact-check/", "/record/", "/contents/", "/compare/"];
  const scanRoutes = routes.filter((route) => !legacyPrefixes.some((prefix) => route.startsWith(prefix)));
  const forbiddenAx = ["provider_receipt", "raw_transcript", "canonical_transcript", "person_truth_score", "omniroute_api_key"];
  for (const route of scanRoutes) {
    await navigate(cdp, `${origin}${route}`);
    const pageAx = (await cdp.send("Accessibility.getFullAXTree")).nodes;
    const encoded = pageAx.map((node) => `${axValue(node, "role")} ${axValue(node, "name")} ${axValue(node, "description")}`).join("\n").toLowerCase();
    for (const marker of forbiddenAx) assert.equal(encoded.includes(marker), false, `${route}: forbidden accessibility-tree marker ${marker}`);
  }

  const personRoute = routes.find((route) => route.startsWith("/persone/"));
  const topicRoute = routes.find((route) => route.startsWith("/temi/"));
  let personShot = null;
  let topicShot = null;
  if (personRoute) {
    await navigate(cdp, `${origin}${personRoute}`);
    personShot = await screenshot(cdp, "person-desktop");
  }
  if (topicRoute) {
    await navigate(cdp, `${origin}${topicRoute}`);
    topicShot = await screenshot(cdp, "topic-desktop");
  }

  // DP-422.8: desktop and phone routes.
  const dp422Families = new Map([
    ["home", "/"], ["explore", "/esplora/"],
    ["statement", scanRoutes.find((route) => route.startsWith("/dichiarazioni/"))],
    ["person", scanRoutes.find((route) => route.startsWith("/persone/"))],
    ["topic", scanRoutes.find((route) => route.startsWith("/temi/"))],
    ["content", scanRoutes.find((route) => route.startsWith("/contenuti/"))],
    ["trace", scanRoutes.find((route) => route.startsWith("/tracce/"))],
    ["method", "/metodo/"], ["utility", "/correzioni/"],
  ]);
  const dp422Matrix = [];
  for (const [variant, width, height, mobile] of [
    ["desktop", 1440, 900, false],
    ["phone", 375, 812, true],
  ]) {
    await cdp.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile });
    for (const [family, route] of dp422Families) {
      if (!route) continue;
      await navigate(cdp, `${origin}${route}`);
      if (family === "explore") await waitFor(cdp, "Boolean(document.querySelector('.results-count'))", "Explore hydration missing in v4 QA");
      const state = await cdp.evaluate(`(() => ({
        viewport: innerWidth,
        scrollWidth: document.documentElement.scrollWidth,
        h1: [...document.querySelectorAll('h1')].map(node => node.textContent.trim()),
        main: Boolean(document.querySelector('main')),
        horizontalScroll: document.documentElement.scrollWidth > innerWidth + 1,
      }))()`);
      assert.equal(state.viewport, width, `${family} ${variant}: wrong CSS viewport ${JSON.stringify(state)}`);
      assert(!state.horizontalScroll, `${family} ${variant}: horizontal page overflow ${JSON.stringify(state)}`);
      assert.equal(state.h1.length, 1, `${family} ${variant}: must have exactly one primary heading`);
      assert(state.h1[0].length > 0 && state.main, `${family} ${variant}: primary heading or main missing`);
      await assertAtlasReadingPath(cdp, family, variant);
      if (family === "content") await assertSourceReader(cdp, variant);
      if (family === "home" || family === "method" || family === "utility") {
        const geometry = await cdp.evaluate(`(() => {
          const box = (selector) => {
            const rect = document.querySelector(selector)?.getBoundingClientRect();
            return rect && { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
          };
          return {
            intro: box('${family === "home" ? ".hero-copy-v4" : ".dp-utility-document__header"}'),
            partner: box('${family === "home" ? ".dp-home-highlight" : family === "method" ? ".dp-method-overview" : ".dp-utility-document__rail"}'),
            body: box('${family === "home" ? ".dp-home-explore" : family === "method" ? ".dp-utility-document__rail" : ".dp-utility-document__body"}'),
          };
        })()`);
        assert(geometry.intro && geometry.partner && geometry.body, `${family} ${variant}: missing layout element`);
        if (variant === "desktop" && family !== "method") {
          assert(geometry.partner.left >= geometry.intro.right - 1, `${family}: right desktop column: ${JSON.stringify(geometry)}`);
          assert(geometry.partner.top < geometry.intro.bottom, `${family}: side-by-side desktop: ${JSON.stringify(geometry)}`);
        } else {
          assert(geometry.partner.top >= geometry.intro.bottom - 1, `${family}: phone reading order must put context after introduction: ${JSON.stringify(geometry)}`);
          assert(geometry.body.top >= geometry.partner.bottom - 1, `${family}: phone context must not appear below document/results: ${JSON.stringify(geometry)}`);
        }
      }
      const shot = await dp422Screenshot(cdp, family, variant);
      dp422Matrix.push({ family, route, variant, viewport: width, screenshot: shot });
    }
  }
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 320, height: 720, deviceScaleFactor: 1, mobile: true });
  for (const [family, route] of dp422Families) {
    if (!route || !["home", "method", "utility"].includes(family)) continue;
    await navigate(cdp, `${origin}${route}`);
    const bounds = await cdp.evaluate("({ viewport: innerWidth, scrollWidth: document.documentElement.scrollWidth })");
    assert.equal(bounds.viewport, 320, `${family}: 320px phone width not observed`);
    assert(bounds.scrollWidth <= bounds.viewport + 1, `${family}: 320px phone horizontal overflow ${JSON.stringify(bounds)}`);
  }
  if (dp422Families.has("person") && personRoute) {
    await navigate(cdp, `${origin}${personRoute}`);
    await cdp.send("Emulation.setEmulatedVisionDeficiency", { type: "achromatopsia" });
    await dp422Screenshot(cdp, "person", "phone-grayscale");
    await cdp.send("Emulation.setEmulatedVisionDeficiency", { type: "none" });
    const mobilePersonAx = (await cdp.send("Accessibility.getFullAXTree")).nodes;
    const personHeading = await cdp.evaluate("document.querySelector('h1')?.textContent.trim()");
    assert(mobilePersonAx.some((node) => axValue(node, "role") === "heading" && axValue(node, "name") === personHeading), "Person primary heading absent from mobile AX tree");
    const filterButton = await cdp.evaluate("document.querySelector('[data-record-filter-toggle]')?.getBoundingClientRect().toJSON() ?? null");
    assert(filterButton && filterButton.height >= 44, `Person phone filter tap target too small: ${JSON.stringify(filterButton)}`);
    await cdp.evaluate("document.querySelector('[data-record-filter-toggle]').focus()");
    await key(cdp, "Enter", { code: "Enter", keyCode: 13, text: "\r" });
    assert.equal(await cdp.evaluate("document.querySelector('[data-record-filter-toggle]').getAttribute('aria-expanded')"), "true", "Person filters did not open from keyboard");
    await cdp.evaluate("document.querySelector('[data-record-filter-close]').click()");
    assert.equal(await cdp.evaluate("document.activeElement?.hasAttribute('data-record-filter-toggle')"), true, "Person filter close failed to restore keyboard focus");
  }
  await cdp.send("Emulation.clearDeviceMetricsOverride");

  const zoomBrowser = await launchChrome(origin, { zoomFactor: 2 });
  let zoom200;
  try {
    await navigate(zoomBrowser.cdp, `${origin}/esplora/`);
    await waitFor(
      zoomBrowser.cdp,
      "document.querySelector('.results-count')?.textContent?.includes('risultat')",
      "Explore did not hydrate at exact 200% browser zoom",
    );
    zoom200 = await zoomBrowser.cdp.evaluate(`({
      innerWidth,
      outerWidth,
      devicePixelRatio,
      visualScale: visualViewport.scale,
      scrollWidth: document.documentElement.scrollWidth,
      filterHeight: document.querySelector('.filter-button').getBoundingClientRect().height,
      searchWidth: document.querySelector('#client-search').getBoundingClientRect().width
    })`);
    assert.equal(zoom200.outerWidth, 1280, `unexpected outer width at 200% browser zoom: ${JSON.stringify(zoom200)}`);
    assert.equal(zoom200.innerWidth, 640, `200% browser zoom did not halve CSS viewport: ${JSON.stringify(zoom200)}`);
    assert.equal(zoom200.devicePixelRatio, 2, `200% browser zoom did not double devicePixelRatio: ${JSON.stringify(zoom200)}`);
    assert.equal(zoom200.visualScale, 1, `200% browser zoom was replaced by pinch/page scaling: ${JSON.stringify(zoom200)}`);
    assert(zoom200.scrollWidth <= zoom200.innerWidth + 1, `exact 200% browser zoom has horizontal page overflow: ${JSON.stringify(zoom200)}`);
    assert(zoom200.filterHeight >= 44, `200% browser zoom filter target below 44px: ${zoom200.filterHeight}`);
    assert(zoom200.searchWidth > 0, "search input disappeared at exact 200% browser zoom");
    for (const [family, route] of dp422Families) {
      if (!route) continue;
      await navigate(zoomBrowser.cdp, `${origin}${route}`);
      const width = await zoomBrowser.cdp.evaluate("({ viewport: innerWidth, scrollWidth: document.documentElement.scrollWidth })");
      assert.equal(width.viewport, 640, `${family}: browser must stay at exact 200% zoom`);
      assert(width.scrollWidth <= width.viewport + 1, `${family}: horizontal overflow at exact 200% zoom: ${JSON.stringify(width)}`);
      await dp422Screenshot(zoomBrowser.cdp, family, "zoom200");
    }
  } finally {
    await zoomBrowser.close();
  }

  assert.deepEqual(externalRequests, [], `browser made external/provider requests: ${externalRequests.join(", ")}`);
  console.log(JSON.stringify({
    status: "PASS",
    search_records: searchIndex.records.length,
    routes_scanned: scanRoutes.length,
    external_requests: externalRequests.length,
    reduced_motion: motion,
    reflow_200_equivalent: reflow,
    browser_zoom_200_exact: zoom200,
    phone,
    dp422_visual_matrix: dp422Matrix,
    screenshots: { mobileShot, personShot, topicShot },
    umami_privacy_consumer: umamiPrivacyProof,
  }, null, 2));
} finally {
  await browser.close();
  // A renderer may outlive Chrome's DevTools browser target briefly; its
  // keep-alive connection must not leave the test server hanging in CI.
  server.closeAllConnections();
  await new Promise((resolve) => server.close(resolve));
}
}

await runBrowserChecks();
