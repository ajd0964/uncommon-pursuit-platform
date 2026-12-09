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

    def place_call(self, to: str, bridge_to: str | None, property_id: str) -> Outcome:
        """Ring the team member, then the person, recording from the answer (decision 0052).
        The recorder only writes the call on the record."""
        return CALL_LOGGED

    def stop_recording(self, call_id: str | None) -> bool:
        return False

    def fetch_recording(self, url: str) -> bytes | None:
        return None

    def send_email(self, out: EmailOut) -> Outcome:
        """An email from the client (decision 0055), with copies, attachments and reply
        headers. The recorder only writes it on the record."""
        return LOGGED


@dataclass(frozen=True)
class EmailOut:
    from_address: str
    from_name: str | None
    to: tuple[str, ...]
    cc: tuple[str, ...]
    subject: str
    text: str
    header_id: str
    in_reply_to: str | None = None
    references: tuple[str, ...] = ()
    attachments: tuple[tuple[str, str, bytes], ...] = ()  # (filename, media type, content)


CALL_LOGGED = Outcome(
    "logged", reason="Telephony keys are not set, so the call was written on the record only."
)


def _get(url: str, headers: dict) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 (fixed https)
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, TimeoutError) as e:
        return 0, str(e).encode()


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

    def __init__(self, sid, token, from_number, sg_key, sg_from, public_url, post=_post, get=_get):
        self.sid, self.token, self.from_number = sid, token, from_number
        self.sg_key, self.sg_from, self.public_url = sg_key, sg_from, public_url
        self._post, self._get = post, get

    def _auth(self) -> str:
        return "Basic " + base64.b64encode(f"{self.sid}:{self.token}".encode()).decode()

    def _hook(self, path: str) -> str:
        return (self.public_url or "").rstrip("/") + path

    def place_call(self, to: str, bridge_to: str | None, property_id: str) -> Outcome:
        """Twilio rings the team member first; when they answer it dials the person, plays
        the person the recording notice before they are connected (the Number url), and
        records both sides from the answer, so the notice itself is on the recording
        (twilio.com/docs/voice/twiml/dial, read 2026-12-08)."""
        if not (self.sid and self.token and self.from_number and self.public_url):
            return CALL_LOGGED
        if not bridge_to:
            return Outcome("failed", "twilio", None, "No phone number to ring the team member.")
        notice = escape(self._hook(f"/hooks/twilio/notice?p={property_id}"), {'"': "&quot;"})
        rec = escape(self._hook("/hooks/twilio/recording"), {'"': "&quot;"})
        twiml = (
            "<Response><Say>Connecting your call. It is recorded and transcribed.</Say>"
            f'<Dial callerId="{escape(self.from_number)}" record="record-from-answer-dual" '
            f'recordingStatusCallback="{rec}" recordingStatusCallbackEvent="completed">'
            f'<Number url="{notice}">{escape(e164(to))}</Number></Dial></Response>'
        )
        return self._twilio(
            "Calls", {"To": e164(bridge_to), "From": self.from_number, "Twiml": twiml}
        )

    def stop_recording(self, call_id: str | None) -> bool:
        """Stop the recording of a call in progress (Twilio.CURRENT is the call's live
        recording)."""
        if not (call_id and self.sid and self.token):
            return False
        code, _h, _raw = self._post(
            f"https://api.twilio.com/2010-04-01/Accounts/{self.sid}/Calls/{call_id}/"
            "Recordings/Twilio.CURRENT.json",
            urllib.parse.urlencode({"Status": "stopped"}).encode(),
            {"Authorization": self._auth(), "Content-Type": "application/x-www-form-urlencoded"},
        )
        return 200 <= code < 300

    def send_email(self, out: EmailOut) -> Outcome:
        """SendGrid v3 mail send with copies, attachments and reply headers. The From is the
        mailbox (a verified sender domain); replies come back through Inbound Parse
        (twilio.com/docs/sendgrid, read 2026-12-08)."""
        if not self.sg_key:
            return LOGGED
        personal: dict = {"to": [{"email": a} for a in out.to]}
        if out.cc:
            personal["cc"] = [{"email": a} for a in out.cc]
        headers = {"Message-ID": out.header_id}
        if out.in_reply_to:
            headers["In-Reply-To"] = out.in_reply_to
        if out.references:
            headers["References"] = " ".join(out.references)
        payload: dict = {
            "personalizations": [personal],
            "from": {
                "email": out.from_address,
                **({"name": out.from_name} if out.from_name else {}),
            },
            "reply_to": {"email": out.from_address},
            "subject": out.subject,
            "content": [{"type": "text/plain", "value": out.text}],
            "headers": headers,
        }
        if out.attachments:
            payload["attachments"] = [
                {
                    "content": base64.b64encode(content).decode(),
                    "filename": name,
                    "type": media,
                    "disposition": "attachment",
                }
                for name, media, content in out.attachments
            ]
        code, resp_headers, raw = self._post(
            "https://api.sendgrid.com/v3/mail/send",
            json.dumps(payload).encode(),
            {"Authorization": f"Bearer {self.sg_key}", "Content-Type": "application/json"},
        )
        if 200 <= code < 300:
            mid = {k.lower(): v for k, v in resp_headers.items()}.get("x-message-id")
            return Outcome("sent", "sendgrid", mid, None, out.from_address)
        why = raw.decode(errors="replace")[:200] if raw else ""
        return Outcome("failed", "sendgrid", None, f"SendGrid {code}: {why}".strip())

    def fetch_recording(self, url: str) -> bytes | None:
        """The recording's audio as MP3. Only Twilio's own API host is fetched."""
        if not (self.sid and self.token):
            return None
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or parts.hostname != "api.twilio.com":
            return None
        code, raw = self._get(url + ".mp3", {"Authorization": self._auth()})
        return raw if 200 <= code < 300 and raw else None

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
