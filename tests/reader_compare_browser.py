"""uv run --with playwright==1.66.0 python tests/reader_compare_browser.py chromium firefox webkit"""

import os
import socket
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

import httpx
import uvicorn
from fixtures.reader_compare import API, CHAPTER, DEFERRED, ROOT, START, fixture
from playwright.sync_api import expect, sync_playwright
from reader_annotations_browser import INIT

from readweb.app.web import create_app

PROBES = """
window.$ = s => document.querySelector(s);
window.rect = node => node.getBoundingClientRect();
window.vp = () => $('.pdf-viewport');
window.stage = n => $('.pdf-page-stage[data-page="'+n+'"]');
window.focal = () => rect($('.reader-bar')).bottom * .78 + innerHeight * .22;
window.frames = () => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))));
window.readAt = async ([selector,t]) => {
  const b=rect($(selector));
  scrollBy(0,b.top + b.height*t - focal());
  await frames();
};
window.browse = async ([page,ny]) => {
  const v=vp(), b=rect(stage(page));
  v.scrollTop += b.top + b.height*ny - rect(v).top - v.clientHeight/2;
  await frames();
};
window.pdfY = (page,offset=vp().clientHeight/2) =>
  (rect(vp()).top+offset-rect(stage(page)).top)/rect(stage(page)).height;
window.mark = () => {
  const r=rect($('article')), x=r.left+r.width/2, y=focal();
  const c=document.caretPositionFromPoint?.(x,y);
  const range=c?document.createRange():document.caretRangeFromPoint(x,y);
  if(c){range.setStart(c.offsetNode,c.offset);range.collapse(true)}
  if(!$('#p0001-b01').contains(range.startContainer)||!rect(range).height) throw Error('missing caret');
  const before=rect(range).top;
  window.drift=()=>Math.abs(rect(range).top-before);
};
window.matchesBox = ([page,selector])=>{
  const b=stage(page)?.querySelector('.pdf-bbox');
  if(!b)return false;
  const target=$(selector);
  const expected=(target.dataset.nextBbox||target.dataset.bbox).split(',').map(Number);
  const {left,top,width,height}=rect(stage(page)), r=rect(b);
  return [r.left-left,r.top-top,r.right-left,r.bottom-top].every((p,i)=>
    Math.abs(p-expected[i]*(i%2?height:width))<1);
};
window.dotAligned = () => !!$('.note-dot') &&
  Math.abs(rect($('.note-dot')).left-rect($('article')).right-5)<1;
document.addEventListener("DOMContentLoaded",()=>{
  if(!$("article"))return;
  watch();
  window.splices=[];
  new MutationObserver(rs=>splices.push(...rs)).observe($('article'),{childList:true,subtree:true});
});
"""


@contextmanager
def server(root):
    app = create_app(root)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        service = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", access_log=False)
        )
        thread = Thread(target=service.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while not service.started and monotonic() < deadline:
                sleep(0.01)
            assert service.started
            with httpx.Client(
                base_url=origin, headers={"Origin": origin}, trust_env=False
            ) as client:
                yield origin, client
        finally:
            service.should_exit = True
            thread.join(5)


def exercise(browser, name, origin, client, html, batches):
    errors, urls, cursors = [], [], []
    context = browser.new_context(
        viewport={"width": 1440, "height": 820}, device_scale_factor=2
    )
    context.add_init_script(INIT + PROBES)
    context.on("page", lambda p: p.on("pageerror", lambda e: errors.append(str(e))))
    context.on("request", lambda req: urls.append(req.url))
    # Only replace the parser transport and chapter input. Page and crop assets,
    # annotations, and all production JS/CSS come from the real application.
    context.route(
        "**" + START + "*",
        lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html),
    )
    context.route("**/progress", lambda route: route.fulfill(json={}))

    def cursor(route):
        cursors.append(route.request.post_data_json["page"])
        route.fulfill(json={})

    context.route("**/cursor", cursor)

    def open_page(fragment=""):
        p = context.new_page()
        p.set_default_timeout(5000)
        p.goto(origin + START + fragment)
        p.wait_for_function("metrics.length && window.stream && window.mutations===0")
        return p

    p = open_page()
    loc = p.locator

    def size(width):
        p.set_viewport_size({"width": width, "height": 820})
        p.evaluate("frames()")

    def read(selector, t=0.1):
        p.evaluate("readAt", [selector, t])

    def marked(page, selector):
        p.wait_for_function("matchesBox", arg=[page, selector])

    def browse(page, y=0.5):
        p.evaluate("browse", [page, y])

    def click_pdf(page, x, y):
        browse(page, y)
        point = p.evaluate(
            """([n,x,y])=>{
          const r=rect(stage(n));return [r.left+r.width*x,r.top+r.height*y]
        }""",
            [page, x, y],
        )
        p.mouse.click(*point)
        p.evaluate("frames()")

    def landed(selector, ratio=None):
        delta = p.evaluate(
            """([s,t])=>{
          const r=rect($(s));return r.top+(t===null?8:r.height*t)-focal()
        }""",
            [selector, ratio],
        )
        assert abs(delta) < 2, (selector, delta)

    def clean():
        assert not errors, errors
        assert p.evaluate("mutations") == 0
        assert all("source.pdf" not in u for u in urls)

    assert loc(".pdf-page-stage").count() == 0
    read("#p0001-b01", 0.49)
    p.evaluate("mark()")
    p.keyboard.press("p")
    expect(loc(".reader-shell")).to_have_attribute("data-layout", "dual")
    p.evaluate("frames()")
    assert p.evaluate("drift()") < 2
    assert p.evaluate("getComputedStyle(vp()).overscrollBehaviorY") == "contain"
    assert loc(".pdf-page-stage").count() == 12
    p.wait_for_function("stage(1).querySelector('img')?.naturalWidth===1200")
    assert not loc('.pdf-page-stage[data-page="12"] img').count()
    assert [url for url in urls if url.startswith(origin + ROOT + "/1?")] == []
    assert origin + ROOT + "/1" in urls
    p.keyboard.press("p")
    p.evaluate("frames()")
    assert p.evaluate("drift()") < 2

    # Create a real note in the closed layout and track its dot through horizontal moves.
    read("#p0002-b02")
    p.evaluate("sel('#p0002-b02','#p0002-b02',0,12)")
    loc("#add-note").click()
    loc("#note-editor textarea").fill("Proof")
    loc("#save-note").click()
    expect(loc("#note-editor output")).to_have_text("已保存")
    loc("#close-note").click()
    p.wait_for_function("dotAligned")
    read("#p0001-b01", 0.53)
    loc("#compare-toggle").click()
    p.wait_for_function("dotAligned")
    p.evaluate("mark()")
    split = loc("#compare-splitter").bounding_box()
    x = split["x"] + 3
    p.mouse.move(x, 310)
    p.mouse.down()
    p.mouse.move(x - 190, 310, steps=10)
    p.mouse.up()
    p.evaluate("frames()")
    assert p.evaluate("drift()") < 2
    p.wait_for_function("dotAligned")
    assert p.evaluate("rect($('main')).width>=544")
    loc("#compare-splitter").dblclick()
    loc("#compare-toggle").click()
    p.wait_for_function("dotAligned")

    # Force a dual layout across the classic scrollbar threshold, including
    # 1536 where the rail would otherwise dock with the default split.
    size(1520)
    loc("#compare-toggle").click()
    loc("#compare-splitter").press("ArrowLeft")
    loc("#compare-splitter").press("ArrowLeft")
    if name == "chromium":
        assert p.evaluate("innerWidth>document.documentElement.clientWidth")
    for width in (1520, 1528, 1536):
        size(width)
        w = p.evaluate("document.documentElement.clientWidth")
        loc("#rail-toggle").click()
        p.evaluate("frames()")
        expect(loc(".rail-drawer")).to_be_visible()
        assert p.evaluate("document.documentElement.clientWidth") == w
        expect(loc(".reader-shell")).to_have_attribute("data-layout", "dual")
        p.keyboard.press("Escape")
        expect(loc(".rail-drawer")).to_be_hidden()
    loc("#compare-splitter").dblclick()
    size(1660)
    expect(loc(".reader-shell")).to_have_attribute("data-layout", "triple")
    loc("#rail-toggle").click()
    expect(loc(".reader-shell")).to_have_attribute("data-layout", "dual")
    loc("#rail-toggle").click()
    expect(loc(".reader-shell")).to_have_attribute("data-layout", "triple")

    # Retain the pointer's PDF coordinate across ctrl+wheel and resize migration.
    read("#p0002-b01", 0.5)
    marked(2, "#p0002-b01")
    p.wait_for_timeout(220)
    before = p.evaluate("pdfY(2,230)")
    p.evaluate("""()=>{
      const v=vp(), r=rect(v);
      v.dispatchEvent(new WheelEvent('wheel',{clientX:r.left+220,clientY:r.top+230,
        deltaY:-100,ctrlKey:true,bubbles:true,cancelable:true}))
    }""")
    assert abs(p.evaluate("pdfY(2,230)") - before) < 0.002
    p.wait_for_function("stage(2).querySelector('img')?.naturalWidth===1560")
    loc('[data-action="plus"]').click()
    loc('[data-action="plus"]').click()
    p.wait_for_function("stage(2).querySelector('img')?.naturalWidth===2100")
    p.emulate_media(color_scheme="dark")
    p.wait_for_function(
        "getComputedStyle(stage(2).querySelector('img')).filter.includes('invert')"
    )
    assert p.evaluate("""[stage(2),stage(2).querySelector('.pdf-overlay'),$('.pdf-bbox')]
        .every(e=>getComputedStyle(e).filter==='none')""")
    original = p.evaluate("pdfY(2)")
    size(390)
    expect(loc("#original-dialog .pdf-viewer")).to_be_visible()
    assert abs(p.evaluate("pdfY(2)") - original) < 0.003
    assert p.evaluate("""$('.reader-bar').scrollWidth<=innerWidth &&
      $('#current-page').clientWidth>50 && !!$('#current-page').textContent""")
    expect(loc('[data-action="more"]')).to_be_visible()
    expect(loc(".pdf-options")).to_be_hidden()
    size(1440)
    expect(loc("#pdf-compare .pdf-viewer")).to_be_visible()
    assert abs(p.evaluate("pdfY(2)") - original) < 0.003
    assert p.evaluate("vp().style.getPropertyValue('--pdf-zoom')") == "1.3"
    loc('[data-action="width"]').click()
    clean()
    print(name, "layout, virtualization, tiers, zoom and migration passed", flush=True)

    # Select both columns, each reference (including nested items) and both halves
    # of the stitched paragraph. Verify the rendered overlay, not internal state.
    left, right = "#p0002-b01", "#p0002-b02"
    targets = [(2, left, 0.2, 0.5), (2, right, 0.7, 0.5)]
    for page in (3, 4):
        for i in range(16):
            col, row = divmod(i, 8)
            pos = col * 7 + row + 1 - int(row >= 2)
            selector = f"#p{page:04}-b01 > li:nth-child({pos})"
            if row == 2:
                selector += " li"
            targets.append((page, selector, 0.25 + 0.5 * col, 0.11 + 0.11 * row))
    targets.extend([(5, "#p0005-b01", 0.5, 0.77), (6, "#page-6", 0.5, 0.2)])
    for page, selector, _, _ in targets:
        read(selector)
        marked(page, selector)
    read("#p0006-b02")
    p.wait_for_timeout(220)
    for page, selector, x, y in targets:
        click_pdf(page, x, y)
        landed(selector)
        marked(page, selector)
        assert p.evaluate("CSS.highlights.has('rw-flash')")
        if selector == right:
            start = p.evaluate("vp().scrollTop")
            p.wait_for_timeout(680)
            p.evaluate("scrollBy(0,4)")
            p.evaluate("frames()")
            marked(2, right)
            assert p.evaluate("vp().scrollTop") == start
    click_pdf(11, 0.4, 0.35)
    landed("#p0011-b02")
    click_pdf(2, 0.47, 0.25)
    landed(left)
    p.wait_for_function("!stage(12).querySelector('img')")
    p.wait_for_function("!CSS.highlights.has('rw-flash')")
    assert not loc("#note-overlay .note-frame").count()
    # A zoomed long block follows progress only outside the central 60%.
    read("#p0010-b01", 0.12)
    marked(10, "#p0010-b01")
    p.wait_for_timeout(220)
    assert abs(p.evaluate("pdfY(10)") - (0.06 + 0.12 * 0.88)) < 0.004
    base = p.evaluate("vp().scrollTop")
    read("#p0010-b01", 0.19)
    p.wait_for_timeout(220)
    assert p.evaluate("vp().scrollTop") == base
    read("#p0010-b01", 0.86)
    p.wait_for_timeout(220)
    assert abs(p.evaluate("pdfY(10)") - (0.06 + 0.86 * 0.88)) < 0.004

    # Closed mode has no ordinary click behavior. Suppress navigation only
    # after checking that Option+link is still owned by the browser.
    loc("#compare-toggle").click()
    read(right)
    loc(right).click()
    expect(loc("#original-dialog")).to_be_hidden()
    p.evaluate("""()=>document.addEventListener('click',e=>{
      window.linkConsumed=e.defaultPrevented;e.preventDefault()
    },{once:true})""")
    loc(right + " a").click(modifiers=["Alt"])
    assert not p.evaluate("linkConsumed")
    expect(loc("#original-dialog")).to_be_hidden()
    loc(right).click(modifiers=["Alt"])
    expect(loc("#original-dialog")).to_be_visible()
    marked(2, right)
    p.keyboard.press("Escape")

    size(960)
    read(left)
    box = loc(left).bounding_box()
    p.keyboard.down("Alt")
    p.mouse.move(box["x"] + 50, box["y"] + 80)
    p.mouse.down()
    p.mouse.move(box["x"] + 140, box["y"] + 80, steps=6)
    p.mouse.up()
    p.keyboard.up("Alt")
    expect(loc("#original-dialog")).to_be_hidden()
    assert p.evaluate("getSelection().toString().length > 0")
    p.evaluate("getSelection().removeAllRanges()")

    # Place the focal line strictly between paragraphs, outside either block.
    assert p.evaluate("""async () => {
      const a = $('#p0002-b01'), b = $('#p0002-b02');
      scrollBy(0, (rect(a).bottom + rect(b).top) / 2 - focal());
      await frames();
      return rect(a).bottom < focal() && focal() < rect(b).top;
    }""")
    p.keyboard.press("Shift+p")
    expect(loc("#original-dialog")).to_be_visible()
    expect(loc(".pdf-page-number")).to_have_text("第 2 页")
    if name == "chromium":
        assert p.evaluate("document.documentElement.clientWidth < 960")
        expect(loc('[data-action="pin"]')).to_have_js_property("hidden", True)
    p.keyboard.press("Escape")
    size(1440)
    read(left)
    p.evaluate("$('#rail-shortcut').checked=false")
    p.keyboard.press("Shift+p")
    expect(loc("#original-dialog")).to_be_hidden()
    p.evaluate("$('#rail-shortcut').checked=true")
    p.keyboard.press("Shift+p")
    expect(loc("#original-dialog")).to_be_visible()
    marked(2, left)
    loc('[data-action="pin"]').click()
    expect(loc("#pdf-compare .pdf-viewer")).to_be_visible()
    marked(2, left)

    read(right)
    for selector in (right, ".immersive-translate-target"):
        browse(5)
        expect(loc(".pdf-follow")).to_be_visible()
        p.evaluate("s=>sel(s,s,0,4)", selector)
        if selector != right:
            expect(loc("#note-tools [data-color]").first).to_be_hidden()
        loc("#note-tools .note-source").click()
        marked(2, right)
        expect(loc(".pdf-follow")).to_be_hidden()
        assert len(client.get(API).json()["annotations"]) == 1
    p.evaluate("getSelection().removeAllRanges()")
    read("#page-6")
    marked(6, "#page-6")
    p.evaluate("""()=>{
      const text=$('#page-6').nextSibling;
      const r=new Range();r.selectNodeContents(text);getSelection().addRange(r)
    }""")
    loc("#note-tools .note-source").click()
    marked(6, "#page-6")
    p.evaluate("""()=>{
      getSelection().removeAllRanges();
      document.documentElement.classList.add('translated-rtl');
      const text=$('#page-6').nextSibling;
      const r=new Range();r.selectNodeContents(text);getSelection().addRange(r)
    }""")
    loc("#note-tools .note-source").click()
    marked(5, "#p0005-b01")
    assert len(client.get(API).json()["annotations"]) == 1
    p.evaluate("""()=>{
      document.documentElement.classList.remove('translated-rtl');
      getSelection().removeAllRanges()
    }""")
    loc("#page-6").click()
    marked(6, "#page-6")
    loc("#rail-toggle").click()
    loc("#notes-tab").click()
    loc("#note-list [data-source]").click()
    marked(2, right)
    loc("#rail-toggle").click()
    loc("#note-list button").first.click()
    loc("#note-editor textarea").press("Shift+p")
    marked(2, right)
    loc("#note-editor .note-source").click()
    marked(2, right)
    loc("#close-note").click()
    loc(".notice [data-source]").click()
    p.wait_for_function("Math.abs(rect(stage(7)).top-rect(vp()).top)<2")
    loc(".equation button").click()
    marked(7, ".equation")
    clean()
    print(
        name,
        "columns, lists, stitching, sticky, selections and shortcuts passed",
        flush=True,
    )

    click_pdf(7, 0.5, 0.5)
    landed(".equation")
    frame = loc("#note-overlay .note-frame")
    expect(frame).to_be_visible()
    loc("#compare-splitter").press("ArrowLeft")
    p.wait_for_function(
        """()=>Math.abs(rect($('.note-frame')).left-rect($('.equation')).left)<1"""
    )
    expect(frame).to_have_count(0)
    click_pdf(7, 0.3, 0.76)
    landed("section[data-slot] img[data-bbox]")
    expect(loc(".pdf-prompt")).to_have_text("该段等待相邻页解析")
    expect(frame).to_be_visible()
    click_pdf(7, 0.05, 0.94)
    landed("section[data-slot]")
    click_pdf(8, 0.5, 0.91)
    landed("#page-8", 0.91)
    p.wait_for_timeout(360)
    assert cursors[-1] == 8, cursors
    click_pdf(9, 0.5, 0.62)
    landed("#page-9", 0.62)
    p.wait_for_function("stage(9).querySelector('img')?.naturalHeight===4000")
    click_pdf(12, 0.5, 0.75)
    expect(loc(".pdf-prompt")).to_contain_text("该区域可能属于相邻章节")
    href = loc(".pdf-prompt a").get_attribute("href")
    base, ny = href.split("?y=")
    assert (
        base == START.rsplit("/", 1)[0] + "/@p12"
        and len(ny.split(".")[1]) == 4
        and abs(float(ny) - 0.75) < 0.003
    )

    read(left, 0.4)
    loc(".pdf-follow button").click()
    marked(2, left)
    p.wait_for_timeout(230)
    browse(6)
    expect(loc(".pdf-follow")).to_have_text("已手动浏览第 6 页 · 回到当前第 2 页")
    browse(2)
    expect(loc(".pdf-follow")).to_have_text("已暂停自动跟随 · 回到当前第 2 页")
    paused = p.evaluate("vp().scrollTop")
    read("#p0003-b01 > li")
    expect(loc(".pdf-follow button")).to_have_text("回到当前第 3 页")
    assert p.evaluate("vp().scrollTop") == paused
    loc(".pdf-follow button").click()
    marked(3, "#p0003-b01 > li")
    expect(loc(".pdf-follow")).to_be_hidden()
    browse(7)
    expect(loc(".pdf-follow")).to_be_visible()
    p.wait_for_timeout(8050)
    read("#p0003-b01 > li:nth-child(2)")
    expect(loc(".pdf-follow")).to_be_visible()
    read("#p0004-b01 > li")
    expect(loc(".pdf-follow")).to_be_hidden()
    marked(4, "#p0004-b01 > li")
    clean()
    p.close()
    print(
        name,
        "frames, pending and failed pages, shared boundary and idle recovery passed",
        flush=True,
    )

    # Real server-generated replacement, delivered while the PDF receives a
    # continuous stream of wheel/touch events. Only the SSE splice may mutate.
    note = client.post(
        API,
        json={
            "chapter_slug": CHAPTER.slug,
            "page_start": 8,
            "page_end": 8,
            "quote": {"exact": DEFERRED, "exact_latex": DEFERRED},
        },
    ).json()
    p = open_page("#ann-" + note["id"])
    loc = p.locator
    p.wait_for_function("rect($('#page-8')).top<150 && scrollY>500")
    expect(loc("#pdf-compare")).to_be_visible()
    clean()
    p.evaluate(
        """batches=>{
      window.wheels=setInterval(()=>{
        for (const type of ['wheel','touchmove']) vp().dispatchEvent(new Event(type,{bubbles:true}));
      },25);
      stream.dispatchEvent(new MessageEvent('unlock',{data:JSON.stringify({batches})}))
    }""",
        batches,
    )
    p.wait_for_function(
        "metrics.some(m=>m.reason==='unlock') && CSS.highlights.has('rw-flash')"
    )
    p.evaluate("clearInterval(wheels)")
    assert abs(loc("#p0008-b01").bounding_box()["y"] - 820 * 0.35) < 30
    assert p.evaluate("mutations") == 2
    assert p.evaluate("""splices.length===2 &&
      splices.every(r=>r.target===$('article') && r.removedNodes.length===1) &&
      splices.map(r=>r.removedNodes[0].dataset.slot).join(',')==='p0007:tail,p0008:full'""")
    p.evaluate("mutations=0")
    click_pdf(8, 0.5, 0.5)
    landed("#p0008-b01")
    marked(8, "#p0008-b01")
    clean()
    # At Retina width we must fetch med on first mount, without an earlier std.
    p.close()
    urls.clear()
    p = context.new_page()
    p.set_viewport_size({"width": 1660, "height": 820})
    p.goto(origin + START + "#page-3")
    p.wait_for_function(
        "window.stream && stage(3).querySelector('img')?.naturalWidth===1560"
    )
    assert (
        origin + ROOT + "/3?tier=med&r=1" in urls and origin + ROOT + "/3" not in urls
    )
    loc = p.locator
    # At the scroll boundary even a real wheel sequence must stay in the PDF.
    browse(1, 0)
    top = p.evaluate("scrollY")
    loc(".pdf-viewport").hover()
    p.mouse.wheel(0, -800)
    p.wait_for_timeout(200)
    assert p.evaluate("scrollY") == top
    browse(12, 1)
    p.mouse.wheel(0, 800)
    p.wait_for_timeout(200)
    assert p.evaluate("scrollY") == top
    loc(".pdf-follow button").click()
    loc('[data-action="page"]').click()
    p.evaluate("frames()")
    assert p.evaluate("rect(stage(3)).height<=vp().clientHeight")
    size(390)
    expect(loc('[data-action="page"]')).to_have_attribute("aria-pressed", "true")
    size(1440)
    expect(loc('[data-action="page"]')).to_have_attribute("aria-pressed", "true")
    clean()
    context.close()
    assert not errors, errors


if __name__ == "__main__":
    with sync_playwright() as pw:
        for name in sys.argv[1:] or ["chromium", "firefox", "webkit"]:
            opts = {}
            if name == "chromium":
                opts["ignore_default_args"] = ["--hide-scrollbars"]
                if os.getenv("CHROME_PATH"):
                    opts["executable_path"] = os.environ["CHROME_PATH"]
            browser = getattr(pw, name).launch(**opts)
            try:
                with TemporaryDirectory() as root:
                    html, batches = fixture(Path(root))
                    with server(Path(root)) as (origin, client):
                        exercise(browser, name, origin, client, html, batches)
                print(
                    name, browser.version, "reader compare contracts passed", flush=True
                )
            finally:
                browser.close()
