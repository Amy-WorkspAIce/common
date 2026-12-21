"""Scripts print non-ASCII text on a console that isn't UTF-8 (AMY-186)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "no_comments.py"
TEXT = "— ─ é"


def cp1252_console() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    return env | {"PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}


def test_amy_186_no_comments_prints_non_ascii_on_a_cp1252_console(tmp_path):
    git = shutil.which("git") or "git"
    subprocess.run([git, "init", "-q"], cwd=tmp_path, check=True)  # noqa: S603
    (tmp_path / "bad.py").write_text(f"x = 1  {'#'} {TEXT}\n", encoding="utf-8")
    subprocess.run([git, "add", "bad.py"], cwd=tmp_path, check=True)  # noqa: S603
    run = subprocess.run(  # noqa: S603
        [sys.executable, str(SCRIPT)], cwd=tmp_path, env=cp1252_console(), capture_output=True
    )
    out = run.stdout.decode("utf-8")
    assert run.returncode == 1
    assert b"Traceback" not in run.stderr
    assert f"bad.py:1: # {TEXT}" in out
