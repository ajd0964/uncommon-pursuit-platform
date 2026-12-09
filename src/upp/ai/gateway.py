"""The one path every model call takes (decision 0054).

Rulings held for the owner's veto: Claude through the Anthropic Messages API (zero data
retention requested on the account; no Batch, Files, MCP connector or Managed Agents on
resident data, since those are outside zero data retention), the platform's own tool loop,
and claude-opus-5-5 on every route until a measured evaluation and the owner's approval
move a route to a smaller model.

The key comes from the environment (ANTHROPIC_API_KEY), never the repository. Where none is
set, as in development, tests and the demonstration, the demonstration engine answers with
a plain, labelled draft so every screen and record works end to end with no outside call.
Activation on real resident data waits for the data processing agreement (D07 §14), the
written D16 §03 evaluation and the Principal's authorization (D16 §11)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

DEFAULT_MODEL = "claude-opus-5-5"
# US dollars per million tokens, input then output (Anthropic list price, 2026-11-03).
PRICES: dict[str, tuple[Decimal, Decimal]] = {
    "claude-opus-5-5": (Decimal("4"), Decimal("20")),
    "claude-sonnet-5-5": (Decimal("2"), Decimal("10")),
    "claude-haiku-5-5": (Decimal("0.10"), Decimal("0.50")),
}


@dataclass(frozen=True)
class Reply:
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0

    @property
    def cost(self) -> Decimal:
        pin, pout = PRICES.get(self.model, (Decimal(0), Decimal(0)))
        return (pin * self.tokens_in + pout * self.tokens_out) / Decimal(1_000_000)


class Engine(Protocol):
    name: str
    model: str

    def complete(self, system: str, prompt: str) -> Reply: ...


class AnthropicEngine:
    name = "anthropic"

    def __init__(self, api_key: str, model: str = DEFAULT_MODEL):
        import anthropic  # imported only where installed (the "ai" extra)

        self._client = anthropic.Anthropic(api_key=api_key)
        self.model = model

    def complete(self, system: str, prompt: str) -> Reply:
        with self._client.messages.stream(
            model=self.model,
            max_tokens=4000,
            thinking={"type": "adaptive"},
            system=system,
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            msg = stream.get_final_message()
        words = "".join(b.text for b in msg.content if b.type == "text").strip()
        return Reply(words, self.model, msg.usage.input_tokens, msg.usage.output_tokens)


class DemonstrationEngine:
    """No outside call. Returns a short draft built from the request, marked as a
    demonstration, so the reviewer sees exactly what the real engine's draft would pass
    through: the pseudonym tokens restored, the Register check, the approval."""

    name = "demonstration"
    model = "demonstration"

    def complete(self, system: str, prompt: str) -> Reply:
        if "\nFacts:\n" in prompt:
            # An insight: the first facts, each cited, as a reader would want them first.
            facts = prompt.split("\nFacts:\n", 1)[1].split("\n\n", 1)[0].splitlines()
            lines = []
            for row in facts[:4]:
                num, _, fact = row.partition(" ")
                lines.append(f"{fact.rstrip('.')}. {num}")
            return Reply("\n".join(lines), self.model)
        ask = prompt.split("Request:", 1)[-1].strip().splitlines()[0] if prompt else ""
        body = ask[:1].upper() + ask[1:]
        if body and body[-1] not in ".?":
            body += "."
        return Reply(body, self.model)


def engine_from_env() -> Engine:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key and os.environ.get("UPP_AI_ENGINE", "anthropic") == "anthropic":
        return AnthropicEngine(key, os.environ.get("UPP_AI_MODEL", DEFAULT_MODEL))
    return DemonstrationEngine()
