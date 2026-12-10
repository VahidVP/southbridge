from __future__ import annotations

import asyncio
import logging
import time

from ..protocol import Frame, ProtocolError, decode_frame
from ..protocol.framing import HEADER_SIZE

log = logging.getLogger("southbridge.udp")


class UdpChannel(asyncio.DatagramProtocol):
    def __init__(self, on_frame) -> None:
        self._on_frame = on_frame
        self._transport: asyncio.DatagramTransport | None = None
        self._closed = asyncio.Event()
        self.rx_frames = 0
        self.rx_bytes = 0
        self.last_rx: float = 0.0

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self._transport = transport  # type: ignore[assignment]
        sock = transport.get_extra_info("socket")
        log.info("udp channel up on %s", sock.getsockname() if sock else "?")

    def connection_lost(self, exc: Exception | None) -> None:
        log.info("UDP transport reported connection lost")
        self._transport = None
        self._closed.set()

    async def wait_closed(self) -> None:
        if self._closed.is_set():
            return
        try:
            await asyncio.wait_for(self._closed.wait(), timeout=2.0)
        except TimeoutError:
            log.warning("udp transport did not confirm shutdown before timeout")

    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) < HEADER_SIZE:
            return
        try:
            frame = decode_frame(data)
        except ProtocolError as exc:
            log.debug("bad datagram from %s: %s", addr, exc)
            return
        self.rx_frames += 1
        self.rx_bytes += len(data)
        self.last_rx = time.monotonic()
        self._on_frame(frame, addr)

    def error_received(self, exc: Exception) -> None:
        log.warning("udp error: %s", exc)

    def send(self, frame: Frame, addr) -> None:
        if self._transport:
            self._transport.sendto(frame.encode(), addr)

    def close(self) -> None:
        transport, self._transport = self._transport, None
        if transport:
            log.info("aborting UDP transport")
            # The desktop never queues outgoing UDP datagrams here. Abort closes
            # the listening socket immediately, which avoids a stale port on
            # Windows when the event loop is shutting down.
            transport.abort()
            sock = getattr(transport, "_sock", None)
            if sock is not None:
                try:
                    sock.close()
                    log.info("closed underlying UDP socket")
                except OSError:
                    pass
        self._closed.set()


async def create_udp_channel(on_frame, host: str = "0.0.0.0", port: int = 8711) -> UdpChannel:
    loop = asyncio.get_running_loop()
    channel = UdpChannel(on_frame)
    await loop.create_datagram_endpoint(lambda: channel, local_addr=(host, port))
    return channel
