# 0015. Institutional palette and density for the console and portal (MVP+)

Date: 2026-12-07. Status: adopted on the owner's direction, with the rulings below held for
the owner's veto.

## Why

The owner set the palette and design direction by sharing a screen from Lodestone, an
internal TIR Equities application: "this is the color palette and design direction". It
supersedes the Soft Cream canvas and Burnished Brass action of D14 Brand Identity Standards
v64 as D16 Digital Experience Standard v80 §05 and §06 assign them, and it partly reverses
decision 0013 (Inter on every screen): record titles return to a serif, as the reference
shows. This is a departure from the canon on the owner's direction, noted here as the
operating instructions require.

## The palette, measured from the reference

Each colour was sampled from the screenshot's pixels, not estimated.

| Role | Colour | Use |
|---|---|---|
| Plum | #2A0F47 | header bar, page and record titles, primary action, strongest badge, active rail entry |
| Plum, deep | #210B3A | search field on the header bar |
| Plum, mid | #583C74 | second badge tone |
| Plum, soft | #988CA9 | link underlines, rules on plum, third badge tone (never small text on it) |
| On plum | #D7D0E1 | secondary text on the header bar |
| Workspace | #FFFFFF | page background |
| Panel | #F5F3EF | rail, filter bar, table heads, quiet cards |
| Rule | #E1DED7 | borders and dividers |
| Ink | #1A1A1F | body text and figures |
| Meta | #6A666F | supporting text, counts |
| Label | #7A6850 | small-caps labels (see ruling 1) |
| Gold | #C4AA6C | attention marks only (site map: owes), never text |
| Negative | #B63831 | negative values only, never an error state |

## What changed

- A plum header bar on every screen with the community's name as a serif wordmark, and on
  desktop the signed-in team member, the site and household counts, and a search field.
- The desktop rail is the panel grey, grouped under small-caps section labels (Operate,
  Community, Books), with right-aligned counts beside Requests, Residents, Home sites and
  Open balance. The counts are the figures those screens open to. Open balance and Trial
  balance join the rail.
- Residents and Home sites carry a filter bar (small-caps labelled selects, a search field
  and Reset) and a dense table whose columns sort with a click or the keyboard
  (`static/console.js`, served from 'self' under the strict CSP; the screens work without
  it). Residents gains a table on desktop; the phone keeps its list.
- Page and record titles are Playfair Display in plum; tables, labels and figures stay in
  Inter with tabular figures. Cards are squarer (6 px radius), tighter and denser; the
  console runs at 14 px on desktop.
- Credits show in red in parentheses, the reference's convention for negative values.
- The dark band and the flash use plum; primary actions are plum with white text.

## Rulings held for the owner's veto

1. Small-caps labels use #7A6850, one step darker than the reference's #877459, because
   #877459 is 4.06:1 on the panel grey and fails WCAG 2.1 AA for small text (D16 requires
   AA). #7A6850 is 4.83:1. The difference is barely visible.
2. White text is never set on plum-soft #988CA9 (3.15:1); that tone is kept for rules and
   underlines.
3. Gold marks the home sites that owe on the site map, with ink text on it, rather than
   the reference's star use, since the platform has no rating to star.
4. Red is used only for negative values, never for an error or a warning; guidance stays
   in words, as D16 asks.
