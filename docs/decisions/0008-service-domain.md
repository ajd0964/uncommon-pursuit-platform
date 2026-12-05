# 0008. Service: issues, clocks, recovery and the Lineup

Date: 2026-12-05. Status: accepted for Phase 1, subject to the owner's veto.

## One record for every need

Every request, complaint, incident report or rights request is one `service.service_issue`,
whatever channel it came through, with the person's own words kept beside the team's
summary. When it is recorded, the database looks up the category's canon standard in force
on that local date (decision 0005) and fixes both clocks on the row: the response clock and
the resolution clock from the D02 v157 §06 Response Time Standards table. The clocks and the
reporting time cannot be changed afterwards, so a late response cannot be made on time by
editing the record. `service.issue_clock` shows what is late; the Lineup brief lists it.

**Same day and same evening** both resolve to the end of the local day in the property's
time zone (ruling held for the owner's veto). Clocks run on the wall clock, not on business
hours, because the canon's table states none.

A resident may report an issue through the app or portal and sees only the issues they
reported. Their report is stamped when it arrives and cannot be backdated. Team members see
the issues at the properties where they hold a role in force (decision 0004).

## The Recovery Sequence

D02 v157 §06 sets five steps: acknowledge without defense, apologize with specificity, act
immediately, leave something behind, follow through and confirm satisfaction. The database
holds them in order, requires the apology to name what went wrong, requires a named owner and
a committed time before the act step is recorded, and counts the case as complete only when
the person's confirmation is recorded in their own words. The case is reviewed at the next
Daily Lineup, which the database refuses before confirmation.

## The Authority Principle

The per-incident guidelines ($100 front desk, $250 maintenance technician, $500 General
Manager, $1,000 on-call emergency) are rows in `governance.standard`. The canon calls a
guideline a documentation trigger, not an authorization gate, so the platform never refuses
a gesture for its size. A gesture over the guideline must carry the judgment behind it, and
the database writes that judgment to the daily log in the same act. The overages appear in
the next Lineup brief.

## Keys after the punch list

The move-in punch list is due 48 hours before the start of move-in day, local time, and keys
are handed over only when it is 100% complete (D02 v157 §06). The database refuses a move-in
event for an agreement whose punch list is not complete.

## Incidents and the Lineup

Incident report clocks come from the standards seeded from D02 §18 and §22: 2 hours for a
suspected data breach and for notice of a threatening interaction, 24 hours for a written
report, 48 hours for the post-crisis check-in. Every clock runs from discovery. The Daily
Lineup records its five elements, rotates the Seven Standards S1 to S7, and writes the senior
team member designated on shift to the daily log, as D02 §06 requires.

## Not yet built

Dispatch and routing, vendor portal access enforcement beyond the bounded window on the
work order, notifications on each clock, and the emergency contact tree.
