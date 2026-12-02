import asyncio
import json

import nbformat
import pytest

from copepod.model import NotebookError, NotebookStore, make_cell, normalize, serialize


@pytest.fixture
def store(tmp_path):
    return NotebookStore(tmp_path)


def write_nb(path, cells):
    nb = nbformat.v4.new_notebook()
    nb.cells = cells
    path.write_bytes(serialize(nb))
    return nb


def disk(store, rel):
    return nbformat.reads((store.root / rel).read_text(), as_version=4)


async def edit_on_disk(store, rel, fn):
    """Simulate the agent editing the file directly, then the watcher firing."""
    nb = disk(store, rel)
    fn(nb)
    (store.root / rel).write_bytes(serialize(nb))
    await store.external_change(store.root / rel)


# ---------- basics ----------
async def test_create_list_and_reload(store):
    await store.create("a/one.ipynb", [{"cell_type": "markdown", "source": "# hi"}])
    assert [n["path"] for n in store.list()] == ["a/one.ipynb"]
    nb = disk(store, "a/one.ipynb")
    assert nb.cells[0].source == "# hi" and nb.cells[0].id


async def test_paths_cannot_escape(store):
    with pytest.raises(NotebookError):
        store.resolve("../evil.ipynb")
    with pytest.raises(NotebookError):
        store.resolve("notes.txt")


def test_old_notebooks_get_cell_ids(store, tmp_path):
    raw = {"nbformat": 4, "nbformat_minor": 2, "metadata": {},
           "cells": [{"cell_type": "code", "metadata": {}, "source": ["a = 1\n", "a"],
                      "outputs": [], "execution_count": None}]}
    (tmp_path / "old.ipynb").write_text(json.dumps(raw))
    note = store.get("old.ipynb")
    assert note.nb.cells[0]["id"] and note.nb.cells[0]["source"] == "a = 1\na"


async def test_ops_and_autosave(store):
    note = await store.create("n.ipynb")
    first = note.nb.cells[0]["id"]
    events = []
    store.listeners.append(events.append)
    op = await store.apply("n.ipynb", {"kind": "insert", "after": first, "cell": {"source": "x = 2"}})
    new = op["cell"]["id"]
    await store.apply("n.ipynb", {"kind": "update", "id": first, "source": "# title", "cell_type": "markdown"})
    await store.apply("n.ipynb", {"kind": "move", "id": new, "index": 0})
    assert [c["id"] for c in note.nb.cells] == [new, first]
    assert note.nb.cells[1]["cell_type"] == "markdown" and "outputs" not in note.nb.cells[1]
    assert note.dirty
    await asyncio.sleep(0.7)
    assert not note.dirty
    assert [c.id for c in disk(store, "n.ipynb").cells] == [new, first]
    assert any(e["type"] == "saved" for e in events)


async def test_deleting_last_cell_leaves_one(store):
    note = await store.create("n.ipynb")
    await store.apply("n.ipynb", {"kind": "delete", "id": note.nb.cells[0]["id"]})
    assert len(note.nb.cells) == 1


# ---------- merge rules ----------
async def test_disk_only_change_is_taken(store):
    note = await store.create("m.ipynb", [{"source": "a = 1"}, {"source": "b = 2"}])
    cid = note.nb.cells[1]["id"]
    await edit_on_disk(store, "m.ipynb", lambda nb: nb.cells[1].update(source="b = 3"))
    assert note.nb.cells[1]["source"] == "b = 3" and not note.conflicts


async def test_local_change_survives_unrelated_disk_change(store):
    note = await store.create("m.ipynb", [{"source": "a = 1"}, {"source": "b = 2"}])
    await store.apply("m.ipynb", {"kind": "update", "id": note.nb.cells[0]["id"], "source": "a = 100"})
    await edit_on_disk(store, "m.ipynb", lambda nb: nb.cells[1].update(source="b = 3"))
    assert [c["source"] for c in note.nb.cells] == ["a = 100", "b = 3"]
    await store.flush(note)
    assert [c.source for c in disk(store, "m.ipynb").cells] == ["a = 100", "b = 3"]


async def test_both_changed_keeps_ours_and_records_conflict(store):
    note = await store.create("m.ipynb", [{"source": "a = 1"}])
    cid = note.nb.cells[0]["id"]
    await store.apply("m.ipynb", {"kind": "update", "id": cid, "source": "mine"})
    await edit_on_disk(store, "m.ipynb", lambda nb: nb.cells[0].update(source="theirs"))
    assert note.nb.cells[0]["source"] == "mine"
    assert note.conflicts[cid]["source"] == "theirs"
    await store.resolve_conflict("m.ipynb", cid, "theirs")
    assert note.nb.cells[0]["source"] == "theirs" and not note.conflicts


async def test_focused_cell_is_never_overwritten(store):
    note = await store.create("m.ipynb", [{"source": "a = 1"}])
    cid = note.nb.cells[0]["id"]  # saved: ours == base
    note.editing = {cid}
    await edit_on_disk(store, "m.ipynb", lambda nb: nb.cells[0].update(source="agent"))
    assert note.nb.cells[0]["source"] == "a = 1" and cid in note.conflicts
    note.editing = set()
    await edit_on_disk(store, "m.ipynb", lambda nb: nb.cells[0].update(source="agent again"))
    assert note.nb.cells[0]["source"] == "agent again"


async def test_disk_adds_deletes_and_reorders(store):
    note = await store.create("m.ipynb", [{"source": "1"}, {"source": "2"}, {"source": "3"}])
    ids = [c["id"] for c in note.nb.cells]

    def change(nb):
        nb.cells = [nb.cells[2], nb.cells[0], make_cell("markdown", "new")]

    await edit_on_disk(store, "m.ipynb", change)
    assert [c["source"] for c in note.nb.cells] == ["3", "1", "new"]
    assert ids[1] not in [c["id"] for c in note.nb.cells]


async def test_local_new_cell_kept_in_place(store):
    note = await store.create("m.ipynb", [{"source": "1"}, {"source": "2"}])
    first = note.nb.cells[0]["id"]
    await store.apply("m.ipynb", {"kind": "insert", "after": first, "cell": {"source": "local"}})
    await edit_on_disk(store, "m.ipynb", lambda nb: nb.cells[1].update(source="2b"))
    assert [c["source"] for c in note.nb.cells] == ["1", "local", "2b"]


async def test_own_writes_and_garbage_are_ignored(store):
    note = await store.create("m.ipynb", [{"source": "1"}])
    v = note.version
    await store.external_change(store.root / "m.ipynb")  # our own save
    assert note.version == v
    (store.root / "m.ipynb").write_text('{"cells": [')  # half-written
    await store.external_change(store.root / "m.ipynb")
    assert note.version == v and note.nb.cells[0]["source"] == "1"
