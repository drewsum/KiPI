"""The user guide ships with the plugin and the toolbar's Help opens it."""

import os
from pathlib import Path

import pytest

pytest.importorskip("qtpy")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qtpy.QtWidgets import QApplication  # noqa: E402

from kipi.gui import browser  # noqa: E402
from kipi.gui import help as kipi_help  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def no_dialogs(monkeypatch):
    """A real message box would wait for a click forever; tests that expect one patch it."""
    def fail(*args):
        raise AssertionError(f"unexpected message box: {args[1:]}")
    monkeypatch.setattr(kipi_help.QMessageBox, "information", fail)


def test_guide_ships_with_the_plugin():
    path = kipi_help.help_path()
    assert path is not None
    text = path.read_text(encoding="utf-8")
    assert "<title>" in text and "KiPI" in text


def test_guide_images_exist():
    import re
    path = kipi_help.help_path()
    for src in re.findall(r'<img[^>]+src="([^"]+)"', path.read_text(encoding="utf-8")):
        assert (path.parent / src).is_file(), src


def test_guide_links_resolve():
    """Every in-page link points at an element id."""
    import re
    text = kipi_help.help_path().read_text(encoding="utf-8")
    ids = set(re.findall(r'\sid="([^"]+)"', text))
    targets = set(re.findall(r'href="#([^"]+)"', text))
    assert targets and targets <= ids, sorted(targets - ids)


def test_open_help_uses_the_desktop_browser(app, monkeypatch):
    opened = []
    monkeypatch.setattr(browser.QDesktopServices, "openUrl",
                        lambda url: opened.append(url.toLocalFile()) or True)
    assert kipi_help.open_help()
    assert opened and opened[0].endswith("help.html")


def test_open_help_falls_back_to_webbrowser(app, monkeypatch):
    import webbrowser
    opened = []
    monkeypatch.setattr(browser.QDesktopServices, "openUrl", lambda url: False)
    monkeypatch.setattr(webbrowser, "open", lambda uri: opened.append(uri) or True)
    assert kipi_help.open_help()
    assert opened and opened[0].startswith("file:")


def test_open_help_says_where_the_guide_is_when_no_browser_opens(app, monkeypatch):
    import webbrowser
    shown = []
    monkeypatch.setattr(browser.QDesktopServices, "openUrl", lambda url: False)
    monkeypatch.setattr(webbrowser, "open", lambda uri: False)
    monkeypatch.setattr(kipi_help.QMessageBox, "information",
                        lambda parent, title, text: shown.append(text))
    assert not kipi_help.open_help()
    assert shown and "help.html" in shown[0]


def test_open_help_without_the_guide_points_online(app, monkeypatch):
    shown = []
    monkeypatch.setattr(kipi_help, "help_path", lambda: None)
    monkeypatch.setattr(kipi_help.QMessageBox, "information",
                        lambda parent, title, text: shown.append(text))
    assert not kipi_help.open_help()
    assert shown and kipi_help.ONLINE in shown[0]


def test_every_control_has_a_tooltip(app, no_3d):
    """Buttons, check boxes, combo boxes and spin boxes all explain themselves on hover."""
    from qtpy.QtWidgets import (
        QAbstractSpinBox, QCheckBox, QComboBox, QLineEdit, QPushButton, QRadioButton,
        QToolBar,
    )
    from kipi.gui.main_window import MainWindow
    w = MainWindow()
    missing = []
    for cls in (QPushButton, QCheckBox, QRadioButton, QComboBox, QAbstractSpinBox):
        for c in w.findChildren(cls):
            if isinstance(c.parent(), (QComboBox, QAbstractSpinBox)):
                continue                     # a combo's or spin box's own parts
            if not c.toolTip():
                missing.append(f"{cls.__name__} {c.text() if hasattr(c, 'text') else ''}"
                               f"{c.objectName()}")
    for c in w.findChildren(QLineEdit):
        if isinstance(c.parent(), (QComboBox, QAbstractSpinBox)):
            continue
        if not c.toolTip():
            missing.append(f"QLineEdit {c.placeholderText()}")
    for a in w.findChild(QToolBar).actions():
        if a.text() and a.toolTip() == a.text():
            missing.append(f"toolbar {a.text()}")
    w.close()
    assert not missing, missing


def test_a_new_report_opens_in_the_browser(app, no_3d, opened_in_browser, tmp_path):
    """A report a solve just wrote opens by itself; a solve without one opens nothing."""
    from kipi.gui.main_window import MainWindow
    w = MainWindow()
    w._open_new_report(None)
    assert opened_in_browser == []
    report = tmp_path / "board_kipi_report.html"
    report.write_text("<html></html>", encoding="utf-8")
    w._open_new_report(report)
    assert [Path(p) for p in opened_in_browser] == [report]
    w.close()


def test_solver_guide_page_ships_and_its_links_resolve():
    """#92: the page on what PI analysis is and how the solvers work."""
    import re
    path = kipi_help.help_path().parent / "solver-guide.html"
    text = path.read_text(encoding="utf-8")
    ids = set(re.findall(r'\sid="([^"]+)"', text))
    targets = set(re.findall(r'href="#([^"]+)"', text))
    assert targets and targets <= ids, sorted(targets - ids)
    for topic in ("tolerance", "PDN impedance", "DC bias", "aging", "0.393%", "PARDISO",
                  "Triangle"):
        assert topic in text, topic
    # The guide and the page point at each other.
    assert 'href="help.html"' in text
    assert 'href="solver-guide.html"' in kipi_help.help_path().read_text(encoding="utf-8")


def test_solver_guide_opens_the_installed_copy_or_else_online(monkeypatch):
    assert kipi_help.solver_guide_url().startswith("file:")
    assert kipi_help.solver_guide_url().endswith("solver-guide.html")
    monkeypatch.setattr(kipi_help, "_DOCS", Path("no/such/folder"))
    assert kipi_help.solver_guide_url() == kipi_help.SOLVER_GUIDE_ONLINE


def test_tutorial_ships_with_its_images_and_its_links_resolve():
    """#242: one board set up and solved in every mode, linked from the guide."""
    import re
    docs = kipi_help.help_path().parent
    text = (docs / "tutorial.html").read_text(encoding="utf-8")
    ids = set(re.findall(r'\sid="([^"]+)"', text))
    targets = set(re.findall(r'href="#([^"]+)"', text))
    assert targets and targets <= ids, sorted(targets - ids)
    images = re.findall(r'<img[^>]+src="([^"]+)"', text)
    assert len(images) > 40
    for src in images + re.findall(r'<a href="(images/[^"]+)"', text):
        assert (docs / src).is_file(), src
    # Every part of the tutorial, and its pages linked both ways.
    for topic in ("VRM", "Series links", "Loads", "Capacitors", "Probes", "Aggressor",
                  "Victim", "datasheet"):
        assert topic in text, topic
    assert 'href="help.html"' in text and 'href="solver-guide.html"' in text
    assert 'href="tutorial.html"' in kipi_help.help_path().read_text(encoding="utf-8")


def test_tutorial_opens_the_installed_copy_or_else_online(monkeypatch):
    assert kipi_help.tutorial_url().startswith("file:")
    assert kipi_help.tutorial_url().endswith("tutorial.html")
    monkeypatch.setattr(kipi_help, "_DOCS", Path("no/such/folder"))
    assert kipi_help.tutorial_url() == kipi_help.TUTORIAL_ONLINE


def test_command_line_page_ships_and_its_links_resolve():
    """#270: the command line's page, linked from the guide."""
    import re
    path = kipi_help.help_path().parent / "cli.html"
    text = path.read_text(encoding="utf-8")
    ids = set(re.findall(r'\sid="([^"]+)"', text))
    targets = set(re.findall(r'href="#([^"]+)"', text))
    assert targets and targets <= ids, sorted(targets - ids)
    # Every command and exit code is documented.
    from kipi.__main__ import COMMANDS
    for command in COMMANDS:
        assert f'id="{command}"' in text, command
    for code in ("<td>0</td>", "<td>1</td>", "<td>2</td>", "<td>3</td>", "<td>130</td>"):
        assert code in text, code
    assert 'href="help.html"' in text
    assert 'href="cli.html"' in kipi_help.help_path().read_text(encoding="utf-8")
