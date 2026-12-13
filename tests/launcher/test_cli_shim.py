"""The `kipi` command the launcher writes for KiPI's command line (#270)."""

import sys
from pathlib import Path, PurePosixPath

import pytest

from kipi.launcher import cli_shim, paths


def test_windows_shim(tmp_path):
    env, data, root = tmp_path / "venv", tmp_path / "KiPI", Path(r"C:\KiPI folder")
    path = cli_shim.write_shim(env, data, root, platform="win32")
    assert path == data / "bin" / "kipi.cmd"
    text = path.read_text(encoding="utf-8")
    python = paths.env_python(env, platform="win32")
    assert f'"{python}" -m kipi %*' in text
    assert f'set "PYTHONPATH={root};%PYTHONPATH%"' in text
    assert 'set "KIPI_HOST=standalone"' in text
    assert "exit /b %ERRORLEVEL%" in text
    assert "pythonw" not in text            # a console Python: output reaches the terminal


def test_posix_shim(tmp_path):
    env, data = PurePosixPath("/home/me/v env"), tmp_path / "kipi"
    root = PurePosixPath("/opt/KiPI dir")
    path = cli_shim.write_shim(env, data, root, platform="linux")
    assert path == data / "bin" / "kipi"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/sh\n")
    assert "'/opt/KiPI dir'" in text                     # quoted
    assert "export PYTHONPATH KIPI_HOST" in text
    assert "exec '/home/me/v env/bin/python' -m kipi \"$@\"" in text


@pytest.mark.skipif(sys.platform == "win32", reason="runs the shell script")
def test_posix_shim_runs(tmp_path):
    import subprocess
    env = tmp_path / "venv"
    (env / "bin").mkdir(parents=True)
    python = env / "bin" / "python"      # this Python, venv and all
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    path = cli_shim.write_shim(env, tmp_path / "data")
    out = subprocess.run([str(path), "--version"], capture_output=True, text=True)
    assert out.returncode == 0 and "KiPI" in out.stdout


def test_install_cli_needs_kipi_set_up(tmp_path, monkeypatch):
    from kipi.launcher import main
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
    monkeypatch.setattr(main, "kicad_env_for", lambda *a: None)
    errors = []

    class UI:
        def error(self, text):
            errors.append(text)

    assert main.main(["--install-cli"], ui=UI()) == 2
    assert "not set up yet" in errors[0]
