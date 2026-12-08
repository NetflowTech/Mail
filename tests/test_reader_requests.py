"""The reader never fetches from a file share or a local file."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QUrl

from emailclient.ui.reader import request_blocked


@pytest.mark.parametrize("url", [
    "file://attacker/share/x.png",        # what "//attacker/x" resolves to
    "file://192.168.1.5/c$/x",
    "smb://attacker/share",
])
def test_network_paths_are_blocked(url):
    assert request_blocked(QUrl(url), main_frame=False)
    assert request_blocked(QUrl(url), main_frame=True)


def test_local_files_only_as_the_page_itself():
    page = QUrl.fromLocalFile("/tmp/reader_view_x.html")
    assert not request_blocked(page, main_frame=True)
    assert request_blocked(QUrl.fromLocalFile("/etc/passwd"), main_frame=False)


@pytest.mark.parametrize("url", ["https://example.com/a.png", "data:image/png;base64,AA=="])
def test_web_and_inline_images_are_not_blocked(url):
    assert not request_blocked(QUrl(url), main_frame=False)
