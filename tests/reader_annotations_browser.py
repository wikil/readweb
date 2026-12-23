"""uv run --with playwright==1.66.0 python tests/reader_annotations_browser.py chromium firefox webkit"""

import json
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
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fixtures.reader_annotations import (
    API,
    META,
    SERIAL,
    SLOT,
    START,
    UNLOCK,
    html,
    payload,
    performance_book,
)
from playwright.sync_api import expect, sync_playwright

from readweb.app.web import create_app
from readweb.core.store import write_model

FIXTURES = Path(__file__).parent / "fixtures"

INIT = """window.metrics=[];
document.addEventListener('readweb:anchored', e=>metrics.push(e.detail));
window.EventSource=class extends EventTarget {
  constructor(){super();window.stream=this}
  close(){}
};
window.deliver = html => stream.dispatchEvent(new MessageEvent("unlock",{
  data:JSON.stringify({batches:[{replace_slots:["p0003:full"],html}]})
}));
window.sel=(a,b=a,lo=0,hi=null)=>{
  const r=document.createRange(), first=document.querySelector(a), last=document.querySelector(b);
  r.setStart(first.firstChild,lo);
  if(hi==null)r.setEnd(last,last.childNodes.length);
  else r.setEnd(last.firstChild,hi);
  getSelection().removeAllRanges();getSelection().addRange(r);
};
window.watch=()=>{
  window.mutations=0;
  new MutationObserver(rs=>mutations+=rs.length).observe(document.querySelector("article"),
    {attributes:true,subtree:true,characterData:true,childList:true});
};
"""


@contextmanager
def serve_book(root):
    app = create_app(root)
    state = app.state
    state.doc = html()
    state.perf = None
    state.requests = []

    @app.middleware("http")
    async def fixture(request, call_next):
        path = request.url.path
        if path == START:
            return HTMLResponse(state.doc, headers={"Cache-Control": "no-store"})
        if path == "/contracts.mjs":
            return FileResponse(
                FIXTURES / "annotation_contracts.mjs", media_type="text/javascript"
            )
        if path == API and state.perf:
            return JSONResponse({"annotations": state.perf, "total": len(state.perf)})
        if path.startswith(API):
            state.requests.append(
                (request.method, path, request.headers.get("if-none-match"))
            )
        elif path.startswith("/api/"):
            return JSONResponse({})
        elif path.startswith("/assets/"):
            return Response(status_code=404)
        return await call_next(request)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", access_log=False)
        )
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while not server.started and monotonic() < deadline:
                sleep(0.01)
            assert server.started
            with httpx.Client(
                base_url=origin, headers={"Origin": origin}, trust_env=False
            ) as client:
                yield client, state
        finally:
            server.should_exit = True
            thread.join(5)


def exercise(browser, client, state, name):
    context = browser.new_context(viewport={"width": 1440, "height": 820})
    context.add_init_script(INIT)
    errors = []
    context.on("page", lambda p: p.on("pageerror", lambda e: errors.append(str(e))))
    origin = str(client.base_url).rstrip("/")
    requests = state.requests

    def open_page(fragment=""):
        page = context.new_page()
        page.set_default_timeout(4500)
        page.goto(origin + START + fragment)
        page.wait_for_function("metrics.length && !!window.stream")
        return page

    def rows():
        return client.get(API).json()["annotations"]

    def add(text, page=1):
        return client.post(API, json=payload(text, page)).json()["id"]

    p = open_page()
    loc = p.locator

    def click_color(color="yellow"):
        loc(f'#note-tools [data-color="{color}"]').click()

    def wait_group(color="yellow", size=1):
        p.wait_for_function(
            "([color,n])=>(CSS.highlights.get('rw-'+color)?.size||0)===n",
            arg=[color, size],
        )

    def edit_first():
        loc("#note-list button").first.click()
        expect(loc("#note-editor")).to_be_visible()

    def point(selector, offset):
        return p.evaluate(
            """([s,i])=>{
          const text=document.querySelector(s).firstChild;
          const r=document.createRange();r.setStart(text,i);r.setEnd(text,i+1);
          const b=r.getBoundingClientRect();return [b.left+b.width/2,b.top+b.height/2]
        }""",
            [selector, offset],
        )

    assert (
        p.evaluate(
            "async serial=>(await import('/contracts.mjs')).check(serial)", SERIAL
        )
        == 28
    )
    loc("#notes-tab").click()
    expect(loc("#note-empty")).to_be_visible()
    expect(loc("#note-filters")).to_be_hidden()
    p.evaluate("watch()")
    for a, b in [("#p0002-b01", "#p0004-b01"), ("#p0004-b01", "#p0006-b01")]:
        p.evaluate("([a,b])=>sel(a,b)", [a, b])
        click_color()
        expect(loc("#note-toast")).to_contain_text("选区包含")
        assert not rows()
    p.evaluate("sel('#p0001-b01','#p0001-b02',0,19)")
    click_color()
    wait_group()
    first = rows()[0]
    assert (
        first["quote"]["exact_latex"]
        == "Alpha original words before $x^2$ after formula.\nMore selected words"
    )
    assert (
        first["quote"]["exact_text"]
        == "Alpha original words before x2 after formula. More selected words"
    )
    assert first["target"] == {"page_offset": 0, "start_block_id": "p0001-b01"}
    assert first["quote"]["suffix"] and first["quote"]["exact"].count("\ufffc") == 1
    p.mouse.dblclick(*point("#p0001-b02", 4))
    p.wait_for_timeout(330)
    expect(loc("#note-editor")).to_be_hidden()
    assert p.evaluate("!getSelection().isCollapsed")
    p.evaluate("getSelection().removeAllRanges()")
    p.mouse.click(*point("#p0001-b02", 5))
    expect(loc("#note-editor")).to_be_visible()
    loc('#note-editor [data-color="green"]').click()
    wait_group("green")
    textarea = loc("#note-editor textarea")
    textarea.fill("<img src=x> my note")
    p.wait_for_timeout(360)
    assert rows()[0]["note"] == ""
    expect(loc("#note-overlay .note-dot")).to_have_count(1)
    expect(loc("#note-list strong")).to_have_text("<img src=x> my note")
    expect(loc("#note-list img")).to_have_count(0)
    loc("#close-note").click()
    loc("#note-list a").click()
    wait_group("flash")
    wait_group("flash", 0)
    assert p.evaluate("location.hash") == "#ann-" + first["id"]
    edit_first()
    # Inline delete confirmation (no native window.confirm); cancel keeps the note.
    loc("#delete-note").click()
    expect(loc("#note-delete-bar")).to_be_visible()
    assert len(rows()) == 1
    loc("#note-delete-cancel").click()
    expect(loc("#note-delete-bar")).to_be_hidden()
    loc("#delete-note").click()
    expect(loc("#note-delete-bar")).to_be_visible()
    # Two synchronous clicks while the first DELETE is still in flight.
    p.evaluate("""()=>{
      const btn=document.querySelector('#note-delete-confirm');
      btn.click(); btn.click();
    }""")
    wait_group("green", 0)
    assert not rows() and p.evaluate("mutations") == 0

    # Pure highlight delete shows 5s Undo toast and restores on click.
    p.evaluate("sel('#p0001-b01','#p0001-b01',0,5)")
    click_color("yellow")
    wait_group("yellow", 1)
    edit_first()
    loc("#delete-note").click()
    wait_group("yellow", 0)
    assert not rows()
    expect(loc("#note-toast")).to_contain_text("已删除高亮")
    loc("#note-toast button").click()
    wait_group("yellow", 1)
    assert len(rows()) == 1
    edit_first()
    loc("#delete-note").click()
    wait_group("yellow", 0)
    assert not rows()

    # A partial MathML selection expands to the whole formula, including on WebKit.
    p.evaluate("sel('.math-inline mi','.math-inline mi',0,1)")
    expect(loc("#note-tools")).to_be_visible()
    assert p.evaluate("""()=>{const r=getSelection().getRangeAt(0).getBoundingClientRect();
        return document.querySelector('#note-tools').getBoundingClientRect().right <= r.right+1}""")
    click_color("blue")
    wait_group("blue")
    assert rows()[0]["quote"]["exact_latex"] == "$x^2$"
    assert rows()[0]["quote"]["exact"] == "\ufffc"
    if name == "webkit":
        expect(loc("#note-overlay .note-rect").first).to_be_visible()
        assert p.evaluate("""()=>{
          const r=document.querySelector('.math-inline').getBoundingClientRect();
          return [...document.querySelectorAll('body > #note-overlay .note-rect')].some(s=>{
            const b=s.getBoundingClientRect();return b.left<=r.left+r.width/2 && b.right>=r.left+r.width/2
          })
        }""")
        loc("#note-list a").click()
        expect(loc('#note-overlay [data-color="flash"]').first).to_be_visible()
    p.evaluate("sel('#p0001-b04')")
    click_color("pink")
    wait_group("pink")
    stitched = rows()[-1]
    assert stitched["page_end"] == 2 and stitched["page_start"] == 1
    assert stitched["quote"]["exact"] == "Stitched across two pages together."
    assert p.evaluate("mutations") == 0
    p.evaluate("sel('#p0001-b01','#p0001-b01',6,20)")
    bottom = p.evaluate("getSelection().getRangeAt(0).getBoundingClientRect().bottom")
    loc("#add-note").click()
    expect(loc("#note-editor")).to_be_visible()
    assert loc("#note-editor").bounding_box()["y"] >= bottom
    textarea.fill("Test sync")
    textarea.press("Control+Enter")
    expect(loc("#note-editor output")).to_have_text("已保存")
    loc("#close-note").click()
    expect(loc("#note-list li")).to_have_count(3)
    expect(loc("#note-empty")).to_be_hidden()
    expect(loc("#note-filters")).to_be_hidden()
    expect(loc("#note-list li").first).to_contain_text("original words")
    # Search/filter toolbar appears once chapter has > 8 annotations.
    extra_ids = [add(f"filler-note-{i}", 1) for i in range(6)]
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(loc("#note-list li")).to_have_count(9)
    expect(loc("#note-filters")).to_be_visible()
    loc("#only-notes").check()
    expect(loc("#note-list li")).to_have_count(1)
    loc("#only-notes").uncheck()
    loc("#note-color").select_option("pink")
    # #add-note remembered the previous highlight color ("pink"), matching both stitched and "Test sync".
    expect(loc("#note-list li")).to_have_count(2)
    loc("#note-color").select_option("blue")
    expect(loc("#note-list li")).to_have_count(1)
    loc("#note-color").select_option("")
    loc("#note-search").fill("sync")
    expect(loc("#note-list li")).to_have_count(1)
    loc("#note-search").fill("")
    for eid in extra_ids:
        client.delete(API + "/" + eid)
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(loc("#note-list li")).to_have_count(3)
    assert p.evaluate("mutations") == 0

    # Only extensions mutate the article in this part.
    p.evaluate("document.documentElement.classList.add('translated-ltr')")
    expect(loc("[data-state=suspended]")).to_have_count(3)
    wait_group("pink", 0)
    p.evaluate("scrollTo(0,1200)")
    assert p.evaluate("scrollY") > 1000
    loc("[data-state=suspended] a").first.click()
    expect(loc("#note-toast")).to_have_text("页面处于翻译或改写状态，已跳至原页")
    expect(loc("#page-1")).to_be_in_viewport()
    wait_group("flash", 0)
    p.evaluate("document.documentElement.classList.remove('translated-ltr')")
    expect(loc("[data-state=active]")).to_have_count(3)
    p.evaluate("""()=>{
      const text=document.querySelector('#p0001-b01').firstChild;
      window.h=document.createElement('hypothesis-highlight'); h.textContent='original words';
      text.splitText(6); const old=text.nextSibling; old.splitText(14); old.replaceWith(h)
    }""")
    p.wait_for_function(
        "[...(CSS.highlights.get('rw-pink')||[])].some(r=>r.startContainer===h.firstChild)"
    )
    p.evaluate("""()=>{
      const t=document.createElement('font'); t.className='immersive-translate-target';
      t.textContent='translated'; h.after(t)
    }""")
    p.wait_for_timeout(160)
    expect(loc("[data-state=active]")).to_have_count(3)
    # A fully excluded selection must leave copying to the browser/extension.
    p.evaluate("""()=>{
      const notice=document.createElement('aside');
      notice.className='notice'; notice.textContent='notice';
      document.querySelector('article').append(notice)
    }""")
    for selector in (".immersive-translate-target", ".notice"):
        p.evaluate("sel('#p0001-b02')")
        expect(loc("#note-tools")).to_be_visible()
        result = p.evaluate(
            """selector=>{
          sel(selector,selector,0,document.querySelector(selector).firstChild.length);
          const e=new Event("copy",{bubbles:true,cancelable:true});
          const writes=[];
          Object.defineProperty(e,"clipboardData",{value:{setData:(...args)=>writes.push(args)}});
          document.querySelector(selector).dispatchEvent(e);
          return [e.defaultPrevented,writes]
        }""",
            selector,
        )
        assert result == [False, []]
        expect(loc("#note-tools")).to_be_hidden()
        # A hidden toolbar must no longer be able to consume its old snapshot.
        p.evaluate("document.querySelector('#note-tools button').click()")
    p.evaluate("getSelection().removeAllRanges()")
    assert len(rows()) == 3
    p.evaluate("h.textContent='translated only'")
    expect(loc("[data-state=suspended]")).to_have_count(1)
    expect(loc("[data-state=orphan]")).to_have_count(0)
    p.evaluate("h.textContent='original words'")
    expect(loc("[data-state=active]")).to_have_count(3)
    assert all("state" not in a for a in rows())

    q = open_page()
    q.locator("#notes-tab").click()
    edit_first()
    textarea.fill("other tab")
    textarea.press("Meta+Enter")
    expect(q.locator("#note-list strong")).to_have_text("other tab")
    # A stale edit must not overwrite another writer or discard the user's draft.
    remote = next(a for a in rows() if a["note"])
    client.patch(
        API + "/" + remote["id"], json={"expected_rev": remote["rev"], "note": "remote"}
    )
    textarea.fill("local draft")
    textarea.press("Control+Enter")
    expect(loc("#note-editor output")).to_contain_text("冲突")
    expect(textarea).to_have_value("local draft")
    p.once("dialog", lambda d: d.accept())
    loc("#save-note").click()
    expect(q.locator("#note-list strong")).to_have_text("local draft")
    # Visibility checks must carry the last ETag even without a BroadcastChannel event.
    p.wait_for_timeout(150)
    requests.clear()
    p.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    p.wait_for_timeout(200)
    assert any(etag for _, _, etag in requests)
    loc("#close-note").click()
    loc(".note-files summary").click()
    loc("#note-links").uncheck()
    loc('[data-scope="book"]').click()
    assert "chapter=" not in loc("#download-md").get_attribute("href")
    assert "include_links=false" in loc("#download-md").get_attribute("href")
    loc('[data-scope="chapter"]').click()
    assert "chapter=full" in loc("#download-json").get_attribute("href")
    # Stub clipboard permission only. Verify the actual server payload.
    p.evaluate("""()=>Object.defineProperty(navigator,'clipboard',{value:{
      writeText: async s=>{window.copied=s}
    }})""")
    loc("#copy-notes").click()
    expect(loc("#file-status")).to_have_text("已复制 Markdown")
    assert p.evaluate("copied") == client.get(API + "/export?include_links=false").text
    backup = client.get(API + "/export?format=json").json()
    backup["doc_sha256"] = "a" * 64
    upload = {
        "name": "test.json",
        "mimeType": "application/json",
        "buffer": json.dumps(backup).encode(),
    }
    p.once("dialog", lambda d: d.accept())
    loc("#import-notes").set_input_files(upload)
    expect(loc("#file-status")).to_contain_text("跳过 3 条")
    assert (
        p.evaluate("""async ()=>{
      const {importAnnotations}=await import('/static/annotation_import.mjs');
      const original=window.fetch;
      window.fetch=async()=>new Response(JSON.stringify({detail:[{msg:"invalid"}]}),{status:422});
      try { await importAnnotations("fixture",new Blob(["{}"])); }
      catch(error) { return error.message; }
      finally { window.fetch=original; }
    }""")
        == "导入失败"
    )
    p.close()
    q.close()

    deferred = add("deferred quote", 3)
    add("not on a terminal page", 5)
    # Hold the initial GET until a keyboard scroll has moved the viewport.
    p = context.new_page()
    p.add_init_script("""{
      const original=window.fetch;
      window.fetch=async (url,opts)=>{
        if (url.endsWith('/annotations')) await new Promise(resolve=>window.resumeNotes=resolve);
        return original(url,opts);
      };
    }""")
    p.goto(origin + START + "#ann-" + deferred)
    p.wait_for_function("!!window.resumeNotes && !!window.stream")
    p.keyboard.press("PageDown")
    p.wait_for_function("scrollY>100")
    p.wait_for_timeout(350)
    before = p.evaluate("scrollY")
    p.evaluate("resumeNotes()")
    p.wait_for_function("metrics.length")
    assert abs(p.evaluate("scrollY") - before) < 2
    p.evaluate("deliver", UNLOCK)
    p.wait_for_function("metrics.some(m=>m.reason==='unlock')")
    assert not p.evaluate("CSS.highlights.has('rw-flash')")
    p.close()
    for cancel in (True, False):
        p = open_page("#ann-" + deferred)
        loc = p.locator
        p.wait_for_function("scrollY>600")
        loc("#notes-tab").click()
        expect(loc("[data-state=pending]")).to_have_count(1)
        expect(loc("[data-state=orphan]")).to_have_count(1)
        if cancel:
            p.mouse.move(720, 400)
            p.mouse.wheel(0, -500)
            p.wait_for_function(
                "document.querySelector('#page-3').getBoundingClientRect().top>250"
            )
        p.evaluate("deliver", UNLOCK)
        p.wait_for_function("metrics.some(m=>m.reason==='unlock')")
        expect(loc("[data-state=pending]")).to_have_count(0)
        assert p.evaluate("metrics.find(m=>m.reason==='unlock').count") == 1
        assert p.evaluate("CSS.highlights.has('rw-flash')") is not cancel
        if not cancel:
            assert abs(loc("#p0003-b01").bounding_box()["y"] - 820 * 0.35) < 30
        p.close()

    p = context.new_page()
    p.goto(origin + "/")
    p.once("dialog", lambda d: d.accept())
    p.locator(".notes-import input").set_input_files(upload)
    expect(p.locator("#upload-status")).to_contain_text("跳过 3 条")
    p.locator(".card-menu summary").click()
    p.locator(".delete-book").click()
    expect(p.locator("#delete-dialog")).to_contain_text(
        "该书包含 5 条高亮或笔记，删除后不可恢复"
    )
    expect(p.locator("#delete-dialog a")).to_have_attribute(
        "href", API + "/export?format=markdown"
    )
    p.locator("#delete-dialog").get_by_role("button", name="取消").click()
    assert len(rows()) == 5
    p.close()

    # A tab can start in full translation. Restoring the source may lag the
    # root class change. There must be no permanent orphan transition.
    state.doc = (
        html()
        .replace("<html", '<html class="translated-rtl"', 1)
        .replace("original words", "replacement")
    )
    p = open_page()
    loc = p.locator
    loc("#notes-tab").click()
    target = loc("#note-list li").filter(has_text="local draft")
    expect(target).to_have_attribute("data-state", "suspended")
    p.evaluate("document.documentElement.classList.remove('translated-rtl')")
    p.wait_for_timeout(120)
    expect(target).to_have_attribute("data-state", "suspended")
    p.evaluate("""()=>{const t=document.querySelector('#p0001-b01').firstChild;
      t.data=t.data.replace('replacement','original words')}""")
    expect(target).to_have_attribute("data-state", "active")
    p.close()
    state.doc = html()

    # A live selection must not swallow an unlock while the toolbar is open.
    p = open_page()
    loc = p.locator
    p.evaluate("sel('#p0002-b01','#p0004-b01')")
    expect(loc("#note-tools")).to_be_visible()
    p.evaluate("deliver", UNLOCK)
    p.wait_for_function("metrics.some(m=>m.reason==='unlock')")
    click_color()
    expect(loc("#note-toast")).to_contain_text("选区包含")
    assert len(rows()) == 5
    p.close()

    # Both adjacent pages can drift into the newly unlocked page. Pending
    # annotations outside the precise unlock interval must not be retried.
    previous = add("Here is the", 2)
    following = add("for tomorrow", 4)
    state.doc = html().replace(
        '<section class="slice-placeholder" id="page-5"',
        '<section class="slice-placeholder" data-slot="p0005:full" data-pages="5" id="page-5"',
    )
    p = open_page()
    loc = p.locator
    loc("#notes-tab").click()
    for key in (previous, following):
        expect(loc(f'[data-id="{key}"]')).to_have_attribute("data-state", "orphan")
    # A change on page 4 must not touch either pending page (3 and 5).
    p.evaluate("""document.dispatchEvent(new CustomEvent('readweb:unlocked',
        {detail:{pages:[4]}}))""")
    p.wait_for_function("metrics.some(m=>m.reason==='unlock')")
    assert p.evaluate("metrics.at(-1).count") == 1
    p.evaluate("deliver", UNLOCK)
    p.wait_for_function("metrics.filter(m=>m.reason==='unlock').length===2")
    assert p.evaluate("metrics.at(-1).count") == 3
    for key in (previous, following, deferred):
        expect(loc(f'[data-id="{key}"]')).to_have_attribute("data-state", "active")
    expect(loc("[data-state=pending]")).to_have_count(1)
    p.close()
    state.doc = html()

    # A triple click can end exactly at the start of the next slot, without
    # actually selecting any placeholder content. Reproduce both DOM forms.
    for endpoint in (None, "#page-3", "#page-3 span"):
        state.doc = html().replace(
            SLOT, SLOT.replace("</section>", "<span>slot</span></section>")
        )
        p = open_page()
        loc = p.locator
        if endpoint is None:
            p.evaluate("scrollTo(0,0)")
            p.mouse.click(*point("#p0002-b01", 2), click_count=3)
        else:
            p.evaluate(
                """selector=>{
              const r=document.createRange();
              r.setStart(document.querySelector('#p0002-b01').firstChild,0);
              r.setEnd(document.querySelector(selector),0);
              getSelection().removeAllRanges(); getSelection().addRange(r);
            }""",
                endpoint,
            )
        click_color("green")
        wait_group("green")
        assert rows()[-1]["quote"]["exact"] == "Before unresolved"
        assert rows()[-1]["page_end"] == 2
        p.close()
        client.delete(API + "/" + rows()[-1]["id"])
    state.doc = html()

    # Dragging a selection with a pause before mouseup must not prematurely
    # open #note-tools and let popover="auto" light-dismiss close it on release.
    p = open_page()
    loc = p.locator
    p.evaluate("scrollTo(0,0)")
    x1, y1 = point("#p0001-b01", 0)
    x2, y2 = point("#p0001-b01", 20)
    p.mouse.move(x1 - 4, y1)
    p.mouse.down()
    p.mouse.move(x2 + 4, y2, steps=10)
    p.wait_for_timeout(180)
    expect(loc("#note-tools")).to_be_hidden()
    p.mouse.up()
    expect(loc("#note-tools")).to_be_visible()
    p.wait_for_timeout(180)
    expect(loc("#note-tools")).to_be_visible()
    # Clicking outside without changing the selection must keep #note-tools closed.
    loc("#rail-toggle").click()
    p.wait_for_timeout(180)
    expect(loc("#note-tools")).to_be_hidden()
    loc("#rail-toggle").click()
    # Continuous drag past the end of a paragraph into the margin must work too.
    box = loc("#p0001-b02").bounding_box()
    p.mouse.move(box["x"] + 2, box["y"] + 8)
    p.mouse.down()
    p.mouse.move(box["x"] + box["width"] + 40, box["y"] + box["height"] - 4, steps=20)
    p.mouse.up()
    expect(loc("#note-tools")).to_be_visible()
    click_color("green")
    wait_group("green")
    assert rows()[-1]["quote"]["exact"] == "More selected words and a link."
    client.delete(API + "/" + rows()[-1]["id"])
    p.close()

    # Preserve insertion order among unknown offsets, after zero and positive offsets.
    for label, offset in [
        ("missing1", None),
        ("later", 10),
        ("missing2", None),
        ("first", 0),
    ]:
        data = {**payload("sort-test " + label, 5), "target": {"page_offset": offset}}
        assert client.post(API, json=data).status_code == 201
    p = open_page()
    loc = p.locator
    loc("#notes-tab").click()
    loc("#note-search").fill("sort-test")
    expect(loc("#note-list li")).to_have_count(4)
    assert [
        text.split("sort-test ")[1] for text in loc("#note-list a").all_text_contents()
    ] == ["first", "later", "missing1", "missing2"]
    p.close()

    # Rects provide both ordinary and flash feedback without CSS.highlights.
    p = context.new_page()
    p.add_init_script("Object.defineProperty(CSS,'highlights',{value:undefined})")
    p.goto(origin + START + "#ann-" + stitched["id"])
    expect(
        p.locator('body > #note-overlay .note-rect[data-color="flash"]').first
    ).to_be_visible()
    assert (
        p.evaluate("getComputedStyle(document.querySelector('main')).position")
        == "static"
    )
    p.close()

    # Overlapping highlights prefer the narrower selection. Clickable links
    # inside the larger one must retain their own navigation.
    add("More selected words and a link.")
    add("selected words")
    p = open_page()
    loc = p.locator
    p.evaluate("scrollTo(0,0)")
    p.mouse.click(*point("#p0001-b02", 8))
    expect(loc("#note-editor blockquote")).to_have_text("selected words")
    loc("#close-note").click()
    loc("#p0001-b02 a").click()
    p.wait_for_timeout(320)
    expect(loc("#note-editor")).to_be_hidden()
    assert p.evaluate("location.hash") == "#page-1"
    p.close()

    state.perf, pages = performance_book()
    state.doc = html("".join(pages))
    p = open_page()
    wait_group(size=1000)
    initial = p.evaluate("metrics[0]")
    p.close()
    state.doc = html("".join(pages[:2] + [SLOT] + pages[3:]))
    p = open_page()
    wait_group(size=900)
    p.evaluate("deliver", pages[2])
    wait_group(size=1000)
    unlock = p.evaluate("metrics.find(m=>m.reason==='unlock')")
    assert initial["count"] == 1000 and unlock["count"] == 100
    print(
        f"{name} {browser.version} 1000 initial={initial['ms']:.2f}ms, 100 unlock={unlock['ms']:.2f}ms"
    )
    context.close()
    assert not errors, errors


if __name__ == "__main__":
    with sync_playwright() as pw:
        for name in sys.argv[1:] or ["chromium", "firefox", "webkit"]:
            opts = {}
            if name == "chromium" and os.getenv("CHROME_PATH"):
                opts["executable_path"] = os.environ["CHROME_PATH"]
            browser = getattr(pw, name).launch(**opts)
            try:
                with TemporaryDirectory() as root:
                    write_model(Path(root) / META.doc_id / "meta.json", META)
                    with serve_book(Path(root)) as (client, state):
                        exercise(browser, client, state, name)
                print(name, "reader annotations contracts passed")
            finally:
                browser.close()
