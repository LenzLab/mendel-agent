"""API + kernel tests against a real ipykernel."""

import time

import pytest
from fastapi.testclient import TestClient

from mendel.server import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as c:
        c.root = tmp_path
        yield c


def test_crud_and_run(client):
    r = client.post("/api/notebooks", json={"path": "work/qc.ipynb"})
    assert r.status_code == 201
    assert client.get("/api/notebooks").json()["notebooks"][0]["path"] == "work/qc.ipynb"

    r = client.post("/api/notebooks/work/qc.ipynb/cells",
                    json={"source": "x = 21\nprint('hello')\nx * 2", "run": True})
    assert r.status_code == 201, r.text
    run = r.json()["run"]
    assert run["status"] == "ok" and run["execution_count"] == 1
    kinds = [o["output_type"] for o in run["outputs"]]
    assert kinds == ["stream", "execute_result"]
    assert run["outputs"][1]["data"]["text/plain"] == "42"
    cid = r.json()["cell"]["id"]

    # shared kernel: state persists between cells
    r = client.post("/api/notebooks/work/qc.ipynb/cells", json={"source": "x + 1", "after": cid, "run": True})
    assert r.json()["run"]["outputs"][0]["data"]["text/plain"] == "22"

    # outputs are on disk
    nb = client.get("/api/notebooks/work/qc.ipynb").json()["notebook"]
    on_disk = (client.root / "work/qc.ipynb").read_text()
    assert '"42"' in on_disk and len(nb["cells"]) == 2  # first agent cell replaced the blank starter

    r = client.patch(f"/api/notebooks/work/qc.ipynb/cells/{cid}", json={"source": "1/0", "run": True})
    assert r.json()["run"]["status"] == "error"
    assert r.json()["run"]["outputs"][0]["ename"] == "ZeroDivisionError"


def test_matplotlib_inline_png(client):
    client.post("/api/notebooks", json={"path": "plot.ipynb"})
    r = client.post("/api/notebooks/plot.ipynb/cells", json={
        "source": "import matplotlib.pyplot as plt\nplt.plot([1, 2, 3])\nplt.show()", "run": True})
    outs = r.json()["run"]["outputs"]
    assert any("image/png" in o.get("data", {}) for o in outs), outs


def test_run_all_stops_on_error(client):
    client.post("/api/notebooks", json={"path": "e.ipynb", "cells": [
        {"source": "a = 1"}, {"source": "raise ValueError('boom')"}, {"source": "b = 2"}]})
    res = client.post("/api/notebooks/e.ipynb/run", json={}).json()["results"]
    assert [r["status"] for r in res] == ["ok", "error", "aborted"]


def test_interrupt(client):
    client.post("/api/notebooks", json={"path": "s.ipynb", "cells": [{"source": "import time; time.sleep(30)"}]})
    cid = client.get("/api/notebooks/s.ipynb").json()["notebook"]["cells"][0]["id"]
    client.post(f"/api/notebooks/s.ipynb/cells/{cid}/run", params={"wait": False})
    time.sleep(1.5)
    client.post("/api/notebooks/s.ipynb/kernel/interrupt")
    t = time.time()
    while time.time() - t < 10:
        cell = client.get("/api/notebooks/s.ipynb").json()["notebook"]["cells"][0]
        if cell.get("outputs"):
            break
        time.sleep(0.2)
    assert cell["outputs"][0]["ename"] == "KeyboardInterrupt"


def test_errors(client):
    assert client.get("/api/notebooks/nope.ipynb").status_code == 404
    assert client.post("/api/notebooks", json={"path": "../x.ipynb"}).status_code == 403
    client.post("/api/notebooks", json={"path": "a.ipynb"})
    assert client.post("/api/notebooks", json={"path": "a.ipynb"}).status_code == 409
    assert client.patch("/api/notebooks/a.ipynb/cells/zzz", json={"source": "x"}).status_code == 404


def test_websocket_sees_agent_changes(client):
    client.post("/api/notebooks", json={"path": "w.ipynb"})
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "hello"
        ws.send_json({"type": "open", "path": "w.ipynb"})
        assert ws.receive_json()["type"] == "snapshot"
        client.post("/api/notebooks/w.ipynb/cells", json={"source": "from the agent"})
        while True:
            ev = ws.receive_json()
            if ev["type"] == "op":
                break
        assert ev["op"]["kind"] == "insert" and ev["op"]["cell"]["source"] == "from the agent"


def test_websocket_sees_direct_file_edit(client):
    import nbformat
    client.post("/api/notebooks", json={"path": "d.ipynb", "cells": [{"source": "old"}]})
    client.get("/api/notebooks/d.ipynb")
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        time.sleep(0.3)
        p = client.root / "d.ipynb"
        nb = nbformat.read(p, as_version=4)
        nb.cells[0].source = "edited by hand"
        nbformat.write(nb, p)
        while True:
            ev = ws.receive_json()
            if ev["type"] == "snapshot":
                break
        assert ev["notebook"]["cells"][0]["source"] == "edited by hand"


def test_agent_edit_of_focused_cell_becomes_suggestion(client):
    client.post("/api/notebooks", json={"path": "f.ipynb", "cells": [{"source": "mine"}]})
    cid = client.get("/api/notebooks/f.ipynb").json()["notebook"]["cells"][0]["id"]
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "focus", "path": "f.ipynb", "id": cid})
        ws.send_json({"type": "open", "path": "f.ipynb"})  # round trip so focus is processed
        while ws.receive_json()["type"] != "snapshot":
            pass
        r = client.patch(f"/api/notebooks/f.ipynb/cells/{cid}", json={"source": "agent"})
        assert r.status_code == 409
        nb = client.get("/api/notebooks/f.ipynb").json()
        assert nb["notebook"]["cells"][0]["source"] == "mine"
        assert nb["conflicts"][cid]["source"] == "agent"


def test_kernel_starts_in_project_root(client):
    """Paths in cells are relative to the project, whatever folder the notebook is in."""
    (client.root / "data").mkdir()
    (client.root / "data" / "x.txt").write_text("hi")
    client.post("/api/notebooks", json={"path": "analysis/deep/qc.ipynb"})
    r = client.post("/api/notebooks/analysis/deep/qc.ipynb/cells", json={
        "source": "import os\nprint(open('data/x.txt').read(), os.getcwd() == os.environ['MENDEL_PROJECT_ROOT'])",
        "run": True})
    assert r.json()["run"]["outputs"][0]["text"].split() == ["hi", "True"]


def test_append_goes_above_trailing_blank_cell(client):
    """After Shift+Enter the researcher has an empty last cell; agent cells go above it."""
    client.post("/api/notebooks", json={"path": "b.ipynb", "cells": [{"source": "a = 1"}, {"source": ""}]})
    for src in ("first", "second"):
        assert client.post("/api/notebooks/b.ipynb/cells", json={"source": src}).status_code == 201
    cells = client.get("/api/notebooks/b.ipynb").json()["notebook"]["cells"]
    assert [c["source"] for c in cells] == ["a = 1", "first", "second", ""]
    # explicit positions are left alone
    client.post("/api/notebooks/b.ipynb/cells", json={"source": "end", "index": 99})
    assert client.get("/api/notebooks/b.ipynb").json()["notebook"]["cells"][-1]["source"] == "end"


def test_project_files_are_served_but_nothing_outside(client):
    (client.root / "results").mkdir()
    (client.root / "results" / "report.html").write_text("<h1>QC</h1>")
    r = client.get("/files/results/report.html")
    assert r.status_code == 200 and r.text == "<h1>QC</h1>" and r.headers["content-type"].startswith("text/html")
    assert client.get("/files/results/missing.html").status_code == 404
    assert client.get("/files/%2E%2E/%2E%2E/etc/passwd").status_code in (403, 404)
