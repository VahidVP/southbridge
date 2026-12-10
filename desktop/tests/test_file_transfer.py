from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

from southbridged.plugins import file_transfer as file_transfer_module
from southbridged.plugins.file_transfer import FileTransferPlugin, safe_name
from southbridged.protocol import Channel, Frame, MsgType

FILE_ID = "0123456789abcdef"


def _frame(msg_type: MsgType, payload: bytes) -> Frame:
    return Frame(msg_type=int(msg_type), channel=int(Channel.FILES), payload=payload)


def _offer(file_id: str, name: str, size: int) -> Frame:
    payload = json.dumps(
        {"id": file_id, "name": name, "size": size, "mime": "application/octet-stream"}
    ).encode()
    return _frame(MsgType.FILE_OFFER, payload)


def _chunk(file_id: str, offset: int, data: bytes) -> Frame:
    payload = file_id.encode("ascii") + offset.to_bytes(8, "little") + data
    return _frame(MsgType.FILE_CHUNK, payload)


def _end(file_id: str, digest: str) -> Frame:
    return _frame(MsgType.FILE_END, json.dumps({"id": file_id, "sha256": digest}).encode())


def _result(file_id: str, ok: bool, error: str = "") -> Frame:
    payload = json.dumps({"id": file_id, "ok": ok, "error": error}).encode()
    return _frame(MsgType.FILE_RESULT, payload)


def _plugin(tmp_path: Path) -> tuple[FileTransferPlugin, list[Frame]]:
    receive = tmp_path / "received"
    outbox = tmp_path / "outbox"
    receive.mkdir()
    outbox.mkdir()
    plugin = FileTransferPlugin(receive_dir=receive, outbox_dir=outbox)
    sent: list[Frame] = []
    plugin.bind_sender(sent.append, alive_fn=lambda: True)
    plugin.bind_session(lambda: object())
    return plugin, sent


def _results(sent: list[Frame]) -> list[dict]:
    return [
        json.loads(f.payload)
        for f in sent
        if f.msg_type == int(MsgType.FILE_RESULT)
    ]


async def test_receive_writes_file_and_replies_ok(tmp_path) -> None:
    plugin, sent = _plugin(tmp_path)
    data = b"southbridge " * 500

    plugin.handle_frame(_offer(FILE_ID, "note.txt", len(data)))
    plugin.handle_frame(_chunk(FILE_ID, 0, data[:700]))
    plugin.handle_frame(_chunk(FILE_ID, 700, data[700:]))
    plugin.handle_frame(_end(FILE_ID, hashlib.sha256(data).hexdigest()))

    written = tmp_path / "received" / "note.txt"
    assert written.read_bytes() == data
    assert not list((tmp_path / "received").glob("*.part"))
    assert plugin.received == 1
    assert _results(sent)[-1]["ok"] is True


async def test_sha_mismatch_fails_and_cleans_part(tmp_path) -> None:
    plugin, sent = _plugin(tmp_path)
    data = b"payload"

    plugin.handle_frame(_offer(FILE_ID, "bad.bin", len(data)))
    plugin.handle_frame(_chunk(FILE_ID, 0, data))
    plugin.handle_frame(_end(FILE_ID, "0" * 64))

    assert not (tmp_path / "received" / "bad.bin").exists()
    assert not list((tmp_path / "received").glob("*.part"))
    result = _results(sent)[-1]
    assert result["ok"] is False
    assert "sha256" in result["error"]


async def test_offset_gap_fails_transfer(tmp_path) -> None:
    plugin, sent = _plugin(tmp_path)
    data = b"0123456789"

    plugin.handle_frame(_offer(FILE_ID, "gap.bin", len(data)))
    plugin.handle_frame(_chunk(FILE_ID, 4, data))

    assert not list((tmp_path / "received").glob("*.part"))
    result = _results(sent)[-1]
    assert result["ok"] is False
    assert "gap" in result["error"]


async def test_path_traversal_is_stripped(tmp_path) -> None:
    plugin, _sent = _plugin(tmp_path)
    data = b"x"

    plugin.handle_frame(_offer(FILE_ID, "../../evil.exe", len(data)))
    plugin.handle_frame(_chunk(FILE_ID, 0, data))
    plugin.handle_frame(_end(FILE_ID, hashlib.sha256(data).hexdigest()))

    assert (tmp_path / "received" / "evil.exe").read_bytes() == data
    assert not (tmp_path / "evil.exe").exists()
    assert not (tmp_path.parent / "evil.exe").exists()
    assert safe_name(r"a\b/c.txt") == "c.txt"
    assert safe_name("..") == "file.bin"


async def test_outbox_sends_and_archives(tmp_path, monkeypatch) -> None:
    plugin, _ = _plugin(tmp_path)
    outbox = tmp_path / "outbox"
    source = outbox / "report.pdf"
    source.write_bytes(b"pdf-bytes " * 40)

    # First scan only records the stable marker; the second may send.
    await plugin._scan_outbox()
    assert not (outbox / "sent").exists()

    recorded: list[Frame] = []

    async def fake_send(session, frame: Frame) -> None:
        recorded.append(frame)

    monkeypatch.setattr(file_transfer_module, "send_control", fake_send)
    task = asyncio.create_task(plugin._scan_outbox())
    for _ in range(200):
        if any(f.msg_type == int(MsgType.FILE_END) for f in recorded):
            break
        await asyncio.sleep(0.005)

    assert [f.msg_type for f in recorded] == [
        int(MsgType.FILE_OFFER),
        int(MsgType.FILE_CHUNK),
        int(MsgType.FILE_END),
    ]
    offer = json.loads(recorded[0].payload)
    assert offer["name"] == "report.pdf"
    assert offer["size"] == 400
    body = b"".join(f.payload[24:] for f in recorded[1:-1])
    assert body == source.read_bytes()
    end = json.loads(recorded[-1].payload)
    assert end["sha256"] == hashlib.sha256(body).hexdigest()

    # The phone answers; the file should be archived out of the outbox.
    plugin.handle_frame(_result(offer["id"], True))
    await asyncio.wait_for(task, 5)
    assert plugin.sent == 1
    assert not source.exists()
    assert (outbox / "sent" / "report.pdf").read_bytes() == b"pdf-bytes " * 40


async def test_outbox_rejection_leaves_file_in_place(tmp_path, monkeypatch) -> None:
    plugin, _ = _plugin(tmp_path)
    outbox = tmp_path / "outbox"
    source = outbox / "rejected.txt"
    source.write_bytes(b"keep me")
    await plugin._scan_outbox()

    recorded: list[Frame] = []

    async def fake_send(session, frame: Frame) -> None:
        recorded.append(frame)

    monkeypatch.setattr(file_transfer_module, "send_control", fake_send)
    task = asyncio.create_task(plugin._scan_outbox())
    for _ in range(200):
        if any(f.msg_type == int(MsgType.FILE_END) for f in recorded):
            break
        await asyncio.sleep(0.005)

    offer = json.loads(recorded[0].payload)
    plugin.handle_frame(_result(offer["id"], False, "disk full"))
    await asyncio.wait_for(task, 5)

    assert plugin.sent == 0
    assert source.exists()
    assert plugin.last_error == "disk full"
    assert not (outbox / "sent" / "rejected.txt").exists()
