"""Offline after browser installation: uv run --with playwright python tests/reader_toc_browser.py."""

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from fixtures.reader_toc import batches, book, entry, ready, render
from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "src/readweb/renderer/static"
ORIGIN = "http://127.0.0.1:17810"


def exercise(browser):
    meta = book()
    first, second = meta.chapters
    start = {1: ready(1, "First", "Unlisted title")}
    end = {**start, 3: ready(3, "Closing section", "Second")}
    paper = book([], short=40)
    full = paper.chapters[0]
    partial = {1: ready(1, *(f"Topic {i}" for i in range(1, 13)))}
    complete = {**partial, 2: ready(2, "Final topic")}
    prefix = f"/read/{meta.doc_id}/"
    long_book = book([entry(f"Chapter {i}", i) for i in range(1, 32)], count=33)
    last = long_book.chapters[-1]
    pages = {
        "/blank": render(paper, full, {1: ready(1, "  ", "Visible")}, workbench=False),
        "/snapshot": render(
            long_book,
            last,
            {
                31: ready(31, "Start", "  ", "Middle"),
                32: ready(32, "Later"),
                33: ready(33, "End"),
            },
            workbench=False,
        ),
        prefix + first.slug: render(meta, first, start),
        prefix + second.slug: render(meta, second, end),
        prefix + full.slug: render(paper, full, {}),
        "/warm": render(meta, first, end),
    }
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.set_default_timeout(4000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def serve(route):
        path = urlsplit(route.request.url).path
        if path in pages:
            route.fulfill(content_type="text/html; charset=utf-8", body=pages[path])
        elif path.startswith("/static/"):
            route.fulfill(
                content_type="text/css" if path.endswith(".css") else "text/javascript",
                path=STATIC / Path(path).name,
            )
        elif path.startswith("/api/"):
            route.fulfill(json={})
        elif path.startswith("/assets/"):
            route.fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="600" height="800"/>',
            )
        else:
            route.fulfill(status=404)

    page.route("**/*", serve)
    # Deterministic EventSource transport. Payloads come from the actual server diff.
    page.add_init_script("""window.unlocks = [];
    document.addEventListener('readweb:unlocked', e => unlocks.push(e.detail.pages));
    window.EventSource = class extends EventTarget {
      constructor() { super(); window.stream = this; }
      close() { window.stream = null; }
    };
    window.deliver = batches => stream.dispatchEvent(
      new MessageEvent('unlock',{data:JSON.stringify({batches})}));
    """)
    loc = page.locator

    def go(path):
        page.goto(ORIGIN + path)
        page.wait_for_function("!!window.stream")

    def resize(width):
        page.set_viewport_size({"width": width, "height": 800})
        page.wait_for_function(
            """wide=>!!document.querySelector('.reader-shell > .reader-rail')===wide""",
            arg=width >= 1280,
        )

    def aligned():
        return page.evaluate("""()=>['article','.chapter-heading'].map(s=>{
          const r=document.querySelector(s).getBoundingClientRect();return [r.left,r.right]
        })""")

    page.goto(ORIGIN + "/blank")
    expect(loc("#chapter-toc a")).to_have_text("Visible")
    assert (
        loc("#chapter-toc li").evaluate("li => li.style.getPropertyValue('--depth')")
        == "0"
    )
    page.goto(ORIGIN + "/snapshot")
    expect(loc("article")).to_have_attribute("data-chapter", last.slug)
    assert page.evaluate("!window.stream")
    expect(loc("#chapter-toc a")).to_have_count(4)
    assert page.evaluate("scrollY") == 0
    loc('[aria-controls="book-toc"]').click()
    expect(loc('#book-toc [aria-current="location"]')).to_have_text(last.title)
    assert loc("#book-toc").evaluate("list => list.scrollTop > 0")
    assert page.evaluate("scrollY") == 0
    loc('[aria-controls="chapter-toc"]').click()
    page.evaluate("document.getElementById('p0032-b01').scrollIntoView()")
    expect(loc('#chapter-toc [aria-current="location"]')).to_have_text("Later")
    page.evaluate("""()=>{
      const node = document.getElementById('p0031-b05');
      window.middle = node;
      const wrap = document.createElement("immersive-translate-target");
      wrap.append(node.cloneNode(true));
      document.querySelector('article').prepend(wrap);
      location.hash = node.id;
    }""")
    page.wait_for_function("Math.abs(middle.getBoundingClientRect().top - 60) < 2")
    expect(loc('#chapter-toc [aria-current="location"]')).to_have_text("Middle")
    page.evaluate("""()=>{
      document.dispatchEvent(new KeyboardEvent("keydown",{code:"KeyT"}));
      document.querySelector("main").style.position = "relative";
      document.querySelector(".reader-shell").style.width = "98%";
    }""")
    page.evaluate(
        "new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done())))"
    )
    assert page.evaluate("document.querySelector('article').offsetLeft") == 0
    page.wait_for_function(
        "document.querySelector('.reader-shell > .reader-rail') !== null"
    )
    page.evaluate("""()=>{
      document.documentElement.style.fontSize = "20px";
      document.querySelector("main").style.position = "";
      document.querySelector(".reader-shell").style.gridTemplateColumns = "1fr calc(100% - 540px) 1fr";
    }""")
    page.wait_for_function("!!document.querySelector('.rail-drawer > .reader-rail')")
    page.evaluate("document.documentElement.style.fontSize = '16px'")
    page.wait_for_function("!!document.querySelector('.reader-shell > .reader-rail')")
    assert not errors, errors

    go(prefix + first.slug)
    expect(loc("main :is(.reader-rail, nav, .reader-bar)")).to_have_count(0)
    expect(loc("nav.chapter-pager")).to_have_count(1)
    expect(loc("nav.chapter-pager .chapter-pager-next a")).to_have_attribute("href", prefix + second.slug)
    assert (
        page.evaluate(
            "document.querySelector('#book-toc-template').content.querySelectorAll('a').length"
        )
        == 3
    )
    expect(loc("#book-toc a")).to_have_count(0)
    expect(loc("#chapter-toc a")).to_have_count(2)
    expect(loc("#chapter-toc a").first).to_have_attribute("href", "#p0001-b01")
    expect(loc("#chapter-toc a").last).to_have_attribute("href", "#page-3")
    for width in (1280, 1440):
        resize(width)
        page.evaluate(
            "document.documentElement.style.setProperty('--serif','Georgia,serif')"
        )
        before = aligned()
        assert (
            before[0] == before[1]
            and abs(sum(before[0]) - width) < 1
            and before[0][0] >= 240
        )
        rail = loc(".reader-rail").bounding_box()
        assert rail and rail["x"] + rail["width"] <= before[0][0] + 1
        loc("#rail-toggle").click()
        expect(loc(".reader-rail")).to_be_hidden()
        assert aligned() == before
        go(prefix + first.slug)
        expect(loc(".reader-rail")).to_be_hidden()
        page.keyboard.press("t")
        expect(loc(".reader-rail")).to_be_visible()
        assert page.evaluate("localStorage['readweb-rail-open']") == "true"
    loc("#notes-tab").click()
    expect(loc("#notes-panel #note-empty")).to_be_visible()
    expect(loc("#notes-panel #note-search")).to_be_hidden()
    loc("#toc-tab").click()
    page.keyboard.press("?")
    expect(loc("#shortcuts-dialog")).to_be_visible()
    loc("#rail-shortcut").uncheck()
    page.keyboard.press("Escape")
    loc("#rail-toggle").focus()
    page.keyboard.press("t")
    expect(loc(".reader-rail")).to_be_visible()
    loc("#reader-menu-toggle").click()
    loc("#reader-menu-items").get_by_role("menuitem", name="键盘快捷键").click()
    expect(loc("#shortcuts-dialog")).to_be_visible()
    loc("#rail-shortcut").check()
    page.keyboard.press("Escape")

    page.evaluate("deliver", batches(meta, first, start, end))
    expect(loc("#chapter-toc a").last).to_have_attribute("href", "#p0003-b01")
    assert page.evaluate("unlocks") == [[3]]
    terminal = loc("article").inner_html()
    page.evaluate("window.originalStream=stream")
    page.evaluate("deliver", [{"replace_slots": ["absent"], "html": ""}])
    page.wait_for_function("window.stream && stream!==originalStream")
    assert page.evaluate("unlocks") == [[3]]
    go("/warm")
    assert loc("article").inner_html() == terminal
    expect(loc("#chapter-toc a").last).to_have_attribute("href", "#p0003-b01")

    go(prefix + second.slug)
    loc('[aria-controls="book-toc"]').click()
    expect(loc("#book-toc a")).to_have_count(3)
    item = loc("#book-toc a").nth(1)
    expect(item).to_have_attribute("href", prefix + first.slug + "#page-3")
    item.click()
    page.wait_for_url(ORIGIN + prefix + first.slug + "#page-3")
    expect(loc("article")).to_have_attribute("data-chapter", first.slug)

    go(prefix + full.slug)
    expect(loc("#toc-empty")).to_be_visible()
    expect(loc(".rail-scope, #book-toc-template")).to_have_count(0)
    page.evaluate("deliver", batches(paper, full, {}, partial))
    expect(loc("#chapter-toc a")).to_have_count(12)
    expect(loc("#toc-filter")).to_be_hidden()
    page.evaluate("""()=>{
      const h=document.querySelector('#p0001-b17');
      for(const markup of ['<div class="immersive-translate-target-inner"></div>',
        '<div data-immersive-translate-translation-element-mark></div>',
        '<immersive-translate-target></immersive-translate-target>']){
        const t=document.createElement('template'); t.innerHTML=markup;
        const wrapper=t.content.firstChild;wrapper.style.cssText='position:fixed;top:8px';
        const clone=h.cloneNode(true);clone.textContent='Duplicate translation';
        wrapper.append(clone);document.querySelector('article').prepend(wrapper);
      }
      h.insertAdjacentHTML('beforeend','<span class="immersive-translate-target-inner">Duplicate translation</span>');
      window.originalHeading=h
    }""")
    page.evaluate("deliver", batches(paper, full, partial, complete))
    expect(loc("#chapter-toc a")).to_have_count(13)
    assert page.evaluate("unlocks") == [[1], [2]]
    expect(loc("#chapter-toc")).not_to_contain_text("Duplicate")
    expect(loc("#toc-filter")).to_be_visible()
    loc("#toc-filter").fill("topic 9")
    loc("#toc-filter").press("t")
    expect(loc("#toc-filter")).to_have_value("topic 9t")
    expect(loc("#toc-empty")).to_contain_text("没有匹配")
    loc("#toc-filter").fill("TOPIC 9")
    expect(loc("#chapter-toc li:visible")).to_have_count(1)
    loc("#toc-filter").fill("")
    for _ in range(2):
        page.evaluate("scrollTo(0,800)")
        loc('#chapter-toc a[href="#p0001-b17"]').click()
        page.wait_for_function(
            "Math.abs(originalHeading.getBoundingClientRect().top-60)<2"
        )
        expect(loc('#chapter-toc [aria-current="location"]')).to_have_text("Topic 9")
    assert page.evaluate(
        "document.getElementById(originalHeading.id)!==originalHeading"
    )
    assert loc(".reader-bar").bounding_box()["y"] == 0
    page.set_viewport_size({"width": 1440, "height": 460})
    page.evaluate("document.querySelector('#p0001-b23').scrollIntoView()")
    expect(loc('#chapter-toc [aria-current="location"]')).to_have_text("Topic 12")
    assert abs(loc("#p0001-b23").bounding_box()["y"] - 60) < 2
    assert loc("#chapter-toc").evaluate("list => list.scrollTop > 0")
    expect(loc('#chapter-toc [aria-current="location"]')).to_be_in_viewport()
    page.evaluate("stream.dispatchEvent(new Event('invalidate'))")
    expect(loc("#reader-notice")).to_be_visible()
    assert loc("#reader-notice").bounding_box()["y"] < 60
    for width in (640, 390):
        resize(width)
        edges = aligned()
        assert edges[0] == edges[1] and abs(sum(edges[0]) - width) < 1
        assert loc(".rail-drawer").bounding_box() is None
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        loc("#rail-toggle").click()
        expect(loc(".rail-drawer[open] .reader-rail")).to_be_visible()
        page.keyboard.press("Escape")
        expect(loc(".rail-drawer")).to_be_hidden()
        loc("#rail-toggle").click()
        loc("#chapter-toc a").nth(3).click()
        expect(loc(".rail-drawer")).to_be_hidden()
        page.wait_for_function("""() => {
          const y = document.querySelector('#p0001-b07').getBoundingClientRect().top;
          const bar = document.querySelector('.reader-bar').getBoundingClientRect();
          return y >= bar.bottom - 1 && y <= bar.bottom + 2;
        }""")
        assert aligned() == edges
        assert page.evaluate("localStorage['readweb-rail-open']") == "true"
    loc("#rail-toggle").click()
    resize(1440)
    expect(loc(".rail-drawer")).to_be_hidden()
    expect(loc(".reader-shell > .reader-rail")).to_be_visible()
    assert not errors, errors
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        for name in sys.argv[1:] or ["chromium"]:
            options = {}
            if name == "chromium" and os.getenv("CHROME_PATH"):
                options["executable_path"] = os.environ["CHROME_PATH"]
            browser = getattr(pw, name).launch(**options)
            try:
                exercise(browser)
                print(f"{name} {browser.version}: reader TOC contracts passed")
            finally:
                browser.close()
