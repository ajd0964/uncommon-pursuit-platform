# 0073. A filed document opens only for the roles of the feature that owns it

Date: 2026-12-10
Status: accepted (owner's ruling on the decision card, 2026-12-10).

## Context

Decision 0040 left filed documents open to every team member at the property, under
row-level security only. The QA pass (decision 0072, finding M4) found that a housekeeper or
maintenance technician who had a document's link could open a signed lease, a bank statement,
a Rent Manager tie-out or a close package. The owner ruled: limit filed documents to the
roles whose feature owns each kind.

## Decision

1. **Each kind of document has an owning feature**, read from where the document is filed:
   a lease version or a document linked to a lease is Leases (`leasing.leases`); a close
   package is Month-End Close (`acct.close`); a bank statement is Bank Reconciliation
   (`acct.bank_rec`); a Rent Manager export for the parallel run is Trial Balance
   (`acct.trial_balance`); a deposit settlement statement is Security Deposits
   (`acct.deposits`); an inspection report is Inspections (`service.inspections`); an
   incident report is Incidents (`service.incidents`). A document of no known kind belongs to
   the property record (`portfolio.properties`).
2. **`/team/documents/{id}` refuses (403) a caller without View on that feature**, whatever
   link brought them there. Row-level security still limits documents to the caller's
   properties.
3. **Screens stop linking what the viewer cannot open.** The household's documents, its
   timeline, the lease page's document list, the community's Documents card and the activity
   trail list only documents the viewer may open; an audit-trail line about one they may not
   open stays, without its link, so the record of the change is not hidden.

## Ruling held for the owner's veto

- A document of no known kind is opened with View on the property record.
