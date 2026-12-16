"""Cloudflare Access: proof that a visitor coming through the tunnel signed in
at Cloudflare first.

Cloudflare Access sits in front of the panel's public hostname and lets only
the admins' emails through. Each request it lets through carries a signed
token (header Cf-Access-Jwt-Assertion, an RS256 JWT). The panel checks that
token itself, so if Access were ever switched off or misconfigured, visitors
from the internet would still be refused rather than reach the login page.

Settings (run_server.cmd):
  AMAIL_ACCESS_TEAM  the Zero Trust team name, e.g. "credesk" (or the full
                     "credesk.cloudflareaccess.com")
  AMAIL_ACCESS_AUD   the Access application's "Application Audience (AUD)
                     Tag"; several may be given, comma-separated
"""
from __future__ import annotations

import base64
import binascii
import json
import logging
import ssl
import threading
import time
import urllib.request

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

log = logging.getLogger(__name__)

HEADER = "Cf-Access-Jwt-Assertion"
KEYS_MAX_AGE = 3600        # Cloudflare rotates its signing keys every 6 weeks
REFETCH_GAP = 60           # an unknown key id fetches again at most this often
LEEWAY = 60                # clock difference tolerated on exp / nbf / iat


def team_domain(team: str) -> str:
    team = (team or "").strip().lower()
    team = team.removeprefix("https://").rstrip("/")
    if team and "." not in team:
        team += ".cloudflareaccess.com"
    return team


def _b64url(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _fetch_keys(url: str) -> dict:
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        ctx = ssl.create_default_context()
    with urllib.request.urlopen(url, context=ctx, timeout=10) as r:
        data = json.loads(r.read(1024 * 1024))
    keys = {}
    for k in data.get("keys", []):
        if k.get("kty") != "RSA" or not k.get("kid"):
            continue
        n = int.from_bytes(_b64url(k["n"]), "big")
        e = int.from_bytes(_b64url(k["e"]), "big")
        keys[k["kid"]] = rsa.RSAPublicNumbers(e, n).public_key()
    return keys


class AccessVerifier:
    """Checks Cloudflare Access tokens for one team and application."""

    def __init__(self, team: str, audiences, fetch=_fetch_keys,
                 clock=time.time):
        self.domain = team_domain(team)
        self.issuer = f"https://{self.domain}"
        self.audiences = {a.strip() for a in audiences if a and a.strip()}
        self._fetch = fetch
        self._clock = clock
        self._keys: dict = {}
        self._fetched = 0.0
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.domain and self.audiences)

    def _key(self, kid: str):
        now = self._clock()
        with self._lock:
            stale = now - self._fetched > KEYS_MAX_AGE
            unknown = kid not in self._keys and now - self._fetched > REFETCH_GAP
            if stale or unknown:
                try:
                    self._keys = self._fetch(
                        f"{self.issuer}/cdn-cgi/access/certs")
                    self._fetched = now
                except Exception as e:      # network down: keep the old keys
                    log.warning("Cloudflare Access keys not fetched: %s", e)
            return self._keys.get(kid)

    def verify(self, token: str) -> dict | None:
        """The token's claims (email etc.) when it is genuine, current and for
        this application; otherwise None."""
        if not self.configured or not token or len(token) > 16384:
            return None
        try:
            h64, p64, s64 = token.split(".")
            header = json.loads(_b64url(h64))
            claims = json.loads(_b64url(p64))
            sig = _b64url(s64)
        except (ValueError, TypeError, binascii.Error):
            return None
        if not isinstance(header, dict) or not isinstance(claims, dict):
            return None
        if header.get("alg") != "RS256":
            return None
        key = self._key(str(header.get("kid", "")))
        if key is None:
            return None
        try:
            key.verify(sig, f"{h64}.{p64}".encode(), padding.PKCS1v15(),
                       hashes.SHA256())
        except InvalidSignature:
            return None
        aud = claims.get("aud")
        aud = {aud} if isinstance(aud, str) else set(aud or [])
        if not aud & self.audiences or claims.get("iss") != self.issuer:
            return None
        now = self._clock()
        try:
            if float(claims["exp"]) < now - LEEWAY:
                return None
            if float(claims.get("nbf", 0)) > now + LEEWAY:
                return None
        except (KeyError, TypeError, ValueError):
            return None
        return claims
