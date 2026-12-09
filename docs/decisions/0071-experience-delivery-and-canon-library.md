# 0071. Experience Delivery and the Canon Library: the canon's own words, never a paraphrase

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner's standing direction (2026-12-09): the primary mission is the delivery of the experience. He approved an Experience Delivery page in the system on one condition, the canon's own words, never a paraphrase. The page sets out Our Conviction, the Credo, the Seven Standards, the Five Emotional Signatures and the audience experience documents. Each is linked to the platform features that deliver it, so anyone can see how a screen serves the experience.

That needs the governing canon documents inside the platform as read-only, versioned text with their source. The same store lets the team copilot cite the canon by section (decision 0059 held canon answers until the canon was loaded).

Trace: D01 (Our Conviction, the foundational declaration); D02 §02 (the Credo and the Seven Standards, canonical home) and §21 (the Five Emotional Signatures, canonical home); D03 to D11 (the audience experience documents). Register functions F10.02 (training: the standard a team member carries) and F11.03 (Emotional Signature evidence). Register v04 has no function for a canon library. Adding one is logged for register v05.

## Decision

1. **The canon library** (migration 0067, schema `canon`).
   - `canon.document` holds one row per document version: code, version, date, the title block, the source file name and its SHA-256.
   - `canon.passage` holds every paragraph of that version in order, with its section, the headings above it and its style.
   - Both tables are append-only. A new version is a new row, and the current version is the highest one loaded (`canon.current`). Earlier versions stay readable.
   - Row-level security lets team members read the canon. A resident, guest or vendor session reads none of it, because the canon is marked Confidential.
2. **The reader** (`upp.canon.docx`) uses only the standard library. It keeps every paragraph's exact characters.
   - Bold and italic are not carried; the words are.
   - A table row is kept as one passage, its cells joined by " | ".
   - The classification line ("Confidential · date") and the file-name footer are marked `meta`. A page or a search never takes them for doctrine.
   - Checked against the 26 Artifacts-root documents on 2026-12-09: every one of their 6,152 non-table paragraphs matched a separate pandoc conversion word for word.
3. **Loading** happens in the console (Canon Library, Principal only through `admin.canon`) or from a folder (`python -m upp.canon <Artifacts root>`). The folder loader reads the folder's own .docx files and never a subfolder, so never Archive.
   - Only a file named as a canon document is taken: `D02_UncommonPursuitPlaybook_2026-08-29_v157.docx`. A `PROPOSED_` draft is refused.
   - An older version than the one loaded is refused.
   - A changed file under a version number already loaded is refused.
   - A file already loaded is noted, not loaded twice.
4. **No canon text in the repository.** The code holds only locators: document, section, heading, and for a single sentence its opening words. The page reads the words from the loaded current version. If that version no longer carries a heading, the page says the passage is not in the loaded version and shows nothing in its place.
5. **Experience Delivery** (`/team/experience`, first in the rail, every team role reads it).
   - It shows Our Purpose and Our Promise, then each of the Seven Standards with its card text and its "In practice" sentence.
   - It shows each of the Five Emotional Signatures in the canonical listing order.
   - It shows the six audiences: Our Conviction's sentence for each, the documents that govern them, and their door's features.
   - It ends with the Daily Affirmation and the whole of Our Conviction.
   - A coverage strip counts how many Standards, Signatures and audiences have a live feature.
6. **Traces** (`upp.canon.experience.TRACES`) link each Standard and Signature to catalog features. Each trace names the canon passage that makes the link, and the page links to it.
7. **Canon Library** (`/team/experience/canon`) offers Postgres full-text search over the current versions, the document list with each file's fingerprint, and a reader for every version with section anchors (`#p<ordinal>`).
   - `upp.canon.store.search` and `cite` are the citation interface for the team copilot.
8. **The API.** `experience.delivery` and `admin.canon` join the API plan under API-9 (Administration, AI and fair housing, decision 0069), so the read-only library reaches the API with the copilot it serves. Loading stays the Principal's alone there too.

## Rulings held for the owner's veto

- The canon's text stays out of the repository and is loaded into each environment from the Artifacts root. The documents are marked Confidential, and this keeps the page on the current version without a code change.
- Loading is the Principal's alone. The Platform Administrator role does not get it.
- Guest and Owner show "No canon document" in plain words. The proposed Guest Experience (D25) is held for counsel and is not canon, so nothing from it is shown.
- The trace list is the platform's reading of the canon. It stays modest on purpose. Create a Mutual Impression and Feels Like Home have no live feature today, and the page says so.
- Catalog door features stand for each audience's own experience. For team members, Team Members And Access and the Daily Lineup stand in until D08 to D11 features exist.
- The TE protocols at the Artifacts root load like any other document. They were not part of this first load.
