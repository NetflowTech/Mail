"""The admin backend end to end, and each security property it promises."""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from amail_admin import crypto                       # noqa: E402
from amail_admin.config import Config                # noqa: E402
from amail_admin.device_api import create_device_app  # noqa: E402
from amail_admin.panel import create_panel_app, open_totp  # noqa: E402
from amail_admin.ratelimit import RateLimiter        # noqa: E402
from amail_admin.store import Store                  # noqa: E402

PW = "correct horse battery staple"
SERVERS = crypto.server_tag("mail.example.com", 993, "mail.example.com", 465)


@pytest.fixture()
def env(tmp_path):
    cfg = Config(data_dir=tmp_path)
    store = Store(cfg.db_path)
    master = crypto.load_or_create_master_key(cfg.master_key_path)
    sign = crypto.load_or_create_signing_key(cfg.signing_key_path)
    crypto.ensure_certificate(cfg.cert_path, cfg.cert_key_path)
    store.set_setting("enroll_code", "ABCD-EFGH-JKLM-NPQR")
    store.set_setting("public_url", "https://mail-admin.local:8443")
    store.set_admin("admin", crypto.hash_password(PW))
    tested = []

    def tester(*a):
        tested.append(a)
        return None

    return {"cfg": cfg, "store": store, "master": master, "sign": sign,
            "dev": create_device_app(store, master, 30, sign).test_client(),
            "panel_app": create_panel_app(cfg, store, master, b"k" * 32,
                                          crypto.signing_public(sign),
                                          RateLimiter(), mailbox_tester=tester),
            "tested": tested}


def lan(app, ip="192.168.1.20"):
    c = app.test_client()
    c.environ_base["REMOTE_ADDR"] = ip
    c.environ_base["wsgi.url_scheme"] = "https"
    return c


def csrf_in(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def totp_now(secret: str, offset: int = 0) -> str:
    return crypto.totp_at(secret, int(time.time() // 30) + offset)


def login(c, env, code_offset=0):
    """Password, then the authenticator code (set up on first sign-in)."""
    tok = csrf_in(c.get("/login").get_data(as_text=True))
    r = c.post("/login", data={"csrf": tok, "username": "admin", "password": PW})
    assert r.status_code == 302 and "/login/code" in r.headers["Location"]
    page = c.get("/login/code").get_data(as_text=True)
    row = env["store"].get_admin("admin")
    secret = (open_totp(env["master"], "admin", row["totp_secret"])
              if row["totp_secret"] else None) or re.search(
        r'<code class="key">([A-Z2-7]+)</code>', page).group(1)
    r = c.post("/login/code", data={"csrf": csrf_in(page),
                                    "code": totp_now(secret, code_offset)})
    assert r.status_code == 302 and r.headers["Location"].endswith("/"), r.data
    return csrf_in(c.get("/settings").get_data(as_text=True)), secret


def enroll(dev, name="Reception PC"):
    key = X25519PrivateKey.generate()
    pub = key.public_key().public_bytes(serialization.Encoding.Raw,
                                        serialization.PublicFormat.Raw)
    r = dev.post("/api/v1/enroll", json={"code": "abcd-efgh-jklm-npqr",
                                         "name": name, "os": "Windows 11",
                                         "public_key": crypto.b64e(pub)})
    assert r.status_code == 200, r.get_json()
    j = r.get_json()
    return key, j["device_id"], j["token"], pub


def checkin(dev, token, accounts=()):
    return dev.post("/api/v1/checkin", json={"app_version": "2.0.14",
                                             "accounts": list(accounts)},
                    headers={"Authorization": f"Bearer {token}"})


def add_mailbox(env, email="sales@example.com", pw="mailpw"):
    s = env["store"]
    mid = s.add_mailbox(email, "Sales", "mail.example.com", 993,
                        "mail.example.com", 465, b"x")
    s.update_mailbox(mid, display_name="Sales", imap_host="mail.example.com",
                     imap_port=993, smtp_host="mail.example.com", smtp_port=465,
                     password_enc=crypto.encrypt_stored(env["master"], pw,
                                                        f"mailbox:{mid}"))
    return mid


# ----- crypto -----

def test_sealed_password_opens_only_on_its_pc_for_its_servers():
    a, b = X25519PrivateKey.generate(), X25519PrivateKey.generate()
    pub = a.public_key().public_bytes(serialization.Encoding.Raw,
                                      serialization.PublicFormat.Raw)
    box = crypto.seal_for_device(pub, "dev1", "Sales@Example.com", 3, "s3cret",
                                 SERVERS)
    assert crypto.open_sealed(a, "dev1", "sales@example.com", 3, box, SERVERS) == "s3cret"
    evil = crypto.server_tag("evil.example.net", 993, "mail.example.com", 465)
    for args in ((b, "dev1", "sales@example.com", 3, box, SERVERS),   # other PC
                 (a, "dev2", "sales@example.com", 3, box, SERVERS),   # replayed
                 (a, "dev1", "boss@example.com", 3, box, SERVERS),    # other mailbox
                 (a, "dev1", "sales@example.com", 2, box, SERVERS),   # old version
                 (a, "dev1", "sales@example.com", 3, box, evil)):     # other server
        with pytest.raises(Exception):
            crypto.open_sealed(*args)


def test_server_tag_ignores_case_and_spaces():
    assert crypto.server_tag(" Mail.Example.com ", "993", "MAIL.example.com", 465) == SERVERS


def test_stored_password_is_bound_to_its_mailbox():
    key = b"m" * 32
    blob = crypto.encrypt_stored(key, "pw", "mailbox:1")
    assert crypto.decrypt_stored(key, blob, "mailbox:1") == "pw"
    with pytest.raises(Exception):
        crypto.decrypt_stored(key, blob, "mailbox:2")


def test_totp_matches_rfc6238_and_works_once():
    import base64
    secret = base64.b32encode(b"12345678901234567890").decode()
    assert crypto.totp_at(secret, 59 // 30) == "287082"        # RFC 6238 vector
    now = 1_000_000_000.0
    step = int(now // 30)
    code = crypto.totp_at(secret, step)
    assert crypto.totp_verify(secret, code, 0, now) == step
    assert crypto.totp_verify(secret, code, step, now) is None   # replay
    assert crypto.totp_verify(secret, crypto.totp_at(secret, step - 5), 0, now) is None


def test_check_code_is_stable_and_short():
    c = crypto.check_code(b"\x01" * 32)
    assert re.fullmatch(r"[A-Z2-7]{4}-[A-Z2-7]{4}", c)
    assert c == crypto.check_code(b"\x01" * 32) != crypto.check_code(b"\x02" * 32)


def test_setup_code_carries_the_signing_key():
    code = crypto.make_setup_code("https://h:8443", "ab" * 32, "ABCD", b"\x07" * 32)
    payload = json.loads(crypto.b64d(code[7:]))
    assert payload == {"u": "https://h:8443", "f": "ab" * 32, "c": "ABCD",
                       "s": crypto.b64e(b"\x07" * 32)}


# ----- device API -----

def test_wrong_or_closed_enrollment_is_refused(env):
    r = env["dev"].post("/api/v1/enroll", json={"code": "nope", "name": "x",
                                                "public_key": crypto.b64e(b"\0" * 32)})
    assert r.status_code == 403
    env["store"].set_setting("enroll_open", "0")
    with pytest.raises(AssertionError):
        enroll(env["dev"])


def test_unknown_token_is_refused(env):
    assert checkin(env["dev"], "made-up").status_code == 401


def test_answers_carry_a_signed_server_time(env):
    _, device_id, token, _ = enroll(env["dev"])
    lease = checkin(env["dev"], token).get_json()["lease"]
    assert abs(lease["t"] - time.time()) < 5
    Ed25519PublicKey.from_public_bytes(crypto.signing_public(env["sign"])).verify(
        crypto.b64d(lease["sig"]), crypto.lease_message(device_id, lease["t"]))


def test_pending_pc_gets_nothing(env):
    _, _, token, _ = enroll(env["dev"])
    j = checkin(env["dev"], token).get_json()
    assert j["state"] == "pending" and j["managed"] == []


def test_full_sign_in_and_sign_out(env):
    store, dev = env["store"], env["dev"]
    key, device_id, token, _ = enroll(dev)
    store.set_device_status(device_id, "approved")
    mid = add_mailbox(env)
    store.grant(device_id, mid)

    item = checkin(dev, token).get_json()["managed"][0]
    assert item["email"] == "sales@example.com" and "mailpw" not in str(item)
    servers = crypto.server_tag(item["imap_host"], item["imap_port"],
                                item["smtp_host"], item["smtp_port"])
    assert crypto.open_sealed(key, device_id, item["email"], item["version"],
                              item["secret"], servers) == "mailpw"
    held = {"email": "sales@example.com", "status": "running", "managed": True,
            "version": item["version"]}
    assert "secret" not in checkin(dev, token, [held]).get_json()["managed"][0]
    store.revoke(device_id, mid)
    assert checkin(dev, token, [held]).get_json()["managed"] == []


def test_blocked_pc_is_told_so_and_loses_grants(env):
    store, dev = env["store"], env["dev"]
    _, device_id, token, _ = enroll(dev)
    store.set_device_status(device_id, "approved")
    store.grant(device_id, add_mailbox(env))
    store.set_device_status(device_id, "revoked")
    j = checkin(dev, token).get_json()
    assert j["state"] == "revoked" and j["managed"] == []
    assert store.granted_mailboxes(device_id) == []


def test_old_tokens_are_rotated_without_locking_the_pc_out(env):
    store, dev = env["store"], env["dev"]
    _, device_id, token, _ = enroll(dev)
    store._x("UPDATE devices SET token_issued_at=? WHERE id=?",
             (time.time() - 31 * 86400, device_id))
    new = checkin(dev, token).get_json()["new_token"]
    # The answer might have been lost: the old token still works...
    assert checkin(dev, token).status_code == 200
    # ...until the new one has been used once.
    assert checkin(dev, new).status_code == 200
    assert checkin(dev, token).status_code == 401


def test_waiting_pcs_are_capped_and_expire(env, monkeypatch):
    from amail_admin import device_api
    monkeypatch.setattr(device_api, "MAX_PENDING", 3)
    dev = create_device_app(env["store"], env["master"], 30, env["sign"],
                            limiter=RateLimiter()).test_client()
    for i in range(3):
        enroll(dev, f"pc{i}")
    with pytest.raises(AssertionError):
        enroll(dev, "one too many")
    env["store"]._x("UPDATE devices SET created_at=?", (time.time() - 8 * 86400,))
    enroll(dev, "after a week")          # stale requests were cleared


def test_a_pc_hammering_checkin_is_slowed(env):
    _, _, token, _ = enroll(env["dev"])
    codes = [checkin(env["dev"], token).status_code for _ in range(25)]
    assert 429 in codes and codes[0] == 200


def test_forwarded_address_only_believed_from_a_trusted_proxy(env):
    import ipaddress
    app = create_device_app(env["store"], env["master"], 30, env["sign"],
                            trusted_proxies=(ipaddress.ip_network("127.0.0.1/32"),),
                            proxy_header="CF-Connecting-IP")
    via_proxy = app.test_client()
    via_proxy.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    key = X25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    via_proxy.post("/api/v1/enroll", json={"code": "ABCD-EFGH-JKLM-NPQR",
                                           "public_key": crypto.b64e(key)},
                   headers={"CF-Connecting-IP": "203.0.113.50"})
    direct = app.test_client()
    direct.environ_base["REMOTE_ADDR"] = "198.51.100.7"
    direct.post("/api/v1/enroll", json={"code": "ABCD-EFGH-JKLM-NPQR",
                                        "public_key": crypto.b64e(key)},
                headers={"X-Forwarded-For": "1.2.3.4"})
    ips = sorted(d["last_ip"] for d in env["store"].devices())
    assert ips == ["198.51.100.7", "203.0.113.50"]


def test_only_the_configured_proxy_header_names_the_client(env):
    """Behind nginx, a client can send CF-Connecting-IP itself: it must be
    ignored, or every rate limit could be dodged with a made-up address."""
    import ipaddress
    app = create_device_app(env["store"], env["master"], 30, env["sign"],
                            trusted_proxies=(ipaddress.ip_network("127.0.0.1/32"),))
    c = app.test_client()
    c.environ_base["REMOTE_ADDR"] = "127.0.0.1"
    key = X25519PrivateKey.generate().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    c.post("/api/v1/enroll", json={"code": "ABCD-EFGH-JKLM-NPQR",
                                   "public_key": crypto.b64e(key)},
           headers={"CF-Connecting-IP": "203.0.113.50",
                    "X-Forwarded-For": "203.0.113.9, 198.51.100.7"})
    assert [d["last_ip"] for d in env["store"].devices()] == ["198.51.100.7"]
    # And the same spoofed header can't buy more enrol attempts.
    for i in range(40):
        c.post("/api/v1/enroll", json={"code": "wrong", "public_key": crypto.b64e(key)},
               headers={"CF-Connecting-IP": f"203.0.113.{i}",
                        "X-Forwarded-For": "198.51.100.7"})
    r = c.post("/api/v1/enroll", json={"code": "wrong", "public_key": crypto.b64e(key)},
               headers={"CF-Connecting-IP": "203.0.113.200",
                        "X-Forwarded-For": "198.51.100.7"})
    assert r.status_code == 429


# ----- panel: access -----

def test_panel_refuses_addresses_outside_the_admin_networks(env, tmp_path):
    assert lan(env["panel_app"], "8.8.8.8").get("/login").status_code == 403
    import ipaddress
    narrow = Config(data_dir=tmp_path,
                    admin_networks=(ipaddress.ip_network("192.168.10.0/28"),))
    app = create_panel_app(narrow, env["store"], env["master"], b"k" * 32,
                           b"s" * 32)
    assert lan(app, "192.168.1.20").get("/login").status_code == 403
    assert lan(app, "192.168.10.5").get("/login").status_code == 200


# ----- panel: from anywhere, through the tunnel and Cloudflare Access -----

def _access(team="credesk", aud="aud-panel"):
    """An AccessVerifier with a made-up Cloudflare signing key, and a function
    that makes tokens with it."""
    import base64
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    from amail_admin.cf_access import AccessVerifier
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    fetched = []

    def fetch(url):
        fetched.append(url)
        return {"k1": key.public_key()}

    def token(signer=key, kid="k1", alg="RS256", **claims):
        def enc(d):
            return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
        body = {"aud": [aud], "iss": "https://credesk.cloudflareaccess.com",
                "email": "boss@cred-desk.com", "exp": time.time() + 600,
                "iat": time.time(), "nbf": time.time()}
        body.update(claims)
        signing = f"{enc({'alg': alg, 'kid': kid})}.{enc(body)}"
        sig = signer.sign(signing.encode(), padding.PKCS1v15(), hashes.SHA256())
        return signing + "." + base64.urlsafe_b64encode(sig).rstrip(b"=").decode()

    return AccessVerifier(team, [aud], fetch=fetch), token, fetched


def _tunnel_panel(env, access=None):
    import ipaddress
    cfg = Config(data_dir=env["cfg"].data_dir,
                 trusted_proxies=(ipaddress.ip_network("127.0.0.1/32"),),
                 proxy_header="CF-Connecting-IP")
    return create_panel_app(cfg, env["store"], env["master"], b"k" * 32,
                            b"s" * 32, RateLimiter(), access=access)


def _via_tunnel(app, visitor="203.0.113.5", token=None):
    c = lan(app, "127.0.0.1")
    c.environ_base["HTTP_CF_CONNECTING_IP"] = visitor
    c.environ_base["HTTP_CF_RAY"] = "8f00aa-DXB"
    if token:
        c.environ_base["HTTP_CF_ACCESS_JWT_ASSERTION"] = token
    return c


def test_tunnel_visitors_are_refused_without_cloudflare_access(env):
    """Before 1.3.0 a visitor through the tunnel looked like 127.0.0.1 and
    passed the office check. Without Access set up, they must be refused."""
    app = _tunnel_panel(env)
    assert _via_tunnel(app).get("/login").status_code == 403
    # Through the tunnel without a usable address: still a tunnel visitor.
    c = lan(app, "127.0.0.1")
    c.environ_base["HTTP_CF_RAY"] = "8f00aa-DXB"
    assert c.get("/login").status_code == 403
    # A browser on the server itself, and the office, still get in.
    assert lan(app, "127.0.0.1").get("/login").status_code == 200
    assert lan(app, "192.168.1.20").get("/login").status_code == 200


def test_tunnel_visitors_need_a_genuine_access_token(env):
    from cryptography.hazmat.primitives.asymmetric import rsa
    verifier, token, fetched = _access()
    app = _tunnel_panel(env, verifier)
    assert _via_tunnel(app, token=token()).get("/login").status_code == 200
    assert fetched == ["https://credesk.cloudflareaccess.com/cdn-cgi/access/certs"]
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for bad in (None, "garbage", "a.b.c", token(signer=other_key),
                token(aud=["another-app"]), token(aud="another-app"),
                token(iss="https://evil.cloudflareaccess.com"),
                token(exp=time.time() - 3600), token(nbf=time.time() + 3600),
                token(kid="unknown"), token(alg="HS256"), token(exp=None)):
        assert _via_tunnel(app, token=bad).get("/login").status_code == 403, bad
    # A token on a direct connection from the internet is no way in either.
    c = lan(app, "8.8.8.8")
    c.environ_base["HTTP_CF_ACCESS_JWT_ASSERTION"] = token()
    assert c.get("/login").status_code == 403


def test_tunnel_sign_in_works_and_logs_the_real_visitor(env):
    verifier, token, _ = _access()
    app = _tunnel_panel(env, verifier)
    c = _via_tunnel(app, "203.0.113.5", token())
    login(c, env)
    assert c.get("/").status_code == 200
    rows = [r for r in env["store"].audit_log(50) if r["action"] == "login"]
    assert "ip=203.0.113.5 via=boss@cred-desk.com" in rows[0]["detail"]


def test_tunnel_login_limit_counts_each_real_visitor(env):
    verifier, token, _ = _access()
    app = _tunnel_panel(env, verifier)
    tok = token()

    def attempt(visitor):
        c = _via_tunnel(app, visitor, tok)
        t = csrf_in(c.get("/login").get_data(as_text=True))
        return c.post("/login", data={"csrf": t, "username": "admin",
                                      "password": "wrong"}).status_code
    for _ in range(10):
        assert attempt("203.0.113.5") != 429
    assert attempt("203.0.113.5") == 429
    assert attempt("198.51.100.7") != 429      # another admin isn't locked out


def test_access_team_name_and_settings(monkeypatch, tmp_path):
    from amail_admin.cf_access import AccessVerifier, team_domain
    from amail_admin.config import from_env
    assert team_domain("credesk") == "credesk.cloudflareaccess.com"
    assert team_domain("https://CredDesk.cloudflareaccess.com/") == "creddesk.cloudflareaccess.com"
    assert not AccessVerifier("", ["x"]).configured
    assert not AccessVerifier("credesk", [" "]).configured
    assert AccessVerifier("credesk", ["x"]).verify("a.b.c") is None
    monkeypatch.setenv("AMAIL_ADMIN_DATA", str(tmp_path))
    monkeypatch.setenv("AMAIL_ACCESS_TEAM", "credesk")
    monkeypatch.setenv("AMAIL_ACCESS_AUD", "aaa, bbb")
    cfg = from_env()
    assert cfg.access_team == "credesk" and cfg.access_aud == ("aaa", "bbb")


def test_password_alone_is_not_enough(env):
    c = lan(env["panel_app"])
    tok = csrf_in(c.get("/login").get_data(as_text=True))
    c.post("/login", data={"csrf": tok, "username": "admin", "password": PW})
    assert c.get("/").status_code == 302                     # still out
    page = c.get("/login/code").get_data(as_text=True)
    r = c.post("/login/code", data={"csrf": csrf_in(page), "code": "000000"})
    assert c.get("/").status_code == 302


def test_two_step_setup_then_codes_work_once(env):
    c = lan(env["panel_app"])
    _, secret = login(c, env)
    stored = env["store"].get_admin("admin")["totp_secret"]
    assert secret not in stored                     # encrypted at rest
    assert open_totp(env["master"], "admin", stored) == secret
    c.post("/logout", data={"csrf": csrf_in(c.get("/settings").get_data(as_text=True))})
    # The code just used can't be used again (even within its 30 seconds).
    c2 = lan(env["panel_app"])
    tok = csrf_in(c2.get("/login").get_data(as_text=True))
    c2.post("/login", data={"csrf": tok, "username": "admin", "password": PW})
    page = c2.get("/login/code").get_data(as_text=True)
    assert 'class="key"' not in page                         # no secret shown again
    c2.post("/login/code", data={"csrf": csrf_in(page), "code": totp_now(secret)})
    assert c2.get("/").status_code == 302
    # The next code does.
    c3 = lan(env["panel_app"])
    login(c3, env, code_offset=1)


def test_wrong_passwords_dont_lock_out_the_admin_elsewhere(env):
    attacker = lan(env["panel_app"], "192.168.1.66")
    tok = csrf_in(attacker.get("/login").get_data(as_text=True))
    for _ in range(12):
        attacker.post("/login", data={"csrf": tok, "username": "admin",
                                      "password": "wrong"})
    r = attacker.post("/login", data={"csrf": tok, "username": "admin",
                                      "password": PW})
    assert r.status_code == 429                              # that computer: blocked
    login(lan(env["panel_app"], "192.168.1.20"), env)        # the admin: fine


def test_logout_ends_the_session_on_the_server(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    stolen = c.get_cookie("amail_admin").value
    c.post("/logout", data={"csrf": tok})
    thief = lan(env["panel_app"])
    thief.set_cookie("amail_admin", stolen)
    assert thief.get("/").status_code == 302


def test_password_change_ends_every_session(env):
    a, b = lan(env["panel_app"]), lan(env["panel_app"], "192.168.1.21")
    tok_a, secret = login(a, env)
    login(b, env, code_offset=1)
    a.post("/settings/password", data={"csrf": tok_a, "current": PW,
                                       "new": "a much longer new password"})
    assert a.get("/").status_code == 302 and b.get("/").status_code == 302


def test_idle_session_expires(env, monkeypatch):
    from amail_admin import panel
    c = lan(env["panel_app"])
    login(c, env)
    env["store"]._x("UPDATE sessions SET last_seen=?", (time.time() - 31 * 60,))
    assert c.get("/").status_code == 302


def test_post_without_csrf_is_rejected(env):
    c = lan(env["panel_app"])
    login(c, env)
    assert c.post("/mailboxes/add", data={"email": "a@b.com"}).status_code == 400


def test_security_headers_and_certificate_download(env):
    c = lan(env["panel_app"])
    r = c.get("/login")
    assert "script-src 'none'" in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY"
    cert = c.get("/certificate")
    assert cert.status_code == 200 and b"BEGIN CERTIFICATE" in cert.data


# ----- panel: devices and mailboxes -----

def test_approval_needs_the_code_shown_on_the_pc(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    _, device_id, _, pub = enroll(env["dev"])
    page = c.get(f"/devices/{device_id}").get_data(as_text=True)
    assert crypto.check_code(pub) not in page                # not given away
    c.post(f"/devices/{device_id}/approve", data={"csrf": tok, "check_code": "AAAA-AAAA"})
    assert env["store"].device(device_id)["status"] == "pending"
    c.post(f"/devices/{device_id}/approve",
           data={"csrf": tok, "check_code": crypto.check_code(pub).lower()})
    assert env["store"].device(device_id)["status"] == "approved"


def test_panel_flow_add_mailbox_sign_in_and_out(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    _, device_id, ptoken, pub = enroll(env["dev"])
    r = c.post("/mailboxes/add", data={
        "csrf": tok, "email": "Sales@Example.com", "display_name": "Sales",
        "imap_host": "mail.example.com", "imap_port": "993",
        "smtp_host": "mail.example.com", "smtp_port": "465",
        "password": "mailpw", "test": "1"})
    assert r.status_code == 302
    assert env["tested"][0][:2] == ("sales@example.com", "mailpw")
    mb = store.mailbox_by_email("sales@example.com")
    c.post(f"/devices/{device_id}/grant", data={"csrf": tok, "mailbox_id": mb["id"]})
    assert store.granted_mailboxes(device_id) == []          # not approved yet
    c.post(f"/devices/{device_id}/approve",
           data={"csrf": tok, "check_code": crypto.check_code(pub)})
    c.post(f"/devices/{device_id}/grant", data={"csrf": tok, "mailbox_id": mb["id"]})
    assert len(store.granted_mailboxes(device_id)) == 1
    for path in ("/", "/mailboxes", f"/mailboxes/{mb['id']}", "/settings",
                 "/audit", f"/devices/{device_id}"):
        assert "mailpw" not in c.get(path).get_data(as_text=True)
    c.post(f"/devices/{device_id}/ungrant", data={"csrf": tok, "mailbox_id": mb["id"]})
    assert checkin(env["dev"], ptoken).get_json()["managed"] == []


def _on_two_pcs(env, c, tok, reports):
    """One mailbox on two approved PCs, each checking in with its report."""
    mid = add_mailbox(env)
    v = env["store"].mailbox(mid)["version"]
    ids = []
    for name, (status, error) in zip(("PC-A", "PC-B"), reports):
        _, did, ptok, pub = enroll(env["dev"], name)
        c.post(f"/devices/{did}/approve",
               data={"csrf": tok, "check_code": crypto.check_code(pub)})
        c.post(f"/devices/{did}/grant", data={"csrf": tok, "mailbox_id": mid})
        checkin(env["dev"], ptok, [{"email": "sales@example.com", "managed": True,
                                    "kind": "password", "version": v,
                                    "status": status, "error": error}])
        ids.append((did, ptok))
    c.get("/settings")          # shows (and so clears) the "approved" notices
    return mid, ids


def test_refused_on_one_pc_is_not_called_a_wrong_password(env):
    """The same password signed in on PC-B: PC-A's failed sign-in can't be a
    wrong password, and every page must say the same thing."""
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    mid, _ = _on_two_pcs(env, c, tok, [("error", "Sign-in failed"),
                                       ("running", "")])
    for path in ("/mailboxes", f"/mailboxes/{mid}", "/"):
        html = c.get(path).get_data(as_text=True)
        assert "Sign-in refused on this PC" in html, path
        assert "Wrong password" not in html, path
        assert "works on PC-B" in html, path


def test_failing_everywhere_is_still_a_wrong_password(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    mid, _ = _on_two_pcs(env, c, tok, [("error", "Sign-in failed"),
                                       ("error", "Sign-in failed")])
    html = c.get(f"/mailboxes/{mid}").get_data(as_text=True)
    assert html.count("Wrong password") == 2
    assert "Sign-in refused" not in html


def test_try_again_sends_the_mailbox_to_its_pcs_again(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    mid, ids = _on_two_pcs(env, c, tok, [("error", "Sign-in failed"),
                                         ("running", "")])
    before = env["store"].mailbox(mid)["version"]
    r = c.post(f"/mailboxes/{mid}/resend", data={"csrf": tok})
    assert r.status_code == 302
    assert env["store"].mailbox(mid)["version"] == before + 1
    # Each PC gets it again at its next check-in (so AMail reconnects it).
    j = checkin(env["dev"], ids[0][1], [{"email": "sales@example.com",
                                         "managed": True, "kind": "password",
                                         "version": before, "status": "error",
                                         "error": "Sign-in failed"}]).get_json()
    assert [b["version"] for b in j["managed"] if b.get("secret")] == [before + 1]
    assert c.post(f"/mailboxes/{mid}/resend").status_code == 400     # CSRF


def test_pcs_page_links_each_mailbox_to_its_page(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    mid, (a, _) = _on_two_pcs(env, c, tok, [("running", ""), ("running", "")])
    assert f'href="/mailboxes/{mid}"' in c.get("/pcs").get_data(as_text=True)
    assert f'href="/mailboxes/{mid}"' in c.get(f"/devices/{a[0]}").get_data(as_text=True)


# ----- panel: search, filters, folding -----

def test_pcs_page_searches_filters_and_sorts(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    mid, (a, b) = _on_two_pcs(env, c, tok, [("error", "Sign-in failed"),
                                            ("error", "Sign-in failed")])
    env["store"].rename_device(a[0], "PC-A", "Reception desk")
    page = c.get("/pcs?q=reception").get_data(as_text=True)
    assert "PC-A" in page and "PC-B" not in page
    page = c.get("/pcs?q=sales@").get_data(as_text=True)    # by a mailbox on it
    assert "PC-A" in page and "PC-B" in page and 'class="st bad hit"' in page
    assert "No PC matches" in c.get("/pcs?q=nothing-like-this").get_data(as_text=True)
    page = c.get("/pcs?show=problem").get_data(as_text=True)
    assert "PC-A" in page and "With a problem <b>2</b>" in page
    assert "PC-A" not in c.get("/pcs?show=pending").get_data(as_text=True)
    for sort in ("seen", "mailboxes", "problems", "bogus"):
        assert c.get(f"/pcs?sort={sort}").status_code == 200
    # The sidebar counts the same PCs.
    assert 'class="count bad"' in c.get("/").get_data(as_text=True)


def test_many_mailboxes_on_a_pc_fold_behind_a_count(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    _, did, _, pub = enroll(env["dev"])
    c.post(f"/devices/{did}/approve", data={"csrf": tok, "check_code": crypto.check_code(pub)})
    for i in range(5):
        c.post(f"/devices/{did}/grant", data={"csrf": tok, "mailbox_id": add_mailbox(
            env, f"box{i}@example.com")})
    page = c.get("/pcs").get_data(as_text=True)
    assert '<details class="fold">' in page and "5 mailboxes" in page
    page = c.get(f"/devices/{did}?mq=box3").get_data(as_text=True)
    assert "box3@example.com" in page and "box1@example.com" not in page.split("Add mailboxes")[0]


def test_search_box_finds_pcs_and_mailboxes(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    mid, (a, b) = _on_two_pcs(env, c, tok, [("running", ""), ("running", "")])
    page = c.get("/search?q=sales").get_data(as_text=True)
    assert "PC-A" in page and "PC-B" in page and f"/mailboxes/{mid}" in page
    # One hit opens it straight away.
    r = c.get("/search?q=PC-A")
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/devices/{a[0]}")
    assert c.get("/search?q=").status_code == 302
    assert "No PC." in c.get("/search?q=zzz").get_data(as_text=True)


def test_users_page_groups_by_pc_and_searches(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    mid, (a, b) = _on_two_pcs(env, c, tok, [("running", ""), ("running", "")])
    now = time.time()
    env["store"].add_events(a[0], [(now - 60, "sales@example.com", "opened",
                                    json.dumps({"subject": "Invoice 42"}))])
    env["store"].add_events(b[0], [(now - 30, "sales@example.com", "sent",
                                    json.dumps({"subject": "Lunch"}))])
    page = c.get("/users").get_data(as_text=True)
    assert page.count('<details class="group"') == 2
    page = c.get("/users?q=invoice").get_data(as_text=True)
    assert "Invoice 42" in page and "Lunch" not in page
    page = c.get("/users?view=list").get_data(as_text=True)
    assert "<details class=\"group\"" not in page and "Lunch" in page


def test_activity_page_searches_and_filters_by_who(env):
    c = lan(env["panel_app"])
    login(c, env)
    env["store"].audit("admin:admin", "mailbox_added", "hr@example.com")
    env["store"].audit("panel", "login_failed", "user=root ip=1.2.3.4")
    page = c.get("/audit?q=hr@").get_data(as_text=True)
    assert "hr@example.com" in page and "user=root" not in page
    page = c.get("/audit?who=panel").get_data(as_text=True)
    assert "user=root" in page and "hr@example.com" not in page


def test_auto_refresh_switch(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    assert 'http-equiv="refresh"' not in c.get("/").get_data(as_text=True)
    r = c.post("/live", data={"csrf": tok, "back": "/pcs?show=online"})
    assert r.headers["Location"].endswith("/pcs?show=online")
    assert 'http-equiv="refresh"' in c.get("/pcs").get_data(as_text=True)
    # Never on pages with forms you type into.
    assert 'http-equiv="refresh"' not in c.get("/mailboxes").get_data(as_text=True)
    # Only back to a page of the panel.
    r = c.post("/live", data={"csrf": tok, "back": "//evil.example.com/"})
    assert r.headers["Location"].endswith("/")
    assert "evil" not in r.headers["Location"]


def test_saved_password_is_never_tested_against_a_new_server(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    mid = add_mailbox(env)
    form = {"csrf": tok, "email": "sales@example.com", "display_name": "Sales",
            "imap_host": "attacker.example.net", "imap_port": "993",
            "smtp_host": "mail.example.com", "smtp_port": "465", "test": "1"}
    c.post(f"/mailboxes/{mid}/edit", data=form)
    assert env["tested"] == []                                # never sent
    assert env["store"].mailbox(mid)["imap_host"] == "mail.example.com"
    c.post(f"/mailboxes/{mid}/edit", data={**form, "password": "typed-again"})
    assert env["tested"][0][1] == "typed-again"


def test_connection_test_refuses_this_machine():
    from amail_admin.panel import test_mailbox
    err = test_mailbox("a@b.com", "pw", "localhost", 993, "localhost", 465)
    assert err and "won't connect" in err


def test_connection_test_connects_to_the_address_it_checked(monkeypatch):
    """A DNS name that answers a public address to the check and 127.0.0.1
    a moment later must not get the test to connect locally: the address
    that passed the check is the one connected to."""
    import socket
    from amail_admin import panel
    answers = iter([("93.184.216.34",), ("127.0.0.1",), ("127.0.0.1",)])

    def getaddrinfo(host, port, *a, **k):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers)[0], 0))]
    connected = []

    def create_connection(address, *a, **k):
        connected.append(address)
        raise OSError("not really connecting")
    monkeypatch.setattr(panel.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(panel.socket, "create_connection", create_connection)
    err = panel.test_mailbox("a@b.com", "pw", "rebind.test", 993, "rebind.test", 465)
    assert err.startswith("IMAP:")
    assert connected == [("93.184.216.34", 993)]


def test_login_limit_counts_an_ipv6_lan_by_its_64(env):
    from amail_admin.panel import limit_key
    assert limit_key("2001:db8:1:2:aaaa:bbbb:cccc:1") == "2001:db8:1:2::/64"
    assert limit_key("192.168.1.20") == "192.168.1.20"
    assert limit_key("garbage") == "garbage"
    # Ten wrong passwords from ten "different" addresses in one /64 use up
    # that /64's allowance.
    for i in range(10):
        c = lan(env["panel_app"], f"fd00:0:0:1::{i}")
        tok = csrf_in(c.get("/login").get_data(as_text=True))
        r = c.post("/login", data={"csrf": tok, "username": "admin", "password": "wrong"})
        assert r.status_code != 429
    c = lan(env["panel_app"], "fd00:0:0:1::ffff")
    tok = csrf_in(c.get("/login").get_data(as_text=True))
    r = c.post("/login", data={"csrf": tok, "username": "admin", "password": "wrong"})
    assert r.status_code == 429
    # Another /64 is unaffected.
    c = lan(env["panel_app"], "fd00:0:0:9::1")
    tok = csrf_in(c.get("/login").get_data(as_text=True))
    r = c.post("/login", data={"csrf": tok, "username": "admin", "password": "wrong"})
    assert r.status_code != 429


def test_bad_ids_are_a_400_not_a_500(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    _, device_id, _, pub = enroll(env["dev"])
    c.post(f"/devices/{device_id}/approve", data={"csrf": tok, "check_code": crypto.check_code(pub)})
    r = c.post(f"/devices/{device_id}/ungrant", data={"csrf": tok, "mailbox_id": "abc"})
    assert r.status_code == 400
    assert c.get("/mailboxes?page=abc").status_code == 400
    r = c.post("/mailboxes/oauth/start", data={"csrf": tok, "provider": "google",
                                               "email": "a@b.com", "mailbox_id": "x"})
    assert r.status_code == 400


def test_a_pc_can_only_record_activity_for_mailboxes_it_holds(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    sales = add_mailbox(env, "sales@example.com")
    add_mailbox(env, "accounts@example.com")
    _, device_id, ptoken, pub = enroll(env["dev"], "Reception PC")
    c.post(f"/devices/{device_id}/approve", data={"csrf": tok, "check_code": crypto.check_code(pub)})
    c.post(f"/devices/{device_id}/grant", data={"csrf": tok, "mailbox_id": sales})

    def ev(email, subject):
        return {"t": time.time(), "email": email, "kind": "opened",
                "detail": {"subject": subject}}
    _checkin(env, ptoken, events=[ev("sales@example.com", "mine"),
                                  ev("accounts@example.com", "forged")])
    assert [e["email"] for e in store.events()] == ["sales@example.com"]
    # Signed out: what was queued just before still lands, for a while.
    c.post(f"/devices/{device_id}/ungrant", data={"csrf": tok, "mailbox_id": sales})
    _checkin(env, ptoken, events=[ev("sales@example.com", "last one")])
    assert len(store.events()) == 2
    store._x("UPDATE revocations SET at = at - 2 * 86400")
    _checkin(env, ptoken, events=[ev("sales@example.com", "too late")])
    assert len(store.events()) == 2


def test_console_password_reset_ends_sessions_whatever_the_case(env, monkeypatch):
    import types
    from amail_admin import __main__ as console
    c = lan(env["panel_app"])
    login(c, env)
    assert c.get("/").status_code == 200
    monkeypatch.setattr(console, "App", lambda: types.SimpleNamespace(store=env["store"]))
    monkeypatch.setattr(console.getpass, "getpass", lambda *_: "a brand new password")
    assert console.cmd_create_admin(types.SimpleNamespace(username="ADMIN", reset_2fa=False)) == 0
    r = c.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_alerts_show_on_suspicious_activity(env):
    c = lan(env["panel_app"])
    login(c, env)
    for _ in range(6):
        env["store"].audit("device", "enroll_refused", "ip=x")
    assert "tried to join with a wrong code" in c.get("/").get_data(as_text=True)


def test_settings_show_a_setup_code(env):
    c = lan(env["panel_app"])
    login(c, env)
    html = c.get("/settings").get_data(as_text=True)
    payload = json.loads(crypto.b64d(
        re.search(r"AMAIL1\.([A-Za-z0-9_-]+)", html).group(1)))
    assert payload["u"] == "https://mail-admin.local:8443"
    assert payload["f"] == crypto.certificate_fingerprint(env["cfg"].cert_path)
    assert payload["s"] == crypto.b64e(crypto.signing_public(env["sign"]))


def test_device_delete_requires_block_first(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    _, device_id, _, pub = enroll(env["dev"])
    c.post(f"/devices/{device_id}/approve",
           data={"csrf": tok, "check_code": crypto.check_code(pub)})
    c.post(f"/devices/{device_id}/delete", data={"csrf": tok})
    assert env["store"].device(device_id) is not None
    c.post(f"/devices/{device_id}/block", data={"csrf": tok})
    c.post(f"/devices/{device_id}/delete", data={"csrf": tok})
    assert env["store"].device(device_id) is None


# ----- Google / Microsoft sign-in -----

def test_sign_in_link_and_pasted_address_checks():
    from amail_admin import oauth
    p = oauth.start("google", "a@gmail.com", oauth.DEFAULT_CLIENTS["google"])
    assert "code_challenge_method=S256" in p["url"] and "login_hint=a%40gmail.com" in p["url"]
    good = f"{p['redirect']}?state={p['state']}&code=4/abc&scope=x"
    assert oauth.code_from_pasted(p, good) == "4/abc"
    for bad in (f"{p['redirect']}?state=WRONG&code=x",              # other sign-in
                f"http://127.0.0.1:1/?state={p['state']}&code=x",    # other port
                f"{p['redirect']}?state={p['state']}&error=access_denied",
                f"{p['redirect']}?state={p['state']}"):
        with pytest.raises(oauth.OAuthError):
            oauth.code_from_pasted(p, bad)
    ms = oauth.start("microsoft", "a@outlook.com", oauth.DEFAULT_CLIENTS["microsoft"])
    assert ms["redirect"].startswith("http://localhost:") and "offline_access" in ms["url"]


class _FakeOAuth:
    """The panel's sign-in steps without Google: records what happened."""
    from amail_admin.oauth import OAuthError, PROVIDERS
    def __init__(self):
        self.revoked, self.n = [], 0
    def start(self, provider, email, client):
        from amail_admin import oauth
        return oauth.start(provider, email, client)
    def code_from_pasted(self, pending, pasted):
        from amail_admin import oauth
        return oauth.code_from_pasted(pending, pasted)
    def exchange(self, pending, code, client):
        self.n += 1
        return {"refresh_token": f"rt-{self.n}", "access_token": "at"}
    def check_mailbox(self, provider, email, token):
        pass
    def revoke(self, provider, rt):
        self.revoked.append(rt)


def _oauth_panel(env):
    fake = _FakeOAuth()
    app = create_panel_app(env["cfg"], env["store"], env["master"], b"k" * 32,
                           crypto.signing_public(env["sign"]), RateLimiter(),
                           oauth_api=fake)
    return app, fake


def _sign_in(c, tok, **form):
    c.post("/mailboxes/oauth/start", data={"csrf": tok, **form})
    page = c.get("/mailboxes/oauth").get_data(as_text=True)
    url = re.search(r'href="([^"]+accounts\.google[^"]+)"', page).group(1).replace("&amp;", "&")
    from urllib.parse import parse_qs, urlparse
    q = parse_qs(urlparse(url).query)
    landed = f"{q['redirect_uri'][0]}?state={q['state'][0]}&code=4/xyz"
    return c.post("/mailboxes/oauth/finish", data={"csrf": tok, "pasted": landed})


def test_google_mailbox_added_without_a_password(env):
    app, fake = _oauth_panel(env)
    c = lan(app)
    tok, _ = login(c, env)
    r = _sign_in(c, tok, provider="google", email="Team@Gmail.com", display_name="Team")
    assert r.status_code == 302
    m = env["store"].mailbox_by_email("team@gmail.com")
    assert m["auth"] == "google" and m["imap_host"] == "imap.gmail.com"
    assert crypto.decrypt_stored(env["master"], m["password_enc"],
                                 f"mailbox:{m['id']}") == "rt-1"
    # Renewing replaces it everywhere and cancels the old one at Google.
    _sign_in(c, tok, provider="google", mailbox_id=str(m["id"]))
    m2 = env["store"].mailbox(m["id"])
    assert m2["version"] > m["version"] and fake.revoked == ["rt-1"]


def test_pcs_get_the_sign_in_sealed_with_its_app_registration(env):
    app, _ = _oauth_panel(env)
    c = lan(app)
    tok, _ = login(c, env)
    _sign_in(c, tok, provider="google", email="team@gmail.com")
    store = env["store"]
    key, device_id, ptoken, _ = enroll(env["dev"])
    store.set_device_status(device_id, "approved")
    store.grant(device_id, store.mailbox_by_email("team@gmail.com")["id"])
    item = checkin(env["dev"], ptoken).get_json()["managed"][0]
    from amail_admin import oauth
    assert item["auth"] == "google"
    assert item["oauth_client"]["id"] == oauth.DEFAULT_CLIENTS["google"]["id"]
    servers = crypto.server_tag("imap.gmail.com", 993, "smtp.gmail.com", 465)
    assert crypto.open_sealed(key, device_id, "team@gmail.com", item["version"],
                              item["secret"], servers) == "rt-1"


def test_signin_mailbox_cant_be_edited_like_a_password_one(env):
    app, _ = _oauth_panel(env)
    c = lan(app)
    tok, _ = login(c, env)
    _sign_in(c, tok, provider="google", email="team@gmail.com")
    mid = env["store"].mailbox_by_email("team@gmail.com")["id"]
    r = c.post(f"/mailboxes/{mid}/edit", data={
        "csrf": tok, "email": "team@gmail.com", "imap_host": "evil.net",
        "imap_port": "993", "smtp_host": "evil.net", "smtp_port": "465",
        "password": "x"})
    assert r.status_code == 400
    assert env["store"].mailbox(mid)["imap_host"] == "imap.gmail.com"


# ----- the panel for a non-technical admin -----

def test_home_page_guides_setup_and_shows_what_needs_doing(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    html = c.get("/").get_data(as_text=True)
    assert "Set up in three steps" in html           # no mailbox, no PC yet
    _, device_id, ptoken, pub = enroll(env["dev"], "Front desk")
    html = c.get("/").get_data(as_text=True)
    assert "Needs you" in html and "Front desk</b> wants to join" in html
    assert f'action="/devices/{device_id}/approve"' in html   # approve inline
    c.post(f"/devices/{device_id}/approve",
           data={"csrf": tok, "check_code": crypto.check_code(pub)})
    add_mailbox(env)
    html = c.get("/").get_data(as_text=True)
    assert "Set up in three steps" not in html and "Needs you" not in html


def test_pc_note_is_saved_and_shown(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    _, device_id, _, _ = enroll(env["dev"])
    r = c.post(f"/devices/{device_id}/edit",
               data={"csrf": tok, "name": "Reception", "note": "Next to the door"})
    assert r.status_code == 302
    dev = env["store"].device(device_id)
    assert (dev["name"], dev["note"]) == ("Reception", "Next to the door")
    assert "Next to the door" in c.get("/").get_data(as_text=True)
    assert "Next to the door" in c.get(f"/devices/{device_id}").get_data(as_text=True)
    c.post(f"/devices/{device_id}/edit", data={"csrf": tok, "name": "", "note": "x"})
    assert env["store"].device(device_id)["name"] == "Reception"   # unchanged


def test_admins_can_be_added_and_removed_from_the_panel(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    # Needs the current admin's own password.
    c.post("/admins/add", data={"csrf": tok, "username": "sara",
                                "password": "a-long-enough-password", "confirm": "wrong"})
    assert store.get_admin("sara") is None
    c.post("/admins/add", data={"csrf": tok, "username": "sa ra",
                                "password": "a-long-enough-password", "confirm": PW})
    assert store.get_admin("sa ra") is None                        # bad username
    c.post("/admins/add", data={"csrf": tok, "username": "sara",
                                "password": "short", "confirm": PW})
    assert store.get_admin("sara") is None
    c.post("/admins/add", data={"csrf": tok, "username": "sara",
                                "password": "a-long-enough-password", "confirm": PW})
    assert store.get_admin("sara") is not None
    html = c.get("/admins").get_data(as_text=True)
    assert "sara" in html and "(you)" in html
    # Can't remove yourself; can remove another, with your password.
    c.post("/admins/remove", data={"csrf": tok, "username": "admin", "confirm": PW})
    assert store.get_admin("admin") is not None
    c.post("/admins/remove", data={"csrf": tok, "username": "sara", "confirm": "wrong"})
    assert store.get_admin("sara") is not None
    c.post("/admins/remove", data={"csrf": tok, "username": "sara", "confirm": PW})
    assert store.get_admin("sara") is None
    actions = [r["action"] for r in store.audit_log()]
    assert "admin_added" in actions and "admin_removed" in actions


def test_two_step_reset_makes_the_admin_set_it_up_again(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    store.set_admin("sara", crypto.hash_password("a-long-enough-password"))
    store.set_totp("sara", crypto.new_totp_secret(), 5)
    c.post("/admins/reset-two-step", data={"csrf": tok, "username": "sara",
                                           "confirm": PW})
    assert store.get_admin("sara")["totp_secret"] == ""
    # Resetting your own ends your session too.
    r = c.post("/admins/reset-two-step", data={"csrf": tok, "username": "admin",
                                               "confirm": PW})
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert c.get("/").status_code == 302


def test_activity_page_speaks_plainly(env):
    c = lan(env["panel_app"])
    login(c, env)
    env["store"].audit("device", "enroll_refused", "ip=10.0.0.9")
    html = c.get("/audit").get_data(as_text=True)
    assert "A PC tried to join with a wrong join code" in html
    assert "enroll_refused" not in html
    assert "Signed in" in html                        # the login just made


# ----- taking over accounts the user added themselves -----

def _checkin(env, token, accounts=(), **extra):
    return env["dev"].post("/api/v1/checkin",
                           json={"app_version": "2.0.14", "accounts": list(accounts),
                                 **extra},
                           headers={"Authorization": f"Bearer {token}"})


def test_admin_takes_over_an_account_and_the_pc_hands_it_over(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    _, device_id, ptoken, pub = enroll(env["dev"], "Reception PC")
    c.post(f"/devices/{device_id}/approve",
           data={"csrf": tok, "check_code": crypto.check_code(pub)})
    _checkin(env, ptoken, [{"email": "me@example.com", "managed": False, "kind": "password"},
                           {"email": "me@gmail.com", "managed": False, "kind": "google"}])
    page = c.get(f"/devices/{device_id}").get_data(as_text=True)
    assert "me@example.com" in page and "Take over" in page
    assert "Google sign-in" in page                    # the Gmail one can't be
    # Nothing is asked of the PC until the admin clicks.
    assert _checkin(env, ptoken).get_json()["collect"] == []
    # A hand-over nobody asked for is ignored.
    _checkin(env, ptoken, [{"email": "me@example.com", "managed": False}],
             handover=[{"email": "me@example.com", "password": "x",
                                     "imap_host": "h", "imap_port": 993,
                                     "smtp_host": "h", "smtp_port": 465}])
    assert store.mailbox_by_email("me@example.com") is None

    c.post(f"/devices/{device_id}/takeover", data={"csrf": tok, "email": "me@gmail.com"})
    assert store.takeovers_for(device_id) == []       # Google: refused
    c.post(f"/devices/{device_id}/takeover", data={"csrf": tok, "email": "me@example.com"})
    r = _checkin(env, ptoken, [{"email": "me@example.com", "managed": False}])
    assert r.get_json()["collect"] == ["me@example.com"]
    page = c.get(f"/devices/{device_id}").get_data(as_text=True)
    assert "Waiting for the user" in page

    r = _checkin(env, ptoken, [{"email": "me@example.com", "managed": False}],
                 handover=[{"email": "me@example.com", "password": "s3cret",
                            "display_name": "Me", "imap_host": "mail.example.com",
                            "imap_port": 993, "smtp_host": "mail.example.com",
                            "smtp_port": 465}]).get_json()
    mb = store.mailbox_by_email("me@example.com")
    assert mb is not None and mb["auth"] == "password" and mb["display_name"] == "Me"
    assert crypto.decrypt_stored(env["master"], mb["password_enc"],
                                 f"mailbox:{mb['id']}") == "s3cret"
    assert r["collect"] == []
    assert [m["email"] for m in r["managed"]] == ["me@example.com"]
    assert "secret" in r["managed"][0]                # sealed for this PC, same answer
    assert store.takeovers_for(device_id)[0]["status"] == "done"
    for path in ("/", f"/devices/{device_id}", "/mailboxes", "/audit"):
        assert "s3cret" not in c.get(path).get_data(as_text=True)


def test_declined_and_existing_mailbox_hand_overs(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    _, d1, t1, pub1 = enroll(env["dev"], "PC one")
    c.post(f"/devices/{d1}/approve", data={"csrf": tok, "check_code": crypto.check_code(pub1)})
    _checkin(env, t1, [{"email": "shared@example.com", "managed": False}])
    c.post(f"/devices/{d1}/takeover", data={"csrf": tok, "email": "shared@example.com"})
    _checkin(env, t1, [{"email": "shared@example.com", "managed": False}],
             declined=[{"email": "shared@example.com", "reason": "the user said no"}])
    assert store.takeovers_for(d1)[0]["status"] == "declined"
    assert "declined to hand over shared@example.com" in c.get("/").get_data(as_text=True)
    c.post(f"/devices/{d1}/takeover/ignore", data={"csrf": tok, "email": "shared@example.com"})
    assert store.takeovers_for(d1)[0]["status"] == "ignored"
    assert "declined to hand over" not in c.get("/").get_data(as_text=True)

    # The mailbox already exists (added by the admin): a hand-over from a
    # second PC just signs that PC in; the admin's password is kept.
    mid = add_mailbox(env, "shared@example.com", "admins-pw")
    _, d2, t2, pub2 = enroll(env["dev"], "PC two")
    c.post(f"/devices/{d2}/approve", data={"csrf": tok, "check_code": crypto.check_code(pub2)})
    _checkin(env, t2, [{"email": "shared@example.com", "managed": False}])
    c.post(f"/devices/{d2}/takeover", data={"csrf": tok, "email": "shared@example.com"})
    r = _checkin(env, t2, [{"email": "shared@example.com", "managed": False}],
                 handover=[{"email": "shared@example.com", "password": "pcs-pw",
                                     "imap_host": "h", "imap_port": 993,
                                     "smtp_host": "h", "smtp_port": 465}]).get_json()
    assert [m["email"] for m in r["managed"]] == ["shared@example.com"]
    mb = store.mailbox(mid)
    assert crypto.decrypt_stored(env["master"], mb["password_enc"], f"mailbox:{mid}") == "admins-pw"
    assert mb["imap_host"] == "mail.example.com"


def test_take_over_with_the_password_in_mailboxes_needs_nothing_from_the_pc(env):
    # The accounts were added on the PC without a password: the PC has
    # nothing to hand over, so it is signed in with the panel's.
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    _, d1, t1, pub1 = enroll(env["dev"], "PC one")
    c.post(f"/devices/{d1}/approve", data={"csrf": tok, "check_code": crypto.check_code(pub1)})
    _, d2, t2, pub2 = enroll(env["dev"], "PC two")
    c.post(f"/devices/{d2}/approve", data={"csrf": tok, "check_code": crypto.check_code(pub2)})
    _checkin(env, t1, [{"email": "a@example.com", "managed": False, "kind": "password"},
                       {"email": "b@example.com", "managed": False, "kind": "password"},
                       {"email": "keep@example.com", "managed": False, "kind": "password"}])
    _checkin(env, t2, [{"email": "c@example.com", "managed": False, "kind": "password"},
                       {"email": "g@gmail.com", "managed": False, "kind": "google"}])
    c.post(f"/devices/{d1}/takeover/ignore", data={"csrf": tok, "email": "keep@example.com"})
    for e in ("a@example.com", "b@example.com"):
        add_mailbox(env, e)
    page = c.get("/").get_data(as_text=True)
    assert "Take over all 3 on every PC" in page        # a, b ready; c needs a password
    assert "c@example.com" in page and "keep@example.com" not in page.split("Take over the accounts")[1].split("</div>")[0]

    c.post("/takeover-all", data={"csrf": tok})
    r1 = _checkin(env, t1, [{"email": "a@example.com", "managed": False},
                            {"email": "b@example.com", "managed": False},
                            {"email": "keep@example.com", "managed": False}]).get_json()
    assert sorted(m["email"] for m in r1["managed"]) == ["a@example.com", "b@example.com"]
    assert all("secret" in m for m in r1["managed"])
    assert r1["collect"] == []                           # nothing asked of the PC
    st = {t["email"]: t["status"] for t in store.takeovers_for(d1)}
    assert st == {"a@example.com": "assigned", "b@example.com": "assigned",
                  "keep@example.com": "ignored"}
    r2 = _checkin(env, t2, [{"email": "c@example.com", "managed": False},
                            {"email": "g@gmail.com", "managed": False, "kind": "google"}]).get_json()
    assert r2["managed"] == [] and r2["collect"] == ["c@example.com"]

    # The PC had no password for c: add it to Mailboxes, take over again.
    _checkin(env, t2, [{"email": "c@example.com", "managed": False}],
             declined=[{"email": "c@example.com", "reason": "no saved password on the PC"}])
    add_mailbox(env, "c@example.com")
    c.post(f"/devices/{d2}/takeover", data={"csrf": tok, "email": "c@example.com"})
    r2 = _checkin(env, t2, [{"email": "c@example.com", "managed": False}]).get_json()
    assert [m["email"] for m in r2["managed"]] == ["c@example.com"]
    assert "Signing in with the password in Mailboxes" in \
        c.get(f"/devices/{d2}").get_data(as_text=True)


# ----- what users do with company mailboxes -----

def test_user_activity_is_kept_shown_and_filtered(env, monkeypatch):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    sales = add_mailbox(env, "sales@example.com")
    _, device_id, ptoken, pub = enroll(env["dev"], "Reception PC")
    events = [
        {"t": time.time() - 60, "email": "sales@example.com", "kind": "opened",
         "detail": {"subject": "Invoice 4411", "who": "acme@example.net",
                    "body": "never stored", "x" * 50: "junk"}},
        {"t": time.time() - 30, "email": "sales@example.com", "kind": "attachment_saved",
         "detail": {"subject": "Invoice 4411", "name": "invoice.pdf"}},
        {"t": time.time() - 20, "email": "personal@gmail.com", "kind": "opened",
         "detail": {"subject": "secret"}},                   # not a company mailbox
        {"t": time.time() - 10, "email": "", "kind": "app_start"},
        {"t": time.time() - 5, "email": "", "kind": "opened"},   # PC-level needs app_*
        {"t": "garbage", "email": "sales@example.com", "kind": "sent",
         "detail": {"subject": "Re: quote", "who": "bob@example.net"}},
    ]
    # Not approved yet: nothing is kept.
    _checkin(env, ptoken, events=events)
    assert store.events() == []
    c.post(f"/devices/{device_id}/approve",
           data={"csrf": tok, "check_code": crypto.check_code(pub)})
    c.post(f"/devices/{device_id}/grant", data={"csrf": tok, "mailbox_id": sales})
    _checkin(env, ptoken, events=events)
    kept = store.events()
    assert [e["kind"] for e in kept] == ["sent", "app_start", "attachment_saved", "opened"]
    assert all("secret" not in e["detail"] and "never stored" not in e["detail"]
               for e in kept)

    html = c.get("/users").get_data(as_text=True)
    assert "Opened \u201cInvoice 4411\u201d from acme@example.net" in html
    assert "Saved attachment invoice.pdf" in html
    assert "Sent \u201cRe: quote\u201d to bob@example.net" in html and "Started AMail" in html
    assert "secret" not in html
    html = c.get("/users?mailbox=sales@example.com").get_data(as_text=True)
    assert "Started AMail" not in html and "Invoice 4411" in html
    html = c.get(f"/users?pc={device_id}&day=2001-01-01").get_data(as_text=True)
    assert "Nothing recorded" in html
    assert "Invoice 4411" in c.get(f"/devices/{device_id}").get_data(as_text=True)

    store.prune_events(time.time() + 1)
    assert store.events() == []


# ----- hundreds of mailboxes -----

def test_import_list_parsing():
    from amail_admin.panel import parse_import
    entries, bad = parse_import(
        "sales@example.com:Str0ng:with:colons\n"
        "accounts@example.com, Pa ss, Accounts team, Ltd\n"
        "# a comment\n\n"
        "notanemail:pw\n"
        "nopassword@example.com\n"
        "UPPER@Example.com:x")
    assert entries == [
        {"email": "sales@example.com", "password": "Str0ng:with:colons", "display_name": ""},
        {"email": "accounts@example.com", "password": "Pa ss", "display_name": "Accounts team, Ltd"},
        {"email": "upper@example.com", "password": "x", "display_name": ""}]
    assert bad == ["notanemail:pw", "nopassword@example.com"]


def test_bulk_import_and_many_at_once_on_a_pc(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    lines = "\n".join(f"user{i}@example.com:pw{i}" for i in range(30))
    host = {"imap_host": "imap.zoho.com", "imap_port": "993",
            "smtp_host": "smtp.zoho.com", "smtp_port": "465"}
    # The first mailbox is checked against the host when asked; a failure
    # imports nothing.
    env["tested"].clear()
    env["panel_app"].view_functions  # noqa: B018 (keep flake quiet)
    r = c.post("/mailboxes/import", data={"csrf": tok, "lines": lines, "test": "1", **host})
    assert r.status_code == 302 and store.mailbox_count() == 30
    assert env["tested"] == [("user0@example.com", "pw0", "imap.zoho.com", 993,
                              "smtp.zoho.com", 465)]
    mb = store.mailbox_by_email("user7@example.com")
    assert crypto.decrypt_stored(env["master"], mb["password_enc"], f"mailbox:{mb['id']}") == "pw7"
    # Importing again adds nothing and says so; the server settings are remembered.
    c.post("/mailboxes/import", data={"csrf": tok, "lines": lines + "\nbad line", **host})
    assert store.mailbox_count() == 30
    page = c.get("/mailboxes").get_data(as_text=True)
    assert "30 company mailboxes, 30 on no PC" in page and 'value="imap.zoho.com"' in page
    assert "1 line(s) could not be read" in page
    # Search and the "on no PC" filter.
    page = c.get("/mailboxes?q=user2").get_data(as_text=True)
    assert "user2@example.com" in page and "user1@example.com" not in page

    # The overview switches from the grid to a PC list past 12 mailboxes,
    # and "find a mailbox" says where one is.
    _, device_id, ptoken, pub = enroll(env["dev"], "Desk 1")
    c.post(f"/devices/{device_id}/approve", data={"csrf": tok, "check_code": crypto.check_code(pub)})
    page = c.get("/").get_data(as_text=True)
    assert "grid-tbl" not in page and "30 mailboxes in all" in page

    # Tick many at once on the PC's page.
    ids = [store.mailbox_by_email(f"user{i}@example.com")["id"] for i in range(25)]
    from werkzeug.datastructures import MultiDict
    r = c.post(f"/devices/{device_id}/grant",
               data=MultiDict([("csrf", tok)] + [("mailbox_id", str(i)) for i in ids]))
    assert r.status_code == 302 and len(store.granted_mailboxes(device_id)) == 25
    page = c.get(f"/devices/{device_id}?q=user2").get_data(as_text=True)
    assert "user25@example.com" in page
    assert 'type="checkbox" name="mailbox_id" value="%d"' % ids[0] not in page   # already on it
    page = c.get("/?q=user7").get_data(as_text=True)
    assert "user7@example.com" in page and "Desk 1" in page
    assert "Only on no PC" in c.get("/mailboxes?only=none").get_data(as_text=True)
    assert "user7@example.com" not in c.get("/mailboxes?only=none").get_data(as_text=True)

    # Copy everything to a second PC, then sign it out of all.
    _, d2, t2, pub2 = enroll(env["dev"], "Desk 2")
    c.post(f"/devices/{d2}/approve", data={"csrf": tok, "check_code": crypto.check_code(pub2)})
    c.post(f"/devices/{d2}/copy", data={"csrf": tok, "source": device_id})
    assert len(store.granted_mailboxes(d2)) == 25
    assert len(checkin(env["dev"], t2).get_json()["managed"]) == 25
    c.post(f"/devices/{d2}/ungrant-all", data={"csrf": tok})
    assert store.granted_mailboxes(d2) == []
    for path in ("/", "/mailboxes", f"/devices/{device_id}", "/audit"):
        assert "pw7" not in c.get(path).get_data(as_text=True)


def test_token_rotation_recovers_when_the_pc_never_took_the_new_token(env, monkeypatch):
    """A PC that keeps using its old token (the answer with the new one was
    lost, or it couldn't be stored) gets another one, instead of the old one
    staying valid for ever."""
    from amail_admin import device_api
    store, dev = env["store"], env["dev"]
    _, device_id, old, _ = enroll(dev)
    store._x("UPDATE devices SET token_issued_at=? WHERE id=?",
             (time.time() - 31 * 86400, device_id))
    first = checkin(dev, old).get_json()["new_token"]
    # Right away: the PC is given time to store it.
    assert "new_token" not in checkin(dev, old).get_json()
    # Still on the old token ten minutes later: a fresh one is issued.
    real = time.time
    monkeypatch.setattr(device_api.time, "time",
                        lambda: real() + device_api.TOKEN_RETRY_AFTER + 1)
    second = checkin(dev, old).get_json()["new_token"]
    assert second != first
    assert checkin(dev, first).status_code == 401           # the unused one is gone
    assert checkin(dev, old).status_code == 200             # the old still works...
    assert checkin(dev, second).status_code == 200
    assert checkin(dev, old).status_code == 401             # ...until the new is used


def test_rate_limiter_forgets_quiet_clients():
    from amail_admin import ratelimit
    now = [0.0]
    lim = RateLimiter(clock=lambda: now[0])
    for i in range(10_000):
        assert lim.allow(f"badtoken:10.0.{i // 256}.{i % 256}", limit=30, per_seconds=600)
    assert len(lim) == 10_000
    now[0] += 601 + ratelimit.SWEEP_EVERY
    lim.allow("device:1", limit=20, per_seconds=60)
    assert len(lim) == 1
    # A window still open is kept, and still enforced.
    for _ in range(19):
        assert lim.allow("device:1", limit=20, per_seconds=60)
    assert not lim.allow("device:1", limit=20, per_seconds=60)
    now[0] += ratelimit.SWEEP_EVERY
    lim.allow("other", limit=1, per_seconds=1)
    assert len(lim) == 2


def test_health_answers_without_a_token(env):
    r = env["dev"].get("/api/v1/health")
    assert r.status_code == 200 and r.get_json() == {"ok": True}


def test_backup_copies_the_database_and_keeps_the_newest(env, tmp_path, monkeypatch):
    import types
    from amail_admin import __main__ as console
    env["store"].set_setting("marker", "present")
    monkeypatch.setattr(console, "from_env", lambda: env["cfg"])
    out = tmp_path / "backups"
    for _ in range(4):
        assert console.cmd_backup(types.SimpleNamespace(dir=str(out), keep=3)) == 0
        time.sleep(1.05)                       # file names carry the second
    copies = sorted(out.glob("admin-*.db"))
    assert len(copies) == 3
    import sqlite3
    db = sqlite3.connect(copies[-1])
    assert db.execute("SELECT value FROM settings WHERE key='marker'").fetchone()[0] == "present"
    db.close()


# ----- mailbox status and the export -----

def _approved_pc(env, c, tok, name="Desk 1"):
    _, device_id, ptoken, pub = enroll(env["dev"], name)
    c.post(f"/devices/{device_id}/approve",
           data={"csrf": tok, "check_code": crypto.check_code(pub)})
    return device_id, ptoken


def test_account_state_reads_like_amail():
    from amail_admin.panel import account_state
    m = {"auth": "password", "version": 2}
    now = 1_000_000.0
    run = {"managed": True, "status": "running", "version": 2}
    assert account_state(m, None, True, now, now)["label"] == "Signing in…"
    assert account_state(m, run, True, now, now)["label"] == "Signed in"
    bad = dict(run, status="error", error="Sign-in failed")
    assert account_state(m, bad, True, now, now)["label"] == "Wrong password"
    assert account_state({"auth": "google", "version": 2}, bad, True, now,
                         now)["label"] == "Google sign-in expired"
    down = dict(run, status="error", error="")
    assert account_state(m, down, True, now, now)["label"] == "Not syncing"
    assert account_state(m, dict(run, status="paused"), True, now,
                         now)["label"] == "Paused on PC"
    # Still on the previous password: not "wrong password" yet.
    old = dict(bad, version=1)
    assert account_state(m, old, True, now, now)["label"] == "Getting the new password…"
    # An offline PC's last report is shown as such, and locks after 7 days.
    s = account_state(m, run, False, now - 3600, now)
    assert s["label"] == "Signed in (PC offline)" and s["tone"] == "muted"
    assert account_state(m, run, False, now - 8 * 86400,
                         now)["label"] == "Locked: PC offline over 7 days"


def test_mailboxes_page_shows_each_pcs_status_and_filters_problems(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    ok_id, bad_id = add_mailbox(env, "ok@example.com"), add_mailbox(env, "bad@example.com")
    device_id, ptoken = _approved_pc(env, c, tok)
    for mid in (ok_id, bad_id):
        c.post(f"/devices/{device_id}/grant", data={"csrf": tok, "mailbox_id": mid})
    managed = {m["email"]: m["version"] for m in checkin(env["dev"], ptoken).get_json()["managed"]}
    checkin(env["dev"], ptoken, [
        {"email": "ok@example.com", "managed": True, "status": "running",
         "version": managed["ok@example.com"]},
        {"email": "bad@example.com", "managed": True, "status": "error",
         "error": "Sign-in failed", "version": managed["bad@example.com"]}])
    page = c.get("/mailboxes").get_data(as_text=True)
    assert "Signed in" in page and "Wrong password" in page and "1 with a problem" in page
    page = c.get("/mailboxes?only=problem").get_data(as_text=True)
    assert "bad@example.com" in page and "ok@example.com" not in page
    assert "Wrong password" in c.get(f"/mailboxes/{bad_id}").get_data(as_text=True)
    assert "Wrong password" in c.get("/").get_data(as_text=True)   # needs attention


def test_export_lists_every_pc_mailbox_and_status(env):
    import csv as _csv
    import io as _io
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    mid = add_mailbox(env, "sales@example.com", "secretpw")
    add_mailbox(env, "spare@example.com")
    device_id, ptoken = _approved_pc(env, c, tok, "=HYPERLINK(evil)")
    c.post(f"/devices/{device_id}/grant", data={"csrf": tok, "mailbox_id": mid})
    v = checkin(env["dev"], ptoken).get_json()["managed"][0]["version"]
    checkin(env["dev"], ptoken, [
        {"email": "sales@example.com", "managed": True, "status": "running", "version": v},
        {"email": "me@gmail.com", "managed": False, "status": "error",
         "error": "Sign-in failed", "kind": "google"}])
    r = c.get("/export/pcs-and-mailboxes.csv")
    assert r.status_code == 200 and r.mimetype == "text/csv"
    assert "attachment" in r.headers["Content-Disposition"]
    text = r.get_data(as_text=True)
    assert "secretpw" not in text
    rows = list(_csv.DictReader(_io.StringIO(text.lstrip("\ufeff"))))
    by = {x["Mailbox"]: x for x in rows}
    assert by["sales@example.com"]["Status"] == "Signed in"
    assert by["sales@example.com"]["PC"] == "'=HYPERLINK(evil)"   # never a formula
    assert by["me@gmail.com"]["Kind"] == "Added by the user"
    assert by["me@gmail.com"]["Status"] == "Sign-in failed"
    assert by["spare@example.com"]["Status"] == "Not on any PC"
    assert any(a["action"] == "exported_list" for a in env["store"].audit_log())


def test_panel_shows_its_version_to_admins_only(env):
    from amail_admin import __version__, build_info
    c = lan(env["panel_app"])
    assert __version__ not in c.get("/login").get_data(as_text=True)
    login(c, env)
    page = c.get("/").get_data(as_text=True)
    assert f"Version {__version__}" in page
    b = build_info()
    if b["commit"]:
        assert f"Build {b['commit']}" in page


# ----- audit fixes -----

def test_setup_secret_and_oauth_state_stay_out_of_the_cookie(env):
    from flask.sessions import SecureCookieSessionInterface
    c = lan(env["panel_app"])
    tok = csrf_in(c.get("/login").get_data(as_text=True))
    c.post("/login", data={"csrf": tok, "username": "admin", "password": PW})
    page = c.get("/login/code").get_data(as_text=True)
    secret = re.search(r'<code class="key">([A-Z2-7]+)</code>', page).group(1)
    raw = c.get_cookie("amail_admin").value
    ser = SecureCookieSessionInterface().get_signing_serializer(env["panel_app"])
    assert secret not in json.dumps(ser.loads(raw))
    # ...and the code still works.
    r = c.post("/login/code", data={"csrf": csrf_in(page), "code": totp_now(secret)})
    assert r.status_code == 302 and r.headers["Location"].endswith("/")


def test_plain_totp_secrets_from_before_are_encrypted_at_next_sign_in(env):
    store = env["store"]
    plain = crypto.new_totp_secret()
    store.set_totp("admin", plain, 0)
    create_panel_app(env["cfg"], store, env["master"], b"k" * 32,
                     crypto.signing_public(env["sign"]), RateLimiter())
    assert store.get_admin("admin")["totp_secret"] == plain   # untouched at start
    c = lan(env["panel_app"])
    _, secret = login(c, env)                       # the old secret still works
    assert secret == plain
    stored = store.get_admin("admin")["totp_secret"]
    assert stored.startswith("enc1:") and plain not in stored
    assert open_totp(env["master"], "admin", stored) == plain


def test_one_computer_cant_lock_every_admin_out(env):
    """Each address has its own limit; there is no shared ceiling."""
    for n in range(8):
        c = lan(env["panel_app"], f"192.168.1.{100 + n}")
        tok = csrf_in(c.get("/login").get_data(as_text=True))
        for _ in range(10):
            c.post("/login", data={"csrf": tok, "username": "admin", "password": "no"})
    c = lan(env["panel_app"], "192.168.1.20")
    login(c, env)                                   # still gets in


def test_password_reconfirmation_is_rate_limited(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    for i in range(10):
        c.post("/admins/add", data={"csrf": tok, "username": f"x{i}",
                                    "password": "a-long-password-1", "confirm": "wrong"})
    r = c.post("/admins/add", data={"csrf": tok, "username": "sara",
                                    "password": "a-long-password-1", "confirm": PW})
    assert env["store"].get_admin("sara") is None   # even the right one, for now
    assert any(a["action"] == "confirm_limited" for a in env["store"].audit_log())


def test_connection_test_refuses_ipv4_mapped_loopback(monkeypatch):
    from amail_admin import panel
    monkeypatch.setattr(panel.socket, "getaddrinfo", lambda *a, **k: [
        (None, None, None, "", ("::ffff:127.0.0.1", 0, 0, 0))])
    err, addr = panel._checked_address("sneaky.example")
    assert err and not addr


def test_tunnel_on_this_machine_is_trusted_by_default(monkeypatch, tmp_path):
    import ipaddress
    from amail_admin.config import from_env
    monkeypatch.delenv("AMAIL_TRUSTED_PROXIES", raising=False)
    monkeypatch.setenv("AMAIL_ADMIN_DATA", str(tmp_path))
    nets = from_env().trusted_proxies
    assert any(ipaddress.ip_address("127.0.0.1") in n for n in nets)
    assert not any(ipaddress.ip_address("192.168.1.5") in n for n in nets)


def test_session_key_file_is_protected_and_old_ones_upgraded(tmp_path):
    p = tmp_path / "session.key"
    p.write_bytes(b"k" * 32)                        # an old, unprotected key
    assert crypto.load_or_create_random(p) == b"k" * 32
    assert p.read_bytes().startswith((b"DPAPI:", b"RAW:"))
    assert crypto.load_or_create_random(p) == b"k" * 32
    q = tmp_path / "new.key"
    k = crypto.load_or_create_random(q)
    assert len(k) == 32 and q.read_bytes().startswith((b"DPAPI:", b"RAW:"))


def test_bulk_password_update_reaches_every_pc(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    mid = add_mailbox(env, "sales@example.com", "oldpw")
    add_mailbox(env, "hr@example.com", "oldpw")
    _, device_id, ptoken, pub = enroll(env["dev"])
    c.post(f"/devices/{device_id}/approve",
           data={"csrf": tok, "check_code": crypto.check_code(pub)})
    c.post(f"/devices/{device_id}/grant", data={"csrf": tok, "mailbox_id": mid})
    v = checkin(env["dev"], ptoken).get_json()["managed"][0]["version"]
    env["tested"].clear()
    r = c.post("/mailboxes/passwords", data={
        "csrf": tok, "test": "1",
        "lines": "sales@example.com:NewPw1\nhr@example.com:NewPw2\nnobody@example.com:x\ngarbage"})
    assert r.status_code == 302
    assert [t[:2] for t in env["tested"]] == [("sales@example.com", "NewPw1"),
                                              ("hr@example.com", "NewPw2")]
    m = store.mailbox(mid)
    assert crypto.decrypt_stored(env["master"], m["password_enc"], f"mailbox:{mid}") == "NewPw1"
    # The PC holds the old version, so its next answer carries the new password.
    got = checkin(env["dev"], ptoken, [{"email": "sales@example.com", "managed": True,
                                        "status": "error", "error": "Sign-in failed",
                                        "version": v}]).get_json()["managed"][0]
    assert got["version"] > v and "secret" in got
    page = c.get("/mailboxes").get_data(as_text=True)
    assert "2 passwords updated" in page and "nobody@example.com" in page
    assert "NewPw1" not in page


def test_bulk_password_update_leaves_a_refused_password_alone(env):
    mid = add_mailbox(env, "sales@example.com", "oldpw")
    app = create_panel_app(env["cfg"], env["store"], env["master"], b"k" * 32,
                           crypto.signing_public(env["sign"]), RateLimiter(),
                           mailbox_tester=lambda *a: "Login refused")
    c = lan(app)
    tok, _ = login(c, env)
    c.post("/mailboxes/passwords", data={"csrf": tok, "test": "1",
                                         "lines": "sales@example.com:WrongPw"})
    m = env["store"].mailbox(mid)
    assert crypto.decrypt_stored(env["master"], m["password_enc"], f"mailbox:{mid}") == "oldpw"


# ----- security & bug audit (Dec 2026) -----

PANEL_PAGES = ("/", "/pcs", "/search?q=x", "/export/pcs-and-mailboxes.csv",
               "/users", "/audit", "/mailboxes")


def test_sec01_pending_pc_cannot_break_the_dashboard(env):
    """A join code alone used to store an email holding \\ud800; every page
    listing PCs then answered 500 until the PC was deleted."""
    c = lan(env["panel_app"])
    login(c, env)
    _key, device_id, token, _pub = enroll(env["dev"])
    bad = '{"app_version": "2\\ud800", "accounts": [{"email": "x\\ud800@evil.test",' \
          ' "status": "running\\ud800", "error": "\\ud800", "managed": true}]}'
    r = env["dev"].post("/api/v1/checkin", data=bad, content_type="application/json",
                        headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.get_json()["state"] == "pending"
    dev = env["store"].device(device_id)
    assert json.loads(dev["report"] or "[]") == []      # nothing believed from it
    for path in PANEL_PAGES + (f"/devices/{device_id}",):
        assert c.get(path, follow_redirects=True).status_code == 200, path
    # Once approved, what it reports is cleaned before it is stored.
    env["store"].set_device_status(device_id, "approved")
    env["dev"].post("/api/v1/checkin", data=bad, content_type="application/json",
                    headers={"Authorization": f"Bearer {token}"})
    stored = env["store"].device(device_id)["report"]
    stored.encode("utf-8")
    rows = json.loads(stored)
    assert rows[0]["email"] == "x@evil.test" and rows[0]["status"] == "running"
    assert "\\ud800" not in stored                     # cleaned, not stored as is
    for path in PANEL_PAGES + (f"/devices/{device_id}",):
        assert c.get(path, follow_redirects=True).status_code == 200, path


def test_sec01_a_bad_row_already_stored_does_not_break_pages(env):
    c = lan(env["panel_app"])
    login(c, env)
    _key, device_id, token, _pub = enroll(env["dev"])
    env["store"].set_device_status(device_id, "approved")
    env["store"].record_checkin(device_id, "1.2.3.4", "2.1.0",
                                [{"email": "a\ud800@x.com", "status": "running",
                                  "managed": True}, "junk", 7])
    for path in PANEL_PAGES + (f"/devices/{device_id}",):
        assert c.get(path, follow_redirects=True).status_code == 200, path
    env["store"]._x("UPDATE devices SET report=? WHERE id=?", ("not json", device_id))
    for path in PANEL_PAGES + (f"/devices/{device_id}",):
        assert c.get(path, follow_redirects=True).status_code == 200, path


@pytest.mark.parametrize("body", [
    "[]", '"text"', "42", "null",
    '{"accounts": "abc", "handover": 5, "declined": {"a": 1}, "events": "x"}',
    '{"accounts": [{"email": ["a"], "status": {}, "version": 1e400}]}',
    '{"app_version": {"x": 1}, "accounts": [{"email": 5, "managed": true, "version": "9"}]}',
    '{"events": [{"email": "a@b.com", "kind": "app_start", "t": "nan"}]}',
])
def test_sec13_malformed_checkins_get_400_or_200_never_500(env, body):
    _key, device_id, token, _pub = enroll(env["dev"])
    env["store"].set_device_status(device_id, "approved")
    r = env["dev"].post("/api/v1/checkin", data=body, content_type="application/json",
                        headers={"Authorization": f"Bearer {token}"})
    assert r.status_code in (200, 400), (body, r.status_code)


@pytest.mark.parametrize("body", [
    "[]", '"x"', "null", '{"code": ["a"], "public_key": 5}',
    '{"code": {"a": 1}, "name": ["n"], "os": {}}',
])
def test_sec13_malformed_enrolment_gets_4xx(env, body):
    r = env["dev"].post("/api/v1/enroll", data=body, content_type="application/json")
    assert 400 <= r.status_code < 500, (body, r.status_code)


def test_sec13_out_of_range_values_on_admin_pages(env):
    c = lan(env["panel_app"])
    login(c, env)
    assert c.get("/mailboxes/99999999999999999999999").status_code == 404
    assert c.get("/users?day=9999-12-31").status_code == 200
    assert c.get("/users?day=0001-01-01").status_code == 200


def test_bug04_repeated_line_in_import_is_skipped_and_audited(env):
    c = lan(env["panel_app"])
    tok, _ = login(c, env)
    store = env["store"]
    host = {"imap_host": "imap.zoho.com", "imap_port": "993",
            "smtp_host": "smtp.zoho.com", "smtp_port": "465"}
    lines = "a@example.com:pw1\nb@example.com:pw2\nA@example.com:pw3\nc@example.com:pw4"
    r = c.post("/mailboxes/import", data={"csrf": tok, "lines": lines, **host})
    assert r.status_code == 302
    assert store.mailbox_count() == 3
    mb = store.mailbox_by_email("a@example.com")      # the first line counts
    assert crypto.decrypt_stored(env["master"], mb["password_enc"],
                                 f"mailbox:{mb['id']}") == "pw1"
    audit = [a for a in store._q("SELECT * FROM audit") if a["action"] == "mailboxes_imported"]
    assert audit and "3 added" in audit[-1]["detail"] and "1 repeated" in audit[-1]["detail"]
    page = c.get("/mailboxes").get_data(as_text=True)
    assert "repeated an address" in page
    # Odd port text is a message, not a 500.
    r = c.post("/mailboxes/import", data={"csrf": tok, "lines": lines,
                                          **dict(host, imap_port="\u00b2")})
    assert r.status_code == 302


def test_review_international_domains_are_reported(env):
    _key, device_id, token, _pub = enroll(env["dev"])
    env["store"].set_device_status(device_id, "approved")
    _checkin(env, token, [{"email": "Info@München.de", "status": "running",
                           "managed": False}])
    rows = json.loads(env["store"].device(device_id)["report"])
    assert rows[0]["email"] == "info@münchen.de"


def test_review_event_with_a_bad_email_is_dropped_not_made_app_wide(env):
    _key, device_id, token, _pub = enroll(env["dev"])
    env["store"].set_device_status(device_id, "approved")
    _checkin(env, token, events=[{"email": "not an address", "kind": "app_start"},
                                 {"kind": "app_start"}])
    kinds = [(r["email"], r["kind"]) for r in env["store"]._q("SELECT * FROM events")]
    assert kinds == [("", "app_start")]
