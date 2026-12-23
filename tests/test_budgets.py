import json

import pytest

from mace import budgets
from mace.auth import Credentials
from mace.errors import MaceError
from mace.jobs import Jobs
from mace.provider import INSTRUCTIONS
from mace.util import token_count

OPUS_INPUT = 1_000_000 - 64_000 - budgets.MARGIN


@pytest.fixture
def credentials(store, monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return Credentials(store)


def test_budgets_follow_the_model(credentials):
    settings = credentials.save_settings(provider="anthropic", model="claude-opus-5-5")
    assert (settings["input_budget"], settings["output_budget"]) == (OPUS_INPUT, 64_000)
    assert settings["budgets"]["model_known"] and not settings["budgets"]["input_custom"]
    # The 5.6 models have the same 1M-token window and 128K output.
    for model in ("claude-opus-5-6", "claude-sonnet-5-6"):
        settings = credentials.save_settings(provider="anthropic", model=model)
        assert (settings["input_budget"], settings["output_budget"]) == (OPUS_INPUT, 64_000), model
        assert settings["budgets"]["model_known"], model
    # A separate input limit wins over the window: 272,000 for GPT-5.4 mini.
    settings = credentials.save_settings(provider="openai", model="gpt-5.4-mini")
    assert (settings["input_budget"], settings["output_budget"]) == (272_000 - budgets.MARGIN, 32_000)
    settings = credentials.save_settings(provider="local", model="qwen3-30b-a3b")
    assert (settings["input_budget"], settings["output_budget"]) == (32_768 - 8_192 - budgets.MARGIN, 8_192)
    assert not settings["budgets"]["model_known"]


def test_saved_legacy_defaults_become_automatic(credentials, store):
    (store.root / "settings.json").write_text(
        json.dumps(
            {
                "provider": "anthropic",
                "model": "claude-opus-5-5",
                "input_budget": 100000,
                "output_budget": 12000,
            }
        )
    )
    settings = credentials.settings()
    assert (settings["input_budget"], settings["output_budget"]) == (OPUS_INPUT, 64_000)
    # Any other saved values were the owner's choice and stay.
    (store.root / "settings.json").write_text(
        json.dumps(
            {
                "provider": "anthropic",
                "model": "claude-opus-5-5",
                "input_budget": 50000,
                "output_budget": 12000,
            }
        )
    )
    settings = credentials.settings()
    assert (settings["input_budget"], settings["output_budget"]) == (50_000, 12_000)
    assert settings["budgets"]["input_custom"] and settings["budgets"]["output_custom"]


def test_custom_budgets_are_checked_against_the_model(credentials):
    credentials.save_settings(provider="anthropic", model="claude-opus-5-5")
    with pytest.raises(MaceError, match="Output budget must be 512–128,000"):
        credentials.save_settings(output_budget=200_000)
    with pytest.raises(MaceError, match=f"Input budget must be 512–{OPUS_INPUT:,}"):
        credentials.save_settings(input_budget=OPUS_INPUT + 1)
    settings = credentials.save_settings(input_budget=900_000)
    assert settings["input_budget"] == 900_000
    # A smaller model keeps the owner's choice but never exceeds its own window.
    settings = credentials.save_settings(model="claude-haiku-4-5")
    assert settings["input_budget"] == 200_000 - 64_000 - budgets.MARGIN
    settings = credentials.save_settings(automatic_budgets=True, model="claude-opus-5-5")
    assert settings["input_budget"] == OPUS_INPUT and not settings["budgets"]["input_custom"]


def test_owner_may_raise_budgets_for_an_unknown_model(credentials):
    credentials.save_settings(provider="local", model="big-local-model")
    settings = credentials.save_settings(input_budget=1_500_000, output_budget=100_000)
    assert (settings["input_budget"], settings["output_budget"]) == (1_500_000, 100_000)
    with pytest.raises(MaceError):
        credentials.save_settings(input_budget=budgets.UNKNOWN_CEILING[0] + 1)


def test_source_limit_leaves_room_for_instructions_and_context():
    limit = budgets.source_limit(100_000, token_count(INSTRUCTIONS), 1_000_000)
    assert limit == 100_000 - token_count(INSTRUCTIONS) - budgets.CONTEXT_BYTES - budgets.ENVELOPE_BYTES
    assert budgets.source_limit(OPUS_INPUT, 2_000, 1_000_000) == OPUS_INPUT - 2_000 - 17_024
    assert budgets.source_limit(10_000, 2_000, 1_000_000) == 0


class Provider:
    def __init__(self, credentials):
        self.credentials = credentials
        self.calls = 0

    async def synthesize(self, evidence, context, wiki_map=None):
        self.calls += 1
        raise AssertionError("an oversized source must not reach the model")


async def test_oversized_source_fails_before_the_model_with_both_numbers(store, project, credentials):
    credentials.save_settings(provider="local", model="small", input_budget=20_000)
    provider = Provider(credentials)
    jobs = Jobs(store, provider)
    limit = jobs.source_limit()
    assert limit == 20_000 - token_count(INSTRUCTIONS) - budgets.CONTEXT_BYTES - budgets.ENVELOPE_BYTES
    credentials.save_settings(input_budget=40_000)
    limit = jobs.source_limit()
    # Newlines count as sent: escaped in JSON, two bytes each.
    text = ("line\n" * (limit // 6 + 10)).encode()
    job = jobs.enqueue(project, "human:owner", "long.txt", text)
    await jobs.run(project, job["id"])
    failed = jobs.get(project, job["id"])
    assert failed["error"]["code"] == "LIMIT_EXCEEDED"
    assert f"allow {limit:,}" in failed["error"]["message"]
    assert provider.calls == 0
