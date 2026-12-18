"""The font picker: every Windows/Office font, searchable, each shown in itself.

A button that opens a popup of our own rather than a QComboBox: a combo's
popup is unreliable under Fusion+QSS on macOS (QFontComboBox's could not be
opened at all), and a combo of ~270 names can't be searched.

Fonts the PC doesn't have are still offered (the recipient on Windows with
Office has them) and shown greyed; install_lookalikes() makes the editor draw
them in the closest font the PC does have, as the recipient without them will.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter
from PySide6.QtWidgets import (QApplication, QCheckBox, QFrame, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QPushButton, QStyle, QStyledItemDelegate,
                               QStyleOptionButton, QStylePainter, QVBoxLayout)

from .. import fonts
from . import theme

_KIND = Qt.ItemDataRole.UserRole          # "header" | "font"
_FAMILY = Qt.ItemDataRole.UserRole + 1
_GROUP = Qt.ItemDataRole.UserRole + 2

_ROW_H = 30
_RECENT_MAX = 8
_RECENT = "Recently used"

_installed: set[str] | None = None


def _c(token: str) -> QColor:
    return QColor(theme.color(token))


def _resized(font: QFont, delta_pt: float) -> QFont:
    """*font* grown or shrunk by *delta_pt*. The app font is set in pixels
    (pointSizeF() is -1), so size in whichever unit it uses."""
    f = QFont(font)
    if f.pixelSize() > 0:
        f.setPixelSize(max(9, round(f.pixelSize() + delta_pt * 4 / 3)))
    else:
        f.setPointSizeF(max(7.0, f.pointSizeF() + delta_pt))
    return f

_lookalikes_done = False


def installed_families() -> set[str]:
    """Lower-cased names of the families this PC has. Read once."""
    global _installed
    if _installed is None:
        _installed = {f.lower() for f in QFontDatabase.families()}
    return _installed


def is_installed(family: str) -> bool:
    return (family or "").strip().lower() in installed_families()


def shown_as(family: str) -> str | None:
    """The lookalike a font this PC lacks is drawn in, or None if it has it."""
    if is_installed(family):
        return None
    f = fonts.info(family)
    for alt in (f.lookalikes if f else []):
        if is_installed(alt):
            return alt
    return None


def install_lookalikes() -> None:
    """Draw each catalog font the PC lacks in its closest lookalike — what a
    recipient without it sees — instead of Qt's default font. Idempotent."""
    global _lookalikes_done
    if _lookalikes_done:
        return
    _lookalikes_done = True
    for f in fonts.FONTS:
        if not is_installed(f.name) and f.lookalikes:
            QFont.insertSubstitutions(f.name, f.lookalikes)


class _Delegate(QStyledItemDelegate):
    def __init__(self, picker: "_FontPopup"):
        super().__init__(picker)
        self._popup = picker

    def sizeHint(self, option, index):   # fixed: no font is loaded to measure
        return QSize(option.rect.width(), _ROW_H)

    def paint(self, p: QPainter, option, index):
        p.save()
        r = option.rect
        kind = index.data(_KIND)
        if kind == "header":
            f = _resized(option.font, -2)
            f.setBold(True)
            f.setCapitalization(QFont.Capitalization.AllUppercase)
            f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
            p.setFont(f)
            p.setPen(_c("TEXT_FAINT"))
            p.drawText(r.adjusted(10, 6, -10, 0),
                       Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       index.data(Qt.ItemDataRole.DisplayRole))
            p.restore()
            return

        family = index.data(_FAMILY)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hover:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(_c("GOLD_SOFT" if selected else "GOLD_HOVER"))
            p.drawRoundedRect(r.adjusted(2, 1, -2, -1), 6, 6)

        have = is_installed(family)
        info = fonts.info(family)
        symbol = info is not None and info.group == "Symbols"
        # Right-hand note: ✓ for the current font, or why it looks different.
        note_font = _resized(option.font, -1.5)
        if family.lower() == self._popup.current.lower():
            note = "✓"
        elif not have:
            note = "not on this PC"
        else:
            note = ""
        note_w = 0
        if note:
            p.setFont(note_font)
            p.setPen(_c("GOLD_DEEP" if note == "✓" else "TEXT_FAINT"))
            note_w = p.fontMetrics().horizontalAdvance(note) + 12
            p.drawText(r.adjusted(0, 0, -12, 0),
                       Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, note)

        # The name, in the font itself when the PC has it and it is letters.
        if have and not symbol:
            name_font = _resized(option.font, 1.5)
            name_font.setFamilies([family])
            p.setPen(_c("TEXT"))
        else:
            name_font = QFont(option.font)
            p.setPen(_c("TEXT_DIM"))
        p.setFont(name_font)
        rect = r.adjusted(12, 0, -12 - note_w, 0)
        text = p.fontMetrics().elidedText(family, Qt.TextElideMode.ElideRight,
                                          rect.width())
        p.drawText(rect, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
        p.restore()


class _FontPopup(QFrame):
    chosen = Signal(str)

    def __init__(self, current: str, recent: list[str], parent=None):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setObjectName("fontPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.current = current or ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        self.search = QLineEdit()
        self.search.setObjectName("searchBox")
        self.search.setPlaceholderText(f"Search {len(fonts.FONTS)} fonts")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        lay.addWidget(self.search)

        self.list = QListWidget()
        self.list.setObjectName("fontList")
        self.list.setMouseTracking(True)
        self.list.setUniformItemSizes(True)
        self.list.setItemDelegate(_Delegate(self))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemClicked.connect(self._clicked)
        self.list.itemActivated.connect(self._clicked)
        lay.addWidget(self.list, 1)

        foot = QHBoxLayout()
        self.only_here = QCheckBox("Only fonts on this PC")
        self.only_here.toggled.connect(lambda _on: self._filter(self.search.text()))
        foot.addWidget(self.only_here)
        foot.addStretch(1)
        self.count = QLabel()
        self.count.setObjectName("fontCount")
        foot.addWidget(self.count)
        lay.addLayout(foot)

        self._fill(recent)
        self._filter("")
        self.resize(330, 440)

    # ----- contents --------------------------------------------------------
    def _header(self, title: str) -> None:
        it = QListWidgetItem(title)
        it.setData(_KIND, "header")
        it.setData(_GROUP, title)
        it.setFlags(Qt.ItemFlag.NoItemFlags)
        self.list.addItem(it)

    def _font(self, family: str, group: str) -> None:
        it = QListWidgetItem(family)
        it.setData(_KIND, "font")
        it.setData(_FAMILY, family)
        it.setData(_GROUP, group)
        f = fonts.info(family)
        look = shown_as(family)
        tip = family
        if f and not is_installed(family):
            tip += (f"\nNot on this PC: shown here in {look}. Recipients with "
                    "Microsoft Office see it as it is; the rest see the "
                    "closest lookalike they have.")
        it.setToolTip(tip)
        self.list.addItem(it)

    def _fill(self, recent: list[str]) -> None:
        recent = [r for r in recent if r][:_RECENT_MAX]
        if recent:
            self._header(_RECENT)
            for r in recent:
                self._font(r, _RECENT)
        known = {f.name.lower() for f in fonts.FONTS}
        if self.current and self.current.lower() not in known:
            # A font chosen before (or pasted in) that the catalog lacks
            # still shows, so the picker never claims another one is current.
            self._header("Current")
            self._font(self.current, "Current")
        for group in fonts.GROUPS:
            self._header(group)
            for f in fonts.FONTS:
                if f.group == group:
                    self._font(f.name, group)

    def _filter(self, text: str) -> None:
        words = text.lower().split()
        only_here = self.only_here.isChecked()
        searching = bool(words)
        visible_in: dict[str, int] = {}
        shown = 0
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(_KIND) != "font":
                continue
            family, group = it.data(_FAMILY), it.data(_GROUP)
            hay = family.lower()
            ok = all(w in hay for w in words) and (not only_here or is_installed(family))
            if searching and group == _RECENT:
                ok = False     # results list each font once
            self.list.setRowHidden(i, not ok)
            if ok:
                visible_in[group] = visible_in.get(group, 0) + 1
                if group != _RECENT:
                    shown += 1
        for i in range(self.list.count()):
            it = self.list.item(i)
            if it.data(_KIND) == "header":
                self.list.setRowHidden(i, not visible_in.get(it.data(_GROUP)))
        self.count.setText(f"{shown} font{'s' if shown != 1 else ''}")
        self._select_first_or_current(searching)

    def _font_rows(self) -> list[int]:
        return [i for i in range(self.list.count())
                if self.list.item(i).data(_KIND) == "font"
                and not self.list.isRowHidden(i)]

    def _select_first_or_current(self, searching: bool) -> None:
        rows = self._font_rows()
        if not rows:
            self.list.setCurrentRow(-1)
            return
        target = rows[0]
        if not searching:
            for i in rows:
                it = self.list.item(i)
                if (it.data(_GROUP) != _RECENT
                        and it.data(_FAMILY).lower() == self.current.lower()):
                    target = i
                    break
        self.list.setCurrentRow(target)
        self.list.scrollToItem(self.list.item(target),
                               QListWidget.ScrollHint.PositionAtCenter)

    def _move(self, step: int) -> None:
        rows = self._font_rows()
        if not rows:
            return
        cur = self.list.currentRow()
        if cur not in rows:
            nxt = rows[0]
        else:
            k = rows.index(cur) + step
            nxt = rows[max(0, min(len(rows) - 1, k))]
        self.list.setCurrentRow(nxt)
        self.list.scrollToItem(self.list.item(nxt))

    # ----- choosing --------------------------------------------------------
    def _clicked(self, it: QListWidgetItem) -> None:
        if it is not None and it.data(_KIND) == "font":
            self.chosen.emit(it.data(_FAMILY))
            self.close()

    def eventFilter(self, obj, ev):
        if obj is self.search and ev.type() == QEvent.Type.KeyPress:
            key = ev.key()
            page = max(1, self.list.viewport().height() // _ROW_H - 1)
            if key == Qt.Key.Key_Down:
                self._move(1)
                return True
            if key == Qt.Key.Key_Up:
                self._move(-1)
                return True
            if key == Qt.Key.Key_PageDown:
                self._move(page)
                return True
            if key == Qt.Key.Key_PageUp:
                self._move(-page)
                return True
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self._clicked(self.list.currentItem())
                return True
            if key == Qt.Key.Key_Escape:
                self.close()
                return True
        return super().eventFilter(obj, ev)

    def popup_below(self, anchor) -> None:
        pos = anchor.mapToGlobal(QPoint(0, anchor.height() + 2))
        screen = (QApplication.screenAt(pos) or anchor.screen()).availableGeometry()
        w, h = self.width(), self.height()
        x = max(screen.left(), min(pos.x(), screen.right() - w))
        y = pos.y()
        if y + h > screen.bottom():   # no room below: open above the button
            y = max(screen.top(), anchor.mapToGlobal(QPoint(0, 0)).y() - h - 2)
        self.move(x, y)
        self.show()
        self.search.setFocus()


class FontPicker(QPushButton):
    """Looks like a combo box; opens the searchable font popup.

    remember_recent: keep the last fonts chosen here at the top of the list
    (the compose toolbar does; the Settings default-font picker does not)."""

    fontChosen = Signal(str)

    def __init__(self, current: str = "", remember_recent: bool = False,
                 parent=None):
        super().__init__(parent)
        self.setObjectName("fontPicker")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Font")
        self._current = ""
        self._remember = remember_recent
        self._popup: _FontPopup | None = None
        install_lookalikes()
        self.setCurrentText(current or fonts.FONT_NAMES[0])
        self.clicked.connect(self.open_popup)

    # The two calls the old QComboBox callers used.
    def currentText(self) -> str:
        return self._current

    def setCurrentText(self, family: str) -> None:
        self._current = (family or "").strip()
        tip = self._current
        look = shown_as(self._current) if self._current else None
        if look:
            tip += f" (not on this PC; shown in {look})"
        self.setToolTip(f"Font: {tip}")
        self.update()

    def open_popup(self) -> None:
        recent = _recent_fonts() if self._remember else []
        self._popup = _FontPopup(self._current, recent, self)
        self._popup.chosen.connect(self._choose)
        self._popup.popup_below(self)

    def _choose(self, family: str) -> None:
        self.setCurrentText(family)
        if self._remember:
            _remember_font(family)
        self.fontChosen.emit(family)

    def sizeHint(self) -> QSize:
        s = super().sizeHint()
        return QSize(max(s.width(), 150), s.height())

    def paintEvent(self, _ev) -> None:
        p = QStylePainter(self)
        opt = QStyleOptionButton()
        self.initStyleOption(opt)
        opt.text = ""
        p.drawControl(QStyle.ControlElement.CE_PushButton, opt)
        r: QRect = self.rect().adjusted(10, 0, -10, 0)
        caret = "▾"
        cw = p.fontMetrics().horizontalAdvance(caret)
        p.setPen(_c("TEXT_DIM"))
        p.drawText(r, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, caret)
        p.setPen(_c("TEXT" if self.isEnabled() else "TEXT_DISABLED"))
        text = p.fontMetrics().elidedText(self._current, Qt.TextElideMode.ElideRight,
                                          r.width() - cw - 6)
        p.drawText(r.adjusted(0, 0, -cw - 6, 0),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)


def _recent_fonts() -> list[str]:
    from ..settings import ComposeSettings
    return ComposeSettings().recent_fonts


def _remember_font(family: str) -> None:
    from ..settings import ComposeSettings
    ComposeSettings().add_recent_font(family)
