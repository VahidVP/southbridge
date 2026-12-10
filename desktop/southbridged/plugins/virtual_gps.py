from __future__ import annotations

import logging

from ..platform_io.serial_sink import SerialSink
from ..protocol import Channel, Frame, MsgType
from .base import Plugin

log = logging.getLogger("southbridge.plugin.virtual_gps")


class VirtualGpsPlugin(Plugin):
    name = "virtual_gps"
    channels = (int(Channel.GPS),)
    msg_types = (int(MsgType.GPS_NMEA),)

    def __init__(self, enabled: bool = True, serial_port: str = "") -> None:
        super().__init__(enabled)
        self._sink = SerialSink(serial_port)
        self.last_sentence = ""
        self.latitude: float | None = None
        self.longitude: float | None = None
        self.altitude: float | None = None
        self.satellites: int = 0

    def start(self) -> None:
        self._sink.open()

    def stop(self) -> None:
        self._sink.close()

    def _parse_nmea(self, text: str) -> None:
        self.last_sentence = text
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("$"):
                continue
            parts = line.split("*")[0].split(",")
            if parts[0] in ("$GPGGA", "$GNGGA") and len(parts) >= 10:
                try:
                    lat_raw, lat_dir = parts[2], parts[3]
                    lon_raw, lon_dir = parts[4], parts[5]
                    if lat_raw and lon_raw:
                        lat_deg = float(lat_raw[:2]) + float(lat_raw[2:]) / 60.0
                        if lat_dir == "S":
                            lat_deg = -lat_deg
                        lon_deg = float(lon_raw[:3]) + float(lon_raw[3:]) / 60.0
                        if lon_dir == "W":
                            lon_deg = -lon_deg
                        self.latitude = round(lat_deg, 6)
                        self.longitude = round(lon_deg, 6)
                    if len(parts) > 7 and parts[7]:
                        self.satellites = int(parts[7])
                    if len(parts) > 9 and parts[9]:
                        self.altitude = float(parts[9])
                except (ValueError, IndexError):
                    pass
            elif parts[0] in ("$GPRMC", "$GNRMC") and len(parts) >= 7:
                try:
                    if parts[2] == "A":
                        lat_raw, lat_dir = parts[3], parts[4]
                        lon_raw, lon_dir = parts[5], parts[6]
                        if lat_raw and lon_raw:
                            lat_deg = float(lat_raw[:2]) + float(lat_raw[2:]) / 60.0
                            if lat_dir == "S":
                                lat_deg = -lat_deg
                            lon_deg = float(lon_raw[:3]) + float(lon_raw[3:]) / 60.0
                            if lon_dir == "W":
                                lon_deg = -lon_deg
                            self.latitude = round(lat_deg, 6)
                            self.longitude = round(lon_deg, 6)
                except (ValueError, IndexError):
                    pass

    def handle_frame(self, frame: Frame, addr=None) -> None:
        if frame.msg_type == int(MsgType.GPS_NMEA):
            text = frame.payload.decode("ascii", "replace").strip()
            self._parse_nmea(text)
            self._sink.write(frame.payload)

    def handle_tunnel(self, kind: str, payload: bytes) -> None:
        if kind == "gps":
            text = payload.decode("ascii", "replace").strip()
            self._parse_nmea(text)
            self._sink.write(payload)
