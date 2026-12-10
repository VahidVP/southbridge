from __future__ import annotations

import math
import struct
import time


def synthetic_quat(t: float) -> tuple[float, float, float, float]:
    """Slow figure-eight orientation so air-mouse motion is visible."""
    yaw = 0.35 * math.sin(t * 0.7)
    pitch = 0.20 * math.sin(t * 0.45 + 1.0)
    half_yaw = yaw / 2.0
    half_pitch = pitch / 2.0
    qy = math.sin(half_yaw)
    qw = math.cos(half_yaw)
    qx = math.sin(half_pitch)
    qz = 0.0
    return qx, qy, qz, qw


def synthetic_accel(t: float) -> tuple[float, float, float]:
    return (
        0.15 * math.sin(t * 2.0),
        0.10 * math.cos(t * 1.7),
        9.81 + 0.05 * math.sin(t * 3.0),
    )


def imu_payload(t: float) -> bytes:
    qx, qy, qz, qw = synthetic_quat(t)
    ax, ay, az = synthetic_accel(t)
    return (
        struct.pack("<4f", qx, qy, qz, qw)
        + struct.pack("<3f", ax, ay, az)
        + struct.pack("<Q", time.time_ns())
    )


def light_lux_payload(t: float) -> bytes:
    lux = 180.0 + 60.0 * math.sin(t * 0.3)
    return struct.pack("<fQ", lux, time.time_ns())


def synthetic_nmea(t: float) -> list[str]:
    lat = 48.8584 + 0.0002 * math.sin(t * 0.1)
    lon = 2.2945 + 0.0002 * math.cos(t * 0.1)
    return [_gpgga(lat, lon, 35.0), _gprmc(lat, lon)]


def _nmea_checksum(body: str) -> str:
    cs = 0
    for ch in body:
        cs ^= ord(ch)
    return f"{cs:02X}"


def _deg_to_nmea(value: float, deg_digits: int) -> str:
    abs_val = abs(value)
    degrees = int(abs_val)
    minutes = (abs_val - degrees) * 60.0
    return f"{degrees:0{deg_digits + 1}d}{minutes:07.4f}"


def _utc_hms() -> str:
    now = time.gmtime()
    return f"{now.tm_hour:02d}{now.tm_min:02d}{now.tm_sec:02d}.00"


def _utc_dmy() -> str:
    now = time.gmtime()
    return f"{now.tm_mday:02d}{now.tm_mon:02d}{now.tm_year % 100:02d}"


def _gpgga(lat: float, lon: float, alt: float) -> str:
    body = (
        f"GPGGA,{_utc_hms()},{_deg_to_nmea(lat, 2)},{_hemis(lat, 'N', 'S')},"
        f"{_deg_to_nmea(lon, 3)},{_hemis(lon, 'E', 'W')},1,08,1.0,{alt:.1f},M,0.0,M,,"
    )
    return f"${body}*{_nmea_checksum(body)}\r\n"


def _gprmc(lat: float, lon: float) -> str:
    body = (
        f"GPRMC,{_utc_hms()},A,{_deg_to_nmea(lat, 2)},{_hemis(lat, 'N', 'S')},"
        f"{_deg_to_nmea(lon, 3)},{_hemis(lon, 'E', 'W')},0.0,0.0,{_utc_dmy()},,,A"
    )
    return f"${body}*{_nmea_checksum(body)}\r\n"


def _hemis(value: float, pos: str, neg: str) -> str:
    return pos if value >= 0 else neg
