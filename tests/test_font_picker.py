"""Every Windows/Office font in the compose font picker, with fallbacks."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QSettings, Qt

from emailclient import fonts
from emailclient.settings import ComposeSettings


class TestCatalog:
    def test_has_the_office_and_windows_fonts(self):
        names = {n.lower() for n in fonts.FONT_NAMES}
        for want in ("Aptos", "Calibri", "Cambria", "Candara", "Consolas",
                     "Constantia", "Corbel", "Century Gothic", "Garamond",
                     "Book Antiqua", "Franklin Gothic Medium", "Gill Sans MT",
                     "Segoe UI", "Bahnschrift", "Arial Narrow", "Sitka Text",
                     "Amasis MT Pro", "Sakkal Majalla", "Wingdings"):
            assert want.lower() in names, want
        assert len(fonts.FONTS) > 250

    def test_no_duplicates_and_every_group_known(self):
        names = [n.lower() for n in fonts.FONT_NAMES]
        assert len(names) == len(set(names))
        assert {f.group for f in fonts.FONTS} == set(fonts.GROUPS)

    def test_names_survive_the_settings_filter(self):
        # ComposeSettings keeps only [\w .-]: a catalog name it would mangle
        # could be picked but never saved as the default.
        import re
        for n in fonts.FONT_NAMES:
            assert re.sub(r"[^\w .-]", "", n) == n, n

    def test_lookalikes_never_name_the_font_itself(self):
        for f in fonts.FONTS:
            assert f.name.lower() not in (x.lower() for x in f.lookalikes)

    def test_stack_shape(self):
        assert fonts.css_stack("century gothic").startswith("'Century Gothic','Avenir Next'")
        assert fonts.css_stack("Times New Roman").endswith(",serif")
        assert fonts.css_stack("Wingdings") is None
        assert fonts.css_stack("Exo 2") is None


@pytest.fixture
def cs(tmp_path):
    return ComposeSettings(QSettings(str(tmp_path / "ui.ini"),
                                     QSettings.Format.IniFormat))


class TestRecentFonts:
    def test_newest_first_no_duplicates_capped(self, cs):
        for f in ["Arial", "Georgia", "arial", *[f"Font {i}" for i in range(10)]]:
            cs.add_recent_font(f)
        r = cs.recent_fonts
        assert r[0] == "Font 9" and len(r) == ComposeSettings.RECENT_FONTS_MAX
        assert sum(1 for x in r if x.lower() == "arial") <= 1

    def test_junk_is_filtered(self, cs):
        cs._qs.setValue("compose_recent_fonts", ["Arial'; x:url(y)", ""])
        assert cs.recent_fonts == ["Arial xurly"]


class TestPicker:
    @pytest.fixture(autouse=True)
    def _no_real_settings(self, monkeypatch):
        from emailclient.ui import font_picker
        saved: list[str] = []
        monkeypatch.setattr(font_picker, "_recent_fonts", lambda: list(saved))
        monkeypatch.setattr(font_picker, "_remember_font",
                            lambda f: saved.insert(0, f))
        self.saved = saved

    def _popup(self, picker):
        picker.open_popup()
        return picker._popup

    def test_lists_every_font_and_marks_current(self, qtbot):
        from emailclient.ui.font_picker import FontPicker, _FAMILY, _KIND
        p = FontPicker("Garamond", remember_recent=True)
        qtbot.addWidget(p)
        pop = self._popup(p)
        fams = [pop.list.item(i).data(_FAMILY) for i in range(pop.list.count())
                if pop.list.item(i).data(_KIND) == "font"]
        assert len(fams) == len(fonts.FONTS)
        assert pop.list.currentItem().data(_FAMILY) == "Garamond"
        pop.close()

    def test_search_then_enter_chooses(self, qtbot):
        from emailclient.ui.font_picker import FontPicker, _FAMILY
        p = FontPicker("Aptos", remember_recent=True)
        qtbot.addWidget(p)
        got = []
        p.fontChosen.connect(got.append)
        pop = self._popup(p)
        qtbot.keyClicks(pop.search, "gothic cent")
        assert pop.list.currentItem().data(_FAMILY) == "Century Gothic"
        qtbot.keyClick(pop.search, Qt.Key.Key_Return)
        assert got == ["Century Gothic"]
        assert p.currentText() == "Century Gothic"
        assert self.saved == ["Century Gothic"]

    def test_recent_shown_on_top_but_not_in_results(self, qtbot):
        from emailclient.ui.font_picker import FontPicker, _FAMILY, _GROUP
        self.saved[:] = ["Consolas"]
        p = FontPicker("Aptos", remember_recent=True)
        qtbot.addWidget(p)
        pop = self._popup(p)
        assert pop.list.item(1).data(_FAMILY) == "Consolas"
        qtbot.keyClicks(pop.search, "consolas")
        visible = [pop.list.item(i) for i in range(pop.list.count())
                   if not pop.list.isRowHidden(i) and pop.list.item(i).data(_FAMILY)]
        assert [(i.data(_FAMILY), i.data(_GROUP)) for i in visible] == [("Consolas", "Monospace")]
        pop.close()

    def test_down_arrow_skips_headers_and_no_match_is_empty(self, qtbot):
        from emailclient.ui.font_picker import FontPicker, _KIND
        p = FontPicker("Aptos")
        qtbot.addWidget(p)
        pop = self._popup(p)
        for _ in range(5):
            qtbot.keyClick(pop.search, Qt.Key.Key_Down)
            assert pop.list.currentItem().data(_KIND) == "font"
        qtbot.keyClicks(pop.search, "zzzz no such font")
        assert pop.list.currentItem() is None
        assert pop.count.text() == "0 fonts"
        pop.close()

    def test_unknown_current_font_still_listed(self, qtbot):
        from emailclient.ui.font_picker import FontPicker, _FAMILY
        p = FontPicker("Exo 2")
        qtbot.addWidget(p)
        pop = self._popup(p)
        assert pop.list.currentItem().data(_FAMILY) == "Exo 2"
        pop.close()


def test_compose_toolbar_applies_and_follows_the_font(qtbot, tmp_path, monkeypatch):
    from emailclient.db import Database
    from emailclient.models import Account
    from emailclient.ui import font_picker, theme
    from emailclient.ui.compose import ComposeDialog
    from emailclient.ui.font_picker import FontPicker
    monkeypatch.setattr(font_picker, "_remember_font", lambda f: None)
    theme.apply_theme("AMail Light")
    db = Database(tmp_path / "mail.db")
    db.add_account(Account(id=None, name="A", email="me@example.com",
                           provider="imap", imap_host="h", imap_port=993,
                           smtp_host="h", smtp_port=465, color="#123456"))
    dlg = ComposeDialog(db)
    qtbot.addWidget(dlg)
    assert isinstance(dlg.font_box, FontPicker)
    dlg.body_edit.setFocus()
    dlg.font_box._choose("Franklin Gothic Book")
    dlg.body_edit.insertPlainText("hello")
    assert dlg.body_edit.currentCharFormat().fontFamilies()[0] == "Franklin Gothic Book"
    dlg._sync_toolbar()
    assert dlg.font_box.currentText() == "Franklin Gothic Book"
    dlg.reject()
    db.conn.close()
