"""What SSH can do while the car isn't parked, see remote_access_driving.py.

The text from the other side is only compared with the commands below, and never given to a shell. Nothing here writes, sends a message to
openpilot, or starts another program. It only uses the standard library, because it starts for every command.
"""
from __future__ import annotations

import fcntl
import os
import re
import resource
import shlex
import signal
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path

PARAMS = Path("/data/params/d")
SHARED_PARAMS = Path("/dev/shm/params/d")
RECORDINGS = Path("/data/media/0/realdata")
LOGS = Path("/data/log")
LOCK = Path(__file__)  # only locked, never written
# nothing private: no keys, passwords or serial numbers
SHOWN_PARAMS = ("GitBranch", "GitCommit", "IsOnroad", "IsEngaged", "CurrentRoute", "AutoLockDoors", "CameraRightOfCenter", "RecordAudio", "BeepTest")

TIMEOUT = 15
COPY_TIMEOUT = 600
CPU_SECONDS = 20
MEMORY = 512 * 1024 * 1024
CHUNK = 64 * 1024
COPY_BYTES_PER_SECOND = 1_000_000  # the disk and the processor are needed for the recording
MAX_COPY_BYTES = 200_000_000
MAX_LOG_LINES = 500
MAX_LOG_BYTES = 512 * 1024
MAX_SEGMENTS = 200
HIDDEN_LOG = b"STATUS_PACKET"  # has the position. The files that get copies have it too

SEGMENT = re.compile(r"[0-9a-f]{8}--[0-9a-f]{10}--[0-9]{1,5}")
LOG_FILES = ("qlog", "qlog.zst", "rlog", "rlog.zst")

HELP = """開車時只能讀取：
  status                  版本、溫度、記憶體、最忙的程式
  log [行數]              最近的系統紀錄，預設 100 行
  trips                   最近的行程片段
  get 片段/檔名           輸出行車數值紀錄，只有 qlog 和 rlog
停好排到 P 檔約 30 秒後，可以用原本的 SSH 做其他事。
"""


class CommandError(Exception):
  pass


def read(path: Path) -> str:
  try:
    return path.read_text(errors="replace").strip()
  except OSError:
    return ""


def read_cpu_times() -> dict[int, tuple[str, int]]:
  times = {}
  for path in Path("/proc").iterdir():
    if path.name.isdigit() and (text := read(path / "stat")):
      name, _, rest = text.rpartition(")")
      fields = rest.split()
      command = read(path / "cmdline").replace("\0", " ").split()
      # only the program, because arguments can be private
      times[int(path.name)] = (command[0][-50:] if command else name.partition("(")[2], int(fields[11]) + int(fields[12]))
  return times


def status(arguments: list[str]) -> None:
  if arguments:
    raise CommandError("status 不需要其他文字")
  for name in SHOWN_PARAMS:
    print(f"{name}: {read(PARAMS / name) or '-'}")
  print(f"InPark: {read(SHARED_PARAMS / 'InPark') or '-'}")
  print(f"uptime: {read(Path('/proc/uptime')).split(' ')[0]} s")
  print(f"load: {read(Path('/proc/loadavg'))}")
  for line in read(Path("/proc/meminfo")).splitlines():
    if line.startswith(("MemTotal", "MemAvailable")):
      print(line)
  temperatures = []
  for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
    value = read(zone / "temp")
    if value.lstrip("-").isdigit() and int(value) > 0:
      degrees = int(value) / 1000 if int(value) >= 1000 else int(value)
      temperatures.append(f"{read(zone / 'type')} {degrees:.0f}")
  print(f"temperatures: {', '.join(temperatures) or '-'}")
  before, started = read_cpu_times(), time.monotonic()
  time.sleep(1)
  after, seconds = read_cpu_times(), time.monotonic() - started
  usage = [((ticks - before[pid][1]) / os.sysconf("SC_CLK_TCK") / seconds * 100, name) for pid, (name, ticks) in after.items() if pid in before]
  for percent, name in sorted(usage, reverse=True)[:12]:
    print(f"{percent:5.1f}% {name}")


def log(arguments: list[str]) -> None:
  if len(arguments) > 1 or not all(re.fullmatch("[0-9]{1,4}", argument) for argument in arguments):
    raise CommandError("用法：log [行數]")
  count = min(int(arguments[0]) if arguments else 100, MAX_LOG_LINES)
  paths = sorted(path for path in LOGS.glob("swaglog.*") if path.is_file() and not path.is_symlink())
  if not count:
    return
  lines: list[bytes] = []
  left = MAX_LOG_BYTES
  for path in reversed(paths):  # a new file starts every minute
    with path.open("rb") as f:
      size = f.seek(0, os.SEEK_END)
      start = f.seek(max(size - left, 0))
      data = f.read(left)
    if start > 0:
      data = data.partition(b"\n")[2]  # the rest of a line, which can have the position without the text that hides it
    lines = [line for line in data.splitlines() if HIDDEN_LOG not in line] + lines
    left -= size
    if len(lines) >= count or left <= 0:
      break
  for line in lines[-count:]:
    print(line.decode(errors="replace"))


def trips(arguments: list[str]) -> None:
  if arguments:
    raise CommandError("trips 不需要其他文字")
  segments = []
  for path in RECORDINGS.iterdir():
    if SEGMENT.fullmatch(path.name):
      segments.append((path.stat().st_mtime, path))
  for modified, path in sorted(segments)[-MAX_SEGMENTS:]:
    files = [f"{name} {(path / name).stat().st_size}" for name in LOG_FILES if (path / name).is_file()]
    print(path.name, time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(modified)), "UTC", *files)


def get(arguments: list[str]) -> None:
  segment, _, name = arguments[0].partition("/") if len(arguments) == 1 else ("", "", "")
  if not SEGMENT.fullmatch(segment) or name not in LOG_FILES:
    raise CommandError("用法：get 片段/檔名，檔名是 " + "、".join(LOG_FILES))
  try:
    directory = os.open(RECORDINGS / segment, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    source = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
  except OSError:
    raise CommandError("沒有這個檔案") from None
  if not stat.S_ISREG(os.fstat(source).st_mode):
    raise CommandError("沒有這個檔案")
  signal.alarm(COPY_TIMEOUT)
  started, size = time.monotonic(), 0
  while size < MAX_COPY_BYTES and (data := os.read(source, CHUNK)):
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    size += len(data)
    time.sleep(max(started + size / COPY_BYTES_PER_SECOND - time.monotonic(), 0))
  if size >= MAX_COPY_BYTES:
    raise CommandError("檔案太大，沒有傳完")


COMMANDS: dict[str, Callable[[list[str]], None]] = {"status": status, "log": log, "trips": trips, "get": get}


def main() -> int:
  signal.signal(signal.SIGPIPE, signal.SIG_DFL)
  signal.alarm(TIMEOUT)  # ends it
  resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
  resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
  resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
  try:
    words = shlex.split(os.environ.get("SSH_ORIGINAL_COMMAND", "")[:1000])
  except ValueError:
    words = []
  if not words or words[0] not in COMMANDS:
    sys.stderr.write(HELP)
    return 2
  try:
    with LOCK.open("rb") as lock:
      try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
      except BlockingIOError:
        sys.stderr.write("另一個指令還在執行，一次只能一個\n")
        return 3
      COMMANDS[words[0]](words[1:])
  except CommandError as error:
    sys.stderr.write(f"{error}\n")
    return 2
  except OSError as error:
    sys.stderr.write(f"讀取失敗：{error.strerror}\n")
    return 1
  sys.stdout.flush()
  return 0


if __name__ == "__main__":
  sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
  sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
  sys.exit(main())
