"""Request signing between the FlowIQ web backend and the engine (HMAC-SHA256 over timestamp + body)."""
import hashlib
import hmac
import time

MAX_SKEW_S = 300


class AuthError(Exception):
    pass


def sign(secret: str, ts: str, body: bytes) -> str:
    return hmac.new(secret.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()


def verify(secret: str, ts: str | None, signature: str | None, body: bytes, now: float | None = None) -> None:
    if not secret or len(secret) < 32:
        raise AuthError("engine is not configured (ENGINE_SHARED_SECRET missing or shorter than 32 characters)")
    if not ts or not signature:
        raise AuthError("missing signature")
    try:
        skew = abs((now or time.time()) - int(ts))
    except ValueError:
        raise AuthError("bad timestamp") from None
    if skew > MAX_SKEW_S:
        raise AuthError("stale request")
    if not hmac.compare_digest(sign(secret, ts, body), signature):
        raise AuthError("bad signature")
