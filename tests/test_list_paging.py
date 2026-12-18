"""The message list never shows one email twice while paging.

It used to page by position: mail arriving between two pages pushed every row
down, so the next page began with rows already on screen."""
from __future__ import annotations

import pytest

from emailclient.db import Database
from emailclient.models import Account, EmailMessage

ORDERS = ("newest", "oldest", "unread", "sender")


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "mail.db")
    d.add_account(Account(id=None, name="A", email="a@x.com", provider="imap",
                          imap_host="h", imap_port=993, smtp_host="h",
                          smtp_port=465, color="#123456"))
    yield d
    d.conn.close()


def _aid(db):
    return db.list_accounts()[0].id


def _add(db, uid, day=1, minute=0, sender="x", read=False):
    m = EmailMessage(id=None, account_id=_aid(db), folder="INBOX", uid=uid,
                     subject=f"s{uid}", sender=sender, recipients="y",
                     date=f"2026-11-{day:02d}T10:{minute:02d}:00+00:00",
                     body_text="b", body_html="", is_read=read)
    m.message_id = f"<{uid}@x>"
    assert db.save_message(m)
    return m


def _pages(db, order, size, between=None):
    out, last = [], None
    while True:
        page = db.list_messages(account_id=_aid(db), order=order, limit=size,
                                after=last)
        out += [m.id for m in page]
        if len(page) < size:
            return out
        last = page[-1]
        if between:
            between()


@pytest.mark.parametrize("order", ORDERS)
def test_keyset_pages_equal_one_query_even_with_ties(db, order):
    # Many rows share a date (and a sender): only the id tells them apart.
    for i in range(1, 121):
        _add(db, i, day=1 + i % 3, sender="AbC" if i % 2 else "abc",
             read=bool(i % 4))
    db.set_pinned(5, True)
    db.set_pinned(77, True)
    whole = [m.id for m in db.list_messages(account_id=_aid(db), order=order,
                                            limit=1000)]
    assert _pages(db, order, 7) == whole
    assert len(whole) == 120


def test_new_mail_between_pages_shows_nothing_twice(db):
    for i in range(1, 51):
        _add(db, i, day=1 + i % 20, minute=i % 60)
    new = iter(range(1000, 1100))
    got = _pages(db, "newest", 10,
                 between=lambda: _add(db, next(new), day=28))
    assert len(got) == len(set(got)) == 50     # the arrivals are above page 1


def test_list_widget_race(qtbot, db):
    from emailclient.ui.message_list import ROLE_MSG_ID, MessageList
    for i in range(1, 251):
        _add(db, i, day=1 + i % 27, minute=i % 60)
    ml = MessageList(db)
    qtbot.addWidget(ml)
    ml.resize(400, 600)
    ml.show()
    ml.show_view(_aid(db), "INBOX")
    assert ml.count() == ml.page_size
    _add(db, 900, day=28)          # arrives before the list refreshes
    _add(db, 901, day=28)
    ml._load_next_page()           # the user scrolls down
    ids = [ml.item(i).data(ROLE_MSG_ID) for i in range(ml.count())]
    assert len(ids) == len(set(ids)) == 2 * ml.page_size


def test_reading_in_unread_first_order_neither_repeats_nor_skips(qtbot, db):
    from emailclient.ui.message_list import ROLE_MSG_ID, MessageList
    for i in range(1, 251):
        _add(db, i, day=1 + i % 27, minute=i % 60)
    ml = MessageList(db)
    qtbot.addWidget(ml)
    ml.order = "unread"
    ml.show_view(_aid(db), "INBOX")
    for i in range(5):             # open five mails on the first page
        db.mark_read(ml.item(i).data(ROLE_MSG_ID))
    while ml._has_more:
        ml._load_next_page()
    ids = [ml.item(i).data(ROLE_MSG_ID) for i in range(ml.count())]
    assert len(ids) == len(set(ids)) == 250
