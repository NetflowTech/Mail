"""'Download all' for a mail's attachments."""
from __future__ import annotations

import json
import os

from PySide6.QtCore import QUrl

from emailclient.safe_paths import unique_path
from emailclient.ui import reader
from emailclient.ui.reader import SAVE_ALL_HREF, attachment_files


def _att(*items):
    return json.dumps([{"name": os.path.basename(p), "path": p, "size": 10, **extra}
                       for p, extra in items])


class TestAttachmentFiles:
    def test_inline_images_left_out_and_order_kept(self):
        j = _att(("/a/one.pdf", {}), ("/a/logo.png", {"cid": "x"}),
                 ("/a/two.xlsx", {}), ("/a/pic.jpg", {"inline": True}),
                 ("/a/one.pdf", {}))
        assert attachment_files(j) == ["/a/one.pdf", "/a/two.xlsx"]

    def test_junk_is_empty(self):
        assert attachment_files(None) == []
        assert attachment_files("not json") == []
        assert attachment_files('[1, {"name": "x"}]') == []


class TestChip:
    def test_shown_from_two_attachments(self):
        html = reader._attachment_chips_html(_att(("/a/one.pdf", {}), ("/a/two.pdf", {})))
        assert SAVE_ALL_HREF in html and "Download all (2)" in html

    def test_not_for_one(self):
        html = reader._attachment_chips_html(
            _att(("/a/one.pdf", {}), ("/a/logo.png", {"cid": "x"})))
        assert SAVE_ALL_HREF not in html


class TestUniquePath:
    def test_never_overwrites(self, tmp_path):
        assert unique_path(str(tmp_path), "a.pdf") == str(tmp_path / "a.pdf")
        (tmp_path / "a.pdf").write_text("x")
        (tmp_path / "a (2).pdf").write_text("x")
        assert unique_path(str(tmp_path), "a.pdf") == str(tmp_path / "a (3).pdf")

    def test_name_cannot_leave_the_folder(self, tmp_path):
        assert unique_path(str(tmp_path), "../../x.exe") == str(tmp_path / "x.exe")
        assert unique_path(str(tmp_path), "..\\..\\y.bat") == str(tmp_path / "y.bat")
        assert unique_path(str(tmp_path), "..") == str(tmp_path / "attachment")


def test_page_turns_the_chip_click_into_a_signal(qtbot):
    from PySide6.QtWebEngineCore import QWebEnginePage
    r = reader.Reader()
    qtbot.addWidget(r)
    page = r.page()
    fired, links = [], []
    page.save_all_activated.connect(lambda: fired.append(1))
    page.link_activated.connect(links.append)
    ok = page.acceptNavigationRequest(
        QUrl(SAVE_ALL_HREF), QWebEnginePage.NavigationType.NavigationTypeLinkClicked, True)
    assert ok is False and fired == [1] and links == []


def test_save_all_copies_every_file_without_overwriting(tmp_path, monkeypatch, qapp):
    from types import SimpleNamespace
    from emailclient.ui import main_window
    src = tmp_path / "src"
    src.mkdir()
    a, b = src / "a.pdf", src / "b.xlsx"
    a.write_text("A")
    b.write_text("B")
    out = tmp_path / "out"
    out.mkdir()
    (out / "a.pdf").write_text("mine")
    monkeypatch.setattr(main_window.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(out)))
    warned = []
    monkeypatch.setattr(main_window.QMessageBox, "warning",
                        staticmethod(lambda *a, **k: warned.append(a)))
    shown = []
    fake = SimpleNamespace(
        _safe_attachment_path=lambda p: p if str(src) in p else None,
        reader=None,
        statusBar=lambda: SimpleNamespace(showMessage=lambda m, t: shown.append(m)))
    main_window.MainWindow._save_all_attachments(fake, [str(a), str(b), "/etc/passwd"])
    assert (out / "a.pdf").read_text() == "mine"          # untouched
    assert (out / "a (2).pdf").read_text() == "A"
    assert (out / "b.xlsx").read_text() == "B"
    assert shown and "Saved 2 attachments" in shown[0]
    assert warned and "Saved 2 of 3" in warned[0][2]      # the rejected path is reported
