# 0064. Passkeys (WebAuthn) on every door

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner asked on 2026-12-09 for two-factor sign-in on the platform. Decision 0063 built authenticator-app codes and recovery codes. A six-digit code can still be read off a fake sign-in page and replayed within seconds. A passkey cannot: the browser signs only for the site's real name, and the private key never leaves the person's device. With user verification required, one touch proves both the device (something you have) and the person's fingerprint, face or device PIN (something you are or know). The security spec (`architecture/security/DefenseGradeSecuritySpec_2026-12-09_v02.md`, item S-3) puts passkeys next.

Trace: D16 Security Standards (two-factor for resident accounts); D16 Technology Selection Standard, third question (the resident should not feel they are using software: one touch instead of a password and a code); NIST SP 800-171 Rev 2 3.5.3 and 3.5.4. Register function F01.05.

## Decision

1. **Library.** `webauthn` (py_webauthn 2.8, BSD-3-Clause) verifies registrations and sign-ins. It runs inside the platform; no outside service sees a key or a sign-in, so it is a library dependency and not a third-party integration under D16 §11.
2. **Registration** from the Security screen, signed in, with a fresh six-digit code as a step-up check. The person names the passkey. Discoverable credentials and user verification are required. Only ECDSA P-256 and RSA PKCS#1 v1.5 with SHA-256 are accepted, both FIPS-approved. Attestation is not requested, so no device maker's identity is collected.
3. **Sign-in** with Sign In With a Passkey on the sign-in page: the device offers the person's passkeys for this site, so nothing is typed. It counts as both factors. Locked or disabled accounts, and people with no role in force, are refused the same way as with a password. A wrong signature counts toward the lockout (decision 0062).
4. **Replay and cloning.** Every challenge is single-use, five minutes long and bound to its purpose (and to the account, for registration). The signature counter must advance; a key that falls behind is refused as a likely copy.
5. **The origin** comes from `UPP_PUBLIC_ORIGIN` in production, never from the request's Host header, which a caller controls. Production with no origin set refuses passkeys.
6. **Removal and reset.** A person removes a passkey on the Security screen. The office's Reset Second Step (decision 0063) now also retires every passkey, since a lost phone may hold one.
7. Migration 0059: `identity.passkey` and `identity.webauthn_challenge` (sign-in role only), `my_passkeys`, `retire_my_passkey`, the new event kinds, and `reset_second_factor` extended.
8. The passkey buttons need JavaScript (`/static/passkey.js`, same-origin under the existing content security policy). Where the browser cannot make or use a passkey they stay hidden, and the password with a code works as before.

## Rulings held for the owner's veto

- A passkey with user verification signs in on its own, with no password.
- An authenticator app stays required before a passkey can be added, so every account keeps a second way in and recovery codes still work. Making passkeys the only second step for team members waits for the owner's word.
- Synced passkeys (iCloud Keychain, Google Password Manager) are accepted and shown as "synced to your other devices"; device-bound keys only would shut out most residents' phones.

## Not in this part

Passkey-first setup at the first sign-in, so a new resident can skip the authenticator app, waits on the ruling above.
