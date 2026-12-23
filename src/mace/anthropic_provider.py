"""Synthesis and field extraction with Claude through the official Anthropic SDK."""

from anthropic import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncAnthropic,
    AuthenticationError,
    CredentialsError,
    transform_schema,
)

from .errors import MaceError
from .provider import (
    CONNECTION_TEST,
    FIELD_INSTRUCTIONS,
    INSTRUCTIONS,
    SELECT_INSTRUCTIONS,
    DocumentFields,
    PageSelection,
    Proposal,
    check_budget,
    field_payload,
    payloads,
    selection_payload,
    with_guidance,
)

ENDPOINT = "https://api.anthropic.com"
# Models that accept the server-side refusal fallback. On a policy decline the API reruns the request on a
# model chosen for the refusal category, inside the same call. Other models stop with stop_reason "refusal".
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = {
    "claude-fable-5-2",
    "claude-fable-5-1",
    "claude-opus-5-6",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-sonnet-5-6",
    "claude-sonnet-5-5",
}
# Models that take output_config.effort with all levels. Synthesis is judgment-heavy, so ask for "high"
# (Claude Opus 5.6, Claude Sonnet 5.6, Claude Opus 5.5 and Claude Haiku 5.5 default to "medium"). Other model IDs run at their own default.
EFFORT_MODELS = FALLBACK_MODELS | {"claude-fable-5", "claude-sonnet-5", "claude-haiku-5-5", "claude-opus-4-8"}
NO_CREDENTIALS = (
    "No Anthropic credentials found. Save an API key in Settings, set ANTHROPIC_API_KEY, "
    "or sign in on this computer with `ant auth login`."
)


class AnthropicProvider:
    def __init__(self, credentials):
        self.credentials = credentials

    def _settings(self, purpose):
        settings = self.credentials.settings(raw=True)
        if not settings["model"]:
            raise MaceError("PROVIDER_ERROR", f"Choose a Claude model in Settings {purpose}.")
        return settings

    async def synthesize(self, evidence, context, wiki_map=None, guidance=None):
        settings = self._settings("to synthesize sources")
        return await self._parse(
            settings, payloads(evidence, context, wiki_map), with_guidance(INSTRUCTIONS, guidance), Proposal
        )

    async def select_pages(self, evidence, wiki_map):
        return await self.structured(
            selection_payload(evidence, wiki_map), SELECT_INSTRUCTIONS, PageSelection
        )

    async def structured(self, content, instructions, schema):
        return await self._parse(self._settings("to synthesize sources"), content, instructions, schema)

    async def extract_fields(self, text):
        settings = self._settings("to extract fields")
        return await self._parse(settings, field_payload(text), FIELD_INSTRUCTIONS, DocumentFields)

    async def _parse(self, settings, content, instructions, schema):
        check_budget(settings, content, instructions)
        model = settings["model"]
        # The schema goes in output_config, and the reply is parsed here after the stop reason is
        # checked: a refused or truncated reply is reported as such, not as a schema failure.
        output_config = {"format": {"type": "json_schema", "schema": transform_schema(schema)}}
        if model in EFFORT_MODELS:
            output_config["effort"] = "high"
        request = {
            "model": model,
            "max_tokens": settings["output_budget"],
            "system": instructions,
            "messages": [{"role": "user", "content": content}],
            "output_config": output_config,
        }
        if model in FALLBACK_MODELS:
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"
        # Without a saved or environment key, the SDK resolves its own credentials, such as an
        # `ant auth login` sign-in. The endpoint is fixed, so ANTHROPIC_BASE_URL cannot redirect source text.
        options = {"api_key": settings["api_key"]} if settings["api_key"] else {}
        try:
            async with AsyncAnthropic(base_url=ENDPOINT, max_retries=2, timeout=120, **options) as client:
                # Streaming keeps large output budgets clear of HTTP timeouts.
                async with client.beta.messages.stream(**request) as stream:
                    message = await stream.get_final_message()
        except CredentialsError:
            raise MaceError("PROVIDER_ERROR", NO_CREDENTIALS) from None
        except AuthenticationError:
            raise MaceError(
                "PROVIDER_ERROR",
                "Anthropic returned HTTP 401. Check the API key, or run `ant auth login` again if the sign-in expired.",
            ) from None
        except APIStatusError as exc:
            raise MaceError(
                "PROVIDER_ERROR",
                f"Anthropic returned HTTP {exc.status_code}. Check credentials, model access, rate limits, and budget.",
            ) from None
        except (APIConnectionError, APITimeoutError):
            raise MaceError(
                "PROVIDER_ERROR",
                "Anthropic connection failed after bounded retries. Retrying may incur another charge.",
            ) from None
        if message.stop_reason == "refusal":
            raise MaceError(
                "PROVIDER_ERROR",
                "Claude declined the request. Review the source; another model may handle it.",
            )
        if message.stop_reason == "max_tokens":
            raise MaceError(
                "PROVIDER_ERROR", "Model output exceeded the output budget. Raise the budget in Settings."
            )
        try:
            parsed = schema.model_validate_json("".join(b.text for b in message.content if b.type == "text"))
        except ValueError:
            raise MaceError("PROVIDER_ERROR", "Model output failed schema validation.") from None
        usage = message.usage.model_dump(exclude_none=True) if message.usage else {}
        usage["total_tokens"] = usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
        return parsed.model_dump(), usage

    async def test(self):
        proposal, usage = await self.synthesize(CONNECTION_TEST, [])
        return {"ok": True, "usage": usage}
