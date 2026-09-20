import pytest

from backend.domain import (
    ApprovalPolicy,
    submission_allowed,
    submission_requires_final_approval,
)


@pytest.mark.parametrize(
    ("policy", "allowed", "approval"),
    [
        (ApprovalPolicy.PREPARE_ONLY, False, False),
        (ApprovalPolicy.APPROVE_THEN_SUBMIT, True, True),
        (ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION, True, False),
    ],
)
def test_submission_policy(policy, allowed, approval):
    assert submission_allowed(policy) is allowed
    assert submission_requires_final_approval(policy) is approval
