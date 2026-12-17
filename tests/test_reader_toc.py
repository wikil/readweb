import pytest
from bs4 import BeautifulSoup
from fixtures.reader_toc import batches, book, entry, ready, render

from readweb.renderer.render import book_toc


def dom(html):
    return BeautifulSoup(html, "html5lib")


def test_shared_page_ownership_and_ssr_sse_convergence():
    meta = book()
    first, second = meta.chapters
    before = {1: ready(1, "First", "Extra heading")}
    after = {**before, 3: ready(3, "Closing section", "Second")}
    page = dom(render(meta, first, after))
    assert not page.select("main :is(nav,.reader-rail,.reader-bar)")
    assert page.select_one('.reader-bar.notranslate[translate="no"] > .reader-controls')
    assert page.select_one(".reader-bar > #reader-notice[hidden]")
    assert page.select_one('.reader-rail[translate="no"] nav[translate="no"]')
    assert not page.select("#book-toc a")
    links = page.select_one("template#book-toc-template").find_all("a")
    assert [link["href"] for link in links] == [
        f"/read/{meta.doc_id}/{first.slug}#page-1",
        f"/read/{meta.doc_id}/{first.slug}#page-3",
        f"/read/{meta.doc_id}/{second.slug}#page-3",
    ]
    assert [a.text for a in page.select("#chapter-toc a")] == [
        "First",
        "Closing section",
    ]
    assert page.select_one('#chapter-toc [data-toc="1"]')["href"] == "#page-3"
    assert page.select_one("#p0001-b01")["data-toc"] == "0"
    assert not page.select_one("#p0001-b03").has_attr("data-toc")
    assert not page.select_one("#p0003-b03")
    (change,) = batches(meta, first, before, after)
    assert change["replace_slots"] == ["p0003:full"]
    heading = dom(change["html"]).select_one("#p0003-b01")
    assert heading["data-toc"] == "1" and heading == page.select_one("#p0003-b01")
    other = dom(render(meta, second, after))
    assert other.select_one("#p0003-b03")["data-toc"] == "2"
    assert not other.select_one("#p0003-b01")
    assert other.select_one("#chapter-toc")["data-source-kind"] == "headings"


def test_frozen_downward_split_and_group_fallback():
    meta = book(
        [
            entry(
                "Root",
                2,
                children=[
                    entry("Part A", 3, 2, [entry("At end", 6, 3)]),
                    entry("Part B", 6, 2, [entry("Within", 7, 3)]),
                ],
            ),
            entry("Next", 8),
        ],
        count=9,
        maximum=5,
    )
    front, root, a, b, nxt = meta.chapters
    assert front.kind == "frontmatter"
    assert [row.slug for row in book_toc(meta)] == [
        x.slug for x in [front, root, a, a, b, b, nxt]
    ]
    meta = book([])
    assert [(row.slug, row.page) for row in book_toc(meta)] == [
        (c.slug, c.start_page) for c in meta.chapters
    ]
    assert not dom(render(meta, meta.chapters[0], {})).select("#chapter-toc a")


@pytest.mark.parametrize("toc", [[], [entry("Matched", 2)]])
def test_fallback_orders_all_headings_by_page_then_dom(toc):
    meta = book(toc, short=40)
    page = dom(
        render(
            meta,
            meta.chapters[0],
            {
                2: ready(2, "Before", "Matched", "After"),
                1: ready(1, "Start <tag>"),
            },
        )
    )
    assert [a.text for a in page.select("#chapter-toc a")] == [
        "Start <tag>",
        "Before",
        "Matched",
        "After",
    ]
    assert not page.select("#chapter-toc tag, .rail-scope, #book-toc-template")
    assert [li["style"] for li in page.select("#chapter-toc li")] == [
        "--depth: 0",
        "--depth: 0",
        "--depth: 1",
        "--depth: 2",
    ]


def test_one_to_one_matches_prefer_exact_headings_over_fuzzy_prefixes():
    meta = book([entry("Intro", 1), entry("Introduction", 1)], short=40)
    page = dom(
        render(meta, meta.chapters[0], {1: ready(1, "Introduction", "Intro", "Intro")})
    )
    assert [h.get("data-toc") for h in page.select("article :is(h2,h3,h4)")] == [
        "1",
        "0",
        None,
    ]


def test_duplicate_child_title_does_not_consume_next_root_on_shared_page():
    meta = book(
        [entry("Start", 1, children=[entry("Review", 3, 2)]), entry("Review", 3)]
    )
    first, second = meta.chapters
    assert [b.slug for b in book_toc(meta)] == [first.slug, first.slug, second.slug]


def test_promoted_child_cannot_be_claimed_by_another_root_on_shared_page():
    summary_entry = entry("Summary", 4, 2)
    meta = book(
        [
            entry("Part 1", 1, children=[summary_entry]),
            entry("Part 2", 4, children=[summary_entry, entry("Detail", 7, 2)]),
        ],
        count=10,
        maximum=5,
    )
    first, second, summary, detail = meta.chapters
    assert [b.slug for b in book_toc(meta)] == [
        first.slug,
        first.slug,
        second.slug,
        summary.slug,
        detail.slug,
    ]
    page = dom(render(meta, first, {}))
    assert [a.text for a in page.select("#chapter-toc a")] == ["Part 1", "Summary"]
    links = page.select_one("#book-toc-template").find_all("a")
    assert links[1]["href"] == f"/read/{meta.doc_id}/{first.slug}#page-4"
    assert links[3]["href"] == f"/read/{meta.doc_id}/{summary.slug}#page-4"


def test_frontmatter_link_depth_and_navigation_landmark():
    meta = book([entry("Root", 2, 3, [entry("Child", 3, 4)])])
    front, root = meta.chapters
    page = dom(render(meta, root, {2: ready(2, "Root")}))
    template = page.select_one("#book-toc-template")
    assert [a["data-slug"] for a in template.find_all("a")] == [
        front.slug,
        root.slug,
        root.slug,
    ]
    assert template.find("a")["href"] == f"/read/{meta.doc_id}/{front.slug}#page-1"
    assert [li["style"] for li in template.find_all("li")] == [
        "--depth: 0",
        "--depth: 0",
        "--depth: 1",
    ]
    assert page.select_one("#p0002-b01")["data-toc"] == "0"
    assert page.select_one('#toc-panel[role="tabpanel"] > nav:not([role])')
    assert not page.select('.reader-rail button:not([type="button"])')


def test_static_snapshot_skips_blank_headings_and_preserves_chapter():
    meta = book([], short=40)
    page = dom(
        render(
            meta, meta.chapters[0], {1: ready(1, "  \t ", "Nonblank")}, workbench=False
        )
    )
    assert page.select_one('article[data-chapter="full"]:not([data-doc])')
    assert [a.text for a in page.select("#chapter-toc a")] == ["Nonblank"]
    assert page.select_one("#chapter-toc li")["style"] == "--depth: 0"


def test_promoted_child_and_following_root_can_have_identical_destinations():
    meta = book(
        [entry("Start", 1, children=[entry("Review", 6, 2)]), entry("Review", 6)],
        count=7,
        maximum=5,
    )
    first, child, last = meta.chapters
    assert [b.slug for b in book_toc(meta)] == [first.slug, child.slug, last.slug]
