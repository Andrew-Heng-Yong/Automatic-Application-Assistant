from .models import ApprovalPolicy


def submission_allowed(policy: ApprovalPolicy) -> bool:
    return policy != ApprovalPolicy.PREPARE_ONLY


def submission_requires_final_approval(policy: ApprovalPolicy) -> bool:
    return policy == ApprovalPolicy.APPROVE_THEN_SUBMIT
