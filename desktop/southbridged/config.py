from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .protocol import DEFAULT_ADMIN_PORT, DEFAULT_TCP_PORT, DEFAULT_UDP_PORT

APP_NAME = "southbridge"


def config_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


@dataclass
class Config:
    host: str = "0.0.0.0"
    link_ip: str = ""  # address the phone dials ("" = auto-detect the LAN IPv4)
    monitor_device: str = ""  # display the phone mirrors ("" = auto-pick virtual/secondary)
    tcp_port: int = DEFAULT_TCP_PORT
    udp_port: int = DEFAULT_UDP_PORT
    admin_port: int = DEFAULT_ADMIN_PORT
    instance_name: str = "Southbridge PC"
    device_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    psk_hex: str = ""
    pair_code: str = ""
    plugins: dict[str, bool] = field(
        default_factory=lambda: {
            "biometric": True,
            "air_mouse": True,
            "virtual_cam": False,
            "studio_mic": False,
            "macro_deck": True,
            "telemetry_hud": True,
            "monitor_stream": False,
            "monitor_control": True,
            "clipboard_sync": True,
            "file_transfer": True,
            "power": True,
            "keyboard": True,
            "volume": True,
        }
    )
    peers: dict[str, dict] = field(default_factory=dict)
    heartbeat_interval_s: float = 2.0
    peer_timeout_s: float = 8.0
    pair_attempts: int = 0

    @property
    def psk(self) -> bytes:
        return bytes.fromhex(self.psk_hex) if self.psk_hex else b""

    @property
    def path(self) -> Path:
        return config_dir() / "config.json"

    @classmethod
    def load(cls) -> Config:
        cfg = cls()
        path = cfg.path
        defaults = dict(cfg.plugins)
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            for key, value in data.items():
                if hasattr(cfg, key):
                    setattr(cfg, key, value)
            if not isinstance(cfg.plugins, dict):
                cfg.plugins = dict(defaults)
            for key, value in defaults.items():
                cfg.plugins.setdefault(key, value)
            for removed in ("gps", "light", "virtual_gps", "ambient_light"):
                cfg.plugins.pop(removed, None)
        else:
            cfg.save()
        return cfg

    def save(self) -> None:
        data = {
            "host": self.host,
            "link_ip": self.link_ip,
            "monitor_device": self.monitor_device,
            "tcp_port": self.tcp_port,
            "udp_port": self.udp_port,
            "admin_port": self.admin_port,
            "instance_name": self.instance_name,
            "device_id": self.device_id,
            "psk_hex": self.psk_hex,
            "pair_code": self.pair_code,
            "plugins": self.plugins,
            "peers": self.peers,
            "heartbeat_interval_s": self.heartbeat_interval_s,
            "peer_timeout_s": self.peer_timeout_s,
            "pair_attempts": self.pair_attempts,
        }
        self.path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    def register_peer_public_key(self, device_id: str, pubkey_hex: str) -> None:
        self.peers[device_id] = {"pubkey_hex": pubkey_hex}
        self.save()
