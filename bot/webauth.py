"""Пароль веб-админки: PBKDF2-SHA256 с солью, защита от перебора по IP."""
import hashlib
import hmac
import os
import time

ROUNDS = 200_000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ROUNDS)
    return f"pbkdf2${ROUNDS}${salt.hex()}${dk.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, digest = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(dk.hex(), digest)
    except (ValueError, AttributeError):
        return False


class Throttle:
    """5 неудачных попыток с одного IP - пауза 15 минут."""

    def __init__(self, limit: int = 5, window: int = 900) -> None:
        self.limit, self.window = limit, window
        self.fails: dict[str, list[float]] = {}

    def blocked(self, ip: str) -> bool:
        t = time.monotonic()
        recent = [x for x in self.fails.get(ip, []) if t - x < self.window]
        self.fails[ip] = recent
        return len(recent) >= self.limit

    def fail(self, ip: str) -> None:
        self.fails.setdefault(ip, []).append(time.monotonic())
        if len(self.fails) > 10_000:
            self.fails.clear()

    def ok(self, ip: str) -> None:
        self.fails.pop(ip, None)
