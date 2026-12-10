"""The family this installation works for: which child of the École Directe account, and the class.

Kept in ~/.config/skoolathome/family.json (mode 600, like the other local files), written by
`skoolathome setup` and updated by each collection: the class follows the school year by itself.
The level goes into every prompt (« un élève de {{niveau}} »), so the sheets fit the child's class.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from skoolathome import secrets

SECRET_NAME = "family"
# Before the first collection or `skoolathome setup`: a level that fits any class of a collège.
FALLBACK = ("collège", "collège")


@dataclass(frozen=True)
class Level:
    name: str    # « 5e », « seconde », « CM2 »: written after « un élève de »
    school: str  # « collège », « lycée », « primaire »: written after « un prof de »


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().upper()


_COLLEGE = re.compile(r"^\s*([3-6])(?!\d)")  # « 5EME B », « 5E3 », « 5 A »
_WORDS = {"SIXIEME": "6", "CINQUIEME": "5", "QUATRIEME": "4", "TROISIEME": "3"}
_LYCEE = [(re.compile(r"^\s*(?:2\s*(?:NDE?|DE)|SECONDE)"), "seconde"),
          (re.compile(r"^\s*(?:1\s*(?:ERE?|RE)|PREMIERE)"), "première"),
          (re.compile(r"^\s*(?:T\s*(?:LE|ERM|ALE)|TERMINALE)"), "terminale")]
_ECOLE = re.compile(r"^\s*(CP|CE1|CE2|CM1|CM2)\b")


def level_of(class_name: str) -> Level:
    """The level from the class École Directe gives: « 5EME B » is a 5e, « 2NDE 4 » a seconde."""
    plain = _plain(class_name or "").strip()
    for word, digit in _WORDS.items():
        if plain.startswith(word):
            plain = digit + plain[len(word):]
    if match := _COLLEGE.match(plain):
        return Level(f"{match.group(1)}e", "collège")
    for pattern, name in _LYCEE:
        if pattern.match(plain):
            return Level(name, "lycée")
    if match := _ECOLE.match(plain):
        return Level(match.group(1), "primaire")
    return Level(*FALLBACK)


def read() -> dict:
    """{"student_id", "first_name", "class_name"}, or {} before the setup."""
    try:
        return secrets.read(SECRET_NAME) or {}
    except PermissionError:
        raise
    except (OSError, ValueError):  # unreadable or half-written: as before the setup
        return {}


def level() -> Level:
    class_name = read().get("class_name", "")
    return level_of(class_name) if class_name else Level(*FALLBACK)


def student_id() -> int | None:
    value = read().get("student_id")
    return int(value) if value not in (None, "") else None


def remember(student: dict) -> bool:
    """Keep the child the collection worked for, with its class. True when something changed (a
    new school year, or the first collection)."""
    current = read()
    found = {"student_id": int(student["id"]), "first_name": student.get("first_name", ""),
             "class_name": student.get("class_name", "")}
    if all(current.get(key) == value for key, value in found.items()):
        return False
    secrets.write(SECRET_NAME, {**current, **found})
    return True


def prompt_variables() -> dict[str, str]:
    """What every prompt may use, filled in by default."""
    found = level()
    return {"niveau": found.name, "etablissement": found.school}
