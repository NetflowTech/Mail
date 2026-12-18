"""App entry point.

Heavy modules (MainWindow pulls in QtWebEngine etc.) are imported INSIDE
main(), after the splash screen is up — so users see the logo immediately
instead of a blank pause while everything loads.
"""
from __future__ import annotations

import os
import sys
import threading

# QtWebEngine in a frozen .app can fail to GPU-composite image-heavy pages,
# leaving the reader blank (the "Skia/GPU fallback" warnings). Force the
# software pipeline so the page always paints. Must be set before QtWebEngine
# initialises (MainWindow imports it lazily inside main()).
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "--disable-gpu --disable-gpu-compositing")
# Never set QTWEBENGINE_DISABLE_SANDBOX: Chromium's sandbox is what contains a
# renderer exploit from a hostile email. It runs in the frozen macOS .app and
# Windows build alike (both tested). The .app's old CrBrowserMain SIGABRT came
# from the GPU flags (--disable-gpu plus --disable-software-rasterizer left
# nothing to draw with), not from the sandbox.

# Point all SSL users (urllib, requests/MSAL, smtplib) to the bundled certifi
# CA store — macOS Python does not use the system keychain by default, so
# connections to well-known servers fail with CERTIFICATE_VERIFY_FAILED.
try:
    import certifi as _certifi
    os.environ.setdefault("SSL_CERT_FILE", _certifi.where())
    os.environ.setdefault("REQUESTS_CA_BUNDLE", _certifi.where())
except Exception:
    pass

from PySide6.QtCore import Qt, QObject, Signal
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QApplication, QMenu, QMessageBox,
                                QProgressDialog, QSplashScreen, QSystemTrayIcon)

from .paths import asset_dir
from .ui import message_list, theme

ASSET_DIR = asset_dir()
LOGO_PATH = ASSET_DIR / "AMail-logo-Exo2.svg"


def _splash_pixmap() -> QPixmap:
    """Splash card: white rounded canvas with the logo + app name."""
    w, h = 420, 300
    pm = QPixmap(w, h)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(theme.BG))
    p.setPen(QColor(theme.BORDER))
    p.drawRoundedRect(0, 0, w - 1, h - 1, 18, 18)
    logo = QPixmap(str(LOGO_PATH))
    if not logo.isNull():
        logo = logo.scaled(128, 128, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
        p.drawPixmap((w - logo.width()) // 2, 42, logo)
    f = QFont()
    f.setPointSize(19)
    f.setWeight(QFont.Weight.Bold)
    p.setFont(f)
    p.setPen(QColor(theme.GOLD_DEEP))
    p.drawText(0, 180, w, 34, Qt.AlignmentFlag.AlignCenter, "AMail")
    f2 = QFont()
    f2.setPointSize(11)
    p.setFont(f2)
    p.setPen(QColor(theme.TEXT_DIM))
    p.drawText(0, 214, w, 22, Qt.AlignmentFlag.AlignCenter, "by AMail")
    p.end()
    return pm


def _raise_fd_limit(target: int = 4096) -> None:
    """Raise the open-file/socket limit (macOS default soft limit is 256 —
    too low for 100 IMAP connections + Qt + attachments)."""
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft < target:
            resource.setrlimit(resource.RLIMIT_NOFILE,
                               (min(target, hard), hard))
    except Exception:
        pass  # non-POSIX or restricted: workers degrade gracefully


def _fallback_tray_pixmap() -> QPixmap:
    """Gold ✦ drawn programmatically — used only if the logo asset is missing."""
    pm = QPixmap(22, 22)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    f = QFont()
    f.setPixelSize(18)
    p.setFont(f)
    p.setPen(QColor(theme.GOLD_DEEP))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "✦")
    p.end()
    return pm


def _tray_icon() -> QIcon:
    """Brand logo scaled for the menu bar.

    The logo is a full-color white disc (black crescent + red star), so it
    stays visible on both light and dark menu bars without a template mask.
    """
    pm = QPixmap(str(LOGO_PATH))
    if pm.isNull():
        return QIcon(_fallback_tray_pixmap())
    return QIcon(pm.scaled(22, 22, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation))


class _UpdateSignaller(QObject):
    update_available = Signal(dict)


def _show_window(window: MainWindow) -> None:
    window.show()
    window.raise_()
    window.activateWindow()


def _collect_garbage_on_gui_thread(app) -> None:
    """Run Python's cycle collector on the GUI thread only.

    Left alone, it runs on whichever thread happens to allocate when its
    counters fill up: a sync worker or a check-in thread. If a closed dialog is
    waiting in a reference cycle, that thread then destroys Qt widgets while
    the GUI thread is using them, and the two deadlock (AMail freezes with
    0% CPU). Here a GUI-thread timer runs the same collections instead."""
    import gc
    from PySide6.QtCore import QTimer
    gc.disable()
    t0, t1, t2 = gc.get_threshold()

    def collect():
        c0, c1, c2 = gc.get_count()
        if c0 > t0:
            gc.collect(2 if c2 > t2 else 1 if c1 > t1 else 0)

    timer = QTimer(app)
    timer.setInterval(500)
    timer.timeout.connect(collect)
    timer.start()
    app._gc_timer = timer


def main():
    # Install crash/exception logging FIRST so anything that dies during startup
    # still leaves a diagnosable trail (local log + best-effort server upload).
    from . import crashlog
    crashlog.install()
    _raise_fd_limit()  # 100+ IMAP connections need more than macOS's 256 fds
    app = QApplication(sys.argv)
    _collect_garbage_on_gui_thread(app)
    try:   # email copies a crash left behind (reader pages, print PDFs)
        from . import temp_files
        temp_files.clean_leftovers()
    except Exception:
        pass
    crashlog.start_hang_watchdog()  # report a frozen UI (hangs throw no exception)
    app.setApplicationName("AMail")
    app.setStyle("Fusion")  # consistent QSS rendering across platforms
    # theme was applied at import time, before a QApplication existed — redo it
    # now that the OS light/dark hint is readable, so "System" starts correct.
    # install() also sets the application palette (Fusion draws tooltips,
    # placeholders, disabled text and dialogs from it) and keeps "System"
    # following the OS when it flips light/dark while the app is running.
    theme.install(app)
    message_list.apply_density()
    # Office fonts this PC lacks are drawn in their closest lookalike — what a
    # recipient without them sees — not in Qt's default font.
    from .ui.font_picker import install_lookalikes
    install_lookalikes()
    app.setWindowIcon(QIcon(str(LOGO_PATH)))  # window + Dock icon
    # Outlook-style background mode: closing the window hides it, the app
    # keeps syncing; only the tray menu's Quit really exits.
    app.setQuitOnLastWindowClosed(False)

    # Splash up FIRST — the heavy imports below (QtWebEngine via MainWindow)
    # take a few seconds on first launch.
    splash = QSplashScreen(_splash_pixmap())
    splash.showMessage("Loading…", Qt.AlignmentFlag.AlignBottom
                       | Qt.AlignmentFlag.AlignHCenter, QColor(theme.TEXT_FAINT))
    splash.show()
    app.processEvents()

    from .backup import run_backup  # noqa: E402  (deferred: splash first)
    from .config import db_path
    from .db import Database
    from .sync.engine import SyncEngine
    from .sync.outbox_worker import OutboxWorker
    from .ui.main_window import MainWindow
    app.processEvents()

    db = Database(db_path())
    engine = SyncEngine(db)
    outbox = OutboxWorker(db)
    window = MainWindow(db, engine, outbox_worker=outbox)

    tray = QSystemTrayIcon(_tray_icon(), app)
    tray.setToolTip("AMail — running in the background")
    tray_menu = QMenu()
    open_action = tray_menu.addAction("📬 Open AMail")
    open_action.triggered.connect(lambda: _show_window(window))
    compose_action = tray_menu.addAction("✉ Compose")
    compose_action.triggered.connect(window.compose_new)
    about_action = tray_menu.addAction("About AMail")

    def _show_about():
        from .ui.about_dialog import AboutDialog
        AboutDialog(window).exec()

    about_action.triggered.connect(_show_about)
    tray_menu.addSeparator()
    quit_action = tray_menu.addAction("Quit AMail")

    def _quit():
        window.shutdown()
        app.quit()

    quit_action.triggered.connect(_quit)
    tray.setContextMenu(tray_menu)
    tray.activated.connect(
        lambda reason: reason != QSystemTrayIcon.ActivationReason.Context
        and _show_window(window))
    tray.show()
    app._tray = tray  # keep the tray (and its menu) alive for the app's lifetime

    # Cmd+Q / external quit: make sure workers are stopped (shutdown is
    # idempotent, so the tray-Quit path doesn't double-stop).
    app.aboutToQuit.connect(window.shutdown)

    # Startup backup (always, regardless of frequency setting) — own thread +
    # own sqlite connections, so it never blocks or races the UI/WAL conn.
    def _startup_backup():
        if run_backup() is not None:
            import time

            from .settings import BackupSettings
            BackupSettings().last_run_epoch = time.time()

    threading.Thread(target=_startup_backup, daemon=True).start()

    window.show()
    splash.finish(window)  # auto-dismiss once the main window is up (no click)


    from . import updater as _updater
    from . import __version__ as _ver
    import tempfile as _tempfile

    _sig = _UpdateSignaller()

    def _on_update(manifest: dict) -> None:
        asset = _updater.platform_asset(manifest)
        if asset is None:
            return
        url, sha256 = asset
        new_ver = manifest.get("version", "")
        box = QMessageBox(window)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("AMail Update Available")
        # Plain text: the version and notes come from the server and must
        # never be rendered as rich text (no links, no look-alike markup).
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"AMail {new_ver} is available (you have {_ver}).")
        notes = _updater.release_notes(manifest)
        box.setInformativeText(
            (f"What's new:\n{notes}\n\n" if notes else "") + "Install now?")
        box.setStandardButtons(QMessageBox.StandardButton.Yes
                               | QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        tmp = _tempfile.NamedTemporaryFile(
            suffix=".exe", delete=False,
            dir=_tempfile.gettempdir())
        tmp.close()
        dest = tmp.name

        prog = QProgressDialog("Downloading update…", None, 0, 100, window)
        prog.setWindowTitle("AMail Update")
        prog.setMinimumDuration(0)
        prog.setValue(0)
        prog.show()
        app.processEvents()

        # The signature is mandatory: without sig_url this always failed.
        ok = _updater.download_and_verify(
            url, sha256, dest,
            progress=lambda p: (prog.setValue(int(p * 100)), app.processEvents()),
            sig_url=_updater.platform_sig_url(manifest),
            version=str(manifest.get("version", "")))
        prog.close()
        if not ok:
            why = _updater.last_failure()
            QMessageBox.warning(window, "AMail Update",
                                "The update could not be downloaded or verified"
                                + (f": {why}." if why else ".")
                                + "\nTry again later.")
            return
        # Say what happens next: the installer runs in a small progress window
        # after AMail closes, and the app comes back on its own. Without this,
        # people re-opened AMail mid-install and got a half-copied app.
        QMessageBox.information(
            window, "AMail Update",
            f"AMail will now close and install version {new_ver}.\n\n"
            "A small progress window will appear while it installs — please "
            "don't open AMail until it reopens by itself (about a minute).")
        if _updater.apply_update(dest):
            window.shutdown()
            app.quit()

    _sig.update_available.connect(_on_update)

    def _check_update():
        import time
        time.sleep(12)
        manifest = _updater.check_only(_ver)
        if manifest:
            _sig.update_available.emit(manifest)

    threading.Thread(target=_check_update, daemon=True).start()
    threading.Thread(target=crashlog.upload_pending, daemon=True).start()

    engine.start_all()
    outbox.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
