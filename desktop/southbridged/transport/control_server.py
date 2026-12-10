from __future__ import annotations

import asyncio
import contextlib
import inspect
import ipaddress
import json
import logging
import os
import socket
import time
from dataclasses import dataclass, field

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import ec

from ..config import Config
from ..discovery.mdns import get_local_adapters
from ..protocol import (
    BioStatus,
    Channel,
    Flags,
    Frame,
    MsgType,
    ProtocolError,
    StreamDecoder,
)
from ..protocol.crypto import (
    decrypt_payload,
    derive_pair_key,
    derive_session_key,
    encrypt_payload,
    generate_random,
    hmac_eq,
    verify_nonce,
)

log = logging.getLogger("southbridge.control")

HEARTBEAT_BEAT_NS = 2_000_000_000
MAX_PAIR_ATTEMPTS = 5
PAIR_CODE_LEN = 6


@dataclass
class PeerSession:
    device_id: str
    name: str
    writer: asyncio.StreamWriter
    caps: list[str] = field(default_factory=list)
    session_key: bytes = b""
    send_counter: int = 0
    recv_counters: set[int] = field(default_factory=set)
    last_seen: float = field(default_factory=time.monotonic)
    seq: int = 0
    write_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    link_stats: dict = field(default_factory=dict, repr=False)
    _cipher_key: bytes = field(default=b"", repr=False)
    _cipher: object | None = field(default=None, repr=False)

    def aes_cipher(self):
        key = self.session_key
        if not key:
            return None
        if self._cipher is None or self._cipher_key != key:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            self._cipher_key = key
            self._cipher = AESGCM(key)
        return self._cipher

    @property
    def host(self) -> str:
        peer = self.writer.get_extra_info("peername")
        return str(peer[0]) if peer else "unknown"

    @property
    def port(self) -> int:
        peer = self.writer.get_extra_info("peername")
        return int(peer[1]) if peer and len(peer) > 1 else 0

    def next_seq(self) -> int:
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        return self.seq


class BiometricService:
    def __init__(self, config: Config) -> None:
        self._config = config
        self._pending: dict[str, asyncio.Future] = {}
        self._nonces: dict[str, bytes] = {}

    def pubkey_for(self, device_id: str) -> ec.EllipticCurvePublicKey | None:
        entry = self._config.peers.get(device_id)
        if not entry or not entry.get("pubkey_hex"):
            return None
        data = bytes.fromhex(entry["pubkey_hex"])
        from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
        from cryptography.hazmat.primitives.serialization import load_der_public_key

        try:
            # Raw uncompressed point (0x04 || X || Y) — the usual pairing form.
            return EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), data)
        except ValueError:
            pass
        try:
            # Older pairings stored the SubjectPublicKeyInfo DER instead.
            pub = load_der_public_key(data)
        except (ValueError, TypeError, UnsupportedAlgorithm):
            return None
        return pub if isinstance(pub, ec.EllipticCurvePublicKey) else None

    async def request_auth(self, session: PeerSession, timeout: float = 30.0) -> BioStatus:
        if session.device_id not in self._config.peers:
            log.warning("no registered public key for %s", session.device_id)
            return BioStatus.UNAVAILABLE
        nonce = os.urandom(32)
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[session.device_id] = fut
        self._nonces[session.device_id] = nonce
        await send_control(
            session,
            Frame(
                msg_type=int(MsgType.BIOMETRIC_CHALLENGE),
                channel=int(Channel.BIOMETRIC),
                seq=session.next_seq(),
                payload=nonce,
            ),
        )
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            return BioStatus.TIMEOUT
        finally:
            self._pending.pop(session.device_id, None)
            self._nonces.pop(session.device_id, None)

    def resolve(self, device_id: str, signature: bytes) -> BioStatus:
        nonce = self._nonces.get(device_id)
        fut = self._pending.get(device_id)
        if nonce is None or fut is None or fut.done():
            return BioStatus.FAIL
        if not signature:
            status = BioStatus.FAIL
        elif len(signature) == 1:
            # A single byte means the phone reported a status with no
            # signature (no usable biometric sensor), so surface that instead
            # of pretending the signature check failed.
            try:
                status = BioStatus(signature[0])
            except ValueError:
                status = BioStatus.FAIL
        else:
            try:
                pub = self.pubkey_for(device_id)
                status = BioStatus.UNAVAILABLE if pub is None else (
                    BioStatus.OK if verify_nonce(pub, nonce, signature) else BioStatus.FAIL
                )
            except Exception:
                log.exception("biometric resolve failed for %s", device_id)
                status = BioStatus.FAIL
        fut.set_result(status)
        return status


async def send_control(session: PeerSession, frame: Frame) -> None:
    async with session.write_lock:
        if session.session_key and frame.msg_type not in (int(MsgType.HELLO), int(MsgType.WELCOME)):
            salt = session.session_key[:4]
            enc = encrypt_payload(
                session.session_key,
                salt,
                session.send_counter,
                frame.payload,
                cipher=session.aes_cipher(),
            )
            session.send_counter += 1
            frame = Frame(
                msg_type=frame.msg_type,
                channel=frame.channel,
                flags=frame.flags | Flags.ENCRYPTED,
                seq=frame.seq,
                ts_ns=frame.ts_ns,
                payload=enc,
            )
        session.writer.write(frame.encode())
        await session.writer.drain()


def _maybe_decrypt(session: PeerSession, frame: Frame) -> bytes:
    if frame.flags & Flags.ENCRYPTED and session.session_key:
        try:
            return decrypt_payload(session.session_key, frame.payload, cipher=session.aes_cipher())
        except Exception:
            log.warning("decrypt failed from %s", session.device_id)
            return b""
    return frame.payload


class ControlServer:
    def __init__(self, config: Config, biometric: BiometricService) -> None:
        self._config = config
        self._biometric = biometric
        self.sessions: dict[str, PeerSession] = {}
        self._server: asyncio.AbstractServer | None = None
        self._heartbeat_task: asyncio.Task | None = None
        self.on_session: callable | None = None
        self.on_udp_frame: callable | None = None
        self.on_pointer_frame: callable | None = None
        self.on_config: callable | None = None
        self.mic_info_provider: callable | None = None
        self._pings: dict[int, asyncio.Future] = {}
        self._dialed_tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle_conn, self._config.host, self._config.tcp_port
        )
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())
        log.info("control server on %s:%d", self._config.host, self._config.tcp_port)

    async def stop(self) -> None:
        heartbeat, self._heartbeat_task = self._heartbeat_task, None
        if heartbeat:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)
        server, self._server = self._server, None
        if server:
            server.close()
        sessions, self.sessions = list(self.sessions.values()), {}
        for session in sessions:
            session.writer.close()
        if sessions:
            await asyncio.gather(
                *(session.writer.wait_closed() for session in sessions),
                return_exceptions=True,
            )
        if server:
            await server.wait_closed()

    def get(self, device_id: str) -> PeerSession | None:
        return self.sessions.get(device_id)

    def primary(self) -> PeerSession | None:
        for session in self.sessions.values():
            if time.monotonic() - session.last_seen < self._config.peer_timeout_s:
                return session
        return None

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self._config.heartbeat_interval_s)
            now = time.monotonic()
            for session in list(self.sessions.values()):
                if now - session.last_seen > self._config.peer_timeout_s:
                    log.info("peer %s timed out after %.1fs", session.device_id, now - session.last_seen)
                    self.sessions.pop(session.device_id, None)
                    session.writer.close()
                    continue
                try:
                    await send_control(
                        session,
                        Frame(
                            msg_type=int(MsgType.HEARTBEAT),
                            channel=int(Channel.CONTROL),
                            seq=session.next_seq(),
                            payload=int(time.monotonic() * 1000).to_bytes(8, "little"),
                        ),
                    )
                except Exception:
                    self.sessions.pop(session.device_id, None)
                    with contextlib.suppress(Exception):
                        session.writer.close()

    @staticmethod
    def _matching_lan_local_ip(host: str) -> str | None:
        """Return our physical LAN IP matching `host`'s subnet (never for loopback)."""
        if host.startswith("127.") or host == "localhost":
            return None
        try:
            target = ipaddress.IPv4Address(host)
        except ValueError:
            return None
        if target.is_loopback or target.is_link_local:
            return None
        for adapter in get_local_adapters():
            try:
                net = ipaddress.IPv4Network(f"{adapter['ip']}/{adapter['prefix']}", strict=False)
                if target in net:
                    return adapter["ip"]
            except ValueError:
                continue
        return None

    async def dial(self, host: str, port: int, timeout: float = 8.0) -> str:
        """Open a control connection to the phone (PC → phone direction).

        The phone answers exactly like we do — it sends HELLO first — so the
        dialed socket is fed through the same _handle_conn loop.
        """
        host = (host or "").strip()
        if not host:
            return "error: enter the phone's IP address."
        existing = self.primary()
        if existing is not None:
            return f"Already connected · {existing.name} ({existing.host}:{existing.port})"
        local_ip = self._matching_lan_local_ip(host)
        try:
            if local_ip:
                try:
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(host, port, local_addr=(local_ip, 0)),
                        timeout=timeout,
                    )
                except OSError:
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(host, port), timeout=timeout
                    )
            else:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port), timeout=timeout
                )
        except Exception as exc:
            return f"error: could not reach {host}:{port} — {exc}"
        log.info("dialed the phone at %s:%d", host, port)
        task = asyncio.create_task(self._handle_conn(reader, writer, dialed=host))
        self._dialed_tasks.add(task)
        task.add_done_callback(self._dialed_tasks.discard)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for session in self.sessions.values():
                if session.host == host:
                    return f"Connected to {session.name} · {host}:{port}"
            await asyncio.sleep(0.15)
        writer.close()
        return (
            f"error: {host}:{port} accepted the connection but no Southbridge "
            "phone session followed — is the phone app running?"
        )

    async def _handle_conn(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        dialed: str | None = None,
    ) -> None:
        sock = writer.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(Exception):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            with contextlib.suppress(Exception):
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_TOS, 0x10)
        peer = writer.get_extra_info("peername")
        if dialed:
            log.info("dialed control connection to %s", dialed)
        else:
            log.info("incoming control connection from %s", peer)
        decoder = StreamDecoder()
        session: PeerSession | None = None
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                for frame in decoder.feed(data):
                    session = await self._dispatch(session, frame, writer)
        except (OSError, asyncio.IncompleteReadError, ProtocolError, ValueError) as exc:
            log.info("connection closed (%s): %s", peer, exc)
        finally:
            if session and self.sessions.get(session.device_id) is session:
                self.sessions.pop(session.device_id, None)
            with contextlib.suppress(OSError):
                writer.close()

    async def _dispatch(
        self, session: PeerSession | None, frame: Frame, writer: asyncio.StreamWriter
    ) -> PeerSession | None:
        if frame.msg_type == int(MsgType.HELLO):
            return await self._handle_hello(frame, writer)
        if session is None:
            log.warning(
                "frame 0x%02x before HELLO ignored from %s",
                frame.msg_type,
                writer.get_extra_info("peername"),
            )
            return None
        session.last_seen = time.monotonic()
        payload = _maybe_decrypt(session, frame)

        if frame.msg_type == int(MsgType.HEARTBEAT):
            return session
        monitor_inputs = (int(MsgType.MONITOR_TOUCH), int(MsgType.MONITOR_CTRL))
        plugin_inputs = (
            int(MsgType.CLIPBOARD_TEXT),
            int(MsgType.CLIPBOARD_IMAGE),
            int(MsgType.FILE_OFFER),
            int(MsgType.FILE_CHUNK),
            int(MsgType.FILE_END),
            int(MsgType.FILE_RESULT),
            int(MsgType.POWER),
            int(MsgType.KEYSTROKES),
            int(MsgType.VOLUME_SET),
            int(MsgType.VIDEO_FRAME),
            int(MsgType.AUDIO_PCM),
        )
        pointer_input = frame.msg_type == int(MsgType.POINTER_DELTA) and frame.channel == int(Channel.MOTION)
        if frame.msg_type in monitor_inputs or frame.msg_type in plugin_inputs or pointer_input:
            if self.on_pointer_frame:
                self.on_pointer_frame(
                    Frame(
                        msg_type=frame.msg_type,
                        channel=frame.channel,
                        flags=frame.flags & ~int(Flags.ENCRYPTED),
                        seq=frame.seq,
                        ts_ns=frame.ts_ns,
                        payload=payload,
                    ),
                    session,
                )
            return session
        if frame.msg_type == int(MsgType.BIOMETRIC_RESPONSE):
            try:
                status = self._biometric.resolve(session.device_id, payload)
            except Exception:
                # A bad answer must never take the whole session down.
                log.exception("biometric response handling failed")
                status = BioStatus.FAIL
            await send_control(
                session,
                Frame(
                    msg_type=int(MsgType.BIOMETRIC_RESULT),
                    channel=int(Channel.BIOMETRIC),
                    flags=Flags.REPLY,
                    seq=session.next_seq(),
                    payload=bytes([int(status)]),
                ),
            )
            return session
        if frame.msg_type == int(MsgType.MACRO_EVENT):
            self._route(ModuleTunnel.MACRO, payload)
            return session
        if frame.msg_type == int(MsgType.CONFIG):
            text = payload.decode("utf-8", "replace")
            log.info("config from %s: %s", session.device_id, text)
            if self.on_config:
                try:
                    result = self.on_config(json.loads(text), session)
                    if inspect.isawaitable(result):
                        await result
                except Exception as exc:
                    log.warning("bad CONFIG payload: %s", exc)
            return session
        if frame.msg_type == int(MsgType.BYE):
            writer.close()
            return session
        if frame.msg_type == int(MsgType.TEXT):
            text = payload.decode("utf-8", "replace")
            if text.startswith("pong:"):
                try:
                    token = int(text[5:].split(":", 1)[0])
                except ValueError:
                    token = -1
                fut = self._pings.pop(token, None)
                if fut and not fut.done():
                    fut.set_result(time.time_ns())
                return session
            if text.startswith("cping:"):
                await send_control(
                    session,
                    Frame(
                        msg_type=int(MsgType.TEXT),
                        channel=int(Channel.CONTROL),
                        flags=Flags.REPLY,
                        seq=session.next_seq(),
                        payload=("cpong:" + text[6:]).encode("utf-8"),
                    ),
                )
                return session
            if text.startswith("link_stats:"):
                try:
                    parsed = json.loads(text[11:])
                    if isinstance(parsed, dict):
                        session.link_stats = parsed
                except ValueError:
                    pass
                return session
            log.debug("text: %s", text)
            return session
        if frame.msg_type == int(MsgType.ERROR):
            log.warning("peer error: %s", payload.decode("utf-8", "replace"))
            return session
        return session

    def _route(self, tunnel: str, payload: bytes) -> None:
        if self.on_udp_frame:
            self.on_udp_frame(tunnel, payload)

    async def ping(self, session: PeerSession, timeout: float = 3.0) -> float:
        """Round-trip latency probe via encrypted TEXT ping/pong (returns ms)."""
        token = time.time_ns() & 0x7FFFFFFFFFFFFFFF
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pings[token] = fut
        try:
            await send_control(
                session,
                Frame(
                    msg_type=int(MsgType.TEXT),
                    channel=int(Channel.CONTROL),
                    seq=session.next_seq(),
                    payload=f"ping:{token}".encode(),
                ),
            )
            t1 = await asyncio.wait_for(fut, timeout=timeout)
        except (TimeoutError, ConnectionError, OSError) as exc:
            raise ConnectionError(str(exc)) from exc
        finally:
            self._pings.pop(token, None)
        return (t1 - token) / 1_000_000.0

    async def _handle_hello(
        self, frame: Frame, writer: asyncio.StreamWriter
    ) -> PeerSession:
        info = json.loads(frame.payload.decode("utf-8"))
        device_id = info.get("device_id", "unknown")
        name = info.get("name", device_id)
        caps = info.get("caps", [])
        client_random = bytes.fromhex(info.get("client_random", ""))
        session = PeerSession(device_id=device_id, name=name, writer=writer, caps=caps)
        server_random = generate_random()
        if self._config.psk and len(client_random) == 32:
            session.session_key = derive_session_key(
                self._config.psk, client_random, server_random
            )
        pubkey_hex = info.get("pubkey_hex", "")
        if pubkey_hex and device_id not in self._config.peers:
            self._config.register_peer_public_key(device_id, pubkey_hex)
            log.info("registered new peer public key for %s", device_id)
        adapters = [
            {"name": adapter["name"], "ip": adapter["ip"]}
            for adapter in get_local_adapters(self._config.link_ip)
        ]
        welcome = {
            "session_id": os.urandom(8).hex(),
            "tcp_port": self._config.tcp_port,
            "udp_port": self._config.udp_port,
            "server_caps": sorted(k for k, v in self._config.plugins.items() if v),
            "server_random": server_random.hex(),
            "encrypted": bool(session.session_key),
            "adapters": adapters,
        }
        if self.mic_info_provider is not None:
            with contextlib.suppress(Exception):
                mic_info = self.mic_info_provider() or {}
                welcome["mic_backend"] = str(mic_info.get("backend", "none"))
                welcome["mic_capture_device"] = str(mic_info.get("capture_device", ""))
        pair_code = str(info.get("pair_code", "") or "")
        if pair_code:
            ok = self._try_pair(pair_code)
            welcome["pair"] = "ok" if ok else "fail"
            if ok and self._config.psk and len(client_random) == 32:
                pair_key = derive_pair_key(pair_code, client_random, server_random)
                wrapped = encrypt_payload(pair_key, pair_key[:4], 0, self._config.psk)
                welcome["psk_wrapped"] = wrapped.hex()
                if not session.session_key:
                    session.session_key = derive_session_key(
                        self._config.psk, client_random, server_random
                    )
                welcome["encrypted"] = bool(session.session_key)
                self._config.pair_code = ""
                self._config.pair_attempts = 0
                self._config.save()
                log.info("pairing succeeded for %s (%s)", name, device_id)
        await send_control(
            session,
            Frame(
                msg_type=int(MsgType.WELCOME),
                channel=int(Channel.CONTROL),
                flags=Flags.REPLY,
                seq=session.next_seq(),
                payload=json.dumps(welcome).encode("utf-8"),
            ),
        )
        old_session = self.sessions.get(device_id)
        if old_session is not None and old_session.writer is not writer:
            with contextlib.suppress(OSError):
                old_session.writer.close()
        self.sessions[device_id] = session
        log.info("session established: %s (%s) encrypted=%s", name, device_id, bool(session.session_key))
        if self.on_session:
            result = self.on_session(session)
            if inspect.isawaitable(result):
                await result
        return session

    def _try_pair(self, pair_code: str) -> bool:
        """Validate the 6-digit pairing wizard code (rate-limited, single-use)."""
        if (
            not self._config.pair_code
            or len(pair_code) != PAIR_CODE_LEN
            or not hmac_eq(pair_code.encode(), self._config.pair_code.encode())
        ):
            self._config.pair_attempts += 1
            if self._config.pair_attempts >= MAX_PAIR_ATTEMPTS:
                log.warning("pairing code invalidated after %d failed attempts", MAX_PAIR_ATTEMPTS)
                self._config.pair_code = ""
                self._config.pair_attempts = 0
            self._config.save()
            log.warning("pairing attempt rejected for %s", pair_code)
            return False
        return True


class ModuleTunnel:
    MACRO = "macro"
    AUDIO = "audio"
