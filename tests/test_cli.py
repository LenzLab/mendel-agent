"""How the CLI shows outputs to agents: short errors, files in .mendel/outputs/."""

import base64

from mendel import cli

TB = ["\x1b[31m-----\x1b[0m", "Cell \x1b[32mIn[3], line 2\x1b[0m", "    df = pd.read_csv('x.csv')",
      "FileNotFoundError: [Errno 2] No such file or directory: 'x.csv'"]


def test_error_is_one_line_with_traceback_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "OUTPUTS", tmp_path / ".mendel" / "outputs")
    out = cli.format_outputs([{"output_type": "error", "ename": "FileNotFoundError",
                               "evalue": "[Errno 2] No such file or directory: 'x.csv'", "traceback": TB}],
                             cli.file_stem("analysis/qc.ipynb", "abc123"))
    first, second = out.splitlines()
    assert first == "FileNotFoundError: [Errno 2] No such file or directory: 'x.csv'  (cell line 2)"
    assert second == "[full traceback: .mendel/outputs/analysis_qc-abc123-traceback.txt]"
    saved = (tmp_path / ".mendel/outputs/analysis_qc-abc123-traceback.txt").read_text()
    assert "pd.read_csv" in saved and "\x1b" not in saved


def test_figure_saved_without_its_text_twin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "OUTPUTS", tmp_path / ".mendel" / "outputs")
    png = base64.b64encode(b"\x89PNG fake").decode()
    out = cli.format_outputs([{"output_type": "display_data",
                               "data": {"image/png": png, "text/plain": "<Figure size 640x480 with 1 Axes>"}},
                              {"output_type": "execute_result", "data": {"text/plain": "42"}}], "plot-c1")
    assert out.splitlines() == ["[image/png saved to .mendel/outputs/plot-c1-0.png]", "42"]
    assert (tmp_path / ".mendel/outputs/plot-c1-0.png").read_bytes() == b"\x89PNG fake"


def test_status_when_not_running(capsys):
    class A:
        url = "http://127.0.0.1:9"  # nothing listens on the discard port
    assert cli.cmd_status(A()) == 1
    assert "not running" in capsys.readouterr().out
