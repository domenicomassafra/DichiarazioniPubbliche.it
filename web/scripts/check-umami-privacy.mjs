import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

export async function createUmamiPrivacyProbe(scriptPath) {
  const script = scriptPath ? await readFile(scriptPath) : null;
  const payloads = [];

  return {
    async handle(req, res, pathname) {
      if (!script) return false;
      if (req.method === "GET" && pathname === "/__umami_privacy_probe__/") {
        const html = `<!doctype html><html><head><title>Umami privacy probe</title></head><body><main>Local analytics privacy test</main><script defer src="/__umami/script.js" data-website-id="e12c1b81-1786-42c7-a0ce-7e53a5ec0669" data-exclude-search="true" data-exclude-hash="true"></script></body></html>`;
        res.writeHead(200, { "content-type": "text/html; charset=utf-8", "cache-control": "no-store" });
        res.end(html);
        return true;
      }
      if (req.method === "GET" && pathname === "/__umami/script.js") {
        res.writeHead(200, { "content-type": "text/javascript; charset=utf-8", "cache-control": "no-store" });
        res.end(script);
        return true;
      }
      if (req.method === "POST" && pathname === "/__umami/api/send") {
        let body = "";
        for await (const chunk of req) body += chunk;
        payloads.push(JSON.parse(body));
        res.writeHead(200, { "content-type": "application/json; charset=utf-8", "cache-control": "no-store" });
        res.end(JSON.stringify({ cache: null }));
        return true;
      }
      return false;
    },

    async run({ cdp, origin, navigate, waitFor, sleep }) {
      if (!script) return null;
      const referrerOverride = await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
        source: `Object.defineProperty(Document.prototype, "referrer", { configurable: true, get: () => "https://referrer.example.test/origin?query=synthetic-referrer-query#synthetic-referrer-hash" });`,
      });
      try {
        await navigate(cdp,
          `${origin}/__umami_privacy_probe__/?q=synthetic-current-query&tipo=synthetic-current-filter#synthetic-current-hash`,
        );
      } finally {
        await cdp.send("Page.removeScriptToEvaluateOnNewDocument", { identifier: referrerOverride.identifier });
      }
      await waitFor(cdp, "Boolean(window.umami)", "installed Umami script did not initialize in the local browser probe");
      const payloadDeadline = Date.now() + 6000;
      while (payloads.length === 0 && Date.now() < payloadDeadline) await sleep(50);
      assert(payloads.length > 0, "installed Umami script sent no pageview payload to the local probe");
      const serializedPayloads = JSON.stringify(payloads);
      for (const sentinel of [
        "synthetic-current-query", "synthetic-current-filter", "synthetic-current-hash",
        "synthetic-referrer-query", "synthetic-referrer-hash",
      ]) {
        assert.equal(serializedPayloads.includes(sentinel), false,
          `installed Umami payload leaked synthetic URL/referrer component: ${sentinel}`);
      }
      const firstPayload = payloads[0].payload;
      assert(firstPayload?.url, "Umami pageview payload omitted the current page URL");
      assert(firstPayload?.referrer, "Umami pageview payload omitted the synthetic referrer");
      assert.equal(new URL(firstPayload.url).search, "", "Umami current page URL retained search parameters");
      assert.equal(new URL(firstPayload.url).hash, "", "Umami current page URL retained its fragment");
      assert.equal(new URL(firstPayload.referrer).search, "", "Umami referrer retained search parameters");
      assert.equal(new URL(firstPayload.referrer).hash, "", "Umami referrer retained its fragment");
      return {
        status: "PASS",
        implementation: "installed Umami script.js",
        payloads_captured_locally: payloads.length,
        current_url: firstPayload.url,
        referrer: firstPayload.referrer,
        synthetic_query_filter_hash_values_absent: true,
      };
    },
  };
}
