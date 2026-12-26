"""Tells phones and computers on the same network where dsf.local is (multicast DNS, RFC 6762).

A hotspot can give the device another address every time, and an icon on the home screen of a phone only works with one that stays
the same. AGNOS has nothing that does this. Only answers questions, which is all that finding an address needs."""
import socket
import struct
import time

from openpilot.common.swaglog import cloudlog

NAME = "dsf.local"
GROUP, PORT = "224.0.0.251", 5353
TTL = 120
JOIN_INTERVAL = 10.  # s, networks come and go

IS_ANSWER = 0x8400  # and we are the authority
A, NSEC = 1, 47
IN_AND_REPLACE = 0x8001  # the internet class, and what was known before isn't true anymore


def _encode_name(name: str) -> bytes:
  return b"".join(bytes([len(label)]) + label.encode() for label in name.split(".")) + b"\0"


def _read_name(packet: bytes, offset: int) -> tuple[str, int]:
  """Returns the name and where it ends. The rest of a name can be at an earlier place in the packet."""
  labels: list[str] = []
  end: int | None = None
  for _ in range(128):
    length = packet[offset]
    if length >= 0xc0:
      end = end or offset + 2
      offset = (length & 0x3f) << 8 | packet[offset + 1]
    elif length == 0:
      return ".".join(labels).lower(), end or offset + 1
    else:
      labels.append(packet[offset + 1:offset + 1 + length].decode("ascii", "replace"))
      offset += 1 + length
  raise ValueError("endless name")


def _is_question(packet: bytes) -> bool:
  _, flags, questions = struct.unpack_from("!HHH", packet)
  offset = 12
  for _ in range(0 if flags & 0x8000 else questions):
    name, offset = _read_name(packet, offset)
    offset += 4  # the type and the class
    if name == NAME:
      return True
  return False


def _build_answer(address: str) -> bytes:
  def record(kind: int, data: bytes) -> bytes:
    return _encode_name(NAME) + struct.pack("!HHIH", kind, IN_AND_REPLACE, TTL, len(data)) + data

  # The second one says that there is nothing but an A record. Phones also ask for an IPv6 address, and wait for it otherwise.
  records = record(A, socket.inet_aton(address)) + record(NSEC, _encode_name(NAME) + bytes([0, 1, 1 << 7 - A]))
  return struct.pack("!6H", 0, IS_ANSWER, 0, 2, 0, 0) + records


def _get_address_for(peer: str) -> str:
  with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
    s.connect((peer, PORT))  # doesn't send anything
    address: str = s.getsockname()[0]
    return address


def _join(sock: socket.socket) -> None:
  for index, name in socket.if_nameindex():
    if not name.startswith(("lo", "rmnet", "wwan")):
      try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, struct.pack("4s4si", socket.inet_aton(GROUP), bytes(4), index))
      except OSError:
        pass  # already joined, or it doesn't have an address yet


def serve() -> None:
  with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("", PORT))
    sock.settimeout(JOIN_INTERVAL)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
    joined_at = -JOIN_INTERVAL
    while True:
      if time.monotonic() - joined_at >= JOIN_INTERVAL:
        _join(sock)
        joined_at = time.monotonic()
      try:
        packet, (peer, port) = sock.recvfrom(9000)
      except TimeoutError:
        continue
      try:
        if not _is_question(packet):
          continue
      except (IndexError, ValueError, struct.error):
        continue  # broken
      try:
        address = _get_address_for(peer)
        answer = _build_answer(address)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(address))
        sock.sendto(answer, (GROUP, PORT))
        sock.sendto(answer, (peer, port))  # not every network passes on multicast
      except OSError:
        pass  # the network is gone


def run() -> None:
  while True:
    try:
      serve()
    except OSError:
      cloudlog.exception("fleetmanager: failed to announce the name")
    time.sleep(60)
