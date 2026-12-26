"""One password for the whole site, which is shown on the device. Anyone on the same Wi-Fi could open it otherwise."""
import hashlib
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Hashable
from functools import cache

from openpilot.common.params import Params

PASSWORD_DIGITS = 8
MAX_FAILURES = 10
FAILURE_WINDOW = 60.
TICKET_SEC = 15 * 60.
TICKET_WAIT_SEC = 5.
MAX_TICKETS = 100

_failures: deque[float] = deque(maxlen=MAX_FAILURES)
_lock = threading.Lock()
_tickets: dict[str, tuple[Hashable, float, str]] = {}  # the oldest one first
_new_ticket = threading.Condition()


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


def add_ticket(ticket: str, download: Hashable) -> None:
  """Opens one download for a browser that doesn't have the login. The app makes up the ticket, see startDownload in common.js.

  Tickets are only kept in memory, and don't depend on the clock either. They end early when the server or the device restarts."""
  if not re.fullmatch(r"[0-9a-f]{32}", ticket):
    raise ValueError("this could be guessed")
  now, token = time.monotonic(), get_token()
  with _new_ticket:
    _tickets.pop(ticket, None)
    while _tickets and (len(_tickets) >= MAX_TICKETS or next(iter(_tickets.values()))[1] < now):
      del _tickets[next(iter(_tickets))]
    _tickets[ticket] = (download, now + TICKET_SEC, token)
    _new_ticket.notify_all()


def check_ticket(ticket: str, download: Hashable) -> bool:
  with _new_ticket:
    # the app sends it at the same time as it opens the download, so it can arrive a little later
    _new_ticket.wait_for(lambda: ticket in _tickets, TICKET_WAIT_SEC)
    allowed, end, token = _tickets.get(ticket, (None, 0., ""))
  return allowed == download and time.monotonic() < end and check_token(token)  # a new password ends it too
