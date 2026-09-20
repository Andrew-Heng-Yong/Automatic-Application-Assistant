from __future__ import annotations

from .models import ApplicationStatus

ALLOWED_TRANSITIONS: dict[ApplicationStatus, set[ApplicationStatus]] = {
    ApplicationStatus.DISCOVERED: {
        ApplicationStatus.FILTERED_OUT,
        ApplicationStatus.REVIEW,
        ApplicationStatus.SKIPPED,
    },
    ApplicationStatus.FILTERED_OUT: {ApplicationStatus.REVIEW},
    ApplicationStatus.REVIEW: {
        ApplicationStatus.FILTERED_OUT,
        ApplicationStatus.APPROVED,
        ApplicationStatus.SKIPPED,
    },
    ApplicationStatus.SKIPPED: {ApplicationStatus.REVIEW},
    ApplicationStatus.APPROVED: {
        ApplicationStatus.PREPARING,
        ApplicationStatus.FAILED,
        ApplicationStatus.SKIPPED,
    },
    ApplicationStatus.PREPARING: {
        ApplicationStatus.SKIPPED,
        ApplicationStatus.APPLYING,
        ApplicationStatus.WAITING_FOR_USER,
        ApplicationStatus.FAILED,
    },
    ApplicationStatus.APPLYING: {
        ApplicationStatus.SKIPPED,
        ApplicationStatus.WAITING_FOR_USER,
        ApplicationStatus.READY_TO_SUBMIT,
        ApplicationStatus.SUBMITTING,
        ApplicationStatus.FAILED,
    },
    ApplicationStatus.WAITING_FOR_USER: {
        ApplicationStatus.SKIPPED,
        ApplicationStatus.APPLYING,
        ApplicationStatus.READY_TO_SUBMIT,
        ApplicationStatus.SUBMITTING,
        ApplicationStatus.FAILED,
    },
    ApplicationStatus.READY_TO_SUBMIT: {
        ApplicationStatus.SKIPPED,
        ApplicationStatus.APPLYING,
        ApplicationStatus.SUBMITTING,
        ApplicationStatus.FAILED,
    },
    ApplicationStatus.SUBMITTING: {
        ApplicationStatus.SKIPPED,
        ApplicationStatus.SUBMITTED,
        ApplicationStatus.FAILED,
    },
    ApplicationStatus.SUBMITTED: set(),
    ApplicationStatus.FAILED: {
        ApplicationStatus.APPROVED,
        ApplicationStatus.APPLYING,
        ApplicationStatus.SKIPPED,
    },
}


def assert_transition(current: ApplicationStatus, target: ApplicationStatus) -> None:
    if current == target:
        return
    if target not in ALLOWED_TRANSITIONS[current]:
        raise ValueError(f"Invalid application transition: {current.value} -> {target.value}")
