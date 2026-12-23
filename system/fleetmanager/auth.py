"""One password for the whole site, which is shown on the device. Anyone on the same Wi-Fi could open it otherwise."""
import hashlib
import secrets
import threading
import time
from collections import deque
from functools import cache

from openpilot.common.params import Params

PASSWORD_DIGITS = 8
MAX_FAILURES = 10
FAILURE_WINDOW = 60.

_failures: deque[float] = deque(maxlen=MAX_FAILURES)
_lock = threading.Lock()


def get_password() -> str:
  params = Params()
  password: str | None = params.get("FleetManagerPassword")
  if not password:
    password = "".join(secrets.choice("0123456789") for _ in range(PASSWORD_DIGITS))
    params.put("FleetManagerPassword", password)
  return password


def get_token() -> str:
  """What the browser keeps after a login. It stays the same until the password changes.

  It has no time in it, because the clock of the device is wrong after every start, until it has a connection or a GPS position."""
  return _derive_token(get_password())


@cache
def _derive_token(password: str) -> str:
  # slow, so that somebody with a token can't find the password by trying all of them
  return hashlib.pbkdf2_hmac("sha256", password.encode(), b"fleetmanager session", 300_000).hex()


def check_token(token: str) -> bool:
  return secrets.compare_digest(token.encode(), get_token().encode())


def is_blocked() -> bool:
  """Limited for everyone together, since it's easy to change your address on a local network."""
  with _lock:
    return len(_failures) == MAX_FAILURES and time.monotonic() - _failures[0] < FAILURE_WINDOW


def check_password(password: str) -> bool:
  if is_blocked():
    return False
  if secrets.compare_digest(password.strip().encode(), get_password().encode()):
    return True
  with _lock:
    _failures.append(time.monotonic())
  return False
