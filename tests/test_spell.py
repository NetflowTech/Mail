"""Spell check: the dictionary loads, typos are flagged, and right-click
suggestions replace the word.

The installed app shipped without the English word list (PyInstaller packs a
package's code but not its data files), so spell check silently stayed off for
users while working from source. The spec test below guards the build side."""
from __future__ import annotations

from pathlib import Path

import pytest

from emailclient import spell

ROOT = Path(__file__).resolve().parent.parent


def test_build_spec_packs_the_dictionary():
    spec = (ROOT / "AMail.spec").read_text(encoding="utf-8")
    assert "collect_data_files('spellchecker')" in spec
    # The import name, not the pip name ("pyspellchecker" is not a module).
    assert "'pyspellchecker'" not in spec


def test_dictionary_is_present_and_loads():
    assert spell.dictionary_present()
    assert spell.available()


def test_common_typo_is_flagged_with_the_fix_first():
    assert spell.is_misspelled("recieve")
    assert spell.suggestions("recieve")[0] == "receive"
    assert not spell.is_misspelled("receive")


def test_right_click_suggestion_replaces_the_word(qapp):
    from PySide6.QtWidgets import QTextEdit
    from emailclient.ui.spellcheck import SpellHighlighter, menu_for_cursor

    edit = QTextEdit()
    edit.setHtml("I will <b>recieve</b> it")
    highlighter = SpellHighlighter(edit.document())
    cursor = edit.textCursor()
    cursor.setPosition(9)                     # inside "recieve"
    menu = menu_for_cursor(edit, highlighter, cursor)
    first = menu.actions()[0]
    assert first.text() == "receive"
    first.trigger()
    assert edit.toPlainText() == "I will receive it"
    edit.document().undo()
    assert edit.toPlainText() == "I will recieve it"


def test_missing_dictionary_is_reported(monkeypatch):
    monkeypatch.setattr(spell, "_checker", False)
    assert not spell.dictionary_present()
