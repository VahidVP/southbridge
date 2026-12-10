from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import struct
import time
from dataclasses import dataclass, field

from southbridged.protocol import (
    Channel,
    Flags,
    Frame,
    MsgType,
    ProtocolError,
    StreamDecoder,
)
from southbridged.protocol.crypto import (
    decrypt_payload,
    derive_pair_key,
    derive_session_key,
    encrypt_payload,
    generate_random,
    sign_nonce,
)

from .identity import PhoneIdentity
from .sensors import imu_payload, light_lux_payload, synthetic_nmea

log = logging.getLogger("phone_sim.client")

FLAGS_ENCRYPTED = 1 << 2


@dataclass
class SimStats:
    connected: bool = False
    encrypted: bool = False
    server: str = ""
    session_key: bytes = b""
    tcp_rx: int = 0
    tcp_tx: int = 0
    udp_tx: int = 0
    imu_sent: int = 0
    light_sent: int = 0
    gps_sent: int = 0
    biometrics: int = 0
    biometric_ok: int = 0
    pair_failed: bool = False
    last_telemetry: dict = field(default_factory=dict)


class PhoneSimulator:
    def __init__(
        self,
        host: str,
        port: int,
        identity: PhoneIdentity | None = None,
        psk_hex: str = "",
        rate_hz: float = 200.0,
        biometric_mode: str = "auto",
        biometric_delay_s: float = 0.15,
        stream_imu: bool = True,
        stream_light: bool = True,
        stream_gps: bool = True,
        pair_code: str = "",
        prompt_input=None,
    ) -> None:
        self.host = host
        self.port = port
        self.identity = identity or PhoneIdentity()
        self.psk_hex = psk_hex
        self.pair_code = pair_code
        self.rate_hz = rate_hz
        self.biometric_mode = biometric_mode
        self.biometric_delay_s = biometric_delay_s
        self.stream_imu = stream_imu
        self.stream_light = stream_light
        self.stream_gps = stream_gps
        self.prompt_input = prompt_input or input
        self.stats = SimStats()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._decoder = StreamDecoder()
        self._client_random = generate_random()
        self._send_counter = 0
        self._seq = 0
        self._udp: asyncio.DatagramTransport | None = None
        self._tasks: list[asyncio.Task] = []
        self.on_telemetry = None
        self.on_biometric_result = None

    async def run(self, duration_s: float | None = None) -> SimStats:
        await self._connect()
        await self._handshake()
        self._tasks = [
            asyncio.create_task(self._read_loop()),
            asyncio.create_task(self._imu_loop()),
            asyncio.create_task(self._ambient_loop()),
        ]
        try:
            if duration_s is None:
                await asyncio.Event().wait()
            else:
                await asyncio.sleep(duration_s)
        finally:
            await self.close()
        return self.stats

    async def _connect(self) -> None:
        self._reader, self._writer = await asyncio.open_connection(self.host, self.port)
        sock = self._writer.get_extra_info("socket")
        if sock:
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.stats.server = f"{self.host}:{self.port}"
        log.info("TCP connected to %s", self.stats.server)

    async def _handshake(self) -> None:
        assert self._writer is not None
        hello = {
            "device_id": self.identity.device_id,
            "name": self.identity.device_name,
            "caps": ["imu", "biometric", "gps", "light", "macro"],
            "proto": 1,
            "client_random": self._client_random.hex(),
            "pair_code": self.pair_code,
            "pubkey_hex": self.identity.pubkey_uncompressed_hex,
        }
        await self._send_raw(
            Frame(
                msg_type=int(MsgType.HELLO),
                channel=int(Channel.CONTROL),
                seq=self._next_seq(),
                payload=json.dumps(hello).encode("utf-8"),
            )
        )
        frame = await self._read_one(timeout=5.0)
        if frame.msg_type != int(MsgType.WELCOME):
            raise ProtocolError(f"expected WELCOME, got 0x{frame.msg_type:02x}")
        welcome = json.loads(frame.payload.decode("utf-8"))
        if welcome.get("pair") == "fail":
            log.warning("pairing code rejected by daemon")
        wrapped = welcome.get("psk_wrapped", "")
        if wrapped and self.pair_code:
            pair_key = derive_pair_key(
                self.pair_code,
                self._client_random,
                bytes.fromhex(welcome.get("server_random", "")),
            )
            self.psk_hex = decrypt_payload(pair_key, bytes.fromhex(wrapped)).hex()
            log.info("pairing ok — psk stored (%d hex chars)", len(self.psk_hex))
        if self.psk_hex:
            self.stats.session_key = derive_session_key(
                bytes.fromhex(self.psk_hex),
                self._client_random,
                bytes.fromhex(welcome.get("server_random", "")),
            )
            self.stats.encrypted = True
        self.stats.connected = True
        udp_port = int(welcome.get("udp_port", 0))
        await self._open_udp(udp_port)
        log.info(
            "handshake ok session=%s encrypted=%s udp=%d",
            welcome.get("session_id", "?"),
            self.stats.encrypted,
            udp_port,
        )
        if self.pair_code and not welcome.get("psk_wrapped"):
            self.stats.pair_failed = True

    async def _open_udp(self, port: int) -> None:
        loop = asyncio.get_running_loop()

        class _Sink(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.transport = transport

            def error_received(self, exc):
                log.debug("udp error: %s", exc)

        self._udp, _ = await loop.create_datagram_endpoint(
            _Sink, remote_addr=(self.host, port)
        )

    async def _read_loop(self) -> None:
        assert self._reader is not None
        try:
            while True:
                data = await self._reader.read(65536)
                if not data:
                    log.info("server closed connection")
                    self.stats.connected = False
                    break
                for frame in self._decoder.feed(data):
                    await self._handle_frame(frame)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("read loop ended: %s", exc)
            self.stats.connected = False

    async def _handle_frame(self, frame: Frame) -> None:
        self.stats.tcp_rx += 1
        payload = frame.payload
        if frame.flags & FLAGS_ENCRYPTED and self.stats.session_key:
            try:
                payload = decrypt_payload(self.stats.session_key, payload)
            except Exception as exc:
                log.warning("decrypt failed: %s", exc)
                return
        if frame.msg_type == int(MsgType.BIOMETRIC_CHALLENGE):
            await self._answer_biometric(payload)
        elif frame.msg_type == int(MsgType.BIOMETRIC_RESULT):
            status = payload[0] if payload else -1
            self.stats.biometrics += 1
            if status == 0:
                self.stats.biometric_ok += 1
            log.info(
                "biometric result: %s",
                {0: "OK", 1: "FAIL", 2: "TIMEOUT", 3: "UNAVAILABLE"}.get(status, status),
            )
            if self.on_biometric_result:
                self.on_biometric_result(status)
        elif frame.msg_type == int(MsgType.TELEMETRY):
            with contextlib.suppress(json.JSONDecodeError):
                self.stats.last_telemetry = json.loads(payload.decode("utf-8"))
            if self.on_telemetry:
                self.on_telemetry(self.stats.last_telemetry)
        elif frame.msg_type == int(MsgType.HEARTBEAT):
            pass
        elif frame.msg_type == int(MsgType.CONFIG):
            log.info("config: %s", payload.decode("utf-8", "replace"))
        elif frame.msg_type == int(MsgType.TEXT):
            text = payload.decode("utf-8", "replace")
            if text.startswith("ping:"):
                log.info("answering latency ping")
                await self._send(
                    int(MsgType.TEXT), int(Channel.CONTROL), text.replace("ping", "pong", 1).encode("utf-8")
                )
            else:
                log.debug("text: %s", text)
        elif frame.msg_type == int(MsgType.BYE):
            log.info("server said bye")
            self.stats.connected = False
        else:
            log.debug("unhandled msg 0x%02x", frame.msg_type)

    async def _answer_biometric(self, nonce: bytes) -> None:
        if self.biometric_mode == "prompt":
            await asyncio.get_running_loop().run_in_executor(
                None, lambda: self.prompt_input("  [sim] BIOMETRIC — press Enter to authenticate… ")
            )
        elif self.biometric_delay_s > 0:
            await asyncio.sleep(self.biometric_delay_s)
        signature = sign_nonce(self.identity.private_key, nonce)
        await self._send(int(MsgType.BIOMETRIC_RESPONSE), int(Channel.BIOMETRIC), signature)
        log.info("biometric signed (%d B)", len(signature))

    async def _imu_loop(self) -> None:
        if not self.stream_imu or self._udp is None:
            return
        period = 1.0 / max(self.rate_hz, 1.0)
        start = time.monotonic()
        next_t = start
        while True:
            now = time.monotonic()
            if now < next_t:
                await asyncio.sleep(next_t - now)
                continue
            frame = Frame(
                msg_type=int(MsgType.IMU_SAMPLE),
                channel=int(Channel.MOTION),
                seq=self._next_seq(),
                ts_ns=time.time_ns(),
                payload=imu_payload(now - start),
            )
            self._udp.sendto(frame.encode())
            self.stats.udp_tx += 1
            self.stats.imu_sent += 1
            next_t += period
            if next_t < now - 1.0:
                next_t = now + period

    async def _ambient_loop(self) -> None:
        t0 = time.monotonic()
        light_every = 1.0
        next_light = t0 + light_every
        next_gps = t0 + 1.0
        while True:
            await asyncio.sleep(0.25)
            if not self.stats.connected:
                break
            now = time.monotonic()
            t = now - t0
            if self.stream_light and now >= next_light:
                frame = Frame(
                    msg_type=int(MsgType.LIGHT_LUX),
                    channel=int(Channel.AMBIENT),
                    seq=self._next_seq(),
                    payload=light_lux_payload(t),
                )
                await self._send_raw(frame)
                self.stats.light_sent += 1
                next_light = now + light_every
            if self.stream_gps and now >= next_gps:
                for sentence in synthetic_nmea(t):
                    await self._send(
                        int(MsgType.GPS_NMEA), int(Channel.GPS), sentence.encode("ascii")
                    )
                    self.stats.gps_sent += 1
                next_gps = now + 1.0

    async def send_macro(self, macro_id: int, pressed: bool = True) -> None:
        payload = struct.pack("<IB", macro_id, 1 if pressed else 0)
        await self._send(int(MsgType.MACRO_EVENT), int(Channel.MACRO), payload)

    async def _send(self, msg_type: int, channel: int, payload: bytes) -> None:
        if self.stats.session_key:
            salt = self.stats.session_key[:4]
            blob = encrypt_payload(
                self.stats.session_key, salt, self._send_counter, payload
            )
            self._send_counter += 1
            await self._send_raw(
                Frame(
                    msg_type=msg_type,
                    channel=channel,
                    flags=Flags.ENCRYPTED,
                    seq=self._next_seq(),
                    payload=blob,
                )
            )
        else:
            await self._send_raw(
                Frame(
                    msg_type=msg_type,
                    channel=channel,
                    seq=self._next_seq(),
                    payload=payload,
                )
            )

    async def _send_raw(self, frame: Frame) -> None:
        if self._writer is None:
            return
        self._writer.write(frame.encode())
        await self._writer.drain()
        self.stats.tcp_tx += 1

    async def _read_one(self, timeout: float = 5.0) -> Frame:
        assert self._reader is not None
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("no frame from server")
            data = await asyncio.wait_for(self._reader.read(65536), timeout=remaining)
            if not data:
                raise ConnectionError("server closed during handshake")
            frames = self._decoder.feed(data)
            if frames:
                return frames[0]

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0x7FFFFFFF
        return self._seq

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        self._tasks = []
        if self._udp:
            self._udp.close()
            self._udp = None
        if self._writer:
            with contextlib.suppress(Exception):
                await self._send_raw(
                    Frame(
                        msg_type=int(MsgType.BYE),
                        channel=int(Channel.CONTROL),
                        payload=b"sim exit",
                    )
                )
            self._writer.close()
            self._writer = None
        self.stats.connected = False
