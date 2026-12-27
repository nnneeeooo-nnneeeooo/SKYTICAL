// Build site/ first. Put Leaflet 1.9.4's dist/leaflet.{js,css} under LEAFLET.
// Run with Playwright installed: node benchmarks/radar_selection.js [baseline-ref]
// CHROME may point to a local executable. Every browser request is intercepted.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const assert = require("node:assert/strict");
const { chromium } = require("playwright");
const site = process.env.SITE || "site";
const leaflet = process.env.LEAFLET || ".";
const variants = {};
if (process.argv[2]) {
  variants.baseline = execFileSync("git", ["show", process.argv[2] + ":static/radar.js"], { encoding: "utf8" });
}

variants.worktree = fs.readFileSync("static/radar.js", "utf8");

async function timedRun(browser, code, count, throttle, network) {
  const errors = [];
  const page = await browser.newPage({ viewport: { width: 1366, height: 960 } });
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", route => {
    const url = new URL(route.request().url());
    if (url.href === "https://local.test/radar/") {
      return route.fulfill({ path: path.join(site, "radar/index.html") });
    }
    if (/^https:\/\/unpkg\.com\/leaflet@1\.9\.4\/dist\/leaflet\.(js|css)$/.test(url.href)) {
      return route.fulfill({ path: path.join(leaflet, path.basename(url.pathname)),
        headers: { "Access-Control-Allow-Origin": "*" } });
    }
    if (url.origin === "https://local.test" && /^\/assets\/[\w.-]+\.(css|js)$/.test(url.pathname)) {
      if (url.pathname === "/assets/radar.js") {
        return route.fulfill({ body: code, contentType: "application/javascript" });
      }
      return route.fulfill({ path: path.join(site, url.pathname) });
    }
    return route.abort();
  });
  await page.addInitScript(({ count, network }) => {
    const ac = Array.from({ length: count }, (_, i) => ({
      flight: "CAL" + (1000 + i), hex: (0xa00000 + i).toString(16), t: "A359",
      lat: 23.7 + (i % 31) / 100, lon: 120.9 + (i % 29) / 100,
      alt_baro: 36000, track: i % 360, seen_pos: 2, gs: 410,
    }));
    // Repeat a key outside the timed sample to exercise duplicate observations.
    ac.at(-1).hex = ac.at(-2).hex;
    window.fetch = async url => {
      if (String(url).includes("/radar.json")) return Response.json({ now: Date.now(), ac });
      if (String(url).includes("/photos/hex/")) {
        if (network === "slow") await new Promise(resolve => setTimeout(resolve, 250));
        if (network === "drop") throw new TypeError("offline");
        return Response.json({ photos: [] });
      }
      return new Response(null, { status: 404 });
    };
  }, { count, network });
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Emulation.setCPUThrottlingRate", { rate: throttle });
  await page.goto("https://local.test/radar/");
  await page.waitForSelector(".radar-list-item");
  const result = await page.evaluate(async ({ count, network }) => {
    const list = [...document.querySelectorAll(".radar-list-item")];
    if (list.length !== count) throw new Error("Missing flights");
    const original = L.Marker.prototype.setIcon;
    let icons = 0;
    L.Marker.prototype.setIcon = function (...args) {
      icons++;
      return original.apply(this, args);
    };
    const samples = [];
    const frame = () => new Promise(requestAnimationFrame);
    for (const item of list.slice(0, 13)) {
      await frame();
      icons = 0;
      const start = performance.now();
      item.click();
      const sync = performance.now() - start;
      await frame();
      await frame();
      const frames = performance.now() - start;
      // Leaflet keeps fading popups in the DOM. The new one is last.
      const photo = [...document.querySelectorAll(".radar-aircraft-photo")].at(-1);
      while (photo.getAttribute("aria-busy") === "true" && performance.now() - start < 2000) {
        await frame();
      }
      const settled = performance.now() - start;
      const match = s => [...document.querySelectorAll(s)];
      if (match(".radar-list-item.selected").length !== 1 ||
          match(".radar-list-item[aria-pressed=true]").length !== 1 ||
          !item.matches(".selected[aria-pressed=true]") ||
          match(".radar-plane.selected").length !== 1 ||
          match(".radar-popup-title").at(-1).textContent !== item.querySelector("strong").textContent ||
          photo.textContent !== (network === "drop" ? "實機照片暫時無法載入" : "暫無這架飛機的照片")) {
        throw new Error("Unexpected list, aircraft, popup or photo state");
      }
      samples.push({ icons, sync, frames, settled });
    }
    function checkSelection(expected) {
      const rows = [...document.querySelectorAll(".radar-list-item")];
      const planes = [...document.querySelectorAll(".radar-plane")];
      if (rows.length !== planes.length || expected.some(i => !rows[i])) throw new Error("Missing aircraft");
      rows.forEach((row, i) => {
        const active = expected.includes(i);
        if (row.classList.contains("selected") !== active ||
            row.getAttribute("aria-pressed") !== String(active) ||
            planes[i].classList.contains("selected") !== active ||
            (Number(planes[i].parentElement.style.zIndex) >= 1000) !== active) {
          throw new Error("Inconsistent selection at " + i);
        }
      });
    }
    // Reselect, select a duplicate pair, redraw, select on the map, then filter away.
    list[12].click();
    checkSelection([12]);
    list.at(-1).click();
    checkSelection([count - 2, count - 1]);
    document.getElementById("radar-callsign-icao").click();
    checkSelection([count - 2, count - 1]);
    document.querySelector(".radar-plane-wrap").click();
    checkSelection([0]);
    const search = document.getElementById("radar-search");
    search.value = "CAL1001";
    search.dispatchEvent(new Event("input"));
    if (document.querySelectorAll(".radar-list-item").length !== 1) throw new Error("Unexpected search");
    checkSelection([]);
    const measured = samples.slice(2);
    const median = key => measured.map(s => s[key]).sort((a, b) => a - b)[5];
    return Object.fromEntries(["icons", "sync", "frames", "settled"].map(k => [k, +median(k).toFixed(2)]));
  }, { count, network });
  await page.close();
  assert.deepEqual(errors, []);
  return result;
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME });
  try {
    console.log(browser.version());
    for (const config of [[50, 1, "local"], [200, 1, "local"], [1000, 1, "local"],
      [200, 4, "drop"], [200, 1, "slow"]]) {
      for (const [name, code] of Object.entries(variants)) {
        const result = await timedRun(browser, code, ...config);
        console.log(config, name, result);
        if (name === "worktree") assert.equal(result.icons, 2);
      }
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
