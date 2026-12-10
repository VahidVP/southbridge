from __future__ import annotations

import logging

log = logging.getLogger("southbridge.platform.serial")


class SerialSink:
    """NMEA sink: PTY/COM via pyserial when configured, else log-only."""

    def __init__(self, port: str = "") -> None:
        self._port = port
        self._ser = None

    def open(self) -> None:
        if not self._port:
            log.info("gps serial sink: not configured (set serial_port in config)")
            return
        try:
            import serial

            self._ser = serial.Serial(self._port, 9600, timeout=0)
            log.info("gps serial sink: %s", self._port)
        except Exception as exc:
            log.warning("serial open failed: %s", exc)
            self._ser = None

    def close(self) -> None:
        if self._ser:
            self._ser.close()
            self._ser = None

    def write(self, data: bytes) -> None:
        if self._ser:
            try:
                self._ser.write(data)
            except Exception as exc:
                log.warning("serial write failed: %s", exc)
                self.close()
        else:
            log.debug("nmea: %s", data.decode("ascii", "replace").strip())
