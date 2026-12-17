import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

const [base, source, store, chromePath, work, docId, slug] = process.argv.slice(2);
const root = join(store, docId);
const profile = join(work, "chrome");
const chrome = spawn(chromePath, [
  "--headless=new", "--no-first-run", "--disable-background-networking",
  "--disable-component-update", "--disable-sync", "--remote-debugging-port=0", "--no-proxy-server",
  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost, EXCLUDE 127.0.0.1",
  "--user-data-dir=" + profile, "--window-size=1280,900", "about:blank",
], { stdio: "ignore" });

async function until(fn, name, timeout = 18000, delay = 10) {
  const end = performance.now() + timeout;
  let last;
  while (performance.now() < end) {
    try {
      const result = await fn();
      if (result) return result;
    } catch (error) {
      last = error;
    }
    await sleep(delay);
  }
  throw new Error("Timed out waiting for " + name + (last ? ": " + last.message : ""));
}

class Page {
  constructor(target) {
    this.id = target.id;
    this.socket = new WebSocket(target.webSocketDebuggerUrl);
    this.counter = 0;
    this.requests = new Map();
    this.outbound = [];
    this.errors = [];
    this.socket.addEventListener("message", (event) => {
      const response = JSON.parse(event.data);
      if (response.method === "Network.requestWillBeSent") {
        const url = response.params.request.url;
        if (url.startsWith("http") && !url.startsWith(base + "/")) this.outbound.push(url);
      }
      if (response.method === "Runtime.exceptionThrown") {
        this.errors.push(response.params.exceptionDetails.exception?.description);
      }
      const pending = this.requests.get(response.id);
      if (!pending) return;
      this.requests.delete(response.id);
      if (response.error) pending.reject(new Error(response.error.message));
      else pending.resolve(response.result);
    });
    this.ready = new Promise((resolve, reject) => {
      this.socket.addEventListener("open", resolve, { once: true });
      this.socket.addEventListener("error", reject, { once: true });
    });
  }

  async command(method, params = {}) {
    await this.ready;
    const id = ++this.counter;
    return new Promise((resolve, reject) => {
      this.requests.set(id, { resolve, reject });
      this.socket.send(JSON.stringify({ id, method, params }));
    });
  }

  async evaluate(expression) {
    const { result, exceptionDetails } = await this.command("Runtime.evaluate", {
      expression, returnByValue: true, awaitPromise: true,
    });
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description || exceptionDetails.text);
    return result.value;
  }

  async go(path) {
    const result = await this.command("Page.navigate", { url: base + path });
    assert.ok(!result.errorText, result.errorText);
  }
}

async function run() {
  const port = await until(async () => (
    await readFile(join(profile, "DevToolsActivePort"), "utf8")
  ).split("\n")[0], "Chrome debugging endpoint", 10000);
  const debuggerUrl = "http://127.0.0.1:" + port;
  async function newPage() {
    const target = await fetch(debuggerUrl + "/json/new?about:blank", { method: "PUT" }).then((r) => r.json());
    const page = new Page(target);
    await Promise.all(["Page.enable", "Runtime.enable", "Network.enable"].map((m) => page.command(m)));
    return page;
  }
  async function api(path) {
    const response = await fetch(base + path);
    assert.equal(response.status, 200);
    return response.json();
  }

  const version = await fetch(debuggerUrl + "/json/version").then((r) => r.json());
  const page = await newPage();
  assert.equal((await fetch(base + "/")).status, 200);
  await page.go("/");
  await until(async () => {
    if (await page.evaluate("Boolean(document.querySelector('#pdf-file') && document.readyState === 'complete')")) return true;
    throw new Error(await page.evaluate("location.href + ' ' + document.title + ' ' + document.readyState"));
  }, "bookshelf file input");
  const { root: dom } = await page.command("DOM.getDocument");
  const { nodeId } = await page.command("DOM.querySelector", { nodeId: dom.nodeId, selector: "#pdf-file" });
  const beginUpload = performance.now();
  await page.command("DOM.setFileInputFiles", { nodeId, files: [source] });
  await until(() => page.evaluate('Boolean(document.querySelector(".listing li a"))'), "uploaded table of contents");
  const toc = performance.now() - beginUpload;
  const meta = JSON.parse(await readFile(join(root, "meta.json"), "utf8"));
  const chapter = meta.chapters.find((c) => c.slug === slug);
  const chapterPath = "/read/" + docId + "/" + slug;
  assert.equal(meta.page_count, 1004);
  const beforeFirstImage = performance.now();
  await page.go(chapterPath);
  await until(() => page.evaluate(`(() => {
    const img = document.querySelector('article [data-slot] img');
    return img?.naturalWidth > 0 && img.getBoundingClientRect().top < innerHeight;
  })()`), "first original page image", 2500);
  const image = performance.now() - beforeFirstImage;
  const indexing = await readFile(join(root, "links.json")).then(() => false, () => true);
  const languageBefore = await page.evaluate("document.documentElement.lang");
  assert.equal(languageBefore, "en");
  console.log(`browser=${version.Browser} pages=1004 largest_chapter_pages=${chapter.end_page - chapter.start_page + 1} toc_ms=${toc.toFixed(1)} first_image_ms=${image.toFixed(1)} indexes_in_progress=${indexing}`);

  const apiDoc = "/api/docs/" + docId;
  for (const [printed, physical] of [["i", 2], ["xviii", 19], ["1", 20], ["100", 119]]) {
    const [match] = await api(apiDoc + "/resolve-page?kind=printed&q=" + printed);
    assert.equal(match.page, physical);
    const [inverse] = await api(apiDoc + "/resolve-page?kind=physical&q=" + physical);
    assert.equal(inverse.label, printed);
  }
  console.log("printed_physical_roundtrips=4 roman_endpoints=2 arabic_endpoints=2");

  const first = chapter.start_page;
  const target = first + 50;
  await until(async () => (await api("/__track_a")).timeline.some(([n]) => n === first),
    "initial parser dispatch", 25000);
  for (let n = first + 10; n <= target; n += 10) {
    await page.evaluate(`window.scrollBy({top:document.getElementById('page-${n}').getBoundingClientRect().top - 48,behavior:'instant'})`);
    await sleep(24);
  }
  const anchorBefore = await page.evaluate(`({
    top: document.querySelector('#page-${target}').getBoundingClientRect().top, scroll: scrollY,
    oldHeight: document.querySelector('#page-${first}').getBoundingClientRect().height
  })`);
  await until(() => page.evaluate(`Boolean(document.querySelector('article a#page-${first}'))`),
    "first page replaced above viewport");
  const anchorAfter = await page.evaluate(`({
    top: document.querySelector('#page-${target}').getBoundingClientRect().top, scroll: scrollY
  })`);
  const drift = Math.abs(anchorAfter.top - anchorBefore.top);
  const deltaHeight = Math.abs(anchorAfter.scroll + anchorAfter.top - anchorBefore.scroll - anchorBefore.top);
  const timeline = await until(async () => {
    const record = await api("/__track_a");
    assert.equal(record.remote_enabled, false);
    return record.timeline.some(([n]) => n === target) && record.timeline;
  }, "jump target dispatched");
  const firstJump = timeline.findIndex(([n]) => n === target);
  const oldWindow = timeline.slice(1, firstJump).filter(([n]) => n < target - 1);
  console.log(`jump=${first}->${target} preempted_old_window=${oldWindow.length === 0} dispatch_before_target=${timeline.slice(0, firstJump).map(([n]) => n).join(",")} anchor_before_y=${anchorBefore.top.toFixed(2)} anchor_after_y=${anchorAfter.top.toFixed(2)} above_change_px=${deltaHeight.toFixed(2)} drift_px=${drift.toFixed(2)}`);

  const links = JSON.parse(await readFile(join(root, "links.json"), "utf8"));
  const index = JSON.parse(await readFile(join(root, "textlayer.json"), "utf8"));
  assert.equal(index.chapter_languages[slug], languageBefore);
  console.log(`first_screen_lang=${languageBefore} stable_after_index=true`);
  const shared = meta.chapters[4];
  assert.equal(shared.start_page, meta.chapters[3].end_page);
  const real = Object.values(links.pages).flat().find((link) => link.target?.page === shared.start_page);
  assert.ok(real);
  const jumpUrl = base + "/read/" + docId + "/@p" + shared.start_page;
  const redirect = async (y) => (await fetch(jumpUrl + "?y=" + y, { redirect: "manual" })).headers.get("location");
  const beforeParse = await redirect(real.target.y ?? 0);
  assert.ok(beforeParse?.includes("/" + shared.slug + "#page-"));
  assert.equal(await page.evaluate(`fetch('${apiDoc}/reparse', {
    method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({chapter_slug:${JSON.stringify(shared.slug)},page:${shared.start_page}})
  }).then(r=>r.status)`), 200);
  await until(async () => (await redirect(.15))?.includes("/" + meta.chapters[3].slug + "#page-"),
    "parsed boundary points above heading to previous chapter");
  const later = await redirect(.70);
  assert.ok(later?.includes("/" + shared.slug + "#page-"));
  console.log(`shared_boundary_page=${shared.start_page} real_bookmark_y=${links.bookmark_y[shared.slug]} real_annotation_redirect=true parsed_replay_above_and_below_route_to_distinct_chapters=true`);

  await until(() => page.evaluate(`Boolean(document.querySelector('article a#page-${target}'))`),
    "jump target finalized");
  const clones = await page.evaluate(`(async () => {
    const { anchors, envelopes, viewportPage } = await import("/static/reader_pages.mjs");
    const article = document.querySelector("article");
    const original = article.querySelector("a#page-${target}");
    const snapshot = () => ({ ranges: envelopes(article), current: viewportPage(article) });
    const before = snapshot();
    // The synthetic target shrinks to one paragraph, so a neighbor may dominate.
    const visible = before.ranges.map(({page, start, end}) => ({
      page, pixels: Math.max(0, Math.min(innerHeight, end) - Math.max(0, start)),
    })).sort((a,b) => b.pixels - a.pixels);
    const wrapper = document.createElement("span");
    wrapper.className = "immersive-translate-target-wrapper";
    wrapper.style.cssText = "position:fixed;top:75vh";
    wrapper.append(original.cloneNode(true));
    const extra = original.cloneNode(true);
    extra.style.cssText = "position:fixed;top:90vh";
    article.prepend(wrapper);
    article.append(extra);
    const link = document.createElement("a");
    link.href = "#page-${target}";
    document.body.append(link);
    try {
      const after = snapshot();
      const nextFrame = () => new Promise(resolve => requestAnimationFrame(resolve));
      const displace = () => {
        window.scrollBy({ top: 350, behavior: "instant" });
        return original.getBoundingClientRect().top;
      };
      const beforeHash = displace();
      const changed = new Promise(resolve => addEventListener("hashchange", resolve, { once: true }));
      location.hash = link.hash;
      await changed;
      await nextFrame();
      const afterHash = original.getBoundingClientRect().top;
      const beforeRepeat = displace();
      link.click();
      await nextFrame();
      await nextFrame();
      return {
        beforeHash, afterHash, beforeRepeat, afterRepeat: original.getBoundingClientRect().top,
        margin: parseFloat(getComputedStyle(original).scrollMarginTop),
        hash: location.hash,
        duplicateFirst: document.getElementById(original.id) !== original,
        selectedOriginal: anchors(article).get(${target}) === original,
        unchanged: JSON.stringify(before) === JSON.stringify(after),
        count: after.ranges.length, page: after.current.page, dominant: visible[0],
      };
    } finally {
      link.remove();
      wrapper.remove();
      extra.remove();
    }
  })()`);
  console.log("translation_clones=" + JSON.stringify(clones));
  assert.ok(clones.duplicateFirst && clones.selectedOriginal && clones.unchanged);
  assert.equal(clones.hash, "#page-" + target);
  assert.ok(clones.beforeHash < -100 && clones.beforeRepeat < -100);
  assert.equal(clones.margin, 60);
  assert.ok(Math.abs(clones.afterHash - clones.margin) < 2 && Math.abs(clones.afterRepeat - clones.margin) < 2);
  assert.ok(clones.dominant.pixels > 0);
  assert.equal(clones.page, clones.dominant.page);
  assert.equal(clones.count, chapter.end_page - chapter.start_page + 1);
  const restorePage = target + 10;
  await page.evaluate(`window.scrollBy({top:document.getElementById('page-${restorePage}').getBoundingClientRect().top + 18,behavior:'instant'})`);
  const storage = JSON.stringify("readweb-progress:" + docId);
  const saved = await until(() => page.evaluate(`(() => {
    const progress=JSON.parse(localStorage.getItem(${storage}));
    return progress && progress.page===${restorePage} ? progress : null;
  })()`),
    "client progress saved");
  const beforeClose = await page.evaluate(`(() => {
    const el=document.getElementById('page-${saved.page}');
    return { top: el.getBoundingClientRect().top, view: innerHeight };
  })()`);
  await fetch(debuggerUrl + "/json/close/" + page.id);
  page.socket.close();
  const resumed = await newPage();
  await resumed.go(chapterPath);
  await until(() => resumed.evaluate("scrollY > 300"), "restored chapter position");
  const afterClose = await resumed.evaluate(`document.getElementById('page-${saved.page}').getBoundingClientRect().top`);
  const restoreError = Math.abs(afterClose - beforeClose.top);
  console.log(`progress_page=${saved.page} progress_restore_error_px=${restoreError.toFixed(2)} viewport_px=${beforeClose.view} external_browser_requests=${page.outbound.length + resumed.outbound.length}`);
  for (const width of [640, 390]) {
    await resumed.command("Emulation.setDeviceMetricsOverride", {
      width, height: 844, deviceScaleFactor: 1, mobile: true,
    });
    await until(() => resumed.evaluate(`(() => {
      const drawer = document.querySelector(".rail-drawer");
      return drawer.querySelector(".reader-rail") && !drawer.open && !drawer.getClientRects().length;
    })()`), "closed drawer removed from flow");
    const edges = await resumed.evaluate(`[".chapter-heading", "article"].map(selector => {
      const { left, right } = document.querySelector(selector).getBoundingClientRect();
      return [left, right];
    })`);
    console.log("mobile_width=" + width + " drawer_closed=true heading_article=" + JSON.stringify(edges));
    assert.deepEqual(edges[0], edges[1]);
    assert.ok(edges[0][0] > 0 && edges[0][1] < width);
  }
  resumed.socket.close();
  assert.ok(toc < 2000 && image < 500 && indexing);
  assert.ok(oldWindow.length === 0);
  assert.ok(deltaHeight > 300 && drift < 2);
  assert.ok(restoreError < beforeClose.view);
  assert.deepEqual([...page.outbound, ...resumed.outbound], []);
  assert.deepEqual([...page.errors, ...resumed.errors], []);
}

try {
  await run();
} finally {
  chrome.kill("SIGTERM");
}
