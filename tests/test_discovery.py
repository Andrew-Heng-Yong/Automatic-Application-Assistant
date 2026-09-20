import pytest

from backend.agents.orchestrator import JobApplicationSystem
from backend.computer import RecordingComputer
from backend.discovery import parse_waterlooworks_text


def test_waterlooworks_text_is_normalized():
    job = parse_waterlooworks_text(
        """Organization: Example Corp
Job Title: Platform Developer
Location: Toronto, Ontario
Application Deadline: 2027-01-01
Work Term Duration: 4 months

Build reliable systems.
""",
        url="https://example.com/job/1",
    )
    assert job.employer == "Example Corp"
    assert job.title == "Platform Developer"
    assert job.location == "Toronto, Ontario"
    assert job.deadline == "2027-01-01"
    assert job.work_term == "4 months"


def test_separate_waterlooworks_location_fields_are_combined_with_visible_override():
    job = parse_waterlooworks_text(
        """Organization:
Example Corp
Job Title:
Platform Developer
Job - Address Line One:
2275 Example Road
Job - City:
Oakville
Job - Province/State:
Ontario
Employment Location Arrangement:
Remote

Build reliable systems.
""",
        location="2275 Example Road",
    )

    assert job.location == "2275 Example Road, Oakville, Ontario"
    assert job.work_arrangement == "Remote"


def test_copied_job_text_is_validated_before_analysis():
    posting = (
        "Organization: Example Corp\nJob Title: Platform Developer\n\n"
        "Build and operate reliable distributed systems using Python."
    )
    computer = RecordingComputer(clipboard_data=posting)

    assert JobApplicationSystem._copied_job_text(computer) == posting
    with pytest.raises(ValueError, match="too short"):
        JobApplicationSystem._copied_job_text(RecordingComputer(clipboard_data="short"))
    with pytest.raises(ValueError, match="too large"):
        JobApplicationSystem._copied_job_text(RecordingComputer(clipboard_data="x" * 60_001))
