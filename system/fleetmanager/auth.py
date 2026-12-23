"""One password for the whole site, which is shown on the device. Anyone on the same Wi-Fi could open it otherwise."""
import hashlib
import secrets
import threading
import time
from collections import deque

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


def get_session_key() -> bytes:
  """Derived from the password, so that sessions survive a restart and end when the password changes."""
  # the session cookie is signed with this, so it has to be slow to try all passwords against one
  return hashlib.pbkdf2_hmac("sha256", get_password().encode(), b"fleetmanager session", 300_000)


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
