import json

from mendel.cli import IMPORT_LINE, init_project


def test_init_empty_project(tmp_path):
    init_project(tmp_path)
    assert (tmp_path / ".mendel" / "AGENTS.md").read_text().count("mendel add") >= 1
    assert IMPORT_LINE in (tmp_path / "CLAUDE.md").read_text()
    allow = json.loads((tmp_path / ".claude" / "settings.json").read_text())["permissions"]["allow"]
    assert allow == ["Bash(mendel:*)"]
    assert (tmp_path / ".mendel" / ".gitignore").read_text().split() == ["server.json", "outputs/"]


def test_init_keeps_existing_files_and_is_idempotent(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("# My project\nkeep me\n")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)"]}, "x": 1}))
    init_project(tmp_path)
    assert init_project(tmp_path) == ["wrote .mendel/AGENTS.md"]  # second run changes nothing else
    claude = (tmp_path / "CLAUDE.md").read_text()
    assert claude.startswith("# My project\nkeep me\n") and claude.count(IMPORT_LINE) == 1
    data = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert data["x"] == 1 and data["permissions"]["allow"] == ["Bash(ls:*)", "Bash(mendel:*)"]
