# 0055. An email client inside the platform, with central email signatures

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner directed (2026-12-08) that an email client is a feature of the communications suite, that signatures are a feature, and that each piece is designed and specified against its best-in-class cohort before it is built. Main could send a one-way email from a household (decision 0032), but nothing came back in, there were no threads, no attachments, no shared mailbox and no signature.

The cohort, read 2026-12-08 from each vendor's public pages (confirmed unless marked): Front and Help Scout offer shared inboxes, threaded two-way email, assignment and internal notes; Help Scout also states collision detection. AppFolio states a central inbox and text templates but no two-way threaded email. Entrata's Message Center states branded templates and read and unsubscribe reporting. Exclaimer manages central, directory-filled signatures with disclaimers but sits outside the mail. None states a shared inbox native to the operating record with central signatures recorded on every message. The full benchmark and spec are in `architecture/comms/EmailClientSpec_2026-12-08_v01.md` in the project files.

Trace: register F02.14 (unified inbox with routed tickets), F01.07 (Register-governed communications engine), F02.04 (prospect and lead CRM), F02.08 (consent); D17 v94 §14 retention classes; decision 0032 (consent per person, channel and purpose).

## Decision

- `comms.mailbox`: one shared mailbox per community (office@ its domain), and personal mailboxes for team members. Inbound mail arrives through SendGrid Inbound Parse at `/hooks/sendgrid/inbound/{key}`; SendGrid does not sign those requests, so the URL carries a secret (`UPP_SENDGRID_INBOUND_KEY`) and a wrong key is refused.
- `comms.email_thread`: messages group by their own reply headers (Message-ID, In-Reply-To, References), else by sender and subject within 30 days. Each thread has a status (Open, Waiting, Closed), an assignee and the record it is filed on. Only status, assignee and filing move; every move is audited.
- `comms.email` extends the `comms.message` row of channel email with sender, recipients, copies, reply headers and the signature version it carried. `comms.email_attachment` keeps files up to 25 MB with the message. `comms.email_note` keeps the team's notes, never sent. All append-only.
- A thread from a known address files itself on the resident, vendor or prospect; an unknown sender is filed later from the thread, or made a prospect in one step.
- Every email the team writes, new or a reply, is read by the fair housing wording check first (`upp.fairhousing.service.guard`, decision 0053, surface `message`), outside the send's own transaction, so held wording stays on the Fair Housing record and the email does not go.
- Outbound email goes through the same consent rules as every message: an opt-out of account email suppresses it, a required notice still goes, and the attempt stays on the record. Email is logged, not sent, until the SendGrid keys are set.
- HTML from outside is never rendered in the console: the text part is shown, and attachments are served as downloads, never inline.
- Signatures: `comms.signature_template` holds one in force for the portfolio and at most one per community, filled from `{name}`, `{title}`, `{phone}`, `{email}` and `{community}`, with an optional disclaimer. A template is never edited: publishing retires the last one, and every sent email names the exact version it carried. Each team member's title and direct line live in `comms.signature_details` (append-only, latest stands). A line whose placeholders are all empty is dropped.
- Every Email button on the console now opens New Email with the person filled in, instead of the device's mail app. The household's Messages card and timeline open the conversation.
- New screens: Email (mailboxes, folders Open, Waiting On Them, Assigned To Me, Not Yet Filed, Closed, Everything; search across names, addresses, subjects and words), one conversation (messages, attachments, notes, reply with signature preview, assign, status, file), New Email, Signatures. New features `comms.inbox` (View, Add, Edit) and `comms.signatures` (View, Add), granted where `comms.messages` is; publishing a signature is for roles given Add on Signatures.

## Rulings held for the owner's veto

1. "Signatures" is read as centrally managed email signatures; lease e-signing already exists (decision 0011).
2. One signature for everyone at a community, filled from each person's details; no one writes their own.
3. Everyone with View on Email at a community sees its shared mailbox, every thread and every note.
4. Read receipts are not built: they track residents without consent.
5. Outside HTML is shown as text only, and attachments only as downloads.
6. Threads fall back to sender and subject within 30 days, because the provider may replace our Message-ID.

## Not in this PR

Saved replies and AI-drafted replies (with the platform AI thread), collision detection, response clocks, calendar invitations, and connecting an existing Microsoft 365 domain are next stages in the spec.
