"""Transient document conversion and model suggestions; never enqueue knowledge jobs."""

from .errors import MaceError
from .extract import extract
from .provider import DocumentFields
from .vault import MAX_DOCUMENT, decode, validate_fields


class FieldExtractor:
    def __init__(self, provider):
        self.provider = provider
        self.active = 0

    async def run(self, filename, data_base64):
        if self.active >= 2:
            raise MaceError(
                "CAPACITY_EXCEEDED", "Two documents are already being analyzed. Try again shortly.", 429
            )
        data = decode(data_base64)
        if not 0 < len(data) <= MAX_DOCUMENT:
            raise MaceError("LIMIT_EXCEEDED", "Choose a nonempty document up to 20 MiB.", 413)
        self.active += 1
        try:
            converted = await extract(data, filename, confidential=True)
            proposal, usage = await self.provider.extract_fields(converted["text"])
            try:
                proposal = DocumentFields.model_validate(proposal).model_dump()
            except ValueError:
                raise MaceError(
                    "PROVIDER_ERROR",
                    "Model returned invalid field suggestions. Enter fields manually or try again.",
                ) from None
            suggestions = proposal["fields"]
            if len(suggestions) > 20:
                raise MaceError("PROVIDER_ERROR", "Model returned too many field suggestions.")
            fields = validate_fields({f["name"]: f["value"] for f in suggestions})
            if len(fields) != len(suggestions):
                raise MaceError(
                    "PROVIDER_ERROR", "Model returned duplicate field names. Review manually or try again."
                )
            warnings = proposal.get("warnings", [])
            if (
                not isinstance(warnings, list)
                or len(warnings) > 20
                or any(not isinstance(w, str) or len(w) > 2000 for w in warnings)
            ):
                raise MaceError("PROVIDER_ERROR", "Model returned invalid extraction warnings.")
            if not fields:
                raise MaceError(
                    "FIELDS_NOT_FOUND",
                    "No fields were found in the document. Try a clearer scan, check the recognition warnings, or enter fields manually.",
                    stage="model",
                    warnings=converted["warnings"] + warnings,
                )
            return {"fields": fields, "warnings": converted["warnings"] + warnings, "usage": usage}
        finally:
            self.active -= 1
