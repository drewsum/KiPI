"""KiCad installs only kicad-python; KiPI's first click sets up the rest, and standalone
KiPI uses KiCad's environment when it lives in KiCad's plugin folders (#7)."""

import json
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from kipi.launcher import (
    deps, kicad_env, main as launcher, paths, plugin_setup, setup_env, state, system,
)
from kipi.launcher.install import InstallError
from kipi.launcher.system import Python
from kipi.launcher.ui_native import NativeUI, SilentUI, question_text

PY = Python(sys.executable, (3, 11, 5), True)
REQ = paths.requirements_file()


def _env(tmp_path, home_exists=True):
    """A stand-in virtual environment, made from a base Python that is (or is not) there."""
    env = tmp_path / "python-environments" / kicad_env.IDENTIFIER
    py = paths.env_python(env)
    py.parent.mkdir(parents=True)
    py.write_text("")
    home = tmp_path / "KiCad" / "bin"
    if home_exists:
        home.mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(f"home = {home}\ninclude-system-site-packages = true\n")
    return env


# --- Where KiCad keeps it -------------------------------------------------------------------

@pytest.mark.parametrize("root, version", [
    (PureWindowsPath(r"C:\Users\a\OneDrive\Documents\KiCad\10.0\3rdparty\plugins"
                     r"\com_github_drewsum_kipi"), "10.0"),
    (PurePosixPath("/home/a/.local/share/kicad/9.0/3rdparty/plugins/com_github_drewsum_kipi"),
     "9.0"),
    (PurePosixPath("/Users/a/Documents/KiCad/10.0/plugins/KiPI"), "10.0"),
    (PurePosixPath("/home/a/src/KiPI"), None),
    (PurePosixPath("/home/a/plugins/KiPI"), None),          # no version folder above
])
def test_kipi_knows_which_kicad_installed_it(root, version):
    assert kicad_env.kicad_version(root) == version


def test_kicads_cache_folder_on_each_platform(tmp_path):
    home = Path("/home/a")
    assert kicad_env.plugin_env("10.0", environ={"LOCALAPPDATA": r"C:\Users\a\AppData\Local"},
                                platform="win32", home=home) == \
        Path(r"C:\Users\a\AppData\Local") / "KiCad" / "10.0" / "python-environments" / \
        "com.github.drewsum.kipi"
    assert kicad_env.cache_dir(environ={}, platform="darwin", home=home) == \
        home / "Library" / "Caches" / "kicad"
    assert kicad_env.cache_dir(environ={}, platform="linux", home=home) == home / ".cache" / "kicad"
    assert kicad_env.cache_dir(environ={"XDG_CACHE_HOME": "/x"}, platform="linux", home=home) \
        == Path("/x") / "kicad"
    assert kicad_env.cache_dir(environ={"KICAD_CACHE_HOME": "/k", "XDG_CACHE_HOME": "/x"},
                               platform="linux", home=home) == Path("/k") / "kicad"


def test_the_identifier_is_the_plugins():
    plugin = json.loads((paths.KIPI_ROOT / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["identifier"] == kicad_env.IDENTIFIER
    assert kicad_env.PCM_FOLDER == "com_github_drewsum_kipi"


def test_an_environment_whose_kicad_is_gone_is_not_used(tmp_path, monkeypatch):
    env = _env(tmp_path, home_exists=False)
    assert "gone" in kicad_env.base_python_missing(env)
    root = tmp_path / "KiCad" / "10.0" / "3rdparty" / "plugins" / kicad_env.PCM_FOLDER
    monkeypatch.setattr(kicad_env, "plugin_env", lambda version, **kw: env)
    found, why = kicad_env.find(root)
    assert found is None and "gone" in why
    (tmp_path / "KiCad" / "bin").mkdir(parents=True)
    assert kicad_env.find(root) == (env, "")


# --- What is missing ------------------------------------------------------------------------

def test_requirements_are_met_by_name_and_version(tmp_path):
    req = tmp_path / "req.txt"
    req.write_text("# c\nPySide6-Essentials>=6.6\nnumpy>=1.24\nscipy>=1.11\nplotly\n")
    have = {"PySide6-Essentials": "6.12.0", "numpy": "1.21.0rc1", "plotly": "7.1.0"}
    assert kicad_env.unmet(req, have.get) == ["numpy>=1.24 (has 1.21.0rc1)", "scipy>=1.11"]
    have["numpy"], have["scipy"] = "2.5.4", "1.18.1"
    assert kicad_env.unmet(req, have.get) == []


def test_another_environment_can_be_asked(tmp_path, monkeypatch):
    """The launcher asks KiCad's environment, which it is not running in."""
    req = tmp_path / "req.txt"
    req.write_text("pytest>=1.0\nno-such-package-kipi>=1\n")
    monkeypatch.setattr(kicad_env, "env_python", lambda env: Path(sys.executable))
    assert kicad_env.unmet_in(tmp_path, req) == ["no-such-package-kipi>=1"]
    monkeypatch.setattr(kicad_env, "env_python", lambda env: tmp_path / "no-python")
    assert kicad_env.unmet_in(tmp_path, req) is None


def test_a_full_environment_is_recorded_not_set_up_again(tmp_path):
    env = _env(tmp_path)
    assert plugin_setup.reason(env, REQ, unmet=lambda r: ["numpy>=1.24"]) == plugin_setup.FIRST
    assert plugin_setup.reason(env, REQ, unmet=lambda r: []) is None
    st = state.load(env)
    assert st.tool == kicad_env.ADOPTED and st.requirements_hash == deps.requirements_hash(REQ)
    assert plugin_setup.reason(env, REQ, unmet=lambda r: pytest.fail("asked again")) is None


def test_new_requirements_are_set_up_only_if_unmet(tmp_path):
    env = _env(tmp_path)
    state.save(env, state.State(requirements_hash="old", pardiso=True, tool="pip"))
    assert plugin_setup.reason(env, REQ, unmet=lambda r: ["scipy>=9"]) == plugin_setup.CHANGED
    assert plugin_setup.reason(env, REQ, unmet=lambda r: []) is None
    st = state.load(env)
    assert st.pardiso and st.tool == "pip"                 # what it was set up with stays


def test_adopting_notices_pardiso(tmp_path):
    env = _env(tmp_path)
    site = env / ("Lib/site-packages" if sys.platform == "win32" else "lib/python3.11/site-packages")
    (site / "pypardiso-0.4.7.dist-info").mkdir(parents=True)
    assert kicad_env.adopt(env, "h", "3.11.5").pardiso


def test_pip_runs_as_kicad_runs_it(tmp_path):
    environ = kicad_env.pip_environ(tmp_path, {"PYTHONHOME": "x", "PYTHONPATH": "y", "PATH": "p"})
    assert environ == {"PATH": "p", "VIRTUAL_ENV": str(tmp_path)}


# --- Installing into KiCad's environment -----------------------------------------------------

class FakeInstaller:
    made = []
    fail_with_uv = False

    def __init__(self, python, env, on_line, uv=None, environ=None):
        self.env, self.uv, self.environ, self.calls = env, uv, environ, []
        FakeInstaller.made.append(self)

    tool = property(lambda self: "uv" if self.uv else "pip")

    def create_env(self):
        pytest.fail("KiCad's environment must never be made again")

    def install(self, requirements=None, packages=()):
        if self.uv and FakeInstaller.fail_with_uv:
            raise InstallError("uv: broken")
        self.calls.append(("install", tuple(packages)))

    def uninstall(self, packages):
        self.calls.append(("uninstall", tuple(packages)))


def _summary(env):
    plan = deps.Plan([deps.Package("numpy", "2.5.4", 13_000_000)], [], "live")
    return setup_env.Summary(plugin_setup.FIRST, PY, env, plan, False, "no MKL", False,
                             intro=plugin_setup.intro(plugin_setup.FIRST))


def test_kicads_environment_is_installed_into_not_remade(tmp_path, monkeypatch):
    FakeInstaller.made, FakeInstaller.fail_with_uv = [], True
    monkeypatch.setattr(setup_env, "Installer", FakeInstaller)
    env = _env(tmp_path)
    st = setup_env.perform(_summary(env), False, tmp_path / "KiPI", REQ, lambda line: None,
                           lambda f: None, lambda inst: None, uv=["uv"], owned=False)
    uv_try, pip_try = FakeInstaller.made
    assert uv_try.uv and not pip_try.uv and pip_try.calls == [("install", ())]
    assert pip_try.environ["VIRTUAL_ENV"] == str(env) and "PYTHONHOME" not in pip_try.environ
    assert state.load(env) == st and (env / "pyvenv.cfg").is_file()


def test_kicads_environment_without_python_is_not_made(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_env, "Installer", FakeInstaller)
    with pytest.raises(InstallError, match="Recreate|recreate"):
        setup_env.perform(_summary(tmp_path / "gone"), False, tmp_path, REQ, lambda line: None,
                          lambda f: None, lambda inst: None, uv=None, owned=False)


# --- The plugin's first start ---------------------------------------------------------------

@pytest.fixture
def plugin(tmp_path, monkeypatch):
    """This Python as KiCad's plugin environment, with nothing of KiPI's in it."""
    env = _env(tmp_path)
    monkeypatch.setattr(sys, "prefix", str(env))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "KiCad" / "bin"))
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    monkeypatch.setattr(kicad_env, "unmet", lambda req: ["numpy>=1.24"])
    monkeypatch.setattr(plugin_setup, "reason",
                        lambda env, req, unmet=None: None if state.load(env) else plugin_setup.FIRST)
    calls = []

    def call(cmd, **kw):
        calls.append(cmd)
        state.save(env, state.State(requirements_hash=deps.requirements_hash(REQ)))
        return 0
    monkeypatch.setattr(plugin_setup.subprocess, "call", call)
    return env, calls


def test_the_first_click_runs_the_setup_screen_once(plugin):
    env, calls = plugin
    assert plugin_setup.ensure(lambda text: None)
    assert calls == [[sys.executable, "-m", "kipi.launcher.plugin_setup"]]
    assert plugin_setup.ensure(lambda text: None) and len(calls) == 1
    assert not (env / plugin_setup.LOCK_NAME).exists()


def test_a_canceled_setup_does_not_start_kipi(plugin, monkeypatch):
    monkeypatch.setattr(plugin_setup.subprocess, "call", lambda cmd, **kw: 1)
    assert not plugin_setup.ensure(lambda text: None)


def test_a_second_click_during_setup_does_nothing(plugin):
    env, calls = plugin
    (env / plugin_setup.LOCK_NAME).write_text("")
    assert not plugin_setup.ensure(lambda text: None) and calls == []


def test_a_stale_lock_is_ignored(plugin):
    import os
    env, calls = plugin
    lock = env / plugin_setup.LOCK_NAME
    lock.write_text("")
    old = lock.stat().st_mtime - plugin_setup.LOCK_STALE_S - 10
    os.utime(lock, (old, old))
    assert plugin_setup.ensure(lambda text: None) and len(calls) == 1


def test_a_system_python_is_left_alone(monkeypatch):
    monkeypatch.setattr(sys, "base_prefix", sys.prefix)
    monkeypatch.setattr(plugin_setup, "reason", lambda *a, **k: pytest.fail("checked"))
    assert plugin_setup.ensure(lambda text: None)


# --- KiCad's Python cannot run KiPI (macOS, #237) ------------------------------------------

def test_a_supported_python_is_not_handed_off():
    fail = lambda *a, **k: pytest.fail("handed off")  # noqa: E731
    assert plugin_setup.handoff(["kipi_entry.py"], fail, fail, version=(3, 10, 0)) is None
    assert plugin_setup.handoff(["kipi_entry.py"], fail, fail, version=(3, 13, 2)) is None


def test_a_too_new_python_is_handed_off(tmp_path, monkeypatch):
    """Linux with system Python 3.14: Triangle cannot be installed there (#267)."""
    monkeypatch.setattr(plugin_setup, "kicad_api_in", lambda env, log: True)
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    monkeypatch.setattr(plugin_setup.subprocess, "call", lambda *a, **k: 0)
    asked, lines = [], []

    def run_launcher(argv, ui):
        asked.append(argv)
        return 0
    assert plugin_setup.handoff(["e.py"], lines.append, run_launcher, version=(3, 14, 0)) == 0
    assert asked == [["--own-env", "--no-launch"]] and "3.14.0" in lines[0]


def test_kicads_pythonpath_is_dropped(tmp_path):
    """Linux KiCad puts the system's dist-packages ahead of the environment's own (#267)."""
    system_pkgs, kipi_root, site = (str(tmp_path / n) for n in ("dist", "kipi", "site"))
    for d in (system_pkgs, kipi_root, site):
        os.makedirs(d)
    environ = {"PYTHONPATH": os.pathsep.join([system_pkgs, kipi_root]), "HOME": "/home/x"}
    path = ["", kipi_root, system_pkgs + os.sep, site]
    gone = system.drop_kicad_pythonpath(environ, path, keep=[kipi_root])
    assert gone == [system_pkgs]
    assert path == ["", kipi_root, site]
    assert environ == {"HOME": "/home/x"}


def test_no_pythonpath_changes_nothing():
    environ, path = {"HOME": "/home/x"}, ["", "/a", "/b"]
    assert system.drop_kicad_pythonpath(environ, path) == []
    assert environ == {"HOME": "/home/x"} and path == ["", "/a", "/b"]


def _probe_script(tmp_path):
    """A stand-in kipi_entry.py that writes what it was started with."""
    out = tmp_path / "started.json"
    script = tmp_path / "entry.py"
    script.write_text(
        "import json, os, sys\n"
        f"open({str(out)!r}, 'w').write(json.dumps({{\n"
        "    'version': list(sys.version_info[:2]), 'prefix': sys.prefix, 'path': sys.path,\n"
        "    'env': {k: os.environ.get(k) for k in ('PYTHONHOME', 'KICAD_API_SOCKET',\n"
        "                                           'KICAD_API_TOKEN', 'VIRTUAL_ENV')}}))\n")
    return script, out


def _kicads_environment(monkeypatch, home):
    """What KiCad on macOS gives its plugin: its own Python home and path, and the API."""
    monkeypatch.setenv("PYTHONHOME", str(home))
    monkeypatch.setenv("PYTHONPATH", str(home / "lib" / "python3.9" / "site-packages"))
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///tmp/kicad/api.sock")
    monkeypatch.setenv("KICAD_API_TOKEN", "token")


def test_kicads_python_home_stops_any_other_python(tmp_path, monkeypatch):
    """The failure in #237: a Python given another Python's home cannot start."""
    _kicads_environment(monkeypatch, tmp_path / "Python.framework" / "Versions" / "Current")
    out = subprocess.run([sys.executable, "-c", "print('ran')"], capture_output=True, text=True)
    assert out.returncode != 0 and "ran" not in out.stdout
    assert "encodings" in out.stderr


def test_a_too_old_python_sets_up_kipis_own_environment_and_runs_there(tmp_path, monkeypatch):
    _kicads_environment(monkeypatch, tmp_path / "Python.framework" / "Versions" / "Current")
    monkeypatch.setattr(plugin_setup, "kicad_api_in", lambda env, log: True)
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    monkeypatch.setattr(plugin_setup.paths, "env_python", lambda env: Path(sys.executable))
    script, out = _probe_script(tmp_path)
    asked, lines = [], []

    def run_launcher(argv, ui):
        asked.append(argv)
        return 0
    code = plugin_setup.handoff([str(script)], lines.append, run_launcher, version=(3, 9, 6))
    assert code == 0 and asked == [["--own-env", "--no-launch"]]
    assert "3.9.6" in lines[0]
    started = json.loads(out.read_text())
    assert started["env"]["PYTHONHOME"] is None
    assert started["env"]["KICAD_API_SOCKET"] == "ipc:///tmp/kicad/api.sock"
    assert started["env"]["VIRTUAL_ENV"] == str(paths.env_dir())
    assert str(paths.KIPI_ROOT) in started["path"]


def test_a_failed_own_setup_does_not_start_kipi(tmp_path, monkeypatch):
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    monkeypatch.setattr(plugin_setup.subprocess, "call", lambda *a, **k: pytest.fail("started"))
    assert plugin_setup.handoff(["e.py"], lambda t: None, lambda argv, ui: 1,
                                version=(3, 9, 6)) == 1

    def broken(argv, ui):
        raise RuntimeError("no")
    assert plugin_setup.handoff(["e.py"], lambda t: None, broken, version=(3, 9, 6)) == 2


def test_the_setup_screen_opens_only_when_needed():
    made = []
    ui = plugin_setup._LazyUI(lambda: made.append(1) or FakeUI(True))
    ui.close()
    assert made == []
    ui.status("x")
    assert made == [1]


def test_the_launcher_sets_up_its_own_environment_for_the_plugin(tmp_path, monkeypatch):
    """KiCad's API socket would otherwise send the launcher straight back into the plugin."""
    from kipi.launcher import shortcut
    monkeypatch.setenv("KICAD_API_SOCKET", "ipc:///tmp/kicad/api.sock")
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    monkeypatch.setattr(shortcut, "keep_folder_icon", lambda root=None, stamp=None: None)
    monkeypatch.setattr(launcher, "kicad_env_for",
                        lambda own, log: None if own else pytest.fail("KiCad's"))
    monkeypatch.setattr(launcher, "needs_setup", lambda env, h: None)
    assert launcher.main(["--own-env", "--no-launch"], ui=FakeUI(True)) == 0


def _python39():
    """A Python 3.9 to stand in for KiCad's: macOS's own /usr/bin/python3 is 3.9, a framework
    build like KiCad's. KIPI_TEST_PY39 names another."""
    import shutil
    for cmd in (os.environ.get("KIPI_TEST_PY39"), "/usr/bin/python3", shutil.which("python3.9")):
        if not cmd or not Path(cmd).is_file():
            continue
        out = subprocess.run([cmd, "-c", "import sys; print(sys.version_info[:2] == (3, 9), sys.prefix)"],
                             capture_output=True, text=True)
        ok, _, prefix = out.stdout.strip().partition(" ")
        if ok == "True":
            return cmd, Path(prefix)
    return None, None


def test_the_plugin_starts_from_kicads_python_39_with_its_python_home(tmp_path, monkeypatch):
    """#237 end to end, as KiCad on macOS starts KiPI: a Python 3.9 with its own PYTHONHOME
    and PYTHONPATH runs KiPI's handoff, which finds KiPI's own environment (made from this
    Python, already set up) and starts the plugin there, where it runs on this Python."""
    py39, home = _python39()
    if py39 is None:
        if sys.platform == "darwin" and os.environ.get("KIPI_REQUIRE_PY39"):
            pytest.fail("no Python 3.9 to stand in for KiCad's")
        pytest.skip("no Python 3.9 to stand in for KiCad's")
    data = tmp_path / "KiPI"
    env = paths.env_dir(data)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(env)], check=True)
    state.save(env, state.State(requirements_hash=deps.requirements_hash(REQ)))
    # The failure itself: KiPI's own environment's Python, given KiCad's Python home. Only
    # where the standard library's folder is named for its version (lib/python3.9): on
    # Windows it is Lib, so another version gets by with it.
    _kicads_environment(monkeypatch, home)
    if sys.platform != "win32":
        out = subprocess.run([str(paths.env_python(env)), "-c", "print('ran')"],
                             capture_output=True, text=True)
        assert out.returncode != 0 and "encodings" in out.stderr
    monkeypatch.setenv("KIPI_HOME", str(data))
    script, started_file = _probe_script(tmp_path)
    run = subprocess.run(
        [py39, "-c", "import sys\n"
                     f"sys.path.insert(0, {str(paths.KIPI_ROOT)!r})\n"
                     "from kipi.launcher import plugin_setup\n"
                     f"sys.exit(plugin_setup.handoff([{str(script)!r}]))\n"],
        capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    started = json.loads(started_file.read_text())
    assert tuple(started["version"]) == tuple(sys.version_info[:2])
    assert Path(started["prefix"]).resolve() == env.resolve()
    assert started["env"]["PYTHONHOME"] is None
    assert started["env"]["KICAD_API_SOCKET"] == "ipc:///tmp/kicad/api.sock"


class FakeUI:
    def __init__(self, answer):
        self.answer, self.seen, self.errors = answer, [], []

    def status(self, text):
        pass

    def confirm(self, s):
        self.seen.append(s)
        return self.answer

    def install(self, task):
        return task(lambda line: None, lambda f: None, lambda inst: None)

    def error(self, text):
        self.errors.append(text)

    def close(self):
        pass


def test_the_screen_installs_what_was_chosen(plugin, monkeypatch):
    env, _ = plugin
    monkeypatch.setattr(plugin_setup.deps, "make_plan",
                        lambda python, req, offer: _summary(env).plan)
    done = []

    def perform(summary, choice, data, req, on_line, on_fraction, register, owned=True):
        done.append((choice, owned, summary.env))
        return state.State()
    monkeypatch.setattr(plugin_setup, "perform", perform)
    ui = FakeUI(True)
    assert plugin_setup.main(ui=ui) == 0
    assert done == [(True, False, env)]
    assert "KiCad made a plugin environment" in ui.seen[0].intro_text()
    assert plugin_setup.main(ui=FakeUI(None)) == 1 and len(done) == 1


def test_the_window_toolkit_falls_back(monkeypatch):
    import builtins
    real = builtins.__import__

    def no_wx(name, *a, **k):
        if name.endswith("ui_wx") or name == "wx" or (a and a[2] and "ui_wx" in a[2]):
            raise ImportError("no wx")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_wx)
    monkeypatch.setattr(plugin_setup.system, "can_show_windows", lambda: False)
    monkeypatch.setattr(NativeUI, "find", classmethod(lambda cls, platform=None, which=None: None))
    assert isinstance(plugin_setup.make_ui(lambda text: None), SilentUI)
    monkeypatch.setattr(NativeUI, "find",
                        classmethod(lambda cls, platform=None, which=None: cls("zenity")))
    assert plugin_setup.make_ui(lambda text: None).tool == "zenity"


# --- The desktop's own dialogs --------------------------------------------------------------

def test_the_desktops_dialog_program_is_found():
    have = {"zenity": "/usr/bin/zenity", "kdialog": "/usr/bin/kdialog", "osascript": "/usr/bin/osascript"}
    assert NativeUI.find("darwin", have.get).tool == "osascript"
    assert NativeUI.find("linux", have.get).tool == "zenity"
    assert NativeUI.find("linux", {"kdialog": "x"}.get).tool == "kdialog"
    assert NativeUI.find("win32", have.get) is None
    assert NativeUI.find("linux", {}.get) is None


def _native(tool, returncode=0, stdout=""):
    ran = []

    def run(cmd):
        ran.append(cmd)
        return subprocess.CompletedProcess(cmd, returncode, stdout, "")
    return NativeUI(tool, run=run), ran


def test_macos_asks_with_a_dialog_and_quotes_the_text(tmp_path):
    ui, ran = _native("osascript", stdout="button returned:Install\n")
    s = _summary(tmp_path)
    assert ui.confirm(s) is False                      # yes, and no PARDISO on a Mac
    script = ran[0][2]
    assert script.startswith("display dialog \"") and "default button \"Install\"" in script
    assert ui.ask('a "quoted" \\ path') and '\\"quoted\\" \\\\' in ran[-1][2]
    ui, _ = _native("osascript", returncode=1)
    assert ui.confirm(s) is None


def test_linux_asks_about_pardiso_too(tmp_path):
    ui, ran = _native("zenity")
    s = _summary(tmp_path)
    s.pardiso_offered = True
    assert ui.confirm(s) is True and len(ran) == 3            # and about PyPEEC
    assert s.pypeec and "Loop impedance" in ran[2][4]
    assert ran[0][:2] == ["zenity", "--question"] and question_text(s) in ran[0][4]
    ui, ran = _native("kdialog", returncode=1)
    assert ui.confirm(s) is None and ran[0][3] == "--yesno"


def test_with_nothing_to_show_it_installs_without_pardiso(tmp_path):
    said = []
    ui = SilentUI(said.append)
    assert ui.confirm(_summary(tmp_path)) is False and said


# --- Standalone in KiCad's environment ------------------------------------------------------

@pytest.fixture
def in_kicad(tmp_path, monkeypatch):
    """The launcher, with KiPI in a PCM folder whose KiCad environment exists."""
    env = _env(tmp_path)
    root = tmp_path / "KiCad" / "10.0" / "3rdparty" / "plugins" / kicad_env.PCM_FOLDER
    monkeypatch.setattr(paths, "KIPI_ROOT", root)
    monkeypatch.setattr(kicad_env, "plugin_env", lambda version, **kw: env)
    monkeypatch.setattr(launcher.system, "probe", lambda cmd, timeout=20.0: PY)
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    monkeypatch.delenv("KICAD_API_SOCKET", raising=False)
    from kipi.launcher import shortcut
    monkeypatch.setattr(shortcut, "keep_folder_icon", lambda root=None, stamp=None: None)
    monkeypatch.setattr(launcher.system, "pardiso_supported", lambda: (False, "no MKL"))
    monkeypatch.setattr(launcher.deps, "make_plan", lambda python, req, offer: _summary(env).plan)
    got = {"launched": [], "performed": []}

    def perform(summary, choice, data, req, on_line, on_fraction, register, fresh=False,
                owned=True):
        got["performed"].append((summary.env, owned, summary.intro))
        paths.env_python(summary.env).parent.mkdir(parents=True, exist_ok=True)
        paths.env_python(summary.env).write_text("")
        st = state.State(requirements_hash=deps.requirements_hash(req))
        state.save(summary.env, st)
        return st
    monkeypatch.setattr(launcher, "perform", perform)
    monkeypatch.setattr(launcher, "launch",
                        lambda env, board, windowed: got["launched"].append(env) or 0)
    monkeypatch.setattr(launcher, "make_ui", lambda console, windowed: FakeUI(False))
    return env, got


def test_standalone_uses_kicads_environment_and_adds_what_is_missing(in_kicad, monkeypatch):
    env, got = in_kicad
    monkeypatch.setattr(kicad_env, "unmet_in", lambda env, req: ["numpy>=1.24"])
    assert launcher.main([]) == 0
    assert got["performed"][0][:2] == (env, False) and "KiCad made for it" in got["performed"][0][2]
    assert got["launched"] == [env]


def test_standalone_records_a_full_kicad_environment(in_kicad, monkeypatch):
    env, got = in_kicad
    monkeypatch.setattr(kicad_env, "unmet_in", lambda env, req: [])
    assert launcher.main([]) == 0
    assert got["performed"] == [] and got["launched"] == [env]
    assert state.load(env).tool == kicad_env.ADOPTED


def test_own_env_and_an_unsupported_kicad_python_use_kipis_own(in_kicad, monkeypatch, tmp_path):
    env, got = in_kicad
    monkeypatch.setattr(launcher.system, "find_python", lambda commands=None: (PY, []))
    assert launcher.main(["--own-env"]) == 0
    own = paths.env_dir(paths.data_dir())
    assert got["performed"][-1][:2] == (own, True) and got["launched"][-1] == own
    monkeypatch.setattr(launcher.system, "probe",
                        lambda cmd, timeout=20.0: Python("x", (3, 14, 0), True))
    assert launcher.main([]) == 0 and got["launched"][-1] == own


def test_repair_and_reset_leave_kicads_environment_to_kicad(in_kicad):
    env, got = in_kicad
    assert launcher.main(["--reset"]) == 2 and launcher.main(["--repair"]) == 2
    assert env.exists() and got["performed"] == []


def test_the_environments_own_folders_stay(tmp_path):
    """Should KiCad list the plugin environment's own site-packages in PYTHONPATH as well,
    it stays: taking it out would take kicad-python (kipy) and KiPI's packages too."""
    env = tmp_path / "venv"
    site = env / "lib" / "python3.13" / "site-packages"
    system_pkgs, kipi_root = tmp_path / "dist", tmp_path / "kipi"
    for d in (site, system_pkgs, kipi_root):
        d.mkdir(parents=True)
    environ = {"PYTHONPATH": os.pathsep.join(map(str, [site, system_pkgs, kipi_root]))}
    path = ["", str(kipi_root), str(site), str(system_pkgs)]
    gone = system.drop_kicad_pythonpath(environ, path, keep=[str(kipi_root)], prefix=str(env))
    assert gone == [str(system_pkgs)]
    assert path == ["", str(kipi_root), str(site)]


def _start_entry(tmp_path, supported: bool):
    """kipi_entry imported in a Python started as KiCad on Linux starts a plugin: a
    'system' folder on PYTHONPATH with a numpy built for another Python in it."""
    dist = tmp_path / "dist"
    (dist / "numpy").mkdir(parents=True)
    (dist / "numpy" / "__init__.py").write_text("raise ImportError('built for 3.14')\n")
    out = tmp_path / "after.json"
    code = (
        "import json, os, sys\n"
        "from kipi.launcher import system\n"
        f"system.is_supported = lambda v: {supported}\n"
        "import kipi_entry\n"
        f"open({str(out)!r}, 'w').write(json.dumps({{'path': sys.path,"
        " 'PYTHONPATH': os.environ.get('PYTHONPATH')}))\n")
    environ = dict(os.environ, PYTHONPATH=os.pathsep.join([str(dist), str(paths.KIPI_ROOT)]))
    subprocess.run([sys.executable, "-c", code], cwd=str(paths.KIPI_ROOT), env=environ,
                   check=True, timeout=60)
    return dist, json.loads(out.read_text())


def test_kicads_pythonpath_goes_before_anything_is_imported(tmp_path):
    """Where KiPI runs in KiCad's Python (3.10 to 3.13), the system's folders go at once,
    before KiPI imports anything that could come from them (#267)."""
    dist, after = _start_entry(tmp_path, supported=True)
    assert str(dist) not in after["path"] and after["PYTHONPATH"] is None
    assert str(paths.KIPI_ROOT) in after["path"]


def test_kicads_pythonpath_stays_for_the_handoff(tmp_path):
    """Where KiCad's Python cannot run KiPI, its folders are that Python's own packages (wx
    for the setup screen): they stay, and KiPI's own environment starts without them."""
    dist, after = _start_entry(tmp_path, supported=False)
    assert str(dist) in after["path"]


class _FakeInstaller:
    def __init__(self, uv, fail=False):
        self.uv, self.fail, self.asked = uv, fail, []

    @property
    def tool(self):
        return "uv" if self.uv else "pip"

    def install(self, requirements=None, packages=(), options=()):
        from kipi.launcher.install import InstallError
        self.asked.append(list(packages))
        if self.fail:
            raise InstallError("No module named pip")


def test_kipis_own_environment_gets_kicad_python(tmp_path, monkeypatch):
    """The launcher sets KiPI's own environment up from requirements-standalone.txt, which
    has no kicad-python: a plugin handed off to it stopped at "No module named 'kipy'"
    (v1.0.3 on Linux with KiCad's Python 3.14). The handoff installs it there, with uv
    first: an environment uv made has no pip ("No module named pip")."""
    env, lines = tmp_path / "env", []
    need = lambda e, r: ["kicad-python>=0.7.1"]          # noqa: E731
    uv, pip = _FakeInstaller(["uv"]), _FakeInstaller(None)
    assert plugin_setup.kicad_api_in(env, lines.append, need, [uv, pip])
    assert uv.asked == [["kicad-python>=0.7.1"]] and pip.asked == []
    assert "Installing what KiPI needs to talk to KiCad" in lines[0]
    # uv fails: pip, after pip itself is put in.
    ensured = []
    monkeypatch.setattr(plugin_setup, "_ensure_pip", lambda e, log: ensured.append(e))
    uv, pip = _FakeInstaller(["uv"], fail=True), _FakeInstaller(None)
    assert plugin_setup.kicad_api_in(env, lines.append, need, [uv, pip])
    assert pip.asked == [["kicad-python>=0.7.1"]] and ensured == [env]
    # There already: nothing installed. Nothing works: False.
    assert plugin_setup.kicad_api_in(env, lines.append, lambda e, r: [], [uv])
    assert not plugin_setup.kicad_api_in(env, lines.append, need,
                                         [_FakeInstaller(None, fail=True)])


def test_pip_is_put_into_an_environment_without_it(tmp_path, monkeypatch):
    calls = []

    def call(cmd, **kw):
        calls.append(cmd[1:3])
        return 1 if cmd[2] == "pip" else 0               # no pip yet
    monkeypatch.setattr(plugin_setup.subprocess, "call", call)
    plugin_setup._ensure_pip(tmp_path, lambda t: None)
    assert calls == [["-m", "pip"], ["-m", "ensurepip"]]


def test_kicad_python_really_installs_into_an_environment_uv_made(tmp_path):
    """The real thing, where uv is there: an environment made by uv (no pip), and the
    plugin's requirements.txt installed into it. Needs the network."""
    import shutil
    from kipi.launcher.install import find_uv
    uv = find_uv()
    if not uv or not shutil.which("uv"):
        pytest.skip("no uv here")
    env = tmp_path / "venv"
    subprocess.run([*uv, "venv", "--python", sys.executable, str(env)], check=True,
                   capture_output=True)
    out = subprocess.run([str(paths.env_python(env)), "-m", "pip", "--version"],
                         capture_output=True)
    assert out.returncode != 0                           # uv's environment: no pip
    lines = []
    if not plugin_setup.kicad_api_in(env, lines.append):
        pytest.skip("could not install (offline?): " + " | ".join(lines[-2:]))
    assert kicad_env.unmet_in(env, paths.KIPI_ROOT / "requirements.txt") == []


def test_a_handoff_without_kicad_python_does_not_start_kipi(tmp_path, monkeypatch):
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    monkeypatch.setattr(plugin_setup, "kicad_api_in", lambda env, log: False)
    started = []
    monkeypatch.setattr(plugin_setup.subprocess, "call", lambda *a, **k: started.append(a) or 0)
    assert plugin_setup.handoff(["e.py"], lambda t: None, lambda argv, ui: 0,
                                version=(3, 14, 0)) == 2
    assert not started


def test_the_handoff_checks_kipis_own_environment_before_starting_kipi(tmp_path, monkeypatch):
    """kicad-python goes into the environment KiPI is then started in, not elsewhere, and
    only once the launcher has set that environment up."""
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    order = []
    monkeypatch.setattr(plugin_setup, "kicad_api_in",
                        lambda env, log: order.append(("check", env)) or True)
    monkeypatch.setattr(plugin_setup.subprocess, "call",
                        lambda cmd, **k: order.append(("start", cmd[0])) or 0)
    run = lambda argv, ui: order.append(("setup", None)) or 0     # noqa: E731
    assert plugin_setup.handoff(["e.py"], lambda t: None, run, version=(3, 14, 0)) == 0
    env = paths.env_dir()
    assert order == [("setup", None), ("check", env), ("start", str(paths.env_python(env)))]


def test_a_failed_setup_does_not_install_kicad_python(tmp_path, monkeypatch):
    monkeypatch.setenv("KIPI_HOME", str(tmp_path / "KiPI"))
    checked = []
    monkeypatch.setattr(plugin_setup, "kicad_api_in", lambda env, log: checked.append(env))
    assert plugin_setup.handoff(["e.py"], lambda t: None, lambda argv, ui: 3,
                                version=(3, 14, 0)) == 3
    assert checked == []


def test_an_environment_that_cannot_be_asked_gets_every_requirement(tmp_path):
    """unmet_in is None when the environment's Python could not be asked: install all of
    requirements.txt rather than start KiPI without kipy."""
    lines, inst = [], _FakeInstaller(["uv"])
    assert plugin_setup.kicad_api_in(tmp_path, lines.append, lambda e, r: None, [inst])
    want = deps.requirement_lines(paths.KIPI_ROOT / "requirements.txt")
    assert inst.asked == [want] and any("kicad-python" in w for w in want)
    assert "kicad-python" in lines[0]


@pytest.mark.parametrize("uv", [["/bin/uv"], None])
def test_the_installers_kicad_python_is_installed_with(tmp_path, monkeypatch, uv):
    """uv first when there is one, then pip; only pip without. Each runs without KiCad's
    PYTHONPATH and PYTHONHOME, with the environment named."""
    from kipi.launcher import install
    made = []

    class Recording:
        def __init__(self, python, env, on_line, uv=None, environ=None):
            self.uv, self.environ = uv, environ
            made.append(self)

        tool = "x"

        def install(self, requirements=None, packages=(), options=()):
            raise InstallError("offline")
    monkeypatch.setattr(install, "find_uv", lambda: uv)
    monkeypatch.setattr(install, "Installer", Recording)
    monkeypatch.setattr(plugin_setup, "_ensure_pip", lambda env, log: None)
    monkeypatch.setenv("PYTHONPATH", "/usr/lib/python3/dist-packages")
    monkeypatch.setenv("PYTHONHOME", "/kicad")
    assert not plugin_setup.kicad_api_in(tmp_path, lambda t: None, lambda e, r: ["x"])
    assert [m.uv for m in made] == ([uv, None] if uv else [None])
    for m in made:
        assert "PYTHONPATH" not in m.environ and "PYTHONHOME" not in m.environ
        assert m.environ["VIRTUAL_ENV"] == str(tmp_path)


def test_pip_that_is_there_is_left_alone(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(plugin_setup.subprocess, "call",
                        lambda cmd, **kw: calls.append(cmd[1:3]) or 0)
    plugin_setup._ensure_pip(tmp_path, lambda t: None)
    assert calls == [["-m", "pip"]]


def test_a_folder_beside_the_environment_is_not_inside_it(tmp_path):
    """Only folders inside the running environment stay: one whose name merely starts with
    the environment's (venv-system beside venv) goes like any of KiCad's."""
    env, beside = tmp_path / "venv", tmp_path / "venv-system"
    for d in (env, beside):
        d.mkdir()
    environ = {"PYTHONPATH": os.pathsep.join([str(env), str(beside)])}
    path = [str(env), str(beside)]
    assert system.drop_kicad_pythonpath(environ, path, prefix=str(env)) == [str(beside)]
    assert path == [str(env)] and "PYTHONPATH" not in environ


def test_kicad_python_really_installs_with_pip_into_an_environment_without_pip(tmp_path):
    """The pip route for real: an environment with no pip (as uv makes them) gets pip from
    ensurepip, then the plugin's requirements.txt. Needs the network."""
    from kipi.launcher.install import Installer
    env = tmp_path / "venv"
    try:
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(env)], check=True,
                       capture_output=True, timeout=120)
    except (subprocess.SubprocessError, OSError) as e:
        pytest.skip(f"cannot make a venv here: {e}")
    lines = []
    inst = Installer(None, env, lines.append, uv=None, environ=kicad_env.pip_environ(env))
    if not plugin_setup.kicad_api_in(env, lines.append, installers=[inst]):
        pytest.skip("could not install (offline?): " + " | ".join(lines[-2:]))
    assert any("ensurepip" in line for line in lines)
    assert kicad_env.unmet_in(env, paths.KIPI_ROOT / "requirements.txt") == []
