"""Dataset cards: scanning, problems, TODOs for uncarded reads, adopt, CLI, REST, upgrade notes."""

import json

import pytest
from fastapi.testclient import TestClient

from mendel import datasets as ds
from mendel.cli import init_project, main
from mendel.server import create_app


@pytest.fixture
def proj(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".mendel").mkdir()
    ds.set_researcher(tmp_path, "A. Researcher")
    return tmp_path


def write(p, text="a,b\n1,2\n"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def test_folder_card_describes_its_folder_but_not_subcards(proj):
    write(proj / "datasets/ctd/station_A1.csv")
    write(proj / "datasets/ctd/notes.txt", "x")
    write(proj / "datasets/ctd/sub/x.csv")
    card = ds.new_card(proj, "ctd", kind="provided", storage="repo")
    assert card == proj / "datasets/ctd/dataset.md"
    ds.new_card(proj, "ctd-sub", kind="provided", at="datasets/ctd/sub")
    s = ds.scan(proj)
    by = {c["id"]: c for c in s["cards"]}
    assert [f["path"] for f in by["ctd"]["files"]] == ["datasets/ctd/notes.txt", "datasets/ctd/station_A1.csv"]
    assert [f["path"] for f in by["ctd-sub"]["files"]] == ["datasets/ctd/sub/x.csv"]
    assert by["ctd"]["meta"]["added_by"] == "A. Researcher"
    assert s["unregistered"] == []


def test_card_only_and_linked_files(proj, tmp_path_factory):
    elsewhere = tmp_path_factory.mktemp("share")
    write(elsewhere / "sst_2015.nc", "x" * 10)
    ds.new_card(proj, "usgs-api", kind="external", storage="on-demand", files=[],
                source_url="https://waterservices.usgs.gov/nwis/iv/")
    ds.new_card(proj, "sst", kind="external", storage="linked", files=[str(elsewhere / "sst_*.nc")],
                source_url="https://example.org/sst")
    by = {c["id"]: c for c in ds.scan(proj)["cards"]}
    assert by["usgs-api"]["files"] == [] and by["usgs-api"]["path"] == "datasets/usgs-api.md"
    assert by["sst"]["bytes"] == 10


def test_problems(proj):
    write(proj / "datasets/x.md", "---\nmendel: dataset\nid: x\nstatus: available\nkind: external\n"
                                  "files: [missing.csv]\n---\nbody\n")
    write(proj / "datasets/stray.csv")
    write(proj / "datasets/notes.md", "# not a card\n")
    s = ds.scan(proj)
    probs = s["cards"][0]["problems"]
    for want in ("missing title", "missing storage", "missing added_by", "missing accessed_at",
                 "external data needs source.url or source.citation", "file not found: missing.csv"):
        assert want in probs, probs
    assert s["unregistered"] == ["datasets/stray.csv"]
    assert "unregistered" in ds.summary(proj)


def test_large_repo_dataset_needs_confirmation(proj):
    write(proj / "datasets/big/a.bin", "x")
    (proj / "datasets/big/a.bin").write_bytes(b"\0" * ds.LARGE_BYTES)
    ds.new_card(proj, "big", kind="provided", storage="repo")
    assert any("confirm with the researcher" in p for p in ds.find(proj, "big")["problems"])


def test_inventory_detects_changes(proj):
    f = write(proj / "datasets/d/a.csv")
    ds.new_card(proj, "d", kind="provided", storage="repo")
    ds.update_card(proj, "d")
    meta, _ = ds.read_card(proj / "datasets/d/dataset.md")
    assert meta["inventory"]["count"] == 1 and "a.csv" in meta["inventory"]["sha256"]
    f.write_text("changed\n")
    assert "checksum changed: a.csv" in ds.scan(proj, check_sums=True)["cards"][0]["problems"]


def test_local_storage_is_gitignored(proj):
    write(proj / "datasets/l/big.csv")
    ds.new_card(proj, "l", kind="external", storage="local", source_url="https://x")
    assert "/l/big.csv" in (proj / "datasets/.gitignore").read_text()


def test_uncarded_read_and_todo(proj):
    write(proj / "data/s1.csv")
    write(proj / "datasets/ok/a.csv")
    ds.new_card(proj, "ok", kind="provided", storage="repo")
    src = "import pandas as pd\na = pd.read_csv('datasets/ok/a.csv')\nb = pd.read_csv(\"data/s1.csv\")\nc = f'{x}.csv'"
    found = ds.uncarded(proj, src, "work/nb.ipynb")
    assert found == [(proj / "data/s1.csv").resolve()]
    card = ds.record_todo(proj, found[0], "work/nb.ipynb", "abc")
    c = ds.find(proj, "s1")
    assert c["status"] == "todo" and c["files"][0]["path"] == "data/s1.csv"
    assert ds.uncarded(proj, src, "work/nb.ipynb") == []  # covered by the TODO now
    assert "work/nb.ipynb (cell abc)" in card.read_text()


def test_adopt(proj):
    write(proj / "data/ctd/a.csv")
    write(proj / "data/ctd/b.csv")
    write(proj / "data/readme.md", "x")
    write(proj / "elsewhere/z.csv")
    made = ds.adopt(proj)
    assert [p.name for p in made] == ["data-ctd.md"]
    c = ds.find(proj, "data-ctd")
    assert c["status"] == "todo" and c["meta"]["storage"] == "linked" and len(c["files"]) == 2
    assert ds.adopt(proj) == []


def test_cli(proj, capsys):
    write(proj / "datasets/q/a.csv")
    with pytest.raises(SystemExit) as e:
        main(["datasets", "new", "q", "--kind", "provided", "--storage", "repo"])
    assert e.value.code == 0
    with pytest.raises(SystemExit):
        main(["datasets", "ls"])
    assert "q " in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        main(["datasets", "check"])
    assert e.value.code == 0  # problems are reported, not an error...
    assert "still requested" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        main(["datasets", "check", "--strict"])
    assert e.value.code == 1  # ...unless asked
    with pytest.raises(SystemExit):
        main(["datasets", "researcher"])
    assert "A. Researcher" in capsys.readouterr().out


def test_rest_and_cell_warning(proj):
    write(proj / "data/s1.csv")
    write(proj / "datasets/ok/a.csv")
    ds.new_card(proj, "ok", kind="provided", storage="repo")
    with TestClient(create_app(proj)) as c:
        cards = c.get("/api/datasets").json()["cards"]
        assert [x["id"] for x in cards] == ["ok"]
        d = c.get("/api/datasets/ok").json()
        assert "## Description" in d["body"]
        pv = c.get("/api/datasets/datasets/ok/dataset.md/preview").json()
        assert pv["kind"] == "table" and pv["header"] == ["a", "b"]
        c.post("/api/notebooks", json={"path": "nb.ipynb"})
        r = c.post("/api/notebooks/nb.ipynb/cells", json={"source": "open('data/s1.csv')"}).json()
        assert r["dataset_todos"][0]["file"] == "data/s1.csv"
        assert c.post("/api/show", json={"dataset": "ok"}).json() == {"ok": True}
        assert c.post("/api/show", json={"dataset": "nope"}).status_code == 404


def test_upgrade_notes(tmp_path, monkeypatch, capsys):
    from mendel import update

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MENDEL_NO_UPDATE_CHECK", "1")
    init_project(tmp_path)
    assert not (tmp_path / ".mendel/upgrade-notes.json").exists()  # fresh install: nothing to explain
    assert (tmp_path / ".mendel/DATASETS.md").exists()
    agents = tmp_path / ".mendel/AGENTS.md"
    agents.write_text(agents.read_text().replace(f"v{update.installed_version()}", "v0.1.0"))
    done = init_project(tmp_path)
    assert any("upgraded from 0.1.0" in d for d in done)
    assert json.loads((tmp_path / ".mendel/upgrade-notes.json").read_text())["from"] == "0.1.0"
    with pytest.raises(SystemExit):
        main(["check-update", "--hook"])
    assert "[mendel upgrade]" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["check-update", "--ack"])
    assert not (tmp_path / ".mendel/upgrade-notes.json").exists()


def test_upgrade_sections():
    from mendel.update import upgrade_sections

    text = "# x\n## v0.3.0: c\nC\n## v0.2.0: b\nB\n## v0.1.0: a\nA\n"
    assert [v for v, _ in upgrade_sections(text, "0.1.0", "0.3.0")] == ["0.3.0", "0.2.0"]
    assert upgrade_sections(text, "0.3.0", "0.3.0") == []


def test_upgrading_has_entry_for_this_version():
    from importlib.resources import files

    from mendel.update import installed_version

    text = files("mendel").joinpath("agent/UPGRADING.md").read_text()
    assert f"## v{installed_version()}" in text, "add an UPGRADING.md entry for this release (see CLAUDE.md)"


def test_set_fields_and_finish_reminder(proj):
    write(proj / "datasets/r/a.fastq.gz", "x")
    ds.new_card(proj, "r", kind="external", source_url="https://ncbi/x", storage="repo")
    assert any("still requested" in p for p in ds.find(proj, "r")["problems"])
    ds.set_fields(proj, "r", ["status=available", "accessed_at=now", "source.method=fasterq-dump X", "tags=[a, b]"],
                  {"Contents": "- reads"}, log="downloaded")
    meta, body = ds.read_card(proj / "datasets/r/dataset.md")
    assert meta["status"] == "available" and meta["accessed_at"].startswith("20")
    assert meta["source"]["method"] == "fasterq-dump X" and meta["tags"] == ["a", "b"]
    assert "## Contents\n- reads\n" in body and "downloaded" in body.split("## Log")[1]
    assert ds.find(proj, "r")["problems"] == []
    with pytest.raises(ds.DatasetError):
        ds.set_fields(proj, "r", ["status=done"])
