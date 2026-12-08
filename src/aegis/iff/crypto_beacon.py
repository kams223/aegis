"""Crypto beacon for Aegis native drone IFF authentication.

Aegis native drones continuously broadcast a cryptographically-signed
heartbeat. The beacon uses HMAC-SHA256 with a pre-shared secret key
to authenticate each drone's identity, preventing spoofing.

The beacon message format:
  drone_id:timestamp:position:nonce → HMAC → beacon = message + "." + hmac_hex
"""

import hashlib
import hmac
import time


BEACON_TTL_SECONDS = 5.0  # max age of a valid beacon


def generate_beacon(
    drone_id: str,
    shared_secret: str,
    x: float,
    y: float,
    z: float,
    timestamp_utc: float | None = None,
) -> str:
    """Generate a cryptographically-signed IFF beacon.

    Returns a beacon string that can be verified by any receiver
    possessing the shared secret.
    """
    ts = timestamp_utc or time.time()
    nonce = _generate_nonce()
    message = f"{drone_id}:{ts:.6f}:{x:.2f}:{y:.2f}:{z:.2f}:{nonce}"
    signature = _sign(message, shared_secret)
    return f"{message}.{signature}"


def verify_beacon(
    beacon: str,
    shared_secret: str,
) -> tuple[bool, str | None, dict | None]:
    """Verify a crypto beacon and extract its payload.

    Returns (valid, drone_id, payload_dict) or (False, None, None).
    """
    try:
        parts = beacon.rsplit(".", 1)
        if len(parts) != 2:
            return False, None, None
        message, signature = parts
    except ValueError:
        return False, None, None

    # verify HMAC
    expected_sig = _sign(message, shared_secret)
    if not hmac.compare_digest(signature, expected_sig):
        return False, None, None

    # parse message
    fields = message.split(":")
    if len(fields) != 6:
        return False, None, None

    drone_id = fields[0]
    try:
        ts = float(fields[1])
        x = float(fields[2])
        y = float(fields[3])
        z = float(fields[4])
    except ValueError:
        return False, None, None

    # check TTL
    if abs(time.time() - ts) > BEACON_TTL_SECONDS:
        return False, None, None

    return True, drone_id, {
        "timestamp_utc": ts,
        "x": x,
        "y": y,
        "z": z,
    }


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _sign(message: str, secret: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _generate_nonce() -> str:
    return hashlib.sha256(
        str(time.time()).encode()
    ).hexdigest()[:16]