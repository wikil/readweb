const dialog = document.querySelector("dialog");
document.addEventListener("click", (event) => {
  const link = event.target.closest("[data-source]");
  if (!link) return;
  event.preventDefault();
  dialog.querySelector("img").src = link.dataset.source;
  const box = dialog.querySelector(".original span");
  box.hidden = !link.dataset.bbox;
  if (!box.hidden) {
    const [l, t, r, b] = link.dataset.bbox.split(",").map(Number);
    Object.assign(box.style, {
      left: l * 100 + "%",
      top: t * 100 + "%",
      width: (r - l) * 100 + "%",
      height: (b - t) * 100 + "%",
    });
  }
  dialog.showModal();
});

// Serialize the selected range without touching the live article or extension annotations.
document.addEventListener("copy", (event) => {
  const selection = window.getSelection();
  if (!selection.rangeCount || selection.isCollapsed) return;
  const range = selection.getRangeAt(0);
  const article = document.querySelector("article");
  if (!article.contains(range.commonAncestorContainer)) return;
  const copy = range.cloneRange();
  for (const end of ["start", "end"]) {
    const node = copy[end + "Container"];
    const math = (node.nodeType === 1 ? node : node.parentElement)?.closest(
      "[data-latex]",
    );
    if (math) {
      if (end === "start") copy.setStartBefore(math);
      else copy.setEndAfter(math);
    }
  }
  const fragment = copy.cloneContents();
  const formulae = fragment.querySelectorAll("[data-latex]");
  if (!formulae.length) return;
  formulae.forEach((el) => {
    const isDisplay = el.classList.contains("eq-body");
    el.replaceWith(isDisplay ? "$$" + el.dataset.latex + "$$" : "$" + el.dataset.latex + "$");
  });
  fragment
    .querySelectorAll("p, h1, h2, h3, li, pre, figure, tr")
    .forEach((el) => el.append("\n"));
  event.clipboardData.setData("text/plain", fragment.textContent.trimEnd());
  event.preventDefault();
});
