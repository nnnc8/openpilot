"""Updating DSF from the phone. updated does the work, and gets the same signals as from the settings on the device."""
from __future__ import annotations

import calendar
import datetime as dt
import subprocess
from typing import Any

from openpilot.common.params import Params

# what updated writes to UpdaterState, with the texts of the device
STEPS = {"checking...": "檢查中", "downloading...": "下載中", "finalizing update...": "整理更新中"}
SIGNALS = {"check": "-SIGUSR1", "download": "-SIGHUP"}
SHOWN_ERROR_CHARACTERS = 600
MONTHS = {name: number for number, name in enumerate(calendar.month_abbr) if name}


def _describe(description: str | None) -> dict[str, str] | None:
  """For example "0.10.1 / friday-test-c3 / 88c27c9 / Dec 23", see updated.py"""
  parts = (description or "").split(" / ")
  if len(parts) != 4:
    return None
  version, branch, commit, date = parts
  month, _, day = date.partition(" ")
  return {"version": version, "branch": branch, "commit": commit, "date": f"{MONTHS[month]}/{int(day)}" if month in MONTHS else ""}


def get_update(params: Params) -> dict[str, Any]:
  checked = params.get("LastUpdateTime")
  return {
    "step": STEPS.get(params.get("UpdaterState") or ""),
    "current": _describe(params.get("UpdaterCurrentDescription")),
    "new": _describe(params.get("UpdaterNewDescription")) if params.get_bool("UpdateAvailable") else None,
    "available": params.get_bool("UpdaterFetchAvailable"),
    "build_failed": params.get_bool("UpdaterBuildFailed"),  # the newest version, see system/updated/previous_version.py
    "branch": params.get("UpdaterTargetBranch"),  # can only be changed on the device
    "checked": checked.replace(tzinfo=dt.UTC).timestamp() if checked else None,
    "error": (params.get("LastUpdateException") or "")[-SHOWN_ERROR_CHARACTERS:].strip() if params.get("UpdateFailedCount") else None,
  }


def request(action: str) -> bool:
  """Returns False when updated isn't running yet. It starts when the car is turned off."""
  return subprocess.run(["pkill", SIGNALS[action], "-f", "system.updated.updated"]).returncode == 0


def restart(params: Params) -> None:
  """The downloaded version replaces this one when the device starts."""
  params.put_bool("DoReboot", True)
