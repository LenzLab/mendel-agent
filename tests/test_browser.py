"""Browser smoke test: the researcher and the agent in the same notebook.

Starts a real `mendel serve` on a temp project and drives it with Playwright.
Skips if Playwright's Chromium isn't installed (`uv run playwright install chromium-headless-shell`).
"""

import json
import socket
import subprocess
import sys
import time
import urllib.request

import nbformat
import pytest

pw = pytest.importorskip("playwright.sync_api")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def api(url, method, route, body=None):
    req = urllib.request.Request(url + route, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    root = tmp_path_factory.mktemp("proj")
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "mendel.cli", "serve", str(root), "--port", str(port),
                             "--no-browser"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            api(url, "GET", "/api/notebooks")
            break
        except Exception:
            time.sleep(0.1)
    else:
        proc.kill()
        pytest.fail("server did not start: " + proc.stdout.read().decode())
    yield url, root
    proc.terminate()
    proc.wait(10)


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:
            pytest.skip(f"no Playwright browser: {e}")
        yield b
        b.close()


@pytest.fixture
def page(browser):
    pg = browser.new_page(viewport={"width": 1300, "height": 900})
    pg.errors = []
    pg.on("pageerror", lambda e: pg.errors.append(str(e)))
    yield pg
    assert not pg.errors, pg.errors
    pg.close()


def open_nb(page, url, path):
    page.goto(f"{url}/#/{path}")
    page.wait_for_selector(".cell")
    page.wait_for_function("document.querySelector('#conn').classList.contains('up')")


def cell_sources(page):
    return page.evaluate("[...document.querySelectorAll('.cell')].map(c => c.querySelector('.CodeMirror').CodeMirror.getValue())")


def test_type_run_and_advance(server, page):
    url, root = server
    api(url, "POST", "/api/notebooks", {"path": "t1.ipynb"})
    open_nb(page, url, "t1.ipynb")
    page.click(".cell .CodeMirror")
    page.keyboard.type("x = 6 * 7\nprint(x")
    page.keyboard.press("Shift+Enter")
    page.wait_for_selector(".cell .output pre:text('42')", timeout=30000)
    # Shift+Enter on the last cell adds a new one and puts you in it
    page.wait_for_function("document.querySelectorAll('.cell').length === 2")
    assert page.evaluate("document.querySelectorAll('.cell')[1].classList.contains('editing')")
    assert page.inner_text(".cell .prompt") == "[1]:"
    time.sleep(1)  # autosave
    nb = nbformat.read(root / "t1.ipynb", as_version=4)
    assert nb.cells[0].source == "x = 6 * 7\nprint(x)" and "42" in nb.cells[0].outputs[0].text


def test_agent_changes_appear_live(server, page):
    url, root = server
    api(url, "POST", "/api/notebooks", {"path": "t2.ipynb", "cells": [{"source": "a = 1"}]})
    open_nb(page, url, "t2.ipynb")
    # agent via REST, with a run: cell and output both show up
    api(url, "POST", "/api/notebooks/t2.ipynb/cells", {"source": "print('from agent')", "run": True})
    page.wait_for_selector(".output pre:text('from agent')", timeout=30000)
    # agent edits the file directly
    p = root / "t2.ipynb"
    nb = nbformat.read(p, as_version=4)
    nb.cells[0].source = "a = 2  # edited on disk"
    nb.cells.append(nbformat.v4.new_markdown_cell("## Added on disk"))
    nbformat.write(nb, p)
    page.wait_for_selector(".md-render h2:text('Added on disk')", timeout=5000)
    assert cell_sources(page)[0] == "a = 2  # edited on disk"


def test_conflict_keeps_researcher_typing(server, page):
    url, root = server
    api(url, "POST", "/api/notebooks", {"path": "t3.ipynb", "cells": [{"source": "mine"}]})
    open_nb(page, url, "t3.ipynb")
    page.click(".cell .CodeMirror")
    page.keyboard.press("End")
    page.keyboard.type(" + typing")
    time.sleep(0.5)
    p = root / "t3.ipynb"
    nb = nbformat.read(p, as_version=4)
    nb.cells[0].source = "agent version"
    nbformat.write(nb, p)
    page.wait_for_selector(".conflict", timeout=5000)
    assert cell_sources(page)[0] == "mine + typing"
    page.click(".conflict [data-c='theirs']")
    page.wait_for_function("!document.querySelector('.conflict')")
    page.wait_for_function("document.querySelector('.cell .CodeMirror').CodeMirror.getValue() === 'agent version'")


def test_command_mode_keys_and_show(server, page):
    url, root = server
    api(url, "POST", "/api/notebooks", {"path": "t4.ipynb", "cells": [{"source": "one"}, {"source": "two"}]})
    open_nb(page, url, "t4.ipynb")
    page.click(".cell .CodeMirror")
    page.keyboard.press("Escape")
    page.keyboard.press("b")          # insert below (enters edit mode)
    page.keyboard.type("three")
    page.keyboard.press("Escape")
    page.keyboard.press("m")          # make it markdown
    page.wait_for_function("document.querySelectorAll('.cell')[1].classList.contains('markdown')")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("d")
    page.keyboard.press("d")          # delete "one"
    page.wait_for_function("document.querySelectorAll('.cell').length === 2")
    time.sleep(1)
    nb = api(url, "GET", "/api/notebooks/t4.ipynb")["notebook"]
    assert [(c["cell_type"], c["source"]) for c in nb["cells"]] == [("markdown", "three"), ("code", "two")]
    # the agent points at a cell
    api(url, "POST", "/api/show", {"path": "t4.ipynb", "cell": nb["cells"][1]["id"]})
    page.wait_for_function("document.querySelectorAll('.cell')[1].classList.contains('selected')")


def test_show_opens_other_notebook_and_list_updates(server, page):
    url, root = server
    open_nb(page, url, "t1.ipynb")
    api(url, "POST", "/api/notebooks", {"path": "sub/new_one.ipynb"})
    page.wait_for_selector("#nblist .item:has-text('new_one.ipynb')", timeout=5000)
    api(url, "POST", "/api/show", {"path": "sub/new_one.ipynb"})
    page.wait_for_function("location.hash === '#/sub/new_one.ipynb'")
    page.wait_for_selector("#nblist .item.active:has-text('new_one.ipynb')")


def test_keyboard_works_after_clicking_a_button(server, page):
    """Regression: clicking out of an editor (e.g. a toolbar/banner button) must leave edit mode."""
    url, root = server
    api(url, "POST", "/api/notebooks", {"path": "t5.ipynb", "cells": [{"source": "print('hi')"}, {"source": "1"}]})
    open_nb(page, url, "t5.ipynb")
    page.click(".cell .CodeMirror")
    page.click("#nbtitle")          # focus leaves the editor
    page.keyboard.press("Shift+Enter")
    page.wait_for_selector(".output pre:text('hi')", timeout=30000)
    assert page.evaluate("document.querySelectorAll('.cell')[1].classList.contains('selected')")


def test_datasets_sidebar_view_and_load(server, page):
    url, root = server
    from mendel import datasets as ds

    d = root / "datasets" / "ctd-2024"
    d.mkdir(parents=True)
    (d / "station_A1.csv").write_text("depth_m,temp_c\n5,8.1\n10,7.4\n")
    ds.new_card(root, "ctd-2024", title="CTD casts, 2024 cruise", kind="provided", storage="repo",
                added_by="A. Researcher")
    api(url, "POST", "/api/notebooks", {"path": "t9.ipynb", "cells": [{"source": "1"}]})
    open_nb(page, url, "t9.ipynb")
    page.wait_for_selector("#dslist .item:has-text('CTD casts, 2024 cruise')")
    # a new card written on disk appears live (watcher)
    ds.new_card(root, "sst-request", kind="external", source_url="https://example.org/sst")
    page.wait_for_selector("#dslist .item:has-text('Sst request') .badge.s-requested", timeout=5000)
    # the agent opens a card on the researcher's screen
    api(url, "POST", "/api/show", {"dataset": "ctd-2024"})
    page.wait_for_selector(".ds-card h1:text('CTD casts, 2024 cruise')", timeout=5000)
    page.wait_for_selector(".ds-preview th:text('temp_c')")
    assert "A. Researcher" in page.inner_text(".ds-meta")
    page.click("#ds-load")
    page.wait_for_function("location.hash === '#/t9.ipynb'")
    page.wait_for_function("document.querySelectorAll('.cell').length === 2")
    assert "pd.read_csv(\"datasets/ctd-2024/station_A1.csv\")" in cell_sources(page)[1]
