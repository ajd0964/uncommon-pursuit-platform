# 0024. Field mode: the move-in punch list and recovery in the field (MVP+)

Date: 2026-12-07. Status: adopted on the owner's approval of the field operations design
(2026-12-07), with the rulings below held for the owner's veto.

## Why

This is field PR 4 of 4 on the approved design (FieldOperationsAudit_2026-12-07_v01, mockup
screens 3 and 5). Decision 0008 enforces both rules in the database. The move-in punch list is
due 48 hours before move-in, and keys are refused until it is 100% complete. The Recovery
Sequence runs in five steps, in order. Until now no team member had a screen for either. The
cohort's field apps carry work orders, inspections and make-ready subtasks. None of the pages
read shows a recovery path or a gesture guideline at the point of service. This change puts
both in the technician's hand.

## What changes

- **Punch list, item by item** (`/field/punch/{id}`, opened from field Today). The 22 items
  are grouped by area: Interior, Kitchen, Bath and Exterior. `service.punch_item` and
  `service.punch_mark` (migration 0022) record them. Items are created on first use, and the
  inspection's counts follow its items. Each item is marked done in one tap or with its
  photo, and a done item can be reopened. Marks are append-only and the latest stands.
- **Keys at 100%.** When the last item is done, the inspection is complete and closed. Only
  then does **Hand over the keys** appear, and it records the move-in on the day the keys are
  handed over, in the asset's time zone. The database still refuses a move-in before the
  list is complete (decision 0008).
- **Recovery in the field** (`/field/requests/{id}/recovery`). A request past its clock
  offers Recovery at the top of its field page, and any open request can open one for an
  unhappy resident. The five steps run in order, and each opens when the one before it is
  recorded:
  1. Acknowledge, without defense.
  2. Apologize, naming what went wrong (at least ten characters).
  3. Act now: the holder owns it and names a time.
  4. Leave something behind: a gift card, a credit on account or another gesture, with its
     amount.
  5. Follow through: the resident's confirmation in their own words.
- **The guideline is shown, never enforced.** Field mode carries the maintenance technician
  guideline ($250 in the standards in force). A gesture above it needs the judgment behind
  it, which the database writes to the daily log in the same act (decision 0008).
- **Phone time.** The recovery steps and gestures now accept the time the phone recorded
  them, so they keep their order and their times through the offline queue (decision 0022).

## Traces

| Feature | Trace |
|---|---|
| Punch list 48 hours before move-in, keys at 100% | D02 §06 via decision 0008 |
| Recovery Sequence, five steps in order, own words | D02 §06 via decision 0008. Cohort gap. |
| Gesture guideline shown, judgment logged above it | D02 §06 Authority Principle via decision 0008. Cohort gap. |
| Item photos, make-ready subtasks | Cohort: Entrata Facilities, AppWork (FieldOperationsAudit) |

## Rulings held for the owner's veto

1. **The punch list is 22 items in four areas** for a manufactured home. A list planned with
   a different count takes the count of its items. Lists for other asset classes arrive with
   those assets.
2. **The move-in is dated the day the keys are handed over**, not the planned move-in day.
3. **Field mode uses the maintenance technician guideline.** A General Manager's guideline
   ($500) applies in the console once roles carry their authority code.
4. **A credit on account is recorded as the gesture.** Posting it to the resident's ledger
   stays an office step until gestures post through the books.
5. **The holder owns the recovery when acting.** Assigning it to someone else stays in the
   console.

## Not in this change

Dispatch across technicians, the vendor portal, notifications on each clock, the emergency
contact tree, parts inventory, and hospitality housekeeping (FieldOperationsAudit, "Not in
this pass").
