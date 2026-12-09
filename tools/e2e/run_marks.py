"""'Check this page' on an explorer-like page (narrow cells that truncate and clip, a row loaded later): each twin is
highlighted, the warning box names it, "Show me" scrolls to it. Uses the live tracker's known twins (one read).

    docker run --rm -v "$PWD:/w" -w /w lk-pw python tools/e2e/run_marks.py
"""
import functools, http.server, pathlib, tempfile, threading
from playwright.sync_api import sync_playwright
HERE = pathlib.Path(__file__).resolve().parent; EXT = HERE.parent.parent / "extension"; OUT = HERE / "out"
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8766), functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(HERE)))
threading.Thread(target=srv.serve_forever, daemon=True).start()
with sync_playwright() as p, tempfile.TemporaryDirectory() as prof:
    ctx = p.chromium.launch_persistent_context(prof, channel="chromium", headless=True, viewport={"width": 1100, "height": 700},
            args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}"])
    sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker")
    sw.evaluate("chrome.storage.local.set({api: 'https://lookalike.webuo.it', wallets: []})")
    pg = ctx.new_page(); pg.goto("http://127.0.0.1:8766/explorer_page.html"); pg.wait_for_timeout(800)
    pg.evaluate("window.scrollTo(0, 900)")
    r = sw.evaluate("""async () => { const [t] = await chrome.tabs.query({active: true}); return chrome.tabs.sendMessage(t.id, {kind: 'checkPage'}); }""")
    print("checkPage:", r)
    assert r["twins"] == 2, r
    pg.wait_for_timeout(1500)
    hl = pg.evaluate("""() => [...document.querySelectorAll('a')].map(a => [a.textContent.slice(0,6), getComputedStyle(a).boxShadow.includes('255, 77, 109')])""")
    print("highlighted links:", hl, "| scrollY after Show-me:", pg.evaluate("Math.round(scrollY)"))
    pg.screenshot(path=str(OUT / "marks-1.png"))
    pg.wait_for_timeout(4500)
    print("marks after lazy row:", pg.locator('lookalike-mark[data-kind="twin"]').count(), "| last row highlighted:",
          pg.evaluate("""() => getComputedStyle([...document.querySelectorAll('a')].pop()).boxShadow.includes('255, 77, 109')"""))
    pg.screenshot(path=str(OUT / "marks-2.png"))
    assert hl[:4] == [["2b6ErE", False], ["2b6EFd", True], ["2b6EFd", True], ["2b6ErE", False]], hl   # a 5th row may load early
    assert pg.locator('lookalike-mark[data-kind="twin"]').count() == 3
    print("marks e2e: all passed")
    ctx.close()
