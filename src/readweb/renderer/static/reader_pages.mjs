// Keep section and span anchors for unresolved pages, including merged slots.
// Translation extensions can clone an inline marker before or after its source.
export function anchors(article) {
  const pages = new Map();
  for (const node of article.querySelectorAll('[id^="page-"]')) {
    if (!/^page-\d+$/.test(node.id) || node.closest(
      ".immersive-translate-target-wrapper, .immersive-translate-target-inner, immersive-translate-target",
    )) continue;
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
