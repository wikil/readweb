import re

from .models import Chapter, TocEntry


def chapters(
    count: int,
    toc: list[TocEntry],
    short: int = 40,
    maximum: int = 120,
    group: int = 20,
) -> tuple[str, list[Chapter]]:
    if count <= short:
        return "full@1", [
            Chapter(
                slug="full", kind="full", title="全文", start_page=1, end_page=count
            )
        ]
    roots = sorted(toc, key=lambda e: e.page)
    if not roots:
        return "pages@1", [
            Chapter(
                slug=f"p{start:04}-{end:04}",
                kind="pages",
                title=f"第 {start}–{end} 页",
                start_page=start,
                end_page=end,
            )
            for start in range(1, count + 1, group)
            for end in [min(start + group - 1, count)]
        ]
    entries: list[TocEntry] = []
    for i, entry in enumerate(roots):
        end = roots[i + 1].page if i + 1 < len(roots) else count
        entries.append(entry)
        if end - entry.page + 1 > maximum:
            entries.extend(
                sorted(
                    (
                        child
                        for child in entry.children
                        if entry.page <= child.page <= end
                    ),
                    key=lambda e: e.page,
                )
            )
    result: list[Chapter] = []
    if entries[0].page > 1:
        result.append(
            Chapter(
                slug="frontmatter",
                kind="frontmatter",
                title="前置页",
                start_page=1,
                end_page=entries[0].page,
            )
        )
    for i, entry in enumerate(entries):
        suffix = re.sub(r"[^\w]+", "-", entry.title.casefold()).strip("-")[:70]
        result.append(
            Chapter(
                slug=f"ch{i + 1:02}-{suffix}".rstrip("-"),
                kind="chapter",
                title=entry.title,
                start_page=entry.page,
                end_page=entries[i + 1].page if i + 1 < len(entries) else count,
                start_heading=entry.title,
            )
        )
    return "toc-l1@1", result
