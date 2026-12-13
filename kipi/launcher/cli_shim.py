"""A ``kipi`` command for KiPI's command line (#270), in the launcher's data folder.

The launcher's environment holds KiPI's packages but not KiPI itself (KiPI runs from its
folder with ``PYTHONPATH``), so it has no ``kipi`` script. The launcher writes one into
``<data dir>/bin`` after each setup: ``kipi.cmd`` on Windows, a ``kipi`` shell script
elsewhere, running ``python -m kipi`` in the environment as :func:`kipi.launcher.main.launch`
does. ``kipi_launcher.py --install-cli`` writes it and puts it on the PATH.

(``pip install`` of KiPI gives a ``kipi`` command of its own, from pyproject.toml.)
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path
from typing import Optional

from kipi.launcher import paths

MARK = "Made by KiPI's launcher"


def shim_path(data: Path, platform: Optional[str] = None) -> Path:
    name = "kipi.cmd" if (platform or sys.platform) == "win32" else "kipi"
    return data / "bin" / name


def shim_text(python: Path, root: Path, platform: Optional[str] = None) -> str:
    """The ``kipi`` command: ``python -m kipi`` with this KiPI folder, standalone, passing
    on its arguments and exit code."""
    if (platform or sys.platform) == "win32":
        return ("@echo off\r\n"
                f"rem {MARK} (kipi_launcher.py --install-cli): KiPI's command line.\r\n"
                "setlocal\r\n"
                f'set "PYTHONPATH={root};%PYTHONPATH%"\r\n'
                'set "KIPI_HOST=standalone"\r\n'
                f'"{python}" -m kipi %*\r\n'
                "exit /b %ERRORLEVEL%\r\n")
    return ("#!/bin/sh\n"
            f"# {MARK} (kipi_launcher.py --install-cli): KiPI's command line.\n"
            f'PYTHONPATH={shlex.quote(str(root))}"${{PYTHONPATH:+:$PYTHONPATH}}"\n'
            "KIPI_HOST=standalone\n"
            "export PYTHONPATH KIPI_HOST\n"
            f'exec {shlex.quote(str(python))} -m kipi "$@"\n')


def write_shim(env: Path, data: Path, root: Path = paths.KIPI_ROOT,
               platform: Optional[str] = None) -> Path:
    """Write (or rewrite) the ``kipi`` command for the environment ``env``."""
    path = shim_path(data, platform)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = shim_text(paths.env_python(env, platform=platform), root, platform)
    path.write_bytes(text.encode("utf-8"))
    if (platform or sys.platform) != "win32":
        path.chmod(0o755)
    return path


def on_path(folder: Path, environ=None) -> bool:
    env = os.environ if environ is None else environ
    want = os.path.normcase(str(Path(folder).resolve()))
    return any(os.path.normcase(str(Path(p).resolve())) == want
               for p in env.get("PATH", "").split(os.pathsep) if p)


def install(env: Path, data: Path) -> str:
    """Write the ``kipi`` command and put it on the PATH; what was done, in words."""
    shim = write_shim(env, data)
    folder = shim.parent
    if sys.platform == "win32":
        if add_to_user_path(folder):
            return (f"Wrote {shim} and added {folder} to your PATH. Open a new terminal "
                    "and run: kipi --help")
        return f"Wrote {shim} ({folder} is on your PATH). Run: kipi --help"
    link_dir = Path.home() / ".local" / "bin"
    link = link_dir / "kipi"
    try:
        link_dir.mkdir(parents=True, exist_ok=True)
        if link.is_symlink() or link.exists():
            if not (link.is_symlink() and Path(os.readlink(link)) == shim):
                return (f"Wrote {shim}, but {link} is something else already: add {folder} "
                        "to your PATH instead.")
        else:
            link.symlink_to(shim)
    except OSError as e:
        return f"Wrote {shim}; could not link it from {link} ({e}): add {folder} to your PATH."
    if on_path(link_dir):
        return f"Wrote {shim}, linked from {link}. Run: kipi --help"
    return (f"Wrote {shim}, linked from {link}; {link_dir} is not on your PATH: add it "
            f'(export PATH="$HOME/.local/bin:$PATH" in your shell\'s profile).')


def add_to_user_path(folder: Path) -> bool:
    """Add ``folder`` to the user's PATH (Windows, HKCU\\Environment) and tell running
    programs; False if it was there already."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0,
                        winreg.KEY_READ | winreg.KEY_WRITE) as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            value, kind = "", winreg.REG_EXPAND_SZ
        parts = [p for p in value.split(";") if p]
        want = os.path.normcase(str(folder))
        if any(os.path.normcase(os.path.expandvars(p)) == want for p in parts):
            return False
        winreg.SetValueEx(key, "Path", 0, kind, ";".join([*parts, str(folder)]))
    try:            # new terminals see it without signing out
        import ctypes
        HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
        ctypes.windll.user32.SendMessageTimeoutW(HWND_BROADCAST, WM_SETTINGCHANGE, 0,
                                                 "Environment", SMTO_ABORTIFHUNG, 2000, None)
    except (AttributeError, OSError):
        pass
    return True
