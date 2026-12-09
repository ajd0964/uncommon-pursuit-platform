# 0063. Two-step sign-in on every door: authenticator setup, recovery codes, Security screen, office reset

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner asked on 2026-12-09 to "add TFA to the platform". The platform already checked a TOTP code at sign-in (decision 0004) and every account is created with `mfa_required` on, but no door let a person set an authenticator up, so an account that required it could not sign in at all, and the demonstration turned it off. There was no fallback for a lost phone and no way for a person to see who had signed in as them.

The doors that exist today are the team console (with field operations) and the resident portal. The guest, owner, investor and vendor doors are frames only (decision 0040); they sign in through the same `/sign-in` and inherit everything here when they are built. The API's interactive sign-in belongs to the API thread and calls the same `sign_in`.

Trace: D16 Security Standards ("Two-factor authentication is available for all resident-facing accounts"); NIST SP 800-171 Rev 2 3.5.3 (multi-factor authentication) and 3.5.4 (replay resistance), as mapped in `architecture/security/DefenseGradeSecuritySpec_2026-12-09_v02.md`; decision 0062 (lockout and the sign-in trail). Register function F01.05.

## Decision

1. **Setup at the first sign-in.** When the password is right and no authenticator is confirmed, the person goes to Set Up Your Second Step with a QR code (an SVG drawn on the server; no outside service sees the key) and the setup key written out. A ten-minute enrolment ticket, signed with the web secret and scoped to `/sign-in`, carries them between the password and the first session. A wrong code counts toward the lockout. The first good code confirms the authenticator, retires any older one and signs them in.
2. **Recovery codes.** Ten single-use codes of twelve characters (60 random bits each, from an alphabet without 0, O, 1 or I) are shown once after setup. Each is kept only as a PBKDF2-HMAC-SHA256 hash. The sign-in code field takes a six-digit code or a recovery code; case, spaces and dashes are ignored. Using one is logged. New codes replace every unused code and need a current six-digit code.
3. **The Security screen** (`/security`, linked from the resident Account page and the console's sidebar foot): whether the second step is on and how many codes are left, Issue New Codes, Sign Out Everywhere Else, and the person's last 20 sign-in events with time, browser and address.
4. **Office reset for a lost phone.** On a household's page, Portal Sign-In shows each person on the lease who has an account, whether it is locked, and two actions: Release Lock and Reset Second Step. Reset retires the authenticator and codes and ends their sessions, so they set up again at the next sign-in. Both are logged with who did it. A team member cannot reset their own second step. The new feature `residents.sign_in` ("Portal Sign-In Help") gates them; Property Manager and District Manager hold it through `residents.*`.
5. Migration 0058: `identity.recovery_code` (sign-in role only), new `auth_event` kinds, and the functions `my_sign_ins`, `my_second_factor`, `end_my_other_sessions` and `reset_second_factor`.

## Rulings held for the owner's veto

- The second step is required on every account, residents included, as the schema's default already said. D16 says it is "available" for resident accounts; requiring it is stricter, and passkeys (next PR) bring it down to one touch.
- The office resets a second step only after confirming who it is speaking with in person or on a call placed to the number on file. The screen says so; the platform cannot check it.
- Ten recovery codes; a new set needs a current code from the authenticator, not a recovery code.
- Times on the Security screen show in UTC until the person's own time zone is on their record.

## Not in this part

Passkeys (WebAuthn), which the security spec makes the team default, come next as their own PR. Text-message codes are not offered: a SIM swap or an intercepted message can hand them to someone else.
