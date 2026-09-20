from __future__ import annotations

import base64
from typing import Any

from agents import Computer
from agents.computer import Button

_ONE_PIXEL_PNG = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDAT\x08\xd7c\xf8"
    b"\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")


class RecordingComputer(Computer):
    """Deterministic generic Computer used for tests and offline workflow checks."""

    def __init__(self, screenshot_data: str = _ONE_PIXEL_PNG, clipboard_data: str = ""):
        self.actions: list[dict[str, Any]] = []
        self.screenshot_data = screenshot_data
        self.clipboard_data = clipboard_data

    @property
    def dimensions(self) -> tuple[int, int]:
        return (1280, 800)

    def screenshot(self) -> str:
        self.actions.append({"action": "screenshot"})
        return self.screenshot_data

    def click(self, x: int, y: int, button: Button) -> None:
        self.actions.append({"action": "click", "x": x, "y": y, "button": button})

    def double_click(self, x: int, y: int) -> None:
        self.actions.append({"action": "double_click", "x": x, "y": y})

    def scroll(self, x: int, y: int, scroll_x: int, scroll_y: int) -> None:
        self.actions.append(
            {
                "action": "scroll",
                "x": x,
                "y": y,
                "scroll_x": scroll_x,
                "scroll_y": scroll_y,
            }
        )

    def type(self, text: str) -> None:
        self.actions.append({"action": "type", "text": text})

    def wait(self) -> None:
        self.actions.append({"action": "wait"})

    def move(self, x: int, y: int) -> None:
        self.actions.append({"action": "move", "x": x, "y": y})

    def keypress(self, keys: list[str]) -> None:
        self.actions.append({"action": "keypress", "keys": keys})

    def clipboard_text(self) -> str:
        self.actions.append({"action": "clipboard_text"})
        return self.clipboard_data

    def drag(self, path: list[tuple[int, int]]) -> None:
        self.actions.append({"action": "drag", "path": path})
