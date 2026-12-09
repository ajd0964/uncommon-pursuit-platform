# 0054. The AI foundation: one gateway, a person on every draft, a chained AI ledger and kill switches

Date: 2026-12-08
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner, 2026-12-08: the platform is to be at the forefront of the technology curve, using AI throughout to achieve The Uncommon Pursuit. The AI Strategy (`architecture/ai/AIStrategyMemo_2026-12-08_v01.md`) and its register of 55 features (`architecture/ai/AIStrategyRegister_2026-12-08_v01.xlsx`) set the order: first one foundation every AI feature goes through, then the features (AI-2 to AI-15). This is AI-1.

Trace: D16 v80 §03 Question 1 (technology gives the team better information and freed time, and never removes a person from a moment the canon gives to one) and Rule 5 (no system-generated language in front of a resident); D24 v15 §11 (no speculation or inference recorded: AI proposes, a person records), §09 (sharing) and §12 (audit); D07 §14 (a data processing agreement before any vendor touches resident data, the model provider included); D16 §11 (the Principal authorizes every third-party integration). Register functions F01.13 (audit trail) and F01.15. Register rows A01 to A05 and A52.

## Decision

1. **`ai` schema** (migration 0049).
   - `ai.feature`: the register, 55 rows seeded from `upp.ai.register` with level (L0 Insight 20, L1 Draft 24, L2 Bounded Action 6, Prohibited 5), register functions, canon trace and the PR that builds each.
   - `ai.switch`: the kill switch, append-only. One row turns a feature on or off at one property or at every property; a row with no feature stops all AI (and lifting that stop turns nothing on). `ai.is_on(feature, property)` is on only when all AI is not stopped, the feature is not off at every property, and it is on here or at every property. **Every feature starts off.** A Prohibited feature is refused by a trigger, not only by the screen.
   - `ai.prompt`: the prompt registry, append-only and versioned; every prompt names the canon section it applies. A changed prompt is a new version.
   - `ai.action`: the AI ledger, append-only and SHA-256 chained in one order under a lock, as `ledger.chain` is. It keeps a digest of what was sent, never the text sent; what came back; the Register findings; any escalation; tokens and cost. `ai.verify_chain()` names the first row that does not follow.
   - `ai.review`: one decision per draft, append-only: approved as written, edited (the final words kept beside the draft) or discarded. `reviewed_by` is required: no decision without a named person.
2. **`upp.ai`**, the one path every feature takes (`service.draft`):
   - refuses unless the feature is in the register, is a drafting level (L1 or L2) and is switched on at the property;
   - drops protected-trait fields and their proxies from the context (`guard.clean_context`), one list at every property (Founding Charter §07), aligned to the fair housing audit (`compliance/FairHousingAuditMemo_2026-12-09_v02.md`);
   - sends a sensitive moment (safety, health, accommodation, fair housing, legal, welfare) to a person **with no model call at all**, recorded as escalated;
   - pseudonymizes names, email addresses, phone numbers and account, card and Social Security numbers before the call and restores them after (`pseudonym.Pseudonymizer`);
   - calls the engine with the feature's registered prompt, runs the Register diagnostic on the draft (`register_check`), and writes the ledger.
   Nothing `draft` returns is sent anywhere.
3. **The gateway** (`gateway.py`): `AnthropicEngine` on the Anthropic Messages API (streamed, adaptive thinking), with the key from `ANTHROPIC_API_KEY` and never the repository. Where no key is set, as in development, tests and the demonstration, the `DemonstrationEngine` answers with a plain draft built from the request, so every screen and record works end to end with no outside call (the same pattern as the Whisper engine in decision 0051). The `anthropic` package is installed at deployment (E06), as `faster-whisper` is.
4. **Screens.** `/team/ai`, AI Drafts For Review (Insight): the drafts waiting, each editable in place with Approve As Written, Save My Edit and Discard; the AI ledger with its verification; 30-day figures. `/team/ai/controls`, AI Controls And Register (Administration): Stop All AI, and the 55 features with their level, canon, the PR that builds them and their state here and at every property.
5. **Access** (decision 0040 convention). Catalog features `ai.review` (VAE) and `admin.ai` (VAE: Add switches on or lifts a stop; Edit switches off or stops); guards `/team/ai/controls` and `/team/ai`; rail entries AI Drafts (count of drafts waiting) and AI Controls. Property and district managers decide drafts and can switch AI off or stop it at their property at once; switching on, and anything for every property, is the Principal's (D16 §11); the asset manager reads both.

## Rulings held for the owner's veto

- Claude through the Anthropic Messages API, with zero data retention requested on the account, and the platform's own tool loop. No Batch, Files API, MCP connector or Managed Agents on resident data, since they are outside zero data retention.
- `claude-opus-5-5` on every route until a measured evaluation and the owner's approval move a route to a smaller model.
- The ledger keeps a digest of what was sent, not the text, so the AI ledger holds no second copy of resident context; the draft and the final words are kept because they are what the team decided.
- Sensitive moments make no model call, rather than a model call with a warning.
- A Register finding is shown to the reviewer and does not block the draft; the person deciding is the one who fixes it.
- Managers can stop AI at once; only the Principal switches it on.
- Activation on real resident data waits for the data processing agreement (D07 §14), the written D16 §03 evaluation and the Principal's D16 §11 authorization. Until then, the demonstration engine and pseudonymized or demonstration data only. The build is not blocked.

## Next

- Done in AI-1b (2026-12-09): every draft passes `upp.fairhousing.service.guard` on the surface the feature names (message by default; one of the surfaces the wording log knows). Held words keep the draft out of the queue: the action is recorded as refused, with the guard's explanation, and logged in `fairhousing.wording_check`. Flagged words show to the reviewer as "Fair housing: ..." findings beside the Register findings. A person's edit must pass `floor()` before it is kept. `guard.clean_context` also drops any field `upp.fairhousing.wording.protected_field()` names, so the two lists cannot drift. The AI path never imports `upp.fairhousing.sealed`.
- AI-2 (team copilot), AI-3 (service intake), AI-4 (Register drafting), AI-5 (call and email intelligence over the communications suite's transcripts), AI-6 (accounting copilot) each call `service.draft` and add their prompts to the registry.
- The evaluation harness (paired fair housing tests and a grounding check run against each prompt version before it is switched on) lands with the first feature that drafts for a resident (AI-3 or AI-4).
