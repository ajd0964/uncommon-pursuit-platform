# 0074. Deletion is a permissions feature: Delete governs every destructive action

Date: 2026-12-10
Status: accepted (owner's ruling on the decision card, 2026-12-10: "deletion is a
permissions feature").

## Context

Decision 0040 required the Delete right only for actions whose address ends in retire,
remove, withdraw or revoke. The QA pass (decision 0072, finding M5) found that voiding an
invoice, cancelling a payment request, ending a vendor contact, cancelling or ending an
amenity booking and discarding a survey draft needed only Edit, so a role without Delete
could still undo records.

## Decision

1. **Every destructive action needs Delete.** An action that retires, removes, withdraws,
   revokes, voids, cancels, ends, discards, reopens, deletes or reverses a record needs the
   Delete right on its feature (`DESTRUCTIVE` in `upp.access.catalog`), checked on every team
   request before the route runs. Nothing is erased: Delete governs undoing, as decision 0040
   defined it.
2. **The role templates are unchanged.** Under them these roles lose these actions until the
   owner grants Delete in the role editor:
   - Property Manager and Maintenance Supervisor: void an invoice.
   - Accountant and Bookkeeper: void an invoice, cancel a payment request, end a vendor
     contact.
   - District Manager, Leasing Consultant and Community Ambassador: cancel or end an amenity
     booking.
3. **A test fails the build** if any of these addresses stops needing Delete.

## Ruling held for the owner's veto

- Closing a legal matter, handing over a package and returning a close task for rework are
  not destructive (they finish or route work, they do not undo a record) and keep needing
  Add or Edit.
