from __future__ import annotations

import json
import time
from types import SimpleNamespace

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from southbridged.plugins import power as power_module
from southbridged.plugins.power import PowerPlugin
from southbridged.protocol import Channel, Frame, MsgType

DEVICE = "phone-under-test"


def _keypair() -> tuple[ec.EllipticCurvePrivateKey, str]:
    priv = ec.generate_private_key(ec.SECP256R1())
    der = priv.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return priv, der.hex()


def _sign(priv: ec.EllipticCurvePrivateKey, message: bytes) -> str:
    return priv.sign(message + b"southbridge-auth-v1", ec.ECDSA(hashes.SHA256())).hex()


def _plugin(priv_hex: str) -> tuple[PowerPlugin, list[Frame]]:
    plugin = PowerPlugin(enabled=True)
    plugin.bind_config(SimpleNamespace(peers={DEVICE: {"pubkey_hex": priv_hex}}))
    plugin.bind_session(lambda: SimpleNamespace(device_id=DEVICE))
    sent: list[Frame] = []
    plugin.bind_sender(sent.append, alive_fn=lambda: True)
    return plugin, sent


def _power_frame(action: str, ts: int, sig: str) -> Frame:
    payload = json.dumps({"action": action, "ts": ts, "sig": sig}).encode()
    return Frame(msg_type=int(MsgType.POWER), channel=int(Channel.POWER), payload=payload)


def _results(sent: list[Frame]) -> list[dict]:
    return [
        json.loads(f.payload)
        for f in sent
        if f.msg_type == int(MsgType.POWER_RESULT)
    ]


def test_signed_action_executes_and_replies_ok(monkeypatch) -> None:
    priv, pub_hex = _keypair()
    plugin, sent = _plugin(pub_hex)
    executed: list[str] = []
    monkeypatch.setattr(power_module, "run_action", executed.append)

    ts = int(time.time() * 1000)
    sig = _sign(priv, f"power:lock:{ts}".encode())
    plugin.handle_frame(_power_frame("lock", ts, sig))

    assert executed == ["lock"]
    result = _results(sent)[-1]
    assert result == {"action": "lock", "ok": True, "error": ""}
    assert plugin.last_status == "ok"


def test_bad_signature_is_rejected(monkeypatch) -> None:
    _, pub_hex = _keypair()
    other, _ = _keypair()
    plugin, sent = _plugin(pub_hex)
    executed: list[str] = []
    monkeypatch.setattr(power_module, "run_action", executed.append)

    ts = int(time.time() * 1000)
    sig = _sign(other, f"power:shutdown:{ts}".encode())
    plugin.handle_frame(_power_frame("shutdown", ts, sig))

    assert executed == []
    result = _results(sent)[-1]
    assert result["ok"] is False
    assert "signature" in result["error"]


def test_stale_request_is_rejected(monkeypatch) -> None:
    priv, pub_hex = _keypair()
    plugin, sent = _plugin(pub_hex)
    executed: list[str] = []
    monkeypatch.setattr(power_module, "run_action", executed.append)

    ts = int(time.time() * 1000) - 300_000
    sig = _sign(priv, f"power:restart:{ts}".encode())
    plugin.handle_frame(_power_frame("restart", ts, sig))

    assert executed == []
    assert _results(sent)[-1]["error"] == "request expired"


def test_unknown_action_is_rejected(monkeypatch) -> None:
    priv, pub_hex = _keypair()
    plugin, sent = _plugin(pub_hex)
    executed: list[str] = []
    monkeypatch.setattr(power_module, "run_action", executed.append)

    ts = int(time.time() * 1000)
    sig = _sign(priv, f"power:explode:{ts}".encode())
    plugin.handle_frame(_power_frame("explode", ts, sig))

    assert executed == []
    assert _results(sent)[-1]["error"] == "unknown action"


def test_unregistered_phone_is_rejected(monkeypatch) -> None:
    priv, _ = _keypair()
    plugin, sent = _plugin("")
    plugin.bind_config(SimpleNamespace(peers={}))
    executed: list[str] = []
    monkeypatch.setattr(power_module, "run_action", executed.append)

    ts = int(time.time() * 1000)
    sig = _sign(priv, f"power:sleep:{ts}".encode())
    plugin.handle_frame(_power_frame("sleep", ts, sig))

    assert executed == []
    assert _results(sent)[-1]["error"] == "no registered phone key"


def test_malformed_payload_is_rejected(monkeypatch) -> None:
    _, pub_hex = _keypair()
    plugin, sent = _plugin(pub_hex)
    executed: list[str] = []
    monkeypatch.setattr(power_module, "run_action", executed.append)

    plugin.handle_frame(
        Frame(msg_type=int(MsgType.POWER), channel=int(Channel.POWER), payload=b"not json")
    )

    assert executed == []
    assert _results(sent)[-1]["error"] == "malformed power request"


def test_run_action_dispatches_to_windows_calls(monkeypatch) -> None:
    calls: list[tuple] = []

    fake_user32 = SimpleNamespace(LockWorkStation=lambda: calls.append(("lock",)))
    fake_powrprof = SimpleNamespace(
        SetSuspendState=lambda h, f, w: calls.append(("suspend", h, f, w))
    )
    fake_windll = SimpleNamespace(user32=fake_user32, powrprof=fake_powrprof)
    monkeypatch.setattr(
        power_module,
        "ctypes",
        SimpleNamespace(windll=fake_windll),
    )

    class FakePopen:
        def __init__(self, args, creationflags=0):
            calls.append(("popen", tuple(args)))

    monkeypatch.setattr(
        power_module,
        "subprocess",
        SimpleNamespace(Popen=FakePopen, CREATE_NO_WINDOW=0x08000000),
    )

    power_module.run_action("lock")
    power_module.run_action("sleep")
    power_module.run_action("hibernate")
    power_module.run_action("shutdown")
    power_module.run_action("restart")

    assert ("lock",) in calls
    assert ("suspend", 0, 0, 0) in calls
    assert ("suspend", 1, 0, 0) in calls
    assert ("popen", ("shutdown", "/s", "/t", "0")) in calls
    assert ("popen", ("shutdown", "/r", "/t", "0")) in calls
