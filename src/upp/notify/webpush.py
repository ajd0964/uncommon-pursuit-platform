"""Web push, built on the standards and nothing else (decision 0078; owner 2026-12-09: build
it ourselves where we can build it at the best quality).

- RFC 8030: the application server POSTs the message to the subscription's push resource
  with TTL (required), Urgency and Topic; 201 means accepted; 404 or 410 means the
  subscription is gone.
- RFC 8291: the payload is encrypted for the browser's P-256 key and 16-byte auth secret
  with ECDH, HKDF-SHA256 and AES-128-GCM in the aes128gcm content coding.
- RFC 8292: the server identifies itself with a VAPID JWT (ES256) over the push service's
  origin, signed with its own P-256 key, and sends the public key beside it.

Keys: UPP_VAPID_PRIVATE_KEY (the 32-byte private scalar, base64url) and UPP_VAPID_SUBJECT
(a mailto: or https: address the push service may contact). Without them a delivery is
logged, as a text is without Twilio keys. The public key the browser subscribes with is
derived from the private key, so there is one setting to keep.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import text

from upp.config import get_secret

TIMEOUT = 15
DEFAULT_TTL = 24 * 3600  # one day: a notice older than that is read in the inbox instead


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    s = s.strip()
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# Keys -----------------------------------------------------------------------------------------


def private_key() -> ec.EllipticCurvePrivateKey | None:
    raw = get_secret("VAPID_PRIVATE_KEY")
    if not raw:
        return None
    scalar = int.from_bytes(unb64u(raw), "big")
    return ec.derive_private_key(scalar, ec.SECP256R1())


def public_key_b64u(key: ec.EllipticCurvePrivateKey | None = None) -> str | None:
    key = key or private_key()
    if key is None:
        return None
    return b64u(
        key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
    )


def new_private_key_b64u() -> str:
    """A fresh VAPID private key for the server settings (run once per environment)."""
    key = ec.generate_private_key(ec.SECP256R1())
    return b64u(key.private_numbers().private_value.to_bytes(32, "big"))


def configured() -> bool:
    return private_key() is not None and bool(get_secret("VAPID_SUBJECT"))


# RFC 8292: the server's identity ---------------------------------------------------------------


def vapid_headers(endpoint: str, key: ec.EllipticCurvePrivateKey, subject: str,
                  now: int | None = None) -> dict:  # fmt: skip
    """Authorization: vapid t=<JWT>, k=<public key> for the push service's origin."""
    u = urllib.parse.urlsplit(endpoint)
    aud = f"{u.scheme}://{u.netloc}"
    now = int(now if now is not None else time.time())
    header = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(
        json.dumps(
            {"aud": aud, "exp": now + 12 * 3600, "sub": subject}, separators=(",", ":")
        ).encode()
    )
    signing_input = f"{header}.{claims}".encode()
    der = key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
    r, s_ = decode_dss_signature(der)
    jwt = f"{header}.{claims}." + b64u(r.to_bytes(32, "big") + s_.to_bytes(32, "big"))
    return {"Authorization": f"vapid t={jwt}, k={public_key_b64u(key)}"}


# RFC 8291: the message for one browser -----------------------------------------------------------


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: bytes | None = None,
            server_key: ec.EllipticCurvePrivateKey | None = None) -> bytes:  # fmt: skip
    """The aes128gcm body: header (salt, record size, server public key) then one record."""
    ua_public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(p256dh))
    auth_secret = unb64u(auth)
    if len(auth_secret) != 16:
        raise ValueError("The subscription's auth secret must be 16 bytes.")
    server_key = server_key or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    as_public = server_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    ua_raw = unb64u(p256dh)
    shared = server_key.exchange(ec.ECDH(), ua_public)
    # IKM = HKDF(auth, ecdh_secret, "WebPush: info" || ua_public || as_public, 32)
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=b"WebPush: info\x00" + ua_raw + as_public,
    ).derive(shared)
    cek = HKDF(
        algorithm=hashes.SHA256(), length=16, salt=salt, info=b"Content-Encoding: aes128gcm\x00"
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(), length=12, salt=salt, info=b"Content-Encoding: nonce\x00"
    ).derive(ikm)
    record = payload + b"\x02"  # the last (only) record ends with the 0x02 delimiter
    body = AESGCM(cek).encrypt(nonce, record, None)
    rs = (len(record) + 16).to_bytes(4, "big")
    return salt + rs + bytes([len(as_public)]) + as_public + body


# RFC 8030: sending ----------------------------------------------------------------------------


@dataclass(frozen=True)
class PushOutcome:
    status: str  # sent, logged, failed, gone
    reason: str | None = None
    code: int = 0


def _post(url: str, data: bytes, headers: dict) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 (https endpoints)
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, TimeoutError) as e:
        return 0, str(e).encode()


def push(sub: dict, payload: dict, *, urgency: str = "normal", topic: str | None = None,
         ttl: int = DEFAULT_TTL, post=_post) -> PushOutcome:  # fmt: skip
    """Send one message to one subscription. Logged when the server has no VAPID keys."""
    key, subject = private_key(), get_secret("VAPID_SUBJECT")
    if key is None or not subject:
        return PushOutcome("logged", "Push keys are not set, so nothing left the platform.")
    if not sub["endpoint"].startswith("https://"):
        return PushOutcome("failed", "The push endpoint is not https.")
    body = encrypt(json.dumps(payload, separators=(",", ":")).encode(), sub["p256dh"], sub["auth"])
    headers = {
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(int(ttl)),
        "Urgency": urgency if urgency in ("very-low", "low", "normal", "high") else "normal",
        **vapid_headers(sub["endpoint"], key, subject),
    }
    if topic:
        headers["Topic"] = b64u(topic.encode())[:32]
    code, raw = post(sub["endpoint"], body, headers)
    if code in (201, 200, 202):
        return PushOutcome("sent", None, code)
    if code in (404, 410):
        return PushOutcome("gone", "The device no longer accepts push.", code)
    said = raw[:120].decode(errors="replace")
    return PushOutcome("failed", f"Push service answered {code}: {said}", code)


def send_to_party(s, party_id, title: str, body: str, kind, fields: dict,
                  post=_post) -> tuple[str, str | None, object]:  # fmt: skip
    """Push to every live device of one person. Returns the delivery status, its reason and
    the first subscription id reached. No device: skipped."""
    subs = s.execute(
        text(
            "SELECT id, endpoint, p256dh, auth FROM notify.push_subscription "
            "WHERE party_id = :p AND ended_at IS NULL ORDER BY created_at"
        ),
        {"p": party_id},
    ).mappings().all()  # fmt: skip
    if not subs:
        return "skipped", "No device has asked for push", None
    payload = {"title": title, "body": body, "href": fields.get("href") or "/notifications"}
    best, reason, first = "skipped", None, None
    for sub in subs:
        out = push(
            dict(sub),
            payload,
            urgency="high" if kind.priority == "urgent" else "normal",
            topic=f"{kind.key}:{fields.get('subject_id', '')}"[:32],
            post=post,
        )
        if out.status == "gone":
            s.execute(
                text(
                    "UPDATE notify.push_subscription SET ended_at = clock_timestamp(), "
                    "ended_reason = :r WHERE id = :i"
                ),
                {"i": sub["id"], "r": out.reason},
            )
            continue
        if out.status == "sent":
            s.execute(
                text(
                    "UPDATE notify.push_subscription SET last_used_at = clock_timestamp() "
                    "WHERE id = :i"
                ),
                {"i": sub["id"]},
            )
        rank = {"sent": 3, "logged": 2, "failed": 1, "skipped": 0}
        if rank[out.status] > rank[best]:
            best, reason, first = out.status, out.reason, sub["id"]
    return best, reason, first


def subscribe(s, party_id, *, endpoint: str, p256dh: str, auth: str, user_agent: str | None):
    """Keep a browser's subscription. The same endpoint subscribed again is kept once."""
    if not endpoint.startswith("https://") or not p256dh or not auth:
        raise ValueError("A push subscription needs an https endpoint and both keys.")
    try:
        unb64u(p256dh), unb64u(auth)
    except Exception:
        raise ValueError("The subscription keys are not base64url.") from None
    s.execute(
        text(
            "UPDATE notify.push_subscription SET ended_at = clock_timestamp(), "
            "ended_reason = 'Subscribed again' WHERE endpoint = :e AND ended_at IS NULL "
            "AND (party_id <> :p OR p256dh <> :k OR auth <> :a)"
        ),
        {"e": endpoint, "p": party_id, "k": p256dh, "a": auth},
    )
    row = s.execute(
        text(
            "INSERT INTO notify.push_subscription (party_id, endpoint, p256dh, auth, user_agent) "
            "SELECT :p, :e, :k, :a, :ua WHERE NOT EXISTS (SELECT 1 FROM notify.push_subscription "
            "WHERE endpoint = :e AND ended_at IS NULL) RETURNING id"
        ),
        {
            "p": party_id,
            "e": endpoint,
            "k": p256dh,
            "a": auth,
            "ua": (user_agent or "")[:200] or None,
        },
    ).scalar()
    return row


def unsubscribe(s, party_id, subscription_id, reason: str = "Removed by the person") -> bool:
    n = s.execute(
        text(
            "UPDATE notify.push_subscription SET ended_at = clock_timestamp(), ended_reason = :r "
            "WHERE id = :i AND party_id = :p AND ended_at IS NULL"
        ),
        {"i": subscription_id, "p": party_id, "r": reason},
    ).rowcount
    return n == 1


def devices(s, party_id) -> list[dict]:
    return [
        dict(r)
        for r in s.execute(
            text(
                "SELECT id, user_agent, created_at, last_used_at FROM notify.push_subscription "
                "WHERE party_id = :p AND ended_at IS NULL ORDER BY created_at"
            ),
            {"p": party_id},
        ).mappings()
    ]
