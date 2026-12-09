import json

from mendel.cli import IMPORT_LINE, init_project


def test_init_empty_project(tmp_path):
    init_project(tmp_path)
    assert (tmp_path / ".mendel" / "AGENTS.md").read_text().count("mendel add") >= 1
    assert IMPORT_LINE in (tmp_path / "CLAUDE.md").read_text()
    allow = json.loads((tmp_path / ".claude" / "settings.json").read_text())["permissions"]["allow"]
    assert allow == ["Bash(mendel:*)"]
    assert (tmp_path / ".mendel" / ".gitignore").read_text().split() == ["server.json", "outputs/", "upgrade-notes.json"]
    assert (tmp_path / ".mendel" / "DATASETS.md").read_text().count("15 MB") >= 1
    assert (tmp_path / ".mendel" / "UPGRADING.md").exists()


def test_init_keeps_existing_files_and_is_idempotent(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("# My project\nkeep me\n")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)"]}, "x": 1}))
    init_project(tmp_path)
    assert init_project(tmp_path) == [  # second run changes nothing else
        "wrote .mendel/AGENTS.md, .mendel/DATASETS.md, .mendel/UPGRADING.md"]
    claude = (tmp_path / "CLAUDE.md").read_text()
    assert claude.startswith("# My project\nkeep me\n") and claude.count(IMPORT_LINE) == 1
    data = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert data["x"] == 1 and data["permissions"]["allow"] == ["Bash(ls:*)", "Bash(mendel:*)"]


def test_init_installs_update_hook_and_version_stamp(tmp_path):
    from mendel.update import installed_version, project_files_version

    init_project(tmp_path)
    init_project(tmp_path)
    start = json.loads((tmp_path / ".claude" / "settings.json").read_text())["hooks"]["SessionStart"]
    assert [h["command"] for g in start for h in g["hooks"]] == ["mendel check-update --hook"]
    assert project_files_version(tmp_path) == installed_version()


def test_update_messages(tmp_path, monkeypatch, capsys):
    from mendel import update

    monkeypatch.setenv("MENDEL_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MENDEL_NO_UPDATE_CHECK", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(update, "installed_version", lambda: "0.2.0")
    monkeypatch.setattr(update, "fetch_latest", lambda: "0.10.0")
    msgs = update.messages(force=True)
    assert len(msgs) == 1 and "0.10.0" in msgs[0] and "every other project" in msgs[0]

    (tmp_path / ".mendel").mkdir()
    (tmp_path / ".mendel" / "AGENTS.md").write_text("<!-- mendel-agent v0.1.0 -->\n")
    monkeypatch.setattr(update, "fetch_latest", lambda: None)  # offline: falls back to the cache
    msgs = update.messages(force=True)
    assert len(msgs) == 2 and "mendel 0.1.0" in msgs[1]

    # Without force, nothing touches the network: the cached answer is used.
    monkeypatch.setattr(update, "fetch_latest", lambda: 1 / 0)
    assert len(update.messages()) == 2
    update.notify_on_command()
    assert "0.10.0" in capsys.readouterr().err
    update.notify_on_command()  # already told today
    assert capsys.readouterr().err == ""

    monkeypatch.setenv("MENDEL_NO_UPDATE_CHECK", "1")
    assert update.messages(force=True) == []


def test_refresh_if_stale(tmp_path, monkeypatch):
    from mendel import update

    monkeypatch.setenv("MENDEL_HOME", str(tmp_path))
    monkeypatch.delenv("MENDEL_NO_UPDATE_CHECK", raising=False)
    calls = []
    monkeypatch.setattr(update, "fetch_latest", lambda: calls.append(1) or "9.9.9")
    update.refresh_if_stale()
    update.refresh_if_stale()  # fresh cache: no second fetch
    assert calls == [1] and update.read_cache()["latest"] == "9.9.9"
