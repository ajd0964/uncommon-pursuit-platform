# 0004. Privacy controls: sessions, row-level security by property, sealed secrets

Date: 2026-12-05. Status: accepted for Phase 1, subject to the owner's veto.

## Why

D16, The Digital Experience Standard (v80, read 2026-12-05), §08 sets the rule: "Resident
data is accessible only to team members who need it to serve the resident", and "System
access is role-based, audited quarterly, and ended at close of business on the departing
team member's last day." The D16 §03 evaluation (stage 1 authorized 2026-12-05) makes three
controls conditions of the Kingsbrook launch: row-level security (enabler E01), encrypted
second-factor secrets with a secret store (E02), and a secret ledger salt per environment.
This change builds all three. Migration 0008 holds the database half;
`tests/test_privacy_controls.py` is the evidence.

## Decisions

**Identity reaches the database through a sign-in, not a claim.** A successful sign-in
writes `identity.app_session` holding the SHA-256 digest of a random token and returns the
token once. Row-level security reads the person from that token
(`governance.actor_party()`), and only while the session is live, the account enabled, the
person unmerged and at least one of their roles in force. A connection that sets no token,
or a forged one, sees no person, space, dossier entry or ledger row. A setting that merely
named a person would have let any code path widen its own scope.

**Scope is the property.** `governance.team_entities()` is the set of entities at which the
acting person holds a `team_member` role in force. A team sees the people who hold or held
any role at those entities, or were first registered there; their spaces, homes, claims
and placements; and their entities' books. A team may only register people, spaces, homes
and roles inside that scope. Scope is granted explicitly per entity: a role at a parent
company does not reach its properties. That is the narrower reading of D16 ("only team
members who need it") and is held for your veto; widening it to descend the ownership tree
is a one-function change.

**A person sees their own record, not the team's notes about them.** A resident signed in
sees their own party row, roles, contact points and consents. The dossier is readable only
by the property team. A person's access to what is held about them is a data-rights
request (F02.08, Phase 1), handled and logged as D24 requires, not a direct read.

**Three database roles.** `upp_app` (the doors) is subject to every policy and cannot read
password hashes, second-factor secrets or session digests, even for rows it may see.
`upp_auth` (sign-in) alone reads those, and nothing else. `upp_ledger_writer` keeps its
Phase 0 rights. The table owner runs migrations and system batch jobs (the rent run) and is
not subject to policies; batch jobs move to a dedicated role with the deployment enabler
(E06).

**Second-factor secrets are sealed.** `upp.crypto` seals each TOTP secret with AES-256-GCM
under the active key of a key ring, bound to its account through the associated data, so a
sealed secret copied to another account will not open. The database refuses any secret
without the seal marker. Keys rotate by putting a new key first and running
`reseal_totp_secrets`; the old key can then be removed.

**Secrets come from a secret store, and the platform fails closed.** `upp.config` reads
`UPP_<NAME>` or the file named by `UPP_<NAME>_FILE` (mounted-secret convention) until E06
wires a managed store. Unless `UPP_ENV` is `development` or `test`, a missing data key, the
published development key, a missing ledger salt, the library's public default salt or a
salt under 32 characters stops the process. An unset `UPP_ENV` means production.

**The ledger salt.** The library seeds its line hashes with a salt that ships publicly in
its `config.toml`. The platform's own chain (decision 0002) does not depend on it, but the
library's hashes are only a tamper signal if the salt is secret, so `ledger_engine()` sets
it from `UPP_LEDGER_SALT` before any posting.

## Rulings held for the owner's veto

1. Scope is explicit per entity and does not descend the ownership tree.
2. A sign-in lasts 8 hours (one shift) before the person signs in again. The doors'
   refresh flow arrives with the service API (E03).
3. Past residents stay visible to their property's team (deposits, alumni care under D16
   §08's alumni record exception); D24 inactivation narrows what the dossier shows.

## Not yet done

Field-level limits by role within a property (D16's example: the technician sees the
morning-appointment preference, not employment details) arrive with the dossier audience
views (F02.02). The quarterly access audit report arrives with the governance audit
(F01.13). Agreement and service tables receive the same policies as they are built.
