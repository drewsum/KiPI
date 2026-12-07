"""KiCad IPC plugin action entry point (see plugin.json).

KiCad starts this in the plugin's own venv with KICAD_API_SOCKET / KICAD_API_TOKEN
set, so kipy connects to the instance that launched us.
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)


def _isolate_from_kicads_pythonpath() -> None:
    """Linux: KiCad puts the system's dist-packages on PYTHONPATH for plugins, ahead of the
    plugin environment's own packages (#267). Where KiPI runs in this Python, they go before
    anything is imported: built for another Python (3.13 here, the system's 3.14) they do
    not load and hide the environment's own numpy and the rest. Where it cannot (KiCad's
    Python too new or too old: the handoff), they are the packages of this very Python and
    stay, for the setup screen's wx; KiPI's own environment starts without them."""
    from kipi.launcher import system          # the standard library only
    if system.is_supported(sys.version_info[:3]):
        system.drop_kicad_pythonpath(keep=[_HERE])


_isolate_from_kicads_pythonpath()


def main() -> int:
    # KiCad installed only kicad-python; the first click installs the rest, with a setup
    # screen, before anything imports it (#7).
    from kipi.launcher import plugin_setup
    # macOS: KiCad's Python 3.9 cannot run KiPI; on to KiPI's own environment (#237).
    code = plugin_setup.handoff([os.path.abspath(__file__), *sys.argv[1:]])
    if code is not None:
        return code
    if not plugin_setup.ensure():
        return 1
    # Windows: on to KiPI.exe, so Task Manager shows KiPI rather than Python (#124).
    from kipi.launcher.named_exe import relaunch
    code = relaunch([os.path.abspath(__file__), *sys.argv[1:]])
    if code is not None:
        return code
    from kipi.gui import app as kipi_app
    from kipi.gui.app import run, setup_logging
    from kipi.sources.kicad_ipc.extract import ExtractionError, connect
    from kipi.sources.kicad_ipc.source import InstalledKiCad, KiCadLiveSource
    from kipi.core.progress import ProgressReporter

    setup_logging(console=False)
    # KiCad captures plugin stdout/stderr through a pipe it does not always drain; a full
    # pipe blocks the writer forever. Send everything to this session's log folder.
    kipi_app.detach_std_streams()
    os.environ.setdefault("QT_API", "pyside6")
    from kipi.host import Host, set_current
    set_current(Host.PLUGIN)
    from kipi.gui import single_instance
    instance = single_instance.claim()
    if instance is None:        # another KiPI is open; it was brought to the front
        return 0
    try:
        # The welcome screen first, so the click in KiCad is answered at once (#55).
        _app, splash = kipi_app.start_splash()
        # Before anything loads MKL: PARDISO is not in requirements.txt, so KiPI offers
        # it here, with an opt-out, rather than KiCad installing it unasked (#129).
        from kipi.gui import pardiso_setup
        pardiso_setup.startup(splash)
        kipi_app.set_status(splash, "Connecting to KiCad…")
        try:
            kicad, board = connect(progress=ProgressReporter())
        except ExtractionError as e:
            from qtpy.QtWidgets import QMessageBox
            if splash is not None:
                splash.close()
            QMessageBox.critical(None, "KiPI", f"{e}\n\nLog: {kipi_app.LOG_PATH}")
            return 1
        source = KiCadLiveSource(kicad, board)
        return run(source=source, tool=InstalledKiCad(source), instance=instance,
                   splash=splash)
    finally:
        instance.release()


if __name__ == "__main__":
    sys.exit(main())
