# ADDED: Sign the exact bytes received, including whitespace.
import hmac

from app.core.errors import AppError


def verify(raw: bytes, header: str, secret: str, now: int, tolerance: int = 300) -> str:
    parts = [item.strip().partition("=") for item in header.split(",")]
    stamps = [value for key, _, value in parts if key == "t"]
    invalid = AppError("INVALID_SIGNATURE", 401, "Invalid signature")
    if len(stamps) != 1:
        raise invalid
    stamp = stamps[0]
    if not (stamp.isascii() and stamp.isdecimal() and len(stamp) <= 12):
        raise invalid
    if abs(now - int(stamp)) > tolerance:
        raise invalid
    expected = hmac.digest(secret.encode(), stamp.encode() + b"." + raw, "sha256")
    for key, _, value in parts:
        if key != "v1" or len(value) != 64:
            continue
        try:
            candidate = bytes.fromhex(value)
        except ValueError:
            continue
        if hmac.compare_digest(candidate, expected):
            return expected.hex()
    raise invalid
