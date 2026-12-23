"""SMTP sending utilities.

- build_mime: construct an EmailMessage ready to send.
- send: connect to SMTP and transmit.
- parse_rcpts: the addresses in comma/semicolon-separated address fields.
"""
from __future__ import annotations

import logging
import mimetypes
import smtplib
from email.message import EmailMessage
from email.utils import (format_datetime, formataddr, getaddresses,
                         make_msgid, parseaddr)
from datetime import datetime, timezone
from os.path import basename

from . import credentials, google_oauth, nethttp, oauth

log = logging.getLogger(__name__)


def _split_addresses(field: str) -> list[str]:
    """The field cut at each ',' or ';' that separates addresses: not inside
    a quoted name, a comment or <...>. Empty pieces ("a@x.com;" left by
    Outlook, ",,") are dropped. getaddresses() can't be given the field
    whole: the strict parser in newer Pythons (3.11.10+, 3.12.6+) returns
    nothing at all for a list ending in a separator."""
    parts, cur = [], []
    quoted, depth, angle, escaped = False, 0, False, False
    for ch in field:
        if escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif quoted:
            quoted = ch != '"'
        elif ch == '"':
            quoted = True
        elif ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        elif ch == "<" and not depth:
            angle = True
        elif ch == ">" and not depth:
            angle = False
        elif ch in ",;" and not depth and not angle:
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
    parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def parse_rcpts(*fields: str) -> list[str]:
    """The bare addresses in comma/semicolon-separated address fields.

    Parsed as addresses, not split on every comma: '"Doe, John" <j@x.com>'
    is one recipient, j@x.com, not the two non-addresses "Doe and John".
    """
    result = []
    for field in fields:
        for part in _split_addresses(field or ""):
            addr = ""
            for _name, a in getaddresses([part]):
                if a.strip():
                    addr = a.strip()
            if not addr:
                # Unparseable piece: keep what was typed, so the server
                # refuses it by name instead of it silently vanishing.
                addr = parseaddr(part)[1] or part
            result.append(addr)
    return result


class PartialDelivery(Exception):
    """The server took the email for some recipients and refused others.
    It HAS gone out, so it must not be sent again; *refused* says to whom it
    didn't, and why: {address: (code, server text)}."""

    def __init__(self, refused: dict):
        self.refused = dict(refused or {})
        super().__init__(describe_refused(self.refused))


def describe_refused(refused: dict) -> str:
    parts = []
    for addr, why in (refused or {}).items():
        try:
            code, text = why
            text = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
            parts.append(f"{addr} ({code} {text.strip()})")
        except (TypeError, ValueError):
            parts.append(str(addr))
    return "Not delivered to: " + "; ".join(parts)


def from_header(name: str, email: str) -> str:
    """The From line for an account: one address the server can parse.

    A name typed as-is next to the address breaks when it holds an @ or a
    comma: "a@x.com <a@x.com>" reads as two senders, and hosts that check
    From against the login refuse it as spoofed (550). formataddr quotes the
    name when it needs it, and a name that is blank or just the address
    again is left out.
    """
    name = (name or "").strip()
    if not name or name.lower() == (email or "").strip().lower():
        return email
    return formataddr((name, email))


def build_mime(account, to_addrs: str, cc: str, subject: str,
               body_text: str, attachments: list[str],
               body_html: str = "",
               inline_images: list[tuple[str, str]] | None = None) -> EmailMessage:
    """Build an EmailMessage from its parts.

    body_text is treated as the final message body (caller is responsible for
    any signature content; this function does NOT append account.signature).
    When body_html is non-empty, it is added as a multipart/alternative HTML
    part alongside the plain text.

    inline_images is a list of (cid, path) tuples; each becomes an image/png
    part related to the HTML part, referenced from the HTML via cid: URLs.
    Only used when body_html is non-empty.

    Missing attachment / inline-image files are skipped with a log.warning.
    """
    msg = EmailMessage()
    msg["From"] = from_header(account.name, account.email)
    msg["To"] = to_addrs
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = subject
    msg["Date"] = format_datetime(datetime.now(timezone.utc))
    # Stamp our own Message-ID. Without one, the provider's SMTP server and its
    # IMAP APPEND each mint a different id for the SAME email, so the Sent
    # folder ended up holding two server copies plus our local copy — three
    # rows for one sent mail, with nothing to tie them together.
    domain = account.email.rpartition("@")[2] or None
    msg["Message-ID"] = make_msgid(domain=domain)
    msg.set_content(body_text)
    if body_html:
        msg.add_alternative(body_html, subtype="html")
        if inline_images:
            html_part = msg.get_payload()[-1]
            for cid, path in inline_images:
                try:
                    with open(path, "rb") as fh:
                        data = fh.read()
                except OSError:
                    log.warning(
                        "smtp_sender: inline image not found, skipping: %s", path)
                    continue
                html_part.add_related(data, maintype="image", subtype="png",
                                      cid=f"<{cid}>")

    for path in attachments:
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            log.warning("smtp_sender: attachment not found, skipping: %s", path)
            continue
        mime_type, _ = mimetypes.guess_type(path)
        if mime_type:
            maintype, subtype = mime_type.split("/", 1)
        else:
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(data, maintype=maintype, subtype=subtype,
                           filename=basename(path))

    return msg


def send(account, msg: EmailMessage, all_rcpts: list[str]) -> None:
    """Connect to SMTP and send *msg* to *all_rcpts*.

    Port 465 → SMTP_SSL; anything else → SMTP + STARTTLS.
    Outlook provider → XOAUTH2 (token from oauth.get_token).
    Gmail with a stored Google login → XOAUTH2 (google_oauth.get_token).
    Others (incl. app-password gmail) → plain login with stored password.
    """
    host = account.smtp_host
    port = account.smtp_port

    if port == 465:
        smtp = smtplib.SMTP_SSL(host, port, timeout=30,
                                context=nethttp.ssl_context())
        smtp.ehlo()
    else:
        smtp = smtplib.SMTP(host, port, timeout=30)
        smtp.ehlo()
        smtp.starttls(context=nethttp.ssl_context())
        smtp.ehlo()

    try:
        if account.provider == "outlook":
            token = oauth.get_token(account.email, account)
            if token is None:
                raise RuntimeError("microsoft re-login required")
            authstr = f"user={account.email}\x01auth=Bearer {token}\x01\x01"
            smtp.auth("XOAUTH2", lambda challenge=None: authstr)
        elif account.provider == "gmail" and google_oauth.has_login(account.email):
            token = google_oauth.get_token(account.email, account)
            if token is None:
                raise RuntimeError("google re-login required")
            authstr = f"user={account.email}\x01auth=Bearer {token}\x01\x01"
            smtp.auth("XOAUTH2", lambda challenge=None: authstr)
        else:
            password = credentials.password_for_account(account) or ""
            smtp.login(account.email, password)

        refused = smtp.send_message(msg, from_addr=account.email,
                                    to_addrs=all_rcpts)
    finally:
        try:
            smtp.quit()
        except Exception:
            pass
    if refused:
        # Some recipients were refused (all refused raises before this).
        raise PartialDelivery(refused)
