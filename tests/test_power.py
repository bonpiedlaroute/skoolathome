"""After the night's work, the laptop goes to sleep, unless it is day or someone uses it."""

from __future__ import annotations

from datetime import datetime

from skoolathome import power

NIGHT = datetime(2026, 12, 3, 1, 40)


def loginctl(*, idle: str = "yes", locked: str = "no", kind: str = "wayland"):
    asked = []

    def run(*command: str) -> str:
        asked.append(command)
        if command[:2] == ("loginctl", "list-sessions"):
            return "1 1000 noelstuff seat0 tty2\n"
        if command[:2] == ("loginctl", "show-session"):
            return f"Type={kind}\nActive=yes\nIdleHint={idle}\nLockedHint={locked}\n"
        return ""

    return run, asked


def test_an_idle_or_locked_desktop_goes_to_sleep_at_night():
    for idle, locked in (("yes", "no"), ("no", "yes")):
        run, asked = loginctl(idle=idle, locked=locked)
        assert power.sleep_after_night(7, say=lambda m: None, run=run, now=NIGHT)
        assert asked[-1] == ("systemctl", "suspend")


def test_never_while_someone_uses_it_nor_during_the_day():
    run, asked = loginctl(idle="no")
    said = []
    assert not power.sleep_after_night(7, say=said.append, run=run, now=NIGHT)
    assert ("systemctl", "suspend") not in asked and "quelqu'un" in said[0]
    run, asked = loginctl()
    assert not power.sleep_after_night(7, say=lambda m: None, run=run, now=NIGHT.replace(hour=9))
    assert asked == []  # a catch-up run in the morning: the laptop is left alone
