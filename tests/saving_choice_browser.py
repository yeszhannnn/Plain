"""A choice that saves at once in Chromium: shown right away, taken back with the reason, and the rest of the screen after it."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "examples/apps/assignments.eng"


def check(command, label, width):
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as p:
        env = {**os.environ, "PORT": "0", "PLAIN_WEB_EXIT_AFTER": "60", "PLAIN_NO_UPDATE_CHECK": "1"}
        browser = p.chromium.launch(executable_path=os.environ.get("PLAIN_TEST_CHROMIUM", "/usr/bin/chromium"), headless=True)
        with subprocess.Popen(command, env=env, cwd=folder, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) as app:
            try:
                origin = "http://127.0.0.1:" + re.search(r"http://localhost:(\d+)", app.stderr.readline())[1]
                context = browser.new_context(viewport={"width": width, "height": 780}, is_mobile=width < 400, has_touch=width < 400)
                page, sent, held, errors = context.new_page(), [], [], []
                page.set_default_timeout(8000)
                page.on("pageerror", lambda e: errors.append(str(e)))

                def saving(route):          # the program answers at once; the test decides when the page hears it
                    if route.request.method != "POST":
                        return route.continue_()
                    sent.append({k: v[0] for k, v in parse_qs(route.request.post_data).items()})
                    held.append((route, route.fetch()))
                page.route("**/home", saving)
                page.goto(origin + "/home")
                box = lambda which, on=page: on.locator(f'[data-key="{which}"]')
                first, last = box("DLV-1048"), box("DLV-3010")
                word = lambda text: expect(first.locator("output")).to_have_text(text)

                def answer():
                    for _ in range(80):
                        if held:
                            break
                        page.wait_for_timeout(25)
                    route, response = held.pop()
                    assert not held
                    route.fulfill(response=response)
                    return response.status

                expect(page.locator(".stat b")).to_have_text("2")
                expect(first.get_by_role("combobox", name="Courier DLV-1048")).to_have_value("Nobody")

                # with the keyboard: shown at once, saved, then the rest of the screen follows and the focus stays
                pick = first.locator("select")
                pick.focus()
                page.keyboard.press("ArrowDown")
                word("Saving\u2026")
                assert pick.input_value() == "Eli"
                assert answer() == 200
                word("Saved")
                expect(page.locator(".stat b")).to_have_text("1")
                expect(pick).to_be_focused()
                assert pick.input_value() == "Eli"

                # changed again while the first one is on its way: both are sent, one after the other
                pick.select_option("Sam")
                pick.select_option("Nobody")
                assert answer() == 200
                word("Saving\u2026")
                assert answer() == 200
                word("Saved")
                expect(page.locator(".stat b")).to_have_text("2")
                assert [x["value"] for x in sent] == ["Eli", "Sam", "Nobody"] and {x["key"] for x in sent} == {"DLV-1048"}

                # the program says no: the old one is back, with the reason
                last.locator("select").select_option("Eli")
                assert answer() == 409
                expect(last.locator("output")).to_have_text("This delivery is already done.")
                expect(last.locator("select")).to_have_value("Sam")

                # no connection: the same, and the next try works
                page.unroute("**/home", saving)
                page.route("**/home", lambda r: r.abort() if r.request.method == "POST" else r.continue_())
                pick.select_option("Eli")
                word("Not saved. Check the connection and try again.")
                expect(pick).to_have_value("Nobody")
                page.unroute("**/home")

                # another visitor sees it without loading the page, and not while they are typing their own
                other = browser.new_context().new_page()
                other.goto(origin + "/home")
                pick.select_option("Sam")
                word("Saved")
                expect(box("DLV-1048", other).locator("select")).to_have_value("Sam")
                page.reload()
                expect(pick).to_have_value("Sam")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

                # a value of the visitor
                page.goto(origin + "/look")
                page.get_by_label("Show").select_option("Waiting")
                expect(page.locator("output")).to_have_text("Saved")
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(150)      # the screen came again: the word is still there, without the focus in the choice
                expect(page.locator("output")).to_have_text("Saved")
                page.goto(origin + "/home")
                expect(page.locator("[data-save]")).to_have_count(1)
                expect(other.locator("[data-save]")).to_have_count(3)
                assert not errors, errors
                return f"{label} at {width}px: kept at once, taken back with the reason, focus and the rest of the screen, two visitors"
            finally:
                app.terminate()
                app.wait(timeout=10)
                browser.close()


if __name__ == "__main__":
    commands = [("reference", [sys.executable, str(ROOT / "engc.py"), "run", str(SOURCE)])]
    commands += [(Path(exe).name, [str(Path(exe).resolve())]) for exe in sys.argv[1:]]
    with ThreadPoolExecutor(3) as pool:
        for line in pool.map(lambda job: check(*job), [(c, n, w) for n, c in commands for w in (360, 1250)]):
            print(line, flush=True)
