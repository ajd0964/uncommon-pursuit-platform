"""Who carries a message out of the platform (decision 0032).

The owner chose Twilio for texts and calls and SendGrid (Twilio's email service) for email
(2026-12-08). Until their keys are set in server settings, every message is recorded as
logged: written on the record, but nothing leaves the platform. The senders use the
standard library only, so no provider SDK becomes a dependency.

Settings (each also readable from a file, `UPP_<NAME>_FILE`; see upp.config):
- UPP_TWILIO_ACCOUNT_SID, UPP_TWILIO_AUTH_TOKEN, UPP_TWILIO_FROM (the community's number)
- UPP_SENDGRID_API_KEY, UPP_SENDGRID_FROM (a verified sender address)
- UPP_PUBLIC_URL (where the provider sends delivery receipts and replies)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from xml.sax.saxutils import escape

from upp.config import get_secret

TIMEOUT = 15  # seconds


@dataclass(frozen=True)
class Outcome:
    """What the provider said: sent (accepted for delivery), failed, or logged (no provider)."""

    status: str
    provider: str | None = None
    provider_id: str | None = None
    reason: str | None = None
    from_value: str | None = None


LOGGED = Outcome("logged", reason="Messaging keys are not set, so nothing left the platform.")


class Sender:
    """Carries one message. Subclasses talk to a provider; this one only records."""

    name = "log"

    def send(self, channel: str, to: str, body: str, subject: str | None = None) -> Outcome:
        return LOGGED


def _post(url: str, data: bytes, headers: dict) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:  # noqa: S310 (fixed https)
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()
    except (urllib.error.URLError, TimeoutError) as e:
        return 0, {}, str(e).encode()


def e164(number: str) -> str:
    digits = "".join(ch for ch in number if ch.isdigit())
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return "+" + digits


class TwilioSendGrid(Sender):
    """Texts and calls through Twilio's REST API; email through SendGrid's v3 mail send."""

    name = "twilio"

    def __init__(self, sid, token, from_number, sg_key, sg_from, public_url, post=_post):
        self.sid, self.token, self.from_number = sid, token, from_number
        self.sg_key, self.sg_from, self.public_url = sg_key, sg_from, public_url
        self._post = post

    def _twilio(self, resource: str, fields: dict) -> Outcome:
        if not (self.sid and self.token and self.from_number):
            return LOGGED
        if self.public_url:
            fields["StatusCallback"] = self.public_url.rstrip("/") + "/hooks/twilio/status"
        auth = base64.b64encode(f"{self.sid}:{self.token}".encode()).decode()
        code, _h, raw = self._post(
            f"https://api.twilio.com/2010-04-01/Accounts/{self.sid}/{resource}.json",
            urllib.parse.urlencode(fields).encode(),
            {
                "Authorization": f"Basic {auth}",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            answer = json.loads(raw or b"{}")
        except ValueError:
            answer = {}
        if 200 <= code < 300 and answer.get("sid"):
            return Outcome("sent", "twilio", answer["sid"], None, self.from_number)
        why = answer.get("message") or (raw.decode(errors="replace")[:200] if raw else "")
        return Outcome("failed", "twilio", None, f"Twilio {code}: {why}".strip(), None)

    def send(self, channel: str, to: str, body: str, subject: str | None = None) -> Outcome:
        if channel == "sms":
            return self._twilio(
                "Messages", {"To": e164(to), "From": self.from_number, "Body": body}
            )
        if channel == "voice":
            twiml = f"<Response><Say>{escape(body)}</Say></Response>"
            return self._twilio("Calls", {"To": e164(to), "From": self.from_number, "Twiml": twiml})
        if channel == "email":
            if not (self.sg_key and self.sg_from):
                return LOGGED
            payload = {
                "personalizations": [{"to": [{"email": to}]}],
                "from": {"email": self.sg_from},
                "subject": subject or "A note from your community",
                "content": [{"type": "text/plain", "value": body}],
            }
            code, headers, raw = self._post(
                "https://api.sendgrid.com/v3/mail/send",
                json.dumps(payload).encode(),
                {"Authorization": f"Bearer {self.sg_key}", "Content-Type": "application/json"},
            )
            if 200 <= code < 300:
                mid = {k.lower(): v for k, v in headers.items()}.get("x-message-id")
                return Outcome("sent", "sendgrid", mid, None, self.sg_from)
            why = raw.decode(errors="replace")[:200] if raw else ""
            return Outcome("failed", "sendgrid", None, f"SendGrid {code}: {why}".strip())
        return Outcome("failed", reason=f"No way to send by {channel}.")


def configured() -> Sender:
    """The sender the server settings allow: the providers once their keys are set, else
    the recorder."""
    sid, token = get_secret("TWILIO_ACCOUNT_SID"), get_secret("TWILIO_AUTH_TOKEN")
    sg = get_secret("SENDGRID_API_KEY")
    if not ((sid and token) or sg):
        return Sender()
    return TwilioSendGrid(
        sid,
        token,
        get_secret("TWILIO_FROM"),
        sg,
        get_secret("SENDGRID_FROM"),
        get_secret("PUBLIC_URL"),
    )


def twilio_signature(token: str, url: str, params: dict) -> str:
    """Twilio's request signature: HMAC-SHA1, keyed by the auth token, over the full URL
    followed by each POST field name and value in name order, base64-encoded
    (twilio.com/docs/usage/security, read 2026-12-08)."""
    s = url + "".join(k + str(params[k]) for k in sorted(params))
    return base64.b64encode(hmac.new(token.encode(), s.encode(), hashlib.sha1).digest()).decode()


def twilio_request_is_genuine(url: str, params: dict, signature: str | None) -> bool:
    token = get_secret("TWILIO_AUTH_TOKEN")
    if not token or not signature:
        return False
    return hmac.compare_digest(twilio_signature(token, url, params), signature)
