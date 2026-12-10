from __future__ import annotations

import ctypes
import json
import logging
import subprocess
import time

from ..protocol import Channel, Frame, MsgType
from ..protocol.crypto import verify_nonce
from .base import Plugin

log = logging.getLogger("southbridge.plugin.power")

ACTIONS = ("lock", "shutdown", "restart", "sleep", "hibernate")
# The phone signs power:<action>:<ts>; refuse anything older than this so a
# captured frame cannot be replayed later.
CLOCK_SKEW_MS = 120_000


def _pubkey_for(config, device_id: str):
    entry = config.peers.get(device_id) if config else None
    if not entry or not entry.get("pubkey_hex"):
        return None
    data = bytes.fromhex(entry["pubkey_hex"])
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import load_der_public_key

    try:
        return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), data)
    except ValueError:
        pass
    try:
        pub = load_der_public_key(data)
    except (ValueError, TypeError):
        return None
    return pub if isinstance(pub, ec.EllipticCurvePublicKey) else None


def run_action(action: str) -> None:
    """Execute one power action in the current user session."""
    if action == "lock":
        ctypes.windll.user32.LockWorkStation()
    elif action == "shutdown":
        subprocess.Popen(["shutdown", "/s", "/t", "0"], creationflags=subprocess.CREATE_NO_WINDOW)
    elif action == "restart":
        subprocess.Popen(["shutdown", "/r", "/t", "0"], creationflags=subprocess.CREATE_NO_WINDOW)
    elif action == "sleep":
        # Hibernate=FALSE requests plain sleep whatever the hibernation state.
        ctypes.windll.powrprof.SetSuspendState(0, 0, 0)
    elif action == "hibernate":
        ctypes.windll.powrprof.SetSuspendState(1, 0, 0)
    else:
        raise ValueError(f"unknown action {action}")


class PowerPlugin(Plugin):
    """Phone-initiated power actions, each gated by a phone-signed request."""

    name = "power"
    channels = (int(Channel.POWER),)
    msg_types = (int(MsgType.POWER),)

    def __init__(self, enabled: bool = True) -> None:
        super().__init__(enabled)
        self._send = None
        self._alive = None
        self._session_fn = None
        self._config = None
        self.last_action = ""
        self.last_status = "idle"
        self.last_error = ""

    def bind_sender(self, send_fn, alive_fn=None) -> None:
        self._send = send_fn
        self._alive = alive_fn

    def bind_session(self, session_fn) -> None:
        self._session_fn = session_fn

    def bind_config(self, config) -> None:
        self._config = config

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type != int(MsgType.POWER):
            return
        try:
            data = json.loads(frame.payload.decode("utf-8"))
            action = str(data.get("action", "")).lower()
            ts = int(data.get("ts", 0))
            sig = bytes.fromhex(str(data.get("sig", "")))
        except (ValueError, TypeError, json.JSONDecodeError):
            self._reply("", False, "malformed power request")
            return

        if action not in ACTIONS:
            self._reply(action, False, "unknown action")
            return
        now_ms = int(time.time() * 1000)
        if abs(now_ms - ts) > CLOCK_SKEW_MS:
            self._reply(action, False, "request expired")
            return

        session = self._session_fn() if self._session_fn else None
        device_id = session.device_id if session is not None else None
        pub = _pubkey_for(self._config, device_id) if device_id else None
        if pub is None:
            self._reply(action, False, "no registered phone key")
            return
        message = f"power:{action}:{ts}".encode()
        if not verify_nonce(pub, message, sig):
            self._reply(action, False, "signature rejected")
            log.warning("power: signature rejected for %s (%s)", device_id, action)
            return

        try:
            run_action(action)
        except Exception as exc:  # report any OS failure back to the phone
            self._reply(action, False, str(exc))
            log.warning("power: %s failed: %s", action, exc)
            return
        self.last_action = action
        self.last_status = "ok"
        self.last_error = ""
        log.info("power: %s requested by %s", action, device_id or addr)
        self._reply(action, True, "")

    def _reply(self, action: str, ok: bool, error: str) -> None:
        if self._send is None:
            return
        if self._alive is not None and not self._alive():
            return
        payload = json.dumps({"action": action, "ok": ok, "error": error}).encode("utf-8")
        try:
            self._send(
                Frame(
                    msg_type=int(MsgType.POWER_RESULT),
                    channel=int(Channel.POWER),
                    payload=payload,
                )
            )
        except Exception as exc:
            log.warning("POWER_RESULT send failed: %s", exc)
