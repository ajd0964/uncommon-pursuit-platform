# 0013. Inter on every screen; serif only for the brand mark and welcome moments

Date: 2026-12-07. Status: accepted on the owner's direction.

## Decision

The owner, walking the MVP+ on 2026-12-07, questioned whether serif type suits the
platform ("i am not sure if serif fonts make sense") and approved the recommendation that
followed: Inter on every screen, headlines included, with a serif kept only for the brand
mark and a few resident welcome moments ("yes", 2026-12-07). This supersedes option C of
decision 0011 (Playfair Display headlines with Inter for the interface).

## Departure from the canon, noted

D14 Brand Identity Standards v64 sets a serif-only type system, and D16 v80 §05 carries a
serif web type stack. Decision 0011 already departed from it for interface text; this
decision departs further, for headlines too. The owner's explicit direction governs and the
departure is recorded here. Print and brand documents governed by D14 are untouched.

## What changed

- `--display` is Inter at weight 600 with tracking of -0.025em: one set of tokens in
  `upp.css`, so the ruling is a one-place change.
- `--serif` (Playfair Display, self-hosted) is used only by `.brandmark` and `.serif`:
  the sign-in welcome ("Welcome home."), the resident's greeting on their home screen, and
  the welcome after the last signature on a lease.
- Every other screen, the team console, the resident portal and the detail screens of
  decision 0012, reads in Inter.
