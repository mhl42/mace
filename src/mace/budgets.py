"""Synthesis budgets derived from the selected provider and model.

MACE measures input in byte-v1 tokens: one per UTF-8 byte. Every tokenizer that models use
covers at least one byte per token, so a byte count is never smaller than the model's token
count. An input budget in bytes of (context window - output budget - margin), kept below any
separate input limit, therefore always fits the model.
"""

from dataclasses import dataclass

# Model limits in model tokens: (context window, maximum output, maximum input or None when only
# the window limits input). Checked on 2026-12-19 (Claude Opus 5.6 and Sonnet 5.6 on 2026-12-23) against the Claude API model reference and
# OpenAI's model pages. Models not listed here get the provider's conservative default.
MODELS = {
    **{
        ("anthropic", model): (1_000_000, 128_000, None)
        for model in (
            "claude-fable-5-2",
            "claude-fable-5-1",
            "claude-fable-5",
            "claude-mythos-5-2",
            "claude-mythos-5-1",
            "claude-opus-5-6",
            "claude-opus-5-5",
            "claude-opus-5",
            "claude-opus-4-8",
            "claude-opus-4-7",
            "claude-opus-4-6",
            "claude-sonnet-5-6",
            "claude-sonnet-5-5",
            "claude-sonnet-5",
            "claude-sonnet-4-6",
            "claude-haiku-5-5",
        )
    },
    ("anthropic", "claude-haiku-4-5"): (200_000, 64_000, None),
    # https://developers.openai.com/api/docs/models/<model>
    ("openai", "gpt-5.6-terra"): (1_050_000, 128_000, 922_000),
    ("openai", "gpt-6-astra"): (1_050_000, 128_000, 922_000),
    ("openai", "gpt-5.4-mini"): (400_000, 128_000, 272_000),
}
# Used when a model's limits are not known: small enough for any current hosted model.
UNKNOWN = {"openai": (128_000, 32_000), "anthropic": (200_000, 32_000), "local": (32_768, 8_192)}
# Default output budget: enough for thinking plus several cited pages, below each model's maximum.
DEFAULT_OUTPUT = {"openai": 32_000, "anthropic": 64_000, "local": 8_192}
MARGIN = 4_096
# For a model whose limits MACE does not know, the owner may set budgets up to these values:
# the default is a guess on the safe side, the owner may know the real window.
UNKNOWN_CEILING = (2_000_000, 128_000)
MINIMUM = 512
# Existing pages sent as context with each source, and the JSON envelope around the request.
# CONTEXT_BYTES is always reserved; when the input budget leaves room beside the source, context
# grows up to CONTEXT_MAX so synthesis sees more of the pages it may merge with.
CONTEXT_BYTES = 16_000
CONTEXT_MAX = 160_000
# The wiki map: every page's ID, title, and description, so synthesis places knowledge without duplicates.
MAP_BYTES = 48_000
ENVELOPE_BYTES = 1_024
# Budgets that every installation saved before budgets followed the model.
LEGACY_DEFAULTS = (100_000, 12_000)


@dataclass(frozen=True)
class Limits:
    context: int
    max_output: int
    input_cap: int | None
    known: bool
    automatic_output: int

    def output_ceiling(self):
        return self.max_output if self.known else UNKNOWN_CEILING[1]

    def automatic_input(self, output):
        """Input in bytes that fits the window beside the output, and any separate input limit."""
        room = self.context - output - MARGIN
        if self.input_cap:
            room = min(room, self.input_cap - MARGIN)
        return max(MINIMUM, room)

    def input_ceiling(self, output):
        return self.automatic_input(output) if self.known else UNKNOWN_CEILING[0]


def model_limits(provider, model):
    entry = MODELS.get((provider, model))
    context, max_output, input_cap = entry or (*UNKNOWN[provider], None)
    return Limits(
        context, max_output, input_cap, entry is not None, min(DEFAULT_OUTPUT[provider], max_output)
    )


def source_limit(input_budget, instructions_bytes, cap):
    """The largest source that still fits the input budget with instructions and context."""
    return max(0, min(cap, input_budget - instructions_bytes - CONTEXT_BYTES - ENVELOPE_BYTES))
