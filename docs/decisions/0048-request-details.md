# 0048. Request details: coming in, best times, photos, voice notes with transcripts, and the rating link

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

Elevated Living's maintenance requests carry a category, photos, entry permission and a preferred time, and every closed job asks for a rating (teardown E04 and E05, `research/resident-apps/ElevatedLivingHappiNestTeardown_2026-12-08_v01.md`). Main had the request, its clocks and its status, but none of the access details, no resident photos, and no rating from the request itself. Third PR of the absorption queue in `architecture/ElevatedLivingHappiNestCoverage_2026-12-08_v01.md`.

Trace: register F06.04 (resident service requests) and F11.11 (satisfaction); D16 v80 (maintenance status among the few app messages); D02 v157 §06 (the clocks, untouched here).

## Decision

1. **`service.issue_access`** (migration 0043): entry (`may_enter`, `call_first`, `be_home`), best times (weekday mornings, afternoons, evenings; Saturday mornings), pets, and a note for the technician. Append-only; the latest row is in force (`service.issue_access_now`), so the record shows what the resident had told us when the technician arrived. The resident who reported the request adds rows while it is open or in progress; the team reads it in scope.
2. **The resident's own photos**: up to three "before" photos on their own open request, through new reporter policies on `service.issue_photo`. They are shown apart from the visit's own before photos, so the technician's photo step still stands (decision 0021).
3. **Where it shows**: the resident's request form and request page (with "Change" while open), the team request (a Coming In card first in the side column) and the field phone (above the steps).
4. **Voice notes with transcripts** (owner, 2026-12-08: "service issues should include pictures, voice recordings, transcriptions so there is no miscommunications"). `service.issue_voice` keeps each recording as made (WebM, Ogg, MP4, M4A, AAC, MP3 or WAV; up to 25 MB and ten minutes); `service.voice_transcript` keeps its words, by the engine or typed by a team member, append-only with the latest shown beside the recording. The resident records with the request or adds one while it is open (and may speak instead of typing); the team adds notes and before or after photos from the console; the technician records on the field phone. The browser records in place where it can (MediaRecorder; `microphone=(self)` and `media-src 'self' blob:` in the headers), and takes a recording file elsewhere.
5. **The rating on every closed job is the service survey** (decision 0039), not a second question. The resident's request page links to its open service survey.

## Rulings held for the owner's veto

- The form preselects "Call me first" when a resident says nothing else; with no details at all the team reads "Call before you go."
- Best times are four fixed windows, not a free calendar, until scheduling (E06) exists.
- Three photos per request from the resident; 15 MB each, as for field photos.
- A refused photo never loses the request: the request is recorded and the resident is told one photo could not be added.
- Transcription runs on our own servers with open-source Whisper (faster-whisper, model at `UPP_WHISPER_MODEL`), so no resident's voice leaves the platform. It is an outside model, not an outside service; installing it is a deployment step (E06). Until then, and wherever it fails, a note waits for its transcript and a team member may type one, shown as typed and by whom.
- Until the job runner (E06) exists, a note is transcribed when it is saved.
- Three voice notes per request from the resident; the team and the field phone are not capped.
- A correction to a transcript is a new row; the earlier words stay on the record.
- No gate or door codes in the note field's guidance; a code belongs to the access rail (queue item 11), not free text.
