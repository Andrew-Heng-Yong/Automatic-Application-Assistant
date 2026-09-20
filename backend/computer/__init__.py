"""Generic computer backends for the Agents SDK ComputerTool."""

from .local_computer import LocalComputer
from .recording_computer import RecordingComputer

__all__ = ["LocalComputer", "RecordingComputer"]
