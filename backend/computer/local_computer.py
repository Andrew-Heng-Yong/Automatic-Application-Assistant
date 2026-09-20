from __future__ import annotations

import base64
import ctypes
import io
import platform
import time
from ctypes import wintypes
from typing import ClassVar

from agents import Computer
from agents.computer import Button
from PIL import ImageGrab

ULONG_PTR = wintypes.WPARAM


class _MouseInput(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KeyboardInput(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HardwareInput(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [("mi", _MouseInput), ("ki", _KeyboardInput), ("hi", _HardwareInput)]


class _Input(ctypes.Structure):
    _anonymous_ = ("value",)
    _fields_ = [("type", wintypes.DWORD), ("value", _InputUnion)]


class LocalComputer(Computer):
    """Minimal Windows desktop implementation of the Agents SDK Computer contract.

    This class deliberately knows nothing about browsers, websites, or application
    workflows. It only captures the screen and executes primitive input events.
    """

    _MOUSE_FLAGS: ClassVar[dict[str, tuple[int, int]]] = {
        "left": (0x0002, 0x0004),
        "right": (0x0008, 0x0010),
        "wheel": (0x0020, 0x0040),
        "back": (0x0080, 0x0100),
        "forward": (0x0080, 0x0100),
    }
    _VK: ClassVar[dict[str, int]] = {
        "backspace": 0x08,
        "tab": 0x09,
        "enter": 0x0D,
        "shift": 0x10,
        "ctrl": 0x11,
        "control": 0x11,
        "alt": 0x12,
        "esc": 0x1B,
        "escape": 0x1B,
        "space": 0x20,
        "pageup": 0x21,
        "pagedown": 0x22,
        "end": 0x23,
        "home": 0x24,
        "left": 0x25,
        "up": 0x26,
        "right": 0x27,
        "down": 0x28,
        "delete": 0x2E,
        "win": 0x5B,
        "meta": 0x5B,
    }

    def __init__(
        self,
        width: int | None = None,
        height: int | None = None,
        wait_seconds: float = 1.0,
    ):
        if platform.system() != "Windows":
            raise RuntimeError("LocalComputer currently supports Windows only")
        self._user32 = ctypes.windll.user32
        self._width = width
        self._height = height
        self._wait_seconds = wait_seconds

    @property
    def dimensions(self) -> tuple[int, int]:
        return (
            self._width or self._user32.GetSystemMetrics(0),
            self._height or self._user32.GetSystemMetrics(1),
        )

    @property
    def _native_dimensions(self) -> tuple[int, int]:
        return (self._user32.GetSystemMetrics(0), self._user32.GetSystemMetrics(1))

    def _native_point(self, x: int, y: int) -> tuple[int, int]:
        target_width, target_height = self.dimensions
        native_width, native_height = self._native_dimensions
        return (
            round(x * native_width / target_width),
            round(y * native_height / target_height),
        )

    def screenshot(self) -> str:
        image = ImageGrab.grab(all_screens=False)
        target = self.dimensions
        if image.size != target:
            image = image.resize(target)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode("ascii")

    def move(self, x: int, y: int) -> None:
        native_x, native_y = self._native_point(x, y)
        self._user32.SetCursorPos(native_x, native_y)

    def click(self, x: int, y: int, button: Button) -> None:
        self.move(x, y)
        down, up = self._MOUSE_FLAGS.get(button, self._MOUSE_FLAGS["left"])
        data = 1 if button == "forward" else 2 if button == "back" else 0
        self._user32.mouse_event(down, 0, 0, data, 0)
        self._user32.mouse_event(up, 0, 0, data, 0)

    def double_click(self, x: int, y: int) -> None:
        self.click(x, y, "left")
        self.click(x, y, "left")

    def scroll(self, x: int, y: int, scroll_x: int, scroll_y: int) -> None:
        self.move(x, y)
        if scroll_y:
            self._user32.mouse_event(0x0800, 0, 0, int(-scroll_y), 0)
        if scroll_x:
            self._user32.mouse_event(0x01000, 0, 0, int(scroll_x), 0)

    def type(self, text: str) -> None:
        code_units = text.encode("utf-16-le")
        for index in range(0, len(code_units), 2):
            scan_code = int.from_bytes(code_units[index : index + 2], "little")
            self._send_unicode(scan_code, key_up=False)
            self._send_unicode(scan_code, key_up=True)

    def wait(self) -> None:
        time.sleep(self._wait_seconds)

    def keypress(self, keys: list[str]) -> None:
        codes = [self._virtual_key(key) for key in keys]
        for code in codes:
            self._user32.keybd_event(code, 0, 0, 0)
        for code in reversed(codes):
            self._user32.keybd_event(code, 0, 0x0002, 0)

    def clipboard_text(self) -> str:
        """Read Unicode text copied by an explicit ComputerTool keyboard action."""
        clipboard_format = 13  # CF_UNICODETEXT
        self._user32.GetClipboardData.argtypes = [wintypes.UINT]
        self._user32.GetClipboardData.restype = wintypes.HANDLE
        kernel32 = ctypes.windll.kernel32
        kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalLock.restype = wintypes.LPVOID
        kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        for _attempt in range(10):
            if self._user32.OpenClipboard(None):
                break
            time.sleep(0.05)
        else:
            raise OSError("Could not open the Windows clipboard")
        try:
            if not self._user32.IsClipboardFormatAvailable(clipboard_format):
                return ""
            handle = self._user32.GetClipboardData(clipboard_format)
            if not handle:
                raise OSError("Windows did not return a clipboard data handle")
            pointer = kernel32.GlobalLock(handle)
            if not pointer:
                raise OSError("Windows could not lock the copied text for reading")
            try:
                return ctypes.wstring_at(pointer)
            finally:
                kernel32.GlobalUnlock(handle)
        finally:
            self._user32.CloseClipboard()

    def drag(self, path: list[tuple[int, int]]) -> None:
        if not path:
            return
        self.move(*path[0])
        self._user32.mouse_event(0x0002, 0, 0, 0, 0)
        try:
            for point in path[1:]:
                self.move(*point)
                time.sleep(0.02)
        finally:
            self._user32.mouse_event(0x0004, 0, 0, 0, 0)

    def _virtual_key(self, key: str) -> int:
        normalized = key.casefold().replace("_", "")
        if normalized in self._VK:
            return self._VK[normalized]
        if normalized.startswith("f") and normalized[1:].isdigit():
            number = int(normalized[1:])
            if 1 <= number <= 24:
                return 0x6F + number
        if len(key) == 1:
            return self._user32.VkKeyScanW(ord(key)) & 0xFF
        raise ValueError(f"Unsupported key: {key}")

    def _send_unicode(self, scan_code: int, *, key_up: bool) -> None:
        flags = 0x0004 | (0x0002 if key_up else 0)
        event = _Input(type=1, ki=_KeyboardInput(0, scan_code, flags, 0, 0))
        sent = self._user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event))
        if sent != 1:
            raise OSError(ctypes.get_last_error(), "SendInput failed")
