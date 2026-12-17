#!/usr/bin/env python3
"""End-to-end check of the GUI's song switching (needs playwright + chromium
and the game files).  Starts its own server on a spare port.

The guarantee it holds the GUI to: a simple switch -- MI2's laundry (110) to
the cartographer (104), the batch SC_096 builds for (14, 8) -- comes out of
all three producers as exactly

    270,110,0; 271,268,110,0,1; 271,-1; 270,110,1; 271,9,104; 271,8,104; 271,-1

(the composer's default for 110 -> 104, the game-transition recipe, and the
script runner with arguments 14, 8), and that running it from the composer
and from the recipe gives the same engine event sequence from the first
trigger on.

    python3 -m imuse_player.test_gui_switch
"""
import sys as _sys, pathlib as _pathlib  # tools/ layout: tools/toolpath.py
_sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[2]))
from toolpath import TOOLS, ROOT  # noqa: E402,F401
import asyncio
import re
import socket
import subprocess
import sys
import time
import urllib.request

WANT = "270,110,0; 271,268,110,0,1; 271,-1; 270,110,1; 271,9,104; 271,8,104; 271,-1"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def from_first_trigger(log):
    rows = []
    for line in reversed(log.splitlines()):
        m = re.match(r"\s*([\d.]+) s\s+#(\S+)\s+(\S+)\s*(.*)", line)
        if not m:
            continue
        _, snd, kind, rest = m.groups()
        if kind == "marker" or (kind == "command" and re.search(r"\[27[01]", rest)):
            continue
        rows.append((snd, kind, re.sub(r"result=.*", "", rest).strip()))
    first = next((i for i, r in enumerate(rows) if r[1] == "trigger_fired"), len(rows))
    return rows[first:]


async def check(url):
    from playwright.async_api import async_playwright
    failures = []

    def expect(ok, what):
        print(("PASS  " if ok else "FAIL  ") + what)
        if not ok:
            failures.append(what)

    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--autoplay-policy=no-user-gesture-required"])
        pg = await b.new_page(viewport={"width": 1500, "height": 1000})
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("response", lambda r: r.status >= 400 and errs.append("HTTP %d %s" % (r.status, r.url)))
        await pg.goto(url)
        await pg.wait_for_selector(".song")
        await pg.click("#btnAudio")

        async def scenario(how, frm=110, to=104):
            await pg.click("#btnReset")
            await pg.wait_for_timeout(300)
            await pg.dblclick('.song[data-id="%d"]' % frm)
            await pg.wait_for_timeout(1500)
            expect((await pg.inner_text("#players")).startswith("%d " % frm), "%s: %d is playing" % (how, frm))
            await pg.click('.song[data-id="%d"]' % to)
            await pg.wait_for_selector("#swGo")
            await pg.wait_for_function("document.querySelector('#swCmds') && document.querySelector('#swCmds').textContent.length > 0")
            await pg.wait_for_timeout(500)
            if (frm, to) != (110, 104):
                verdict = await pg.inner_text("#swVerdict")
                expect(verdict.startswith("✓"), "%d -> %d composer default verdict: %s" % (frm, to, verdict))
                await pg.click("#btnClearLog")
                if how == "composer":
                    await pg.click("#swGo")
                else:
                    rec = pg.locator("#switch > div .recipe").first
                    expect("SC_096" in await rec.inner_text(), "%d -> %d game transition listed" % (frm, to))
                    await rec.locator(".go").click()
                await pg.wait_for_timeout(8000)
                players = await pg.inner_text("#players")
                expect(players.startswith("%d " % to) and "%d t" % frm not in players,
                       "%s %d -> %d: %d playing, %d stopped (%s)" % (how, frm, to, to, frm,
                                                                   players.replace("\n", " | ")))
                return []
            if how == "composer":
                preview = (await pg.locator("#switch .lines.dim").first.inner_text()).strip()
                expect(preview == WANT, "composer default for 110 -> 104 is the batch (%s)" % preview)
                await pg.click("#btnClearLog")
                await pg.click("#swGo")
            else:
                rec = pg.locator("#switch > div .recipe").first
                txt = await rec.inner_text()
                expect("SC_096(14, 8)" in txt, "game transition SC_096(14, 8) is listed")
                nums = "; ".join(m.replace(" ", "") for m in re.findall(r"\[([-\d, ?]+)\]", txt))
                expect(nums == WANT, "its commands are the batch (%s)" % nums)
                await pg.click("#btnClearLog")
                await rec.locator(".go").click()
            await pg.wait_for_timeout(9000)
            return from_first_trigger(await pg.inner_text("#log"))

        a = await scenario("composer")
        bseq = await scenario("recipe")
        await scenario("composer", 101, 110)
        await scenario("recipe", 101, 110)
        expect(bool(a) and a == bseq, "composer and recipe give the same events: %s" % a)
        expect([k for _, k, _ in a][:4] == ["trigger_fired", "command", "jump", "trigger_fired"],
               "marker 0 arms hook 1, the jump goes to an ending, marker 1 fires")
        expect(("104", "started", "") in a and a[-1] == ("110", "stopped", ""),
               "104 starts and 110 finishes its ending")

        card = pg.locator(".script", has_text="SC_096").first
        await card.locator(".runb").click()
        await pg.wait_for_selector(".runner .parg")
        args = card.locator(".runner .parg")
        for k, v in enumerate(("14", "8")):
            await args.nth(k).fill(v)
            await args.nth(k).dispatch_event("change")
        await pg.wait_for_timeout(800)
        out = await card.locator(".runner .out").inner_text()
        nums = "; ".join(m.replace(" ", "") for m in re.findall(r"\[([-\d, ?]+)\]", out))
        expect(nums == WANT, "script runner SC_096(14, 8) sends the batch (%s)" % nums)
        expect(not errs, "no page errors or HTTP errors %s" % errs)
        await b.close()
    return failures


def main():
    port = free_port()
    srv = subprocess.Popen([sys.executable, "-m", "imuse_player.gui", "--port", str(port)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        url = "http://127.0.0.1:%d/" % port
        for _ in range(60):
            try:
                urllib.request.urlopen(url + "api/songs", timeout=2)
                break
            except OSError:
                time.sleep(0.5)
        failures = asyncio.run(check(url))
    finally:
        srv.terminate()
        srv.wait(10)
    print("%s" % ("ALL PASS" if not failures else "%d FAILED" % len(failures)))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
