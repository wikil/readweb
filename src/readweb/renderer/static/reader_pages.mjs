export const TRANSLATION_SELECTOR = [
  '[class*="immersive-translate-"]',
  "[data-immersive-translate-translation-element-mark]",
  "immersive-translate-target",
].join(", ");

export const EXCLUDED_SELECTOR = [
  ".notice", ".slice-placeholder", ".page-marker", ".equation button", ".eq-tag",
  TRANSLATION_SELECTOR,
].join(", ");

export function originalBlock(article, id) {
  return [...article.querySelectorAll("#" + CSS.escape(id))]
    .find(node => !node.closest(EXCLUDED_SELECTOR));
}

// Keep section and span anchors for unresolved pages, including merged slots.
// Translation extensions can clone an inline marker before or after its source.
export function anchors(article) {
  const pages = new Map();
  for (const node of article.querySelectorAll('[id^="page-"]')) {
    if (!/^page-\d+$/.test(node.id) || node.closest(TRANSLATION_SELECTOR)) continue;
    const page = Number(node.id.slice(5));
    if (!pages.has(page)) pages.set(page, node);
  }
  return pages;
}

export function envelopes(article) {
  const markers = [...anchors(article)].map(([page, node]) => ({
    page, start: node.getBoundingClientRect().top,
  }));
  return markers.map(({ page, start }, i) => {
    const end = markers[i + 1]?.start ?? article.getBoundingClientRect().bottom;
    return { page, start, end: Math.max(start + 1, end) };
  });
}

export function viewportPage(article) {
  const ranges = envelopes(article);
  const overlap = (r) => Math.max(0, Math.min(innerHeight, r.end) - Math.max(0, r.start));
  let result = ranges[0];
  for (const r of ranges) {
    if (overlap(r) > overlap(result)) result = r;
  }
  if (!result) return;
  const offset = -result.start / (result.end - result.start);
  return { page: result.page, page_offset: Math.min(1, Math.max(0, offset)) };
}

export function expandFormulae(range) {
  const copy = range.cloneRange();
  for (const end of ["start", "end"]) {
    const node = copy[end + "Container"];
    const math = (node.nodeType === 1 ? node : node.parentElement)?.closest("[data-latex]");
    if (!math) continue;
    if (end === "start") copy.setStartBefore(math);
    else copy.setEndAfter(math);
  }
  return copy;
}

// Walk original ancestors too. cloneContents alone loses an excluded wrapper
// when both boundaries lie inside it (or the parent of an equation button).
export function serializeRange(range, { latex = true } = {}) {
  const copy = expandFormulae(range);
  const root = copy.commonAncestorContainer;
  const element = root.nodeType === 1 ? root : root.parentElement;
  if (element?.closest(EXCLUDED_SELECTOR)) return "";
  const parts = [];
  function visit(node) {
    if (!copy.intersectsNode(node)) return;
    if (node.nodeType === 3) {
      if (node.parentElement?.matches("article") && !node.data.trim()) return;
      parts.push(node.data.slice(node === copy.startContainer ? copy.startOffset : 0,
        node === copy.endContainer ? copy.endOffset : undefined));
    } else if (node.nodeType === 1 && !node.matches(EXCLUDED_SELECTOR)) {
      if (latex && node.hasAttribute("data-latex")) {
        const delimiter = node.matches(".eq-body") ? "$$" : "$";
        parts.push(delimiter + node.dataset.latex + delimiter);
        return;
      }
      for (const child of node.childNodes) visit(child);
      if (node.matches("p,h1,h2,h3,h4,h5,h6,li,pre,figure,tr,aside")) parts.push("\n");
    }
  }
  visit(root);
  return parts.join("").trimEnd();
}
