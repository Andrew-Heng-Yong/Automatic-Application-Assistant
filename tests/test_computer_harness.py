import base64

from backend.computer import RecordingComputer


def test_recording_computer_implements_only_generic_actions():
    computer = RecordingComputer()
    assert base64.b64decode(computer.screenshot()).startswith(b"\x89PNG")
    computer.click(10, 20, "left")
    computer.double_click(30, 40)
    computer.move(50, 60)
    computer.scroll(50, 60, 0, 300)
    computer.type("hello")
    computer.keypress(["ctrl", "a"])
    computer.drag([(1, 2), (3, 4)])
    computer.wait()
    assert [item["action"] for item in computer.actions] == [
        "screenshot",
        "click",
        "double_click",
        "move",
        "scroll",
        "type",
        "keypress",
        "drag",
        "wait",
    ]
    assert all("waterloo" not in str(item).casefold() for item in computer.actions)


def test_recording_computer_exposes_explicitly_copied_text():
    computer = RecordingComputer(clipboard_data="copied job description")

    assert computer.clipboard_text() == "copied job description"
    assert computer.actions == [{"action": "clipboard_text"}]
