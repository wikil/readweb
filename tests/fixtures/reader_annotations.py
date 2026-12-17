"""Hand-authored synthetic OCR variants, stitched paragraph and delayed slot."""

import re

from fixtures.reader_toc import book, render

META = book([], count=10, short=20)
SLUG = META.chapters[0].slug
API = f"/api/docs/{META.doc_id}/annotations"
START = f"/read/{META.doc_id}/{SLUG}"
SLOT = '<section class="slice-placeholder" data-slot="p0003:full" id="page-3" data-pages="3" style="height:1100px"></section>'
UNLOCK = '<a class="page-marker" id="page-3" data-page="3"></a><p id="p0003-b01" data-page="3">Here is the deferred quote for tomorrow.</p><p id="p0003-b02" data-page="3" style="height:1050px">Afterword</p>'
MATH = '<span class="math-inline" data-latex="x^2"><math><msup><mi>x</mi><mn>2</mn></msup></math></span>'
BODY = f"""
<a class="page-marker" data-page="1" id="page-1"></a>
<p id="p0001-b01" data-page="1">Alpha original words before {MATH} after formula.</p>
<p id="p0001-b02" data-page="1">More selected words and a <a href="#page-1">link</a>.</p>
<figure class="equation" id="p0001-b03" data-page="1"><span class="eq-body" data-latex="z"><math><mi>z</mi></math></span><span class="eq-tag">12</span><button data-source="/original">Not quoted</button></figure>
<p id="p0001-b04" data-page="1">Stitched across<a class="page-marker" data-page="2" id="page-2"></a> two pages together.</p>
<p id="p0002-b01" data-page="2" style="height:1000px">Before unresolved</p>
{SLOT}
<p id="p0004-b01" data-page="4">Beyond unresolved</p>
<section class="slice-placeholder" id="page-5">Unstructured</section>
<p id="p0006-b01" data-page="6">End paragraph</p>
"""
HEADINGS = "".join(f"<h{i}>H{i}</h{i}>" for i in range(1, 7))
SERIAL = f"""<article>{HEADINGS}<p>Test {MATH}<font class="immersive-translate-target">wrong</font></p><aside class="notice">warning</aside><section class="slice-placeholder">hidden</section><a class="page-marker">page</a><figure class="equation"><span class="eq-body" data-latex="z">formula</span><span class="eq-tag">tag</span><button>button</button></figure></article>"""


def html(body=BODY):
    return re.sub(
        r"(<article [^>]+>).*?</article>",
        lambda m: m[1] + body + "</article>",
        render(META, META.chapters[0], {}),
        flags=re.S,
    )


def payload(text, page=1):
    return {
        "chapter_slug": SLUG,
        "page_start": page,
        "page_end": page,
        "quote": {"exact": text, "exact_latex": text},
    }


def performance_book():
    rows = []
    pages = []
    for n in range(1, 11):
        chunks = [f'<a class="page-marker" data-page="{n}" id="page-{n}"></a>']
        for i in range(100):
            k = (n - 1) * 100 + i
            quote = f"Sample number {k:04d}."
            chunks.append(
                f'<p id="p{n:04}-b{i:02}" data-page="{n}">Before the {quote} After the example.</p>'
            )
            rows.append(
                {
                    **payload(quote, n),
                    "id": f"ann_{k:012x}",
                    "target": {"page_offset": i * 100},
                    "color": "yellow",
                    "note": "",
                    "rev": 1,
                }
            )
        pages.append("".join(chunks))
    return rows, pages
