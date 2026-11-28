// Render smoke test: runs a page's script against the real site/data files with a minimal
// fake DOM and fails if anything throws, or if rendered text contains NaN / undefined.
// Usage: node tests/render_smoke.mjs site/index.html [required-id ...]
import fs from "fs";
import path from "path";

const [page, ...required] = process.argv.slice(2);
const dataDir = path.join(path.dirname(page).replace(/[\\/]mini$/, ""), "data");
const html = fs.readFileSync(page, "utf8");
const js = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]).join("\n");

const written = new Map();      // element id -> last written text/html
const problems = [];
const mk = id => new Proxy({ id, style: {}, dataset: {}, value: 0,
  classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } } }, {
  get(t, k) {
    if (k in t) return t[k];
    if (k === "innerHTML" || k === "textContent" || k === "innerText") return written.get(t.id) || "";
    if (k === "querySelectorAll") return q => (q === "input" ? [mk(t.id + ":from"), mk(t.id + ":to")] : []);
    if (k === "querySelector" || k === "closest") return () => mk(t.id + ":child");
    if (k === "getBoundingClientRect") return () => ({ width: 640, height: 320 });
    if (k === "clientWidth" || k === "offsetWidth") return 640;
    if (k === "parentNode") return mk(t.id + ":parent");
    return () => {};             // addEventListener, setAttribute, appendChild, …
  },
  set(t, k, v) {
    if (k === "innerHTML" || k === "textContent" || k === "innerText") written.set(t.id, String(v));
    else t[k] = v;
    return true;
  },
});
const els = {};
globalThis.document = {
  getElementById: id => (els[id] ??= mk(id)), querySelectorAll: () => [], querySelector: () => mk("q"),
  createElement: () => mk("new"), addEventListener() {}, body: mk("body"), documentElement: mk("html"),
};
globalThis.window = globalThis;
globalThis.location = { search: "", hash: "", href: "https://example.test/" };
globalThis.addEventListener = () => {};
globalThis.matchMedia = () => ({ matches: false, addEventListener() {} });
globalThis.fetch = async url => {
  const name = String(url).split("?")[0].split("/").pop();
  const file = path.join(dataDir, name);
  if (!fs.existsSync(file)) return { ok: false, status: 404, json: async () => null };
  const body = JSON.parse(fs.readFileSync(file, "utf8"));
  return { ok: true, status: 200, json: async () => body };
};
process.on("unhandledRejection", e => { problems.push("unhandled error: " + (e && e.stack || e)); });
process.on("uncaughtException", e => { problems.push("uncaught error: " + (e && e.stack || e)); });

try { (0, eval)(js); } catch (e) { problems.push("script error: " + e.stack); }

setTimeout(() => {
  for (const [id, text] of written) {
    const plain = text.replace(/<[^>]*>/g, " ");
    for (const bad of ["NaN", "undefined", "[object Object]", "Infinity"])
      if (new RegExp(`(^|[^A-Za-z])${bad.replace(/[[\]]/g, "\\$&")}([^A-Za-z]|$)`).test(plain))
        problems.push(`#${id} shows "${bad}": ${plain.replace(/\s+/g, " ").trim().slice(0, 140)}`);
  }
  for (const id of required)
    if (!(written.get(id) || "").trim() || /^[–-]$/.test(written.get(id).trim())) problems.push(`#${id} is empty`);
  if (problems.length) {
    console.error(`render check FAILED for ${page}:\n- ` + problems.join("\n- "));
    process.exit(1);
  }
  console.log(`render check ok: ${page} (${written.size} elements rendered)`);
  process.exit(0);
}, 1500);
