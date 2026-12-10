from __future__ import annotations

import io

from PIL import Image

from southbridged.platform_io import clipboard
from southbridged.plugins.clipboard_sync import ClipboardSyncPlugin
from southbridged.protocol import Channel, Frame, MsgType


def _install(monkeypatch, seq: int = 1, text: str | None = None, image=None):
    """Point the plugin at an in-memory clipboard we fully control."""
    state = {"seq": seq, "text": text, "image": image, "written": [], "busy": False}
    monkeypatch.setattr(clipboard, "sequence_number", lambda: state["seq"])
    monkeypatch.setattr(
        clipboard,
        "read_clipboard",
        lambda: None if state["busy"] else (state["text"], state["image"]),
    )
    monkeypatch.setattr(
        clipboard, "write_text", lambda t: state["written"].append(("t", t)) or True
    )
    monkeypatch.setattr(
        clipboard, "write_image", lambda d: state["written"].append(("i", d)) or True
    )
    return state


def _plugin(monkeypatch, **kwargs):
    """Plugin seeded from the current clipboard with no watcher running."""
    state = _install(monkeypatch, **kwargs)
    plugin = ClipboardSyncPlugin()
    sent: list[Frame] = []
    plugin.bind_sender(sent.append, alive_fn=lambda: True)
    plugin.start()
    plugin.stop()  # keep the watcher out of the test: _poll_once is driven by hand
    return plugin, sent, state


def _png_bytes() -> bytes:
    image = Image.new("RGB", (4, 4), (10, 20, 30))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def test_text_change_is_forwarded_once(monkeypatch) -> None:
    plugin, sent, state = _plugin(monkeypatch)

    await plugin._poll_once()
    assert sent == []  # nothing copied since the plugin started

    state["seq"] = 2
    state["text"] = "hello"
    await plugin._poll_once()
    assert [f.msg_type for f in sent] == [int(MsgType.CLIPBOARD_TEXT)]
    assert sent[0].channel == int(Channel.CLIPBOARD)
    assert sent[0].payload == b"hello"
    assert plugin.sent == 1

    await plugin._poll_once()
    assert len(sent) == 1  # same sequence number: no second copy

    state["seq"] = 3
    state["text"] = "second"
    await plugin._poll_once()
    assert sent[-1].payload == b"second"


async def test_image_change_is_forwarded(monkeypatch) -> None:
    plugin, sent, state = _plugin(monkeypatch)

    state["seq"] = 2
    state["image"] = _png_bytes()
    await plugin._poll_once()
    assert [f.msg_type for f in sent] == [int(MsgType.CLIPBOARD_IMAGE)]
    assert sent[0].payload.startswith(b"\x89PNG")


async def test_busy_clipboard_is_retried(monkeypatch) -> None:
    plugin, sent, state = _plugin(monkeypatch, seq=7)

    state["seq"] = 8
    state["text"] = "pending"
    state["busy"] = True
    await plugin._poll_once()
    assert sent == []  # another app owns the clipboard: keep the change pending

    state["busy"] = False
    await plugin._poll_once()
    assert [f.payload for f in sent] == [b"pending"]


async def test_received_text_is_written_and_not_echoed(monkeypatch) -> None:
    plugin, sent, state = _plugin(monkeypatch)

    plugin.handle_frame(
        Frame(msg_type=int(MsgType.CLIPBOARD_TEXT), payload=b"from the phone")
    )
    assert state["written"] == [("t", "from the phone")]
    assert plugin.received == 1

    # The plugin re-read the sequence number after writing, so a poll that
    # sees the same value stays quiet even though the text would match.
    state["text"] = "from the phone"
    state["seq"] += 1
    await plugin._poll_once()
    assert sent == []


async def test_received_image_is_written_then_sync_moves_on(monkeypatch) -> None:
    plugin, sent, state = _plugin(monkeypatch)

    payload = _png_bytes()
    plugin.handle_frame(Frame(msg_type=int(MsgType.CLIPBOARD_IMAGE), payload=payload))
    assert state["written"] == [("i", payload)]

    # Nothing else changed: the write itself must not be echoed back.
    await plugin._poll_once()
    assert sent == []

    # A later copy on the PC still goes out.
    state["text"] = "fresh copy"
    state["image"] = None
    state["seq"] += 1
    await plugin._poll_once()
    assert [f.msg_type for f in sent] == [int(MsgType.CLIPBOARD_TEXT)]
    assert sent[-1].payload == b"fresh copy"


async def test_no_live_session_means_no_send(monkeypatch) -> None:
    state = _install(monkeypatch)
    plugin = ClipboardSyncPlugin()
    plugin.bind_sender(
        lambda frame: (_ for _ in ()).throw(AssertionError("must not send")),
        alive_fn=lambda: False,
    )
    plugin.start()
    plugin.stop()
    state["seq"] = 2
    state["text"] = "hello"
    await plugin._poll_once()
    assert plugin.sent == 0


async def test_image_write_failure_is_logged(monkeypatch, caplog) -> None:
    plugin, _sent, _state = _plugin(monkeypatch)
    monkeypatch.setattr(clipboard, "write_image", lambda d: False)

    with caplog.at_level("WARNING"):
        plugin.handle_frame(
            Frame(msg_type=int(MsgType.CLIPBOARD_IMAGE), payload=_png_bytes())
        )

    assert plugin.received == 0
    assert any("could not write clipboard image" in r.message for r in caplog.records)
