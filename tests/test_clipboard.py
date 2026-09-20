import ctypes
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import Mock

from backend.computer.local_computer import LocalComputer


def test_clipboard_unlock_uses_full_width_handle_and_closes_clipboard(monkeypatch):
    buffer = ctypes.create_unicode_buffer("Copied job description")
    handle = 0x123456789ABC
    kernel = SimpleNamespace(
        GlobalLock=Mock(return_value=ctypes.addressof(buffer)), GlobalUnlock=Mock(return_value=True)
    )
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    computer = LocalComputer.__new__(LocalComputer)
    computer._user32 = SimpleNamespace(
        OpenClipboard=Mock(return_value=True),
        IsClipboardFormatAvailable=Mock(return_value=True),
        GetClipboardData=Mock(return_value=handle),
        CloseClipboard=Mock(),
    )
    assert computer.clipboard_text() == "Copied job description"
    assert kernel.GlobalUnlock.argtypes == [wintypes.HGLOBAL]
    assert kernel.GlobalUnlock.restype == wintypes.BOOL
    kernel.GlobalUnlock.assert_called_once_with(handle)
    computer._user32.CloseClipboard.assert_called_once()
