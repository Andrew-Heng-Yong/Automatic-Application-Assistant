from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from typing import Any

from agents import Computer, RunHooks
from agents.computer import Button

from backend.diagnostics import get_logger


class AgentStoppedError(RuntimeError):
    """Raised when the user cooperatively stops the active agent operation."""


class AgentControl:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._resume = threading.Event()
        self._resume.set()
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._status_callback: Callable[[str], None] | None = None
        self._activity_callback: Callable[[str], None] | None = None
        self._last_activity_status = ""
        self._last_status = "Idle"
        self._job = ""

    def set_status_callback(self, callback: Callable[[str], None] | None) -> None:
        self._status_callback = callback

    def set_activity_callback(self, callback: Callable[[str], None] | None) -> None:
        self._activity_callback = callback

    def activity(self, category: str, message: str) -> None:
        context = f"{self._job} | " if self._job else ""
        entry = f"[{category}] {context}{message}"
        get_logger().info(entry)
        if self._activity_callback is not None:
            self._activity_callback(entry)

    def begin(self, status: str) -> None:
        self._stop.clear()
        self._resume.set()
        self._job = ""
        self._last_activity_status = ""
        self.status(status)

    def set_job(self, description: str) -> None:
        changed = description != self._job
        self._job = description
        if changed and description:
            self.activity("JOB", "Selected current job")

    def bind_current_task(self) -> None:
        with self._lock:
            self._loop = asyncio.get_running_loop()
            self._task = asyncio.current_task()
            if self._stop.is_set() and self._task is not None:
                self._task.cancel()

    def unbind(self) -> None:
        with self._lock:
            self._loop = None
            self._task = None
        self._resume.set()
        self._stop.clear()

    def request_stop(self) -> None:
        self._stop.set()
        self._resume.set()
        self.status("Stopping agent safely…")
        with self._lock:
            loop = self._loop
            task = self._task
        if loop is not None and task is not None:
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass  # The worker may have finished and closed its loop meanwhile.

    def set_paused(self, paused: bool) -> None:
        self.activity(
            "CONTROL",
            "Pause requested; waiting for the next checkpoint" if paused else "Resume requested",
        )
        if paused:
            self._resume.clear()
            self._notify("Pausing after the current action…")
        else:
            self._resume.set()
            self._notify(self._last_status)

    def checkpoint(self, status: str) -> None:
        self.status(status)
        while not self._resume.wait(0.1):
            if self._stop.is_set():
                raise AgentStoppedError("Agent stopped by user")
        if self._stop.is_set():
            raise AgentStoppedError("Agent stopped by user")

    async def checkpoint_async(self, status: str) -> None:
        self.status(status)
        while not self._resume.is_set():
            if self._stop.is_set():
                raise AgentStoppedError("Agent stopped by user")
            await asyncio.sleep(0.1)
        if self._stop.is_set():
            raise AgentStoppedError("Agent stopped by user")

    def status(self, status: str) -> None:
        self._last_status = status
        self._notify("Paused" if not self._resume.is_set() else status)

    def _notify(self, status: str) -> None:
        activity_status = f"{self._job}|{status}"
        if activity_status != self._last_activity_status:
            self.activity("STEP", status)
            self._last_activity_status = activity_status
        callback = self._status_callback
        if callback is not None:
            if self._stop.is_set():
                status = "Stopping agent safely…"
            callback(f"{self._job}\n{status}" if self._job else status)


class ControlHooks(RunHooks):
    def __init__(self, control: AgentControl):
        self.control = control
        self._model_started = 0.0

    async def on_llm_start(self, context: Any, agent: Any, system_prompt: Any, input_items: Any):
        await self.control.checkpoint_async(f"{agent.name}: deciding the next step")
        self._model_started = time.monotonic()
        self.control.activity("MODEL", f"{agent.name}: request started")

    async def on_llm_end(self, context: Any, agent: Any, response: Any):
        elapsed = time.monotonic() - self._model_started
        usage = getattr(response, "usage", None)
        tokens = (
            f"; input tokens={usage.input_tokens}, output tokens={usage.output_tokens}"
            if usage is not None
            else ""
        )
        self.control.activity("MODEL", f"{agent.name}: response received in {elapsed:.1f}s{tokens}")

    async def on_tool_start(self, context: Any, agent: Any, tool: Any):
        await self.control.checkpoint_async(f"{agent.name}: {tool.name.replace('_', ' ')}")

    async def on_tool_end(self, context: Any, agent: Any, tool: Any, result: Any):
        self.control.activity("TOOL", f"{agent.name}: {tool.name} returned (content omitted)")


class ControlledComputer(Computer):
    """Computer wrapper that exposes safe progress and cooperative pause/stop points."""

    def __init__(self, computer: Computer, control: AgentControl):
        self._computer = computer
        self._control = control

    @property
    def dimensions(self) -> tuple[int, int]:
        return self._computer.dimensions

    def screenshot(self) -> str:
        self._control.checkpoint("Capturing the current screen")
        return self._computer.screenshot()

    def click(self, x: int, y: int, button: Button) -> None:
        self._control.checkpoint("Clicking a browser control")
        self._computer.click(x, y, button)

    def double_click(self, x: int, y: int) -> None:
        self._control.checkpoint("Double-clicking a browser control")
        self._computer.double_click(x, y)

    def scroll(self, x: int, y: int, scroll_x: int, scroll_y: int) -> None:
        self._control.checkpoint("Scrolling the current page")
        self._computer.scroll(x, y, scroll_x, scroll_y)

    def type(self, text: str) -> None:
        self._control.checkpoint("Entering an application response")
        self._computer.type(text)

    def wait(self) -> None:
        self._control.checkpoint("Waiting for the page to update")
        self._computer.wait()

    def move(self, x: int, y: int) -> None:
        self._control.checkpoint("Moving the pointer")
        self._computer.move(x, y)

    def keypress(self, keys: list[str]) -> None:
        self._control.checkpoint("Using a keyboard shortcut")
        self._computer.keypress(keys)

    def clipboard_text(self) -> str:
        self._control.checkpoint("Reading the copied job description")
        reader = getattr(self._computer, "clipboard_text", None)
        if not callable(reader):
            raise RuntimeError("This computer backend cannot read copied job text")
        return str(reader())

    def drag(self, path: list[tuple[int, int]]) -> None:
        self._control.checkpoint("Dragging an item")
        self._computer.drag(path)
