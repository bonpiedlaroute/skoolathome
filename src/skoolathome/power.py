"""The laptop goes to sleep after the night's work, unless someone is using it."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from datetime import datetime

GRAPHICAL = ("wayland", "x11")


def _run(*command: str) -> str:
    return subprocess.run(command, capture_output=True, text=True, check=False, timeout=30).stdout


def in_use(run: Callable[..., str] = _run) -> bool:
    """An open desktop session neither idle nor locked: someone is at the screen."""
    for line in run("loginctl", "list-sessions", "--no-legend").splitlines():
        if not line.split():
            continue
        found = dict(part.split("=", 1) for part in run(
            "loginctl", "show-session", line.split()[0], "-p", "Type", "-p", "Active", "-p", "IdleHint",
            "-p", "LockedHint").split() if "=" in part)
        if (found.get("Type") in GRAPHICAL and found.get("Active") == "yes"
                and found.get("IdleHint") == "no" and found.get("LockedHint") == "no"):
            return True
    return False


def sleep_after_night(night_ends: int, say: Callable[[str], None] = print, run: Callable[..., str] = _run,
                      now: datetime | None = None) -> bool:
    """Suspend, only at night and when nobody uses the laptop. True when asked to sleep."""
    if (now or datetime.now()).hour >= night_ends:
        say("Pas de mise en veille : c'est déjà la journée.")
        return False
    if in_use(run):
        say("Pas de mise en veille : quelqu'un utilise l'ordinateur.")
        return False
    say("Mise en veille.")
    run("systemctl", "suspend")
    return True
