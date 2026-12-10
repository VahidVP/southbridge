from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec


def identity_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / "southbridge"
    d.mkdir(parents=True, exist_ok=True)
    return d / "phone_sim_identity.json"


class PhoneIdentity:
    """EC P-256 identity standing in for the Android Keystore key."""

    def __init__(self) -> None:
        self.device_id: str
        self.device_name: str
        self._priv_int: int
        self._load_or_create()

    def _load_or_create(self) -> None:
        path = identity_path()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            self.device_id = data["device_id"]
            self.device_name = data.get("device_name", "Sim Phone")
            self._priv_int = int(data["priv_int_hex"], 16)
            return
        self.device_id = str(uuid.uuid4())
        self.device_name = "Sim Phone"
        self._priv_int = ec.generate_private_key(ec.SECP256R1()).private_numbers().private_value
        path.write_text(
            json.dumps(
                {
                    "device_id": self.device_id,
                    "device_name": self.device_name,
                    "priv_int_hex": format(self._priv_int, "064x"),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    @property
    def private_key(self) -> ec.EllipticCurvePrivateKey:
        return ec.derive_private_key(self._priv_int, ec.SECP256R1())

    @property
    def pubkey_uncompressed_hex(self) -> str:
        numbers = self.private_key.public_key().public_numbers()
        return "04" + format(numbers.x, "064x") + format(numbers.y, "064x")
