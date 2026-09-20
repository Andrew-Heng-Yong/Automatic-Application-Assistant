from __future__ import annotations

import httpx2
from openai import AuthenticationError, RateLimitError

from backend.errors import OPENAI_BILLING_URL, present_agent_error


def _response(status_code: int) -> httpx2.Response:
    request = httpx2.Request("POST", "https://api.openai.com/v1/responses")
    return httpx2.Response(status_code, request=request)


def test_credit_balance_error_points_to_billing() -> None:
    error = RateLimitError(
        "You have no credits remaining.",
        response=_response(429),
        body={"code": "credit_balance_exhausted"},
    )

    presentation = present_agent_error(error)

    assert presentation.title == "OpenAI API credits required"
    assert presentation.action_label == "Open billing"
    assert presentation.action_url == OPENAI_BILLING_URL
    assert "Add credits" in presentation.message


def test_authentication_error_points_to_settings() -> None:
    error = AuthenticationError(
        "Incorrect API key provided.",
        response=_response(401),
        body={"code": "invalid_api_key"},
    )

    presentation = present_agent_error(error)

    assert presentation.title == "OpenAI API key rejected"
    assert "Settings" in presentation.message
