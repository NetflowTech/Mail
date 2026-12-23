"""Regression tests for the AMail 2.1.0 security & bug report (Dec 2026).

Each test is named after the finding it covers and reproduces the report's
own example where one was given."""
from __future__ import annotations

import base64
import json
import os
import smtplib
import time
import xml.dom.minidom
from types import SimpleNamespace

import pytest

from emailclient.db import Database
from emailclient.models import Account, EmailMessage


def _msg(**kw):
    base = dict(id=1, account_id=1, folder="INBOX", uid=1, sender="a@x.com",
                recipients="me@x.com", subject="s", date="2026-12-01T10:00:00+00:00",
                body_text="", body_html="", attachments="[]")
    base.update(kw)
    return EmailMessage(**base)


def _db(tmp_path):
    db = Database(tmp_path / "mail.db")
    aid = db.add_account(Account(id=None, name="A", email="a@x.com",
                                 provider="custom", imap_host="i", imap_port=993,
                                 smtp_host="s", smtp_port=465, color=""))
    return db, aid


# ----- SEC-02: the email can't hide or replace AMail's header -----

def test_sec02_email_lives_in_its_own_shadow_root():
    from emailclient.ui.reader import build_message_document, message_header_html
    attack = ("<style>.mail-header{display:none}</style>"
              "</template><style>.mail-header{display:none}</style><TEMPLATE>x")
    m = _msg(sender="attacker@evil.test", body_html=attack)
    doc, _ = build_message_document(m, message_header_html(m))
    head, shadow = doc.split('<template shadowrootmode="open">', 1)
    assert "attacker@evil.test" in head and "display:none" not in head
    # The email can't close the shadow root early: only AMail's own
    # closing tag remains, at the very end.
    assert shadow.lower().count("</template>") == 1
    assert shadow.endswith("</template></div></div></body></html>")
    assert "<amail-template>" in shadow.lower() and "</amail-template>" in shadow
    # The box around the email clips anything it positions over the header.
    assert '<div class="mail-sheet" style="contain:paint;position:relative">' in head


# ----- SEC-03: "]]>" can't leave the notification's CDATA -----

def test_sec03_subject_cannot_close_cdata():
    from emailclient.notify import windows_safe_text
    evil = ('Hi]]></text><image src="\\\\evil\\x.png"/><text><![CDATA['
            ' and ]]]>>')
    safe = windows_safe_text(evil)
    assert "]]>" not in safe
    xml.dom.minidom.parseString(
        f"<toast><text><![CDATA[{safe}]]></text></toast>")   # one text node, valid


# ----- SEC-04: crafted <img soup doesn't freeze the reader -----

def test_sec04_unclosed_img_tags_are_linear():
    from emailclient.ui.reader import wrap_body_images
    body = "<img " * 120_000                        # ~600 KB, like the report
    t = time.perf_counter()
    wrap_body_images(body)
    assert time.perf_counter() - t < 1.0            # was 19 s
    out, srcs = wrap_body_images('<p><img src="a.png"></p>')
    assert srcs == ["a.png"] and 'href="amailimg:0"' in out


# ----- SEC-05: a far-future date doesn't empty the list -----

@pytest.fixture()
def dubai(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("needs tzset")
    monkeypatch.setenv("TZ", "Asia/Dubai")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_sec05_year_9999_in_a_zone_ahead_of_utc(dubai):
    from emailclient.ui.message_list import _local_time
    from emailclient.ui.compose import format_local_date
    from emailclient.ui.reader import message_header_html
    d = "9999-12-31T23:59:00+00:00"
    assert _local_time(d)                          # no OverflowError
    assert format_local_date(d)
    assert "9999" in message_header_html(_msg(date=d))
    assert _local_time("2026-01-01T10:00:00+00:00") == "01 Jan 2026  14:00"


# ----- SEC-06: one inline image referenced many times -----

def test_sec06_repeated_cid_is_capped(tmp_path, monkeypatch):
    from emailclient.ui import reader
    png = tmp_path / "logo.png"
    png.write_bytes(b"\x89PNG" + b"0" * (1024 * 1024))         # 1 MB
    atts = json.dumps([{"name": "logo.png", "path": str(png), "cid": "logo"}])
    body = '<img src="cid:logo">' * 400                        # the report's case
    out = reader.resolve_cid_images(body, atts)
    assert len(out) <= reader._CID_TOTAL_MAX + len(body) * 2   # was 533 MB
    assert out.count("data:image/png;base64,") >= 1
    assert 'src=""' in out
    # Ordinary use is unchanged: a small image, used twice, in both quote styles.
    png.write_bytes(b"\x89PNG small")
    out = reader.resolve_cid_images("<img src=\"cid:logo\"><img src='cid:logo'>", atts)
    b64 = base64.b64encode(b"\x89PNG small").decode()
    assert out.count(f'src="data:image/png;base64,{b64}"') == 2


def test_sec06_old_rows_without_cid_still_map_in_order(tmp_path):
    from emailclient.ui.reader import resolve_cid_images
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    a.write_bytes(b"A")
    b.write_bytes(b"B")
    atts = json.dumps([{"name": "a.png", "path": str(a)},
                       {"name": "b.png", "path": str(b)}])
    out = resolve_cid_images('<img src="cid:one"><img src="cid:two"><img src="cid:one">', atts)
    qa, qb = base64.b64encode(b"A").decode(), base64.b64encode(b"B").decode()
    assert out.count(qa) == 2 and out.count(qb) == 1


# ----- SEC-08: no network paths through CSS in replies -----

@pytest.mark.parametrize("css", [
    "url(//host/x)", "url(\\\\host\\x)", "image-set('file:///C:/x.png' 1x)",
    "url('//host/y')", "-webkit-image-set(url(//h/a) 1x)", "url(\\2f\\2fhost/x)",
    "url(file:///etc/passwd)", "url(relative.png)",
])
def test_sec08_network_paths_in_styles_are_dropped(css):
    from emailclient.html_sanitize import sanitize
    assert "style" not in sanitize(f'<div style="background:{css}">x</div>')


@pytest.mark.parametrize("css", [
    "url(https://ok.com/a.png)", "url(cid:abc)", "url(data:image/png;base64,AA)",
    "image-set('https://a/b.png' 1x)", "color:red",
])
def test_sec08_ordinary_styles_kept(css):
    from emailclient.html_sanitize import sanitize
    assert "style" in sanitize(f'<div style="background:{css}">x</div>')


# ----- SEC-09: forward / copy-as-email only take AMail's own files -----

def test_sec09_stored_paths_outside_the_mail_folders_are_ignored(tmp_path, monkeypatch):
    from emailclient import safe_paths
    from emailclient.eml import build_eml
    from emailclient.ui.compose import forwarded_attachment_paths
    data = tmp_path / "data"
    (data / "attachments").mkdir(parents=True)
    monkeypatch.setattr(safe_paths.config, "data_dir", lambda: data)
    secret = tmp_path / "id_rsa"
    secret.write_bytes(b"PRIVATE KEY")
    ours = data / "attachments" / "report.pdf"
    ours.write_bytes(b"PDF")
    atts = json.dumps([{"name": "id_rsa", "path": str(secret)},
                       {"name": "report.pdf", "path": str(ours)},
                       {"name": "x", "path": str(data / "attachments" / ".." / ".." / "id_rsa")}])
    assert forwarded_attachment_paths(atts) == [os.path.realpath(ours)]
    raw = build_eml(_msg(attachments=atts, body_text="b"))
    assert b"PRIVATE KEY" not in raw and b"report.pdf" in raw


# ----- SEC-10 / BUG-10: notification labels -----

def test_sec10_toast_and_notification_text_is_plain(qtbot):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel
    from emailclient.ui.notif_center import _NotifCard
    from emailclient.ui.toast import _Card
    evil = "<span style='color:red'>Microsoft 365</span><h1>Password expired</h1>"
    card = _Card(1, evil, evil, "#c00")
    qtbot.addWidget(card)
    texts = {lbl.text(): lbl.textFormat() for lbl in card.findChildren(QLabel)}
    assert texts[evil] == Qt.TextFormat.PlainText
    ncard = _NotifCard(evil, evil, "now")
    qtbot.addWidget(ncard)
    assert all(lbl.textFormat() == Qt.TextFormat.PlainText
               for lbl in ncard.findChildren(QLabel) if lbl.text() == evil)


def test_bug10_toast_dot_stylesheet_has_balanced_braces(qtbot):
    from PySide6.QtWidgets import QLabel
    from emailclient.ui.toast import _Card
    card = _Card(1, "t", "s", "#c00")
    qtbot.addWidget(card)
    dot = card.findChild(QLabel, "toastDot")
    ss = dot.styleSheet()
    assert ss.count("{") == ss.count("}") == 1


# ----- SEC-14 / SEC-15: attachment names and types -----

def test_sec14_bidi_and_invisible_characters_removed():
    from emailclient.mailparse import _sanitize_filename
    assert _sanitize_filename("invoice\u202efdp.exe", "x") == "invoicefdp.exe"
    assert _sanitize_filename("a\u200b\u2066b\ufeff.pdf", "x") == "ab.pdf"


def test_sec15_more_risky_types_blocked_and_macros_flagged():
    from emailclient.attachment_safety import is_blocked, may_have_macros
    for ext in (".theme .themepack .diagpkg .pyzw .csh .ksh .vsw .grp .contact "
                ".printerexport .msu .appcontent-ms").split():
        assert is_blocked("file" + ext), ext
    assert may_have_macros("q3.docm") and may_have_macros("Q3.XLSM.")
    assert not may_have_macros("q3.docx") and not is_blocked("q3.docm")


# ----- SEC-16: mailto keeps only message fields -----

def test_sec16_mailto_attach_parameters_dropped():
    from PySide6.QtCore import QUrl
    from emailclient.ui.reader import safe_mailto
    u = safe_mailto(QUrl("mailto:a@b.com?subject=Hi%20there&attach=C:%5Cx.txt"
                         "&ATTACHMENT=/etc/passwd&cc=c@d.com&body=x%26y"))
    s = u.toString(QUrl.ComponentFormattingOption.FullyEncoded)
    assert s == "mailto:a@b.com?subject=Hi%20there&cc=c@d.com&body=x%26y"
    assert safe_mailto(QUrl("mailto:a@b.com?attach=x")).toString() == "mailto:a@b.com"


# ----- BUG-02 / BUG-07 / BUG-08: queued server actions -----

class FakeImap:
    def __init__(self, uidplus=True, move=True, drop_on=None):
        self.uidplus, self.can_move, self.drop_on = uidplus, move, drop_on
        self.calls = []

    def select_folder(self, f):
        self.calls.append(("select", f))
        if self.drop_on == f:
            raise ConnectionResetError("reset")

    def move(self, uids, target):
        if not self.can_move:
            raise Exception("MOVE not supported")
        self.calls.append(("move", tuple(uids), target))

    def copy(self, uids, target):
        self.calls.append(("copy", tuple(uids), target))

    def delete_messages(self, uids):
        self.calls.append(("delete", tuple(uids)))

    def has_capability(self, c):
        return self.uidplus

    def expunge(self, uids=None):
        self.calls.append(("expunge", tuple(uids) if uids else None))


def _worker(db, aid):
    from emailclient.sync.imap_worker import ImapWorker
    w = ImapWorker.__new__(ImapWorker)
    w.account = SimpleNamespace(email="a@x.com", id=aid)
    w.db = db
    return w


FOLDERS = {"SENT": "Sent", "TRASH": "Trash", "SPAM": "Junk", "DRAFTS": None}


def test_bug02_delete_in_a_custom_folder_reaches_the_server(tmp_path):
    db, aid = _db(tmp_path)
    db.add_op(aid, "delete", "Clients", 5)
    c = FakeImap()
    _worker(db, aid)._process_ops(c, FOLDERS)
    assert c.calls == [("select", "Clients"), ("move", (5,), "Trash")]
    assert db.peek_ops(aid) == []


def test_bug02_unresolved_special_folder_is_still_skipped(tmp_path):
    db, aid = _db(tmp_path)
    db.add_op(aid, "delete", "DRAFTS", 5)
    c = FakeImap()
    _worker(db, aid)._process_ops(c, FOLDERS)
    assert c.calls == [] and db.peek_ops(aid) == []


def test_bug07_actions_survive_a_dropped_connection(tmp_path):
    db, aid = _db(tmp_path)
    db.add_op(aid, "delete", "INBOX", 1)
    db.add_op(aid, "spam", "Clients", 2)
    db.add_op(aid, "delete", "INBOX", 3)
    c = FakeImap(drop_on="Clients")
    with pytest.raises(ConnectionResetError):
        _worker(db, aid)._process_ops(c, FOLDERS)
    left = [(o["op"], o["uid"]) for o in db.peek_ops(aid)]
    assert left == [("spam", 2), ("delete", 3)]       # the first went through
    c = FakeImap()
    _worker(db, aid)._process_ops(c, FOLDERS)          # next connection
    assert ("move", (2,), "Junk") in c.calls and ("move", (3,), "Trash") in c.calls
    assert db.peek_ops(aid) == []


def test_bug07_a_refused_action_is_not_retried_forever(tmp_path):
    db, aid = _db(tmp_path)
    db.add_op(aid, "delete", "INBOX", 1)

    class Refuses(FakeImap):
        def move(self, uids, target):
            raise Exception("NO such message")

        def copy(self, uids, target):
            raise Exception("NO such message")
    _worker(db, aid)._process_ops(Refuses(), FOLDERS)
    assert db.peek_ops(aid) == []


def test_bug08_fallback_never_expunges_other_mail(tmp_path):
    db, aid = _db(tmp_path)
    db.add_op(aid, "delete", "INBOX", 9)
    c = FakeImap(uidplus=True, move=False)
    _worker(db, aid)._process_ops(c, FOLDERS)
    assert c.calls[-1] == ("expunge", (9,))
    db.add_op(aid, "delete", "INBOX", 9)
    c = FakeImap(uidplus=False, move=False)
    _worker(db, aid)._process_ops(c, FOLDERS)
    assert ("expunge", None) not in c.calls
    assert ("delete", (9,)) in c.calls and ("copy", (9,), "Trash") in c.calls


# ----- BUG-03: recipients and partial delivery -----

def test_bug03_refused_recipients_are_reported(monkeypatch):
    from emailclient import smtp_sender

    class FakeSMTP:
        def __init__(self, *a, **k):
            pass

        def ehlo(self):
            pass

        def login(self, *a):
            pass

        def send_message(self, msg, from_addr, to_addrs):
            assert to_addrs == ["al@x.com", "z@x.com"]
            return {"al@x.com": (550, b"No such user")}

        def quit(self):
            pass
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    monkeypatch.setattr(smtp_sender.credentials, "password_for_account", lambda a: "pw")
    acc = Account(id=1, name="A", email="a@x.com", provider="custom",
                  imap_host="i", imap_port=993, smtp_host="s", smtp_port=465, color="")
    rcpts = smtp_sender.parse_rcpts('"Smith, Al, Jr" <al@x.com>, z@x.com')
    with pytest.raises(smtp_sender.PartialDelivery) as e:
        smtp_sender.send(acc, smtp_sender.build_mime(acc, "z@x.com", "", "s", "b", []), rcpts)
    assert "al@x.com (550 No such user)" in str(e.value)


# ----- BUG-05: UIDVALIDITY change -----

def test_bug05_rebuilt_folder_saves_every_new_mail(tmp_path, monkeypatch):
    from emailclient.sync import imap_worker
    db, aid = _db(tmp_path)
    for uid in (1, 2, 3):
        db.save_message(_msg(id=None, account_id=aid, uid=uid, subject=f"old{uid}",
                             message_id=f"<old{uid}@x>"))
    db.save_message(_msg(id=None, account_id=aid, folder="SENT", uid=-4,
                         subject="local sent copy"))
    db.set_folder_state(aid, "INBOX", 111, 3)
    db.add_op(aid, "delete", "INBOX", 2)

    # After the rebuild: old3 is back under UID 9; three new mails took
    # UIDs the old rows had (1, 2) and a fresh one (4).
    new = {1: "new1", 2: "new2", 4: "new4", 9: "old3"}

    class Client:
        def search(self, crit):
            return sorted(new)

        def fetch(self, uids, what):
            return {u: {b"BODY[]": f"Subject: {new[u]}\r\nMessage-ID: <{new[u]}@x>"
                        f"\r\n\r\nhi".encode(), b"FLAGS": ()} for u in uids}
    w = _worker(db, aid)
    w.account = SimpleNamespace(email="a@x.com", id=aid, sync_depth="50",
                                attachments_only=False)
    w._backfill_floor = {"INBOX": 2}
    monkeypatch.setattr(imap_worker, "data_dir", lambda: tmp_path)
    w._fetch_new(Client(), "INBOX", 222)
    rows = {r["subject"]: r["uid"] for r in db.conn.execute(
        "SELECT subject, uid FROM messages WHERE account_id=? AND folder='INBOX'", (aid,))}
    # Every new mail saved; no old mail lost; old3 back on its new server UID;
    # the ones the server no longer has stay as local-only rows (uid < 0).
    assert rows["new1"] == 1 and rows["new2"] == 2 and rows["new4"] == 4
    assert rows["old3"] == 9
    assert rows["old1"] < -db.STALE_UID_BASE and rows["old2"] < -db.STALE_UID_BASE
    assert db.conn.execute("SELECT uid FROM messages WHERE folder='SENT'").fetchone()[0] == -4
    assert db.peek_ops(aid) == []                         # stale uid 2 never sent
    assert db.get_folder_state(aid, "INBOX") == (222, 9)
    assert "INBOX" not in w._backfill_floor


def test_bug05_unknown_uidvalidity_keeps_mail(tmp_path):
    db, aid = _db(tmp_path)
    db.save_message(_msg(id=None, account_id=aid, uid=1))
    db.set_folder_state(aid, "INBOX", 111, 1)

    class Client:
        def search(self, crit):
            return []

        def fetch(self, uids, what):
            return {}
    w = _worker(db, aid)
    w.account = SimpleNamespace(email="a@x.com", id=aid, sync_depth="50",
                                attachments_only=False)
    w._backfill_floor = {}
    w._fetch_new(Client(), "INBOX", 0)
    assert db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1


# ----- BUG-06: a delivered email is never marked failed -----

def test_bug06_failure_after_delivery_keeps_it_sent(tmp_path, monkeypatch):
    from emailclient.sync import outbox_worker as ow
    db, aid = _db(tmp_path)
    oid = db.queue_outbox(aid, "b@x.com", "", "", "s", "body", "")
    row = db.claim_next_outbox()
    sends = []
    monkeypatch.setattr(ow.smtp_sender, "send", lambda *a: sends.append(a))
    monkeypatch.setattr(ow.approval, "cached_accounts", lambda: set())
    monkeypatch.setattr(ow, "data_dir", lambda: tmp_path)

    def broken_save(msg):
        raise OSError("disk full")
    monkeypatch.setattr(db, "save_message", broken_save)
    w = ow.OutboxWorker(db)
    sent, failed = [], []
    w.sent.connect(sent.append)
    w.failed.connect(lambda i, e: failed.append(i))
    w._process_row(row)
    assert len(sends) == 1 and sent == [oid] and failed == []
    assert db.get_outbox(oid)["status"] == "sent"


def test_bug06_partial_delivery_is_sent_and_reported(tmp_path, monkeypatch):
    from emailclient.sync import outbox_worker as ow
    db, aid = _db(tmp_path)
    oid = db.queue_outbox(aid, "b@x.com, c@x.com", "", "", "s", "body", "")
    row = db.claim_next_outbox()

    def send(*a):
        raise ow.smtp_sender.PartialDelivery({"c@x.com": (550, b"unknown")})
    monkeypatch.setattr(ow.smtp_sender, "send", send)
    monkeypatch.setattr(ow.approval, "cached_accounts", lambda: set())
    monkeypatch.setattr(ow, "data_dir", lambda: tmp_path)
    w = ow.OutboxWorker(db)
    partial, failed = [], []
    w.partial.connect(lambda i, n: partial.append((i, n)))
    w.failed.connect(lambda i, e: failed.append(i))
    w._process_row(row)
    assert failed == [] and db.get_outbox(oid)["status"] == "sent"
    assert partial and "c@x.com" in partial[0][1]


# ----- BUG-09: importing keeps this PC's Microsoft sign-ins -----

def test_bug09_msal_caches_are_merged():
    from emailclient.account_transfer import merge_msal_caches
    mine = json.dumps({"RefreshToken": {"me-key": {"secret": "MINE"}},
                       "Account": {"me": {"username": "me@corp.com"}}})
    theirs = json.dumps({"RefreshToken": {"them-key": {"secret": "THEIRS"},
                                          "me-key": {"secret": "OLD"}},
                         "Account": {"them": {"username": "them@corp.com"}},
                         "AppMetadata": {"x": {}}})
    merged = json.loads(merge_msal_caches(mine, theirs))
    assert merged["RefreshToken"] == {"me-key": {"secret": "MINE"},
                                      "them-key": {"secret": "THEIRS"}}
    assert set(merged["Account"]) == {"me", "them"} and "AppMetadata" in merged
    assert json.loads(merge_msal_caches(None, theirs))["Account"]["them"]
    assert merge_msal_caches(mine, "not json") is None



# ----- review of the fixes (Dec 2026) -----

def test_review_trailing_separator_keeps_every_recipient():
    from emailclient.smtp_sender import parse_rcpts
    assert parse_rcpts("a@x.com; b@y.com;") == ["a@x.com", "b@y.com"]
    assert parse_rcpts("chip@x.com, c@z.com;", "d@x.com,") == [
        "chip@x.com", "c@z.com", "d@x.com"]
    assert parse_rcpts(",,; ;") == []
    assert parse_rcpts("Bob") == ["Bob"]      # kept, so the server names it


def test_review_split_never_relies_on_strict_getaddresses(monkeypatch):
    # Python 3.11.10+/3.12.6+: getaddresses(['a@x.com,']) == [('', '')].
    from email import utils
    from emailclient import smtp_sender
    real = utils.getaddresses

    def strict(fields):
        if any(f.rstrip().endswith((",", ";")) for f in fields):
            return [("", "")]
        return real(fields)
    monkeypatch.setattr(smtp_sender, "getaddresses", strict)
    assert smtp_sender.parse_rcpts("a@x.com, b@y.com;") == ["a@x.com", "b@y.com"]


@pytest.mark.parametrize("css", [
    'background-image:image-set("a;b" 1x, "//evil/x.png" 2x)',
    'background-image:image-set("a)b" 1x, "//evil/x.png" 2x)',
    "background-image:image-set('a\"b' 1x, '\\\\evil\\x' 2x)",
])
def test_review_image_set_cannot_hide_a_share_address(css):
    from emailclient.html_sanitize import _style_ok
    assert not _style_ok(css)


def test_review_font_names_with_image_set_still_allowed():
    from emailclient.html_sanitize import _style_ok
    assert _style_ok('font-family:"Segoe UI";background:image-set("https://a/b.png" 1x)')


def test_review_approval_card_text_is_plain(qtbot):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel
    from emailclient.ui import approval_dialog
    evil = "<img src='\\\\evil\\s\\x.png'><b>x</b>"
    item = {"subject": evil, "account_email": "a@x.com", "to": evil,
            "sender_label": evil, "ip": "1.2.3.4", "body_text": "Hi\n" + evil,
            "attachments": []}
    noop = lambda *a, **k: None  # noqa: E731
    card = approval_dialog._ItemCard(item, noop, noop, noop)
    qtbot.addWidget(card)
    for lbl in card.findChildren(QLabel):
        if "evil" in lbl.text():
            assert lbl.textFormat() == Qt.TextFormat.PlainText, lbl.text()


def test_review_stuck_op_is_given_up_after_a_few_tries(tmp_path):
    from emailclient.sync.imap_worker import OP_MAX_ATTEMPTS
    db, aid = _db(tmp_path)
    db.add_op(aid, "delete", "INBOX", 1)
    db.add_op(aid, "delete", "INBOX", 2)

    class Hangs(FakeImap):
        def move(self, uids, target):
            if uids == [1]:
                raise TimeoutError("timed out")
            super().move(uids, target)
    for _ in range(OP_MAX_ATTEMPTS - 1):
        with pytest.raises(TimeoutError):
            _worker(db, aid)._process_ops(Hangs(), FOLDERS)
    c = Hangs()
    _worker(db, aid)._process_ops(c, FOLDERS)          # gives up, carries on
    assert ("move", (2,), "Trash") in c.calls and db.peek_ops(aid) == []


def test_review_retry_after_copy_does_not_copy_again(tmp_path):
    db, aid = _db(tmp_path)
    db.add_op(aid, "delete", "INBOX", 7)

    class DropsAfterCopy(FakeImap):
        def delete_messages(self, uids):
            raise ConnectionResetError("wifi")
    with pytest.raises(ConnectionResetError):
        _worker(db, aid)._process_ops(DropsAfterCopy(move=False), FOLDERS)
    c = FakeImap(move=False)
    _worker(db, aid)._process_ops(c, FOLDERS)
    assert not any(call[0] in ("copy", "move") for call in c.calls)
    assert ("delete", (7,)) in c.calls and ("expunge", (7,)) in c.calls


def test_review_rebuilt_sent_folder_keeps_its_history(tmp_path):
    db, aid = _db(tmp_path)
    for uid in range(1, 201):
        db.save_message(_msg(id=None, account_id=aid, folder="SENT", uid=uid,
                             subject=f"s{uid}", message_id=f"<s{uid}@x>"))
    db.forget_folder_uids(aid, "SENT")
    n = db.conn.execute("SELECT COUNT(*) FROM messages WHERE folder='SENT'").fetchone()[0]
    assert n == 200
    assert db.conn.execute("SELECT COUNT(*) FROM messages WHERE uid > 0").fetchone()[0] == 0


def test_review_newsletter_page_background_survives():
    from emailclient.ui.reader import build_message_document, message_header_html
    nl = ('<html><head><style>body{background:#d8e4f0} html body .x{color:red}'
          ' .body{a:b} td{font-family:body}</style></head>'
          '<body bgcolor="#eee" style="margin:0"><p class="x">x</p></body></html>')
    m = _msg(body_html=nl)
    doc, _ = build_message_document(m, message_header_html(m))
    shadow = doc.split('<template shadowrootmode="open">', 1)[1]
    assert ":host{background:#d8e4f0}" in shadow and ":host .x{color:red}" in shadow
    assert ".body{a:b}" in shadow and "font-family:body" in shadow
    assert ":host{background-color:#eee;margin:0}" in shadow
    head = doc.split('<template shadowrootmode="open">', 1)[0]
    # contain:paint clips; no overflow:hidden on the box, so printing pages on
    assert '<div class="mail-sheet" style="contain:paint;position:relative">' in head
