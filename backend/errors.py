from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from openai import APIConnectionError, APIStatusError, AuthenticationError, RateLimitError

OPENAI_BILLING_URL = "https://platform.openai.com/settings/organization/billing"


@dataclass(frozen=True, slots=True)
class ErrorPresentation:
    title: str
    message: str
    action_label: str | None = None
    action_url: str | None = None


def _error_code(error: BaseException) -> str:
    code = getattr(error, "code", None)
    body: Any = getattr(error, "body", None)
    if isinstance(body, dict):
        nested = body.get("error")
        if isinstance(nested, dict):
            code = nested.get("code") or code
        code = body.get("code") or code
    return str(code or "")


def present_agent_error(error: BaseException) -> ErrorPresentation:
    """Turn SDK/network failures into concise, actionable GUI messages."""
    code = _error_code(error)
    text = str(error)
    lowered = text.lower()

    if isinstance(error, RateLimitError):
        if code in {"credit_balance_exhausted", "insufficient_quota"} or (
            "no credits remaining" in lowered
        ):
            return ErrorPresentation(
                title="OpenAI API credits required",
                message=(
                    "The API key is valid, but its OpenAI organization has no API credits "
                    "remaining. Add credits in OpenAI billing, then run this operation again."
                ),
                action_label="Open billing",
                action_url=OPENAI_BILLING_URL,
            )
        return ErrorPresentation(
            title="OpenAI rate limit reached",
            message="OpenAI is temporarily rate-limiting requests. Wait briefly, then try again.",
        )

    if isinstance(error, AuthenticationError):
        return ErrorPresentation(
            title="OpenAI API key rejected",
            message="The saved OpenAI API key was rejected. Replace it in Settings and try again.",
        )

    if isinstance(error, APIConnectionError):
        return ErrorPresentation(
            title="Could not reach OpenAI",
            message="Check the internet connection and try the operation again.",
        )

    if isinstance(error, APIStatusError):
        return ErrorPresentation(
            title="OpenAI request failed",
            message=f"OpenAI returned HTTP {error.status_code}. {text}",
        )

    return ErrorPresentation(
        title="Agent operation failed",
        message=text or error.__class__.__name__,
    )
