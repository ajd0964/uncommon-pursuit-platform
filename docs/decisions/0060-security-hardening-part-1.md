# 0060. Security hardening, part 1: FIPS-approved password hashing, lockout, sign-in audit, session limits

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner directed on 2026-12-09 that the platform have "DoD level encryption and security". The security spec of the same day (`architecture/security/DefenseGradeSecuritySpec_2026-12-09_v01.md`) reads that as the controls behind DoD-grade systems: FIPS 140-3 validated cryptography and the NIST SP 800-53 / SP 800-171 control families that CMMC Level 2 assesses. A formal certification is the owner's decision and is not assumed here.

This PR closes the gaps the spec found in sign-in and sessions, which need no outside vendor:

- Passwords were hashed with scrypt. scrypt is not a FIPS-approved algorithm. PBKDF2 (NIST SP 800-132) is, and OWASP's Password Storage Cheat Sheet gives PBKDF2-HMAC-SHA256 at 600,000 iterations where FIPS 140 compliance is required (read 2026-12-09).
- No password policy existed. NIST SP 800-63B-4 section 3.1.1.2 sets 15 characters for a password used on its own, at least 64 accepted, no composition rules, and a blocklist of common, expected or compromised values (read 2026-12-09).
- Failed sign-ins were not limited (SP 800-53 AC-7), not logged (AU-2, AU-3, AU-12), sessions had no idle limit (AC-12; SP 800-171 3.1.11), and one account could hold any number of sessions (AC-10).
- Nothing checked that production runs on a FIPS-validated module, or that the database connection is encrypted and verified.

Trace: D16 Security Standards ("Passwords are never stored in plain text"; "System access is role-based, audited quarterly"); D16 Technology Selection Standard, second question (privacy by architectural choice); D24 §12 (annual audit of access handling). Register enabler E01 (identity and access).

## Decision

1. **Password hashing** (`upp.identity.secrets`). New hashes are `$pbkdf2-sha256$600000$<salt>$<digest>`, 16-byte salt, 32-byte digest. scrypt hashes still verify and are re-hashed at the next successful sign-in; the database accepts both prefixes and nothing else.
2. **Password policy** (`password_problems`). At least 15 characters, at most 256; no composition rules; the whole password, lower-cased with spaces removed, is refused if it is on the bundled blocklist, repeats a pattern of one to four characters, is a counting or keyboard run, or is the sign-in name or the service's name. `create_account` enforces it.
3. **Lockout.** Three failed passwords or codes within 15 minutes lock the account for 30 minutes. A locked account is refused with the same answer as a wrong password, at the same cost. A team member releases a lock for a person in their scope through `identity.release_lockout()`, which is logged.
4. **Sign-in audit trail** (`identity.auth_event`, migration 0055). Every sign-in, refusal by reason, lockout, release, re-hash, session cap and sign-out, with the address and browser. A login that names no account is kept only as its SHA-256 digest. Append-only; written only through `identity.log_auth_event()`; neither door role can read it.
5. **Idle limit.** A team member's session ends after 15 minutes unused, a resident's after 30. The eight-hour absolute limit (decision 0004) stands. `governance.actor_party()` refuses an idle session; the doors record use through `identity.touch_session()`, at most once a minute.
6. **Session cap.** One account holds at most three sessions; a new sign-in ends the oldest beyond that.
7. **FIPS at start-up** (`upp.config.check_fips`). Production refuses to start unless the OpenSSL under `cryptography` is in FIPS mode, or `UPP_FIPS=off` is set for a deployment that is explicitly not federal. Development and test check only when `UPP_FIPS=on`.
8. **Database TLS** (`upp.config.check_database_tls`). Production refuses a database URL without `sslmode=verify-full`, except a Unix socket on the same machine.

The demo password became `welcome home to kingsbrook` to meet the policy.

## Rulings held for the owner's veto

- 15 characters for every account, team and resident alike, though NIST allows 8 where a second factor is used. One rule is simpler to explain and stricter.
- Three failures in 15 minutes, locked for 30 minutes and then released on its own. The DISA application STIG keeps the lock until an administrator releases it; an automatic release spares a resident a call to the office. A lock can be used to keep a known person out for 30 minutes at a time; the audit trail shows it.
- 15 idle minutes for team members, 30 for residents; three sessions per account.
- Production fails closed on FIPS mode unless `UPP_FIPS=off` is set deliberately.

## Not in this part

Envelope encryption under a managed key service or HSM, phishing-resistant sign-in (passkeys), a breached-password corpus, field-level encryption of further personal data, the security event pipeline, and the deployment controls (TLS 1.3 at the edge, network segmentation, backups) follow in the spec's queue. Each outside service needs its own D16 Technology Selection evaluation and the Principal's authorization.
