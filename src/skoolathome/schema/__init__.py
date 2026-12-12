"""Common format: what the agent knows about school, whatever the school tool.

Collectors translate their own responses into these models. Nothing here is
specific to École Directe.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    # Fields left out of the fingerprint: what the agent never reads, so that adding them does not
    # make every item look changed (a changed lesson is summarized again by the model).
    unprinted: ClassVar[frozenset[str]] = frozenset()

    def fingerprint(self) -> str:
        """Hash of the content: a changed fingerprint means the source changed the item."""
        canonical = json.dumps(self.model_dump(mode="json", exclude=set(self.unprinted)), sort_keys=True,
                               ensure_ascii=False)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Document(Model):
    """A file attached by a teacher. Downloaded later (T25), only referenced here."""

    source_id: str
    name: str
    kind: str  # the source's own file type, needed to download it
    size: int | None = None


class Link(Model):
    """A web page a teacher linked in a lesson (GeoGebra, a video…): public, given as it is."""

    url: str
    label: str = ""


class TimetableSlot(Model):
    source: str
    source_id: str
    student_id: str
    subject_code: str
    subject: str
    teacher: str
    room: str
    starts_at: datetime
    ends_at: datetime
    kind: str  # "COURS", "CONGE"… as given by the source
    cancelled: bool


class Lesson(Model):
    """What was done in class for one subject on one day."""

    source: str
    source_id: str
    student_id: str
    day: date
    subject_code: str
    subject: str
    teacher: str
    content: str  # plain text, HTML removed
    is_empty: bool
    documents: tuple[Document, ...] = ()
    links: tuple[Link, ...] = ()  # for the PWA only: the models read the content

    unprinted: ClassVar[frozenset[str]] = frozenset({"links"})


class Homework(Model):
    source: str
    source_id: str
    student_id: str
    subject_code: str
    subject: str
    given_on: date | None
    due_on: date
    text: str  # plain text; empty when the source only lists the homework
    done: bool
    flagged_as_assessment: bool  # the teacher ticked the source's own "test" box
    documents: tuple[Document, ...] = ()


class Grade(Model):
    source: str
    source_id: str
    student_id: str
    subject_code: str
    subject: str
    day: date
    kind: str  # "Contrôle", "Interrogation"… as given by the source
    title: str
    raw_value: str  # as displayed: "15,5", "Abs", ""
    value: Decimal | None  # None when the grade is not a number
    out_of: Decimal | None
    coefficient: Decimal | None
    period: str
    class_average: Decimal | None = None  # the class's average, lowest and highest grade on this test
    class_min: Decimal | None = None
    class_max: Decimal | None = None
    significant: bool = True  # False: shown, but not counted in the averages (École Directe's « nonSignificatif »)


class SchoolSnapshot(Model):
    """Everything one collection brought back for one student."""

    student_id: str
    slots: tuple[TimetableSlot, ...] = ()
    lessons: tuple[Lesson, ...] = ()
    homework: tuple[Homework, ...] = ()
    grades: tuple[Grade, ...] = ()
    # The days the timetable was read for, when the source answered with slots: its answer is then
    # the whole timetable of these days, and a slot it no longer gives is gone.
    timetable_days: tuple[date, date] | None = None


Assessment = Literal["yes", "no", "unknown"]
