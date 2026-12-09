# 0052. Every phone call recorded and transcribed, on the record of the person called

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner directed (2026-12-08) that all phone calls are recorded and transcribed, and that all fair housing rules are complied with. Main could note a call by hand (decision 0032) and transcribe a voice note on our own servers (decision 0051), but a call itself left no recording, no words, and no proof of what the caller was told about recording. Calls with vendors and prospects had no home at all.

The cohort, read 2026-12-08 from each vendor's public pages (confirmed unless marked): Aircall records every call automatically, pauses and resumes, transcribes and summarizes, searches across transcripts, and offers an optional pre-call announcement on outbound calls; Dialpad offers pause and resume, AI recaps, PII redaction and retention controls, and leaves recording notices to the customer; Knock (RealPage) sells call intelligence for leasing teams; EliseAI's VoiceAI logs voice recordings and transcripts to the CRM. None of them states that it plays a notice on every call by default, keeps the notice and the governing law with each call, or keeps every version of a transcript. The full benchmark and spec are in `architecture/comms/CallRecordingSpec_2026-12-08_v01.md` in the project files.

Trace: register F01.07 (communications), F01.17 (contact center), F02.15 (prospect follow-up); D17 v94 §14 retention classes (resident and prospect records); the jurisdiction rules library (F13.06).

## Decision

- Every call through the platform hears the same notice before anyone speaks on the recording: "This call with [community] is recorded and transcribed so that we both have an accurate record of what we discuss. If you would prefer it not be recorded, just say so." Outbound, the platform rings the team member, then the person, and plays them the notice before they are connected; inbound, a call to a community line hears it before the office rings. Recording starts at the answer, so the notice is on the recording itself.
- `comms.call` keeps, per call, the property's jurisdiction, whether its law asks every party's consent (from `governance.jurisdiction_rule` topic `call.recording_consent`), the exact notice played and whether recording was on. Append-only.
- `comms.call_recording` keeps the audio as recorded, from the provider or uploaded for a call made another way; `comms.call_transcript` keeps every version of the words (machine or typed; the latest is shown). Both append-only, like voice notes.
- Transcription runs on our own servers with the same Whisper engine as voice notes (decision 0051): no caller's voice leaves the platform. Card numbers and Social Security numbers said aloud are withheld from the machine words.
- A caller who asks not to be recorded: the team member stops the recording from the call's page (Twilio stops the live recording), the request is kept in `comms.call_stop`, and what was said before it stays (the caller had heard the notice).
- Calls from numbers we do not know are kept and filed afterwards on a resident's, vendor's or prospect's record (`comms.call_filing`, append-only); a new caller can be made a prospect in one step.
- Every Call button on the console (household, vendor, purchase order, invoice, equipment, dashboard contacts) now opens Place A Recorded Call instead of the phone's dialer. Calling from a personal phone can still be noted by hand, and its recording added.
- New screens: Calls (the log, filtered by record and searchable by what was said), one call (recording, words, corrections, the notice and the law, filing, stop recording), Place A Recorded Call; Calls cards on the household and the vendor. New feature `comms.calls` (View, Add, Edit) granted wherever `comms.messages` is.
- Telephony is simulated until a provider is contracted: placed calls are written on the record and nothing rings. With the Twilio keys set (decision 0032), the same code places real calls; `/hooks/twilio/voice`, `/notice` and `/recording` answer the provider.

## Rulings held for the owner's veto

1. One notice on every call in every state, rather than a notice only where the law asks every party's consent. The strictest states (California, Florida, Washington, Pennsylvania and others) need it, Michigan's rule for participants is unsettled, a call can cross state lines, and one standard for every caller is the fair housing posture.
2. The consent library is seeded from the Justia 50-state survey (read 2026-12-08) as `inferred`, counsel review pending, and is a record of the law each call was made under, not a switch: no call skips the notice.
3. Callers are never scored or classified by voice, accent, sentiment or language. Transcripts are kept in the language spoken.
4. After a stop request, the part recorded before it is kept.
5. A live call to a person who opted out of account calls is not placed (recorded as not placed, like a suppressed message).
6. Recordings follow the retention class of the record they are filed on (resident or prospect, D17 §14). No separate class is created. Twilio's own copy of each recording should be deleted after we fetch it once a provider is contracted.
7. Recordings are seen by every team member with View on Calls at the property; residents do not see recordings in the portal yet.

## Not in this PR

AI summaries, suggested replies and an AI voice agent belong to the platform AI thread, which reads these tables. Pause and resume (as opposed to stop), redaction of the audio itself, and a resident's own view of their calls are next stages in the spec.
