import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from cryptography.hazmat.primitives.asymmetric import ec

from southbridged.protocol import Flags, Frame, MsgType
from southbridged.protocol.crypto import derive_pair_key, derive_session_key, sign_nonce

root = pathlib.Path(__file__).resolve().parents[1]

hello_payload = b'{"device_id":"phone-01","name":"Pixel","caps":["imu","bio"],"proto":1}'
f1 = Frame(
    msg_type=int(MsgType.HELLO),
    channel=0,
    flags=Flags.NONE,
    seq=1,
    ts_ns=1758000000000000000,
    payload=hello_payload,
)

imu_payload = (
    bytes.fromhex("0000803f00000000000000000000803f")
    + bytes.fromhex("000000000000803f00000040")
    + (1758000000123456789).to_bytes(8, "little")
)
f2 = Frame(
    msg_type=int(MsgType.IMU_SAMPLE),
    channel=0x0010,
    flags=Flags.NONE,
    seq=42,
    ts_ns=1758000000123456789,
    payload=imu_payload,
)

priv = ec.derive_private_key(
    int("4a3f19c8e2b7d6051f8a90c4e5d7b2a1908f7e6d5c4b3a291807060504030211", 16),
    ec.SECP256R1(),
)
nonce = bytes.fromhex(
    "d4f8a19b6c2e5708a3b5c7d9e0f123456789abcdef0123456789abcdef012345"
)
sig = sign_nonce(priv, nonce)
pub = priv.public_key().public_numbers()
psk = bytes(range(32))
key = derive_session_key(psk, bytes([1]) * 32, bytes([2]) * 32)

pair_code = "123456"
pair_key = derive_pair_key(pair_code, bytes([1]) * 32, bytes([2]) * 32)

vectors = {
    "spec": "southbridge-wire-v1",
    "frame_hello": {
        "msg_type": int(MsgType.HELLO),
        "channel": 0,
        "flags": 0,
        "seq": 1,
        "ts_ns": 1758000000000000000,
        "payload_hex": hello_payload.hex(),
        "frame_hex": f1.encode().hex(),
    },
    "frame_imu": {
        "msg_type": int(MsgType.IMU_SAMPLE),
        "channel": 0x0010,
        "flags": 0,
        "seq": 42,
        "ts_ns": 1758000000123456789,
        "payload_hex": imu_payload.hex(),
        "frame_hex": f2.encode().hex(),
    },
    "biometric": {
        "curve": "secp256r1",
        "priv_int_hex": "4a3f19c8e2b7d6051f8a90c4e5d7b2a1908f7e6d5c4b3a291807060504030211",
        "pub_x_hex": format(pub.x, "064x"),
        "pub_y_hex": format(pub.y, "064x"),
        "pub_uncompressed_hex": "04" + format(pub.x, "064x") + format(pub.y, "064x"),
        "nonce_hex": nonce.hex(),
        "sig_hex": sig.hex(),
        "context": "southbridge-auth-v1",
    },
    "session": {
        "psk_hex": psk.hex(),
        "client_random_hex": (bytes([1]) * 32).hex(),
        "server_random_hex": (bytes([2]) * 32).hex(),
        "session_key_hex": key.hex(),
    },
    "pairing": {
        "pair_code": pair_code,
        "client_random_hex": (bytes([1]) * 32).hex(),
        "server_random_hex": (bytes([2]) * 32).hex(),
        "pair_key_hex": pair_key.hex(),
    },
}
out = root / "protocol" / "test_vectors.json"
out.write_text(json.dumps(vectors, indent=2) + "\n", encoding="utf-8")
print("wrote", out)
