"""Messages to a household about its payment methods and autopay (decision 0053).

Each is an email to the newest address on file, kept in comms.message like every other
message. An autopay copy and the confirmation that an autopay ended are notices the law
requires (Regulation E 1005.10(b): the consumer gets a copy of the authorization), so they go
as purpose 'legal' and an opt-out does not stop them; receipts, reminders and failures go as
'account'. A household with no email is recorded as not reached, so the office can call. The
words follow D16's notification rule: rent reminders and account notices, no promotion.
"""

from __future__ import annotations

from sqlalchemy import text

from upp.comms.providers import Sender


def notify(
    conn,
    sender: Sender | None,
    *,
    property_id,
    agreement_id,
    party_id,
    purpose: str,
    subject: str,
    body: str,
):
    sender = sender or Sender()
    row = conn.execute(
        text("SELECT * FROM payments.household_email(:p, :u)"), {"p": party_id, "u": purpose}
    ).first()
    email, allowed = (row.email, row.allowed) if row else (None, False)
    provider = provider_id = from_value = None
    if not email:
        status, reason = "suppressed", "No email on file; please call the household."
    elif not allowed:
        status, reason = "suppressed", "The household asked not to get account email."
    else:
        outcome = sender.send("email", email, body, subject)
        status, reason = outcome.status, outcome.reason
        provider, provider_id, from_value = (
            outcome.provider,
            outcome.provider_id,
            outcome.from_value,
        )
    return conn.execute(
        text(
            "INSERT INTO comms.message (property_id, party_id, agreement_id, channel, "
            "direction, purpose, to_value, from_value, subject, body, status, status_reason, "
            "provider, provider_id) VALUES (:prop, :p, :a, 'email', 'out', :u, :to, :fr, :sub, "
            ":b, :st, :why, :pv, :pid) RETURNING id"
        ),
        {
            "prop": property_id,
            "p": party_id,
            "a": agreement_id,
            "u": purpose,
            "to": email,
            "fr": from_value,
            "sub": subject,
            "b": body,
            "st": status,
            "why": reason,
            "pv": provider,
            "pid": provider_id,
        },
    ).scalar_one()
