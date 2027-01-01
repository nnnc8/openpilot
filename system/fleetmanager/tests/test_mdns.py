import socket
import struct

import pytest

from openpilot.system.fleetmanager import mdns

IPHONE_QUESTION = bytes.fromhex(  # for the HTTPS, AAAA and A records of dsf.local, the last two with the name of the first
  "000000000003000000000000" + "03647366056c6f63616c00" + "00418001" + "c00c" + "001c8001" + "c00c" + "00018001")


def question(name: str, flags=0) -> bytes:
  return struct.pack("!6H", 0, flags, 1, 0, 0, 0) + mdns._encode_name(name) + struct.pack("!HH", mdns.A, 1)


def test_questions():
  assert mdns._is_question(IPHONE_QUESTION)
  assert mdns._is_question(question("DSF.local"))
  assert not mdns._is_question(question("dsf.local", flags=0x8400))  # an answer of another device
  assert not mdns._is_question(question("other.local")) and not mdns._is_question(question("dsf.local.example.com"))


@pytest.mark.parametrize("packet", [b"", b"\0" * 5, IPHONE_QUESTION[:20], struct.pack("!6H", 0, 0, 1, 0, 0, 0) + b"\xc0\x0c"])
def test_broken_packets(packet):
  with pytest.raises((IndexError, ValueError, struct.error)):
    mdns._is_question(packet)


def test_answer():
  answer = mdns._build_answer("172.20.10.10")
  assert struct.unpack_from("!6H", answer) == (0, 0x8400, 0, 2, 0, 0)
  records, offset = {}, 12
  while offset < len(answer):
    name, offset = mdns._read_name(answer, offset)
    kind, _, _, size = struct.unpack_from("!HHIH", answer, offset)
    assert name == "dsf.local"
    records[kind] = answer[offset + 10:offset + 10 + size]
    offset += 10 + size
  assert records[mdns.A] == socket.inet_aton("172.20.10.10")
  # RFC 4034: the next name, the first 256 types, one byte for them, and the bit of A
  assert records[mdns.NSEC] == b"\x03dsf\x05local\0" + b"\0\x01\x40"
