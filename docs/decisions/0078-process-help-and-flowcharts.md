# 0078. Process Help: a swimlane chart for every process

Date: 2026-12-11
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

On 2026-12-11 the owner asked for "graphical flowcharts for each process, as well as a user
manual". Shown a sample of the seven-stage payables flow, the owner chose (card,
2026-12-11) swimlane charts that live both in the user manual and inside the platform.

The Operational Formatting Standard governs the manual (format routing: operating manual
and training material). Its native diagrams draw a straight flow of at most ten steps or a
decision tree of at most four levels (OFS Section 13). They cannot show who acts, an
approval by a second person, or a return path. Those are the parts of AP, the close and
service that a reader most needs to see.

## Decision

1. **A chart is data, tied to the code.** Each process is a `Flow` in `upp.help.flows`.
   It names its lanes (who acts), its steps and decisions, and the arrows between them.
   Every step the platform performs names its function as `module:function`. The tests
   import each one, so a chart cannot outlive the code it describes. Each flow also
   carries a summary, the rules the platform enforces, its basis (decisions and canon
   sections) and related processes.
2. **One engine, two looks.** `upp.help.chart` lays out the lanes and routes every arrow
   at right angles. For each arrow it picks the path that crosses no box, runs along no
   other arrow and turns the fewest times. The `app` look uses classes only, styled by
   console.css, because the console's content security policy forbids inline styles.
   The `ofs` look writes the OFS Section 13 diagram values as attributes for the manual:
   white boxes with a 0.75 pt Dark Blue border, a 1 pt Dark Blue decision box, Medium Gray
   connectors and branch labels, and Palatino Linotype.
3. **The tests hold every chart to a clean drawing.** No arrow crosses a box it does not
   join. No label sits on a box. Every word fits its box. Every box but a start is
   reached, every box but an end leads on, and every decision branches at least two
   labelled ways.
4. **Process Help in the console.** `/team/help` lists the processes a person can open,
   grouped as in the manual. `/team/help/{key}` shows the chart, a Step By Step table,
   the rules and the related processes. A chart opens with View on the feature it belongs
   to (404 for no such process, 403 without the right). Every screen a process is worked
   on shows a How This Works link to its chart. The rail gains a Help section open to
   every team member, like Today.
5. **Coverage.** 50 processes in eight groups, from main at `60bac09`. Autopay (draft
   PR 64), the night audit, violations and utility billing get their charts when they
   merge.

## Rulings held for the owner's veto

- Lanes name the role that acts where the code requires one (the Principal above the
  General Manager's authority, a second approver, the certifier). Elsewhere they name the
  function (Accounts Payable, Maintenance Team), because each role's rights are set in
  the role editor.
- Process Help is open to every team member. Each chart checks its own feature.
- Assigning people to roles from a screen is not built (Team Members And Access is
  partial). The Roles And Permissions chart says so rather than drawing a step that does
  not exist.
