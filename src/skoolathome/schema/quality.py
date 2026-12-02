"""The quality of the day before (skoolathome quality): what the laptop made, read again after
midnight by a bigger model, with what the child did. Sent to the API for the parent's page
« Qualité », and as scores to Langfuse on each sheet's trace.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Finding(Strict):
    """A question the night judge found wrong, and why."""

    item_id: str = Field(max_length=10)
    prompt: str = Field(max_length=240)
    failed: list[Literal["answer_correct", "grounded", "useful", "feasible"]]
    problem: str = Field(default="", max_length=400)


class NightReview(Strict):
    """What the night judge thought of one sheet. None of it when the sheet was not made."""

    checked: int = Field(ge=0)          # questions read
    passed: int = Field(ge=0)           # questions with no problem at all
    rates: dict[str, float] = {}        # answer_correct, grounded, useful, feasible: share of questions
    variety: int | None = Field(default=None, ge=1, le=5)
    missing: str = Field(default="", max_length=400)
    findings: list[Finding] = Field(default=[], max_length=60)
    error: str = Field(default="", max_length=300)  # the judge could not read it: why


class SheetQuality(Strict):
    id: str = Field(max_length=120)
    subject: str = Field(max_length=60)
    kind: str = Field(max_length=30)
    title: str = Field(default="", max_length=200)
    status: Literal["published", "ready", "abstained"]
    requested: bool = False             # asked for by the parent
    reason: str = Field(default="", max_length=600)  # an abstention: why
    minutes_asked: int = 0
    minutes_made: int = 0
    items: int = 0
    attempts: int = 0
    left_out: int = 0                   # questions left out by the checks before publishing
    sources: list[str] = Field(default=[], max_length=30)  # what it was made from, as the parent reads it
    night: NightReview | None = None
    score: int | None = Field(default=None, ge=0, le=100)  # share of questions with no problem


class ChildDay(Strict):
    """What the child did that day."""

    answered: int = 0
    right: int = 0
    finished: int = 0
    reports: list[str] = Field(default=[], max_length=30)


class QualityReport(Strict):
    day: date
    generated_at: datetime
    judge_model: str = Field(max_length=120)
    title: str = Field(max_length=160)
    summary: str = Field(max_length=600)
    sheets: list[SheetQuality] = Field(default=[], max_length=40)
    child: ChildDay = ChildDay()
    indicators: dict[str, float | int | None] = {}
