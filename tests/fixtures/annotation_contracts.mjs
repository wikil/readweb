import { createIndex, extractNormalizedStream } from "/static/reader_annotations.mjs";
import { serializeRange } from "/static/reader_pages.mjs";

export function check(serial) {
  function assert(value, message) {
    if (!value) throw Error(message);
  }
  const doc = new DOMParser().parseFromString(serial, "text/html");
  const article = doc.querySelector("article");
  const range = doc.createRange();
  range.selectNodeContents(article);
  assert(serializeRange(range, { latex: true }) === "H1\nH2\nH3\nH4\nH5\nH6\nTest $x^2$\n$$z$$", "serialize");
  const f = '<span class="math-inline" data-latex="h"><math><mi>h</mi></math></span>';
  const atom = "\ufffc";
  function fixture(one, two) {
    const body = '<article><p data-page="1" id="first">' + one + '</p>' +
      (two ? '<p data-page="2" id="second">' + two + '</p>' : "") + "</article>";
    return new DOMParser().parseFromString(body, "text/html").querySelector("article");
  }
  const a = fixture("📝 hy-  phen   , here " + f + "  !", "end.");
  const r = a.ownerDocument.createRange();
  r.selectNodeContents(a);
  const streams = extractNormalizedStream(r);
  assert(streams.exact === "📝 hyphen, here" + atom + "! end.", "atomic " + streams.exact);
  assert(streams.exact_text === "📝 hyphen, here h! end.", "raw");
  let count = 0;
  function test(expected, one, exact, { text, prefix = "", suffix = "", offset, two } = {}) {
    const root = fixture(one, two);
    const index = createIndex(root);
    const result = index.anchor({
      page_start: 1, page_end: 1, quote: { exact, exact_text: text, prefix, suffix, exact_latex: "fake" },
      target: { page_offset: offset, start_block_id: "first" },
    });
    const start = result.range?.startContainer;
    const got = result.mode ? result.mode + ":" + (start.nodeType === 1 ? start : start.parentElement).id +
      ":" + result.range.startOffset : result.state;
    assert(expected === got, [expected, got, one, exact, offset].join(" | "));
    count++;
  }
  test("A:first:0", "Before " + f.replace("<math><mi>h</mi></math>", '<code class="math-error">broken</code>'),
    "Before" + atom, { text: "Before h" });
  test("B:first:0", "Before h", "Before" + atom, { text: "Before h", offset: 0 });
  test("B:first:0", "Before " + f, "Before h", { text: "Before h" });
  const fallback = text => '<span class="math-inline" data-latex="x"><code class="math-error">' +
    text + '</code></span>';
  test("B:first:0", "Before " + fallback("x  ") + " after", "Before x", { text: "Before x" });
  test("B:first:1", "Before" + fallback("  x") + " after", "x after", { text: "x after" });
  test("orphan", "Before " + fallback("x y"), "Before x", { text: "Before x" });
  test("orphan", fallback("y x") + " after", "x after", { text: "x after" });
  test("orphan", "Before h", "Before" + atom);
  test("orphan", "Before " + f.replace(">h<", ">hello<"), "Before h", { text: "Before h" });
  test("orphan", f, atom, { offset: 0 });
  test("orphan", "ab", "ab", { offset: 0 });
  test("orphan", "....ab", "ab", { prefix: "....", offset: 4 });
  test("orphan", "zab", "ab", { prefix: "z" });
  test("A:first:1", "zab", "ab", { prefix: "z", offset: 9 });
  test("orphan", "zab", "ab", { prefix: "z", offset: 10 });
  test("A:first:4", "abcdab", "ab", { prefix: "abcd" });
  test("orphan", "same same", "same", { offset: 0 });
  test("orphan", "same. same.", "same", { suffix: "." });
  test("A:second:4", "bad same", "same", { prefix: "yes ", two: "yes same" });
  test("orphan", "zsame zsame", "same", { prefix: "z" });
  test("orphan", "zsame zsame", "same", { prefix: "z", offset: 4 });
  test("A:first:7", "zsame zsame", "same", { prefix: "z", offset: 6 });
  test("orphan", "zsame zsame", "same", { prefix: "z", offset: 16 });
  test("orphan", "word " + f + " word " + f.replace(">h<", ">k<"), "word" + atom, { text: "word h", offset: 0 });
  test("orphan", "x h", atom, { text: "h", prefix: "x " });
  test("B:first:2", "x h", atom, { text: "h", prefix: "x ", offset: 2 });
  test("orphan", "one h one h", "one" + atom, { text: "one h", offset: 0 });
  test("B:first:8", "zwordh zwordh", "word" + atom, { text: "wordh", prefix: "z", offset: 7 });
  return count;
}
