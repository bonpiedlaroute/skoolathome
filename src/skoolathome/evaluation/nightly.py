"""The quality of the day before, read after midnight (skoolathome quality, its own timer).

Every sheet the laptop made that day, published or given up, with what the code already knows
(the duration asked and obtained, the questions left out, the tries, why it was given up), read
again by a bigger model than the evening's judge: is each answer right, is it in the course, does
it help for the test, can the child do it as written. With what the child did that day.

The report goes to the API (the parent's page « Qualité ») and each sheet's figures to Langfuse,
as scores on the trace that made it. The night judge's reading is kept on the laptop
(agent.night_reviews): run again, a sheet that did not change is not read twice.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, ValidationError

from skoolathome.agent import config, formats, making, prompts, tracing
from skoolathome.agent.draft import Draft
from skoolathome.agent.judge import render
from skoolathome.agent.llm import ModelError
from skoolathome.schema.quality import (
    ChildDay,
    Finding,
    NightReview,
    QualityReport,
    SheetQuality,
)
from skoolathome.schema.sheet import Sheet
from skoolathome.subjects import fr_day

ROLE = "night_judge"
PROMPT = "sheet-night-judge"
CHUNK = 6               # questions read in one call: the course and six questions fit in 8 192 tokens
SOURCE_CHARS = 6000     # the course given to the night judge, at most
CRITERIA = ("answer_correct", "grounded", "useful", "feasible")
SCORE_NAMES = {name: f"night.{name}" for name in CRITERIA}
KIND_NAMES = {"exercises": "exercices", "test_revision": "révision de contrôle", "quick_quiz": "quiz",
              "lesson_recap": "cours en clair"}


class NightItem(Draft):
    id: str
    answer_correct: bool = Field(description="the expected answer and the correction say nothing wrong")
    grounded: bool = Field(description="what is asked is seen in the course given")
    useful: bool = Field(description="it helps to prepare a test on this course; not a duplicate")
    feasible: bool = Field(description="it can be done as written: nothing missing, clear")
    problem: str = Field(description="when one of the four is false: the problem in one sentence; else empty")


class NightVerdict(Draft):
    items: list[NightItem]
    missing: str = Field(description="what of the course would be in the test and is not worked; else empty")
    variety: int = Field(ge=1, le=5, description="1: only recitation; 5: many kinds of exercises")


@dataclass
class Made:
    """A sheet of that day, as the laptop stored it."""

    id: str
    subject_code: str
    kind: str
    status: str
    reason: str
    attempts: int
    trace_id: str
    model: str
    rule_id: str
    prompt_version: str
    updated_at: datetime
    body: dict | None
    model_input: dict | None

    @property
    def task(self) -> dict:
        return (self.model_input or {}).get("task") or {}

    @property
    def sources(self) -> dict[str, str]:
        return (self.model_input or {}).get("sources") or {}

    @property
    def labels(self) -> dict[str, str]:
        return (self.model_input or {}).get("labels") or {}


def made_on(conn: psycopg.Connection, day: date) -> list[Made]:
    rows = conn.execute(
        "SELECT id, subject_code, kind, status, reason, attempts, trace_id, model, rule_id, prompt_version, "
        "updated_at, body, model_input FROM agent.sheets WHERE run_date = %s ORDER BY created_at", (day,),
    ).fetchall()
    return [Made(*row) for row in rows]


# ------------------------------------------------------------------------ the night judge


def _sources_text(sources: dict[str, str]) -> str:
    parts, budget = [], SOURCE_CHARS
    for key, text in sources.items():
        if budget < 200:
            break
        parts.append(f"[{key}]\n{text[:budget]}")
        budget -= len(parts[-1])
    return "\n\n".join(parts)


def read_sheet(models: Any, made: Made, prompt: prompts.Prompt) -> NightReview:
    """The night judge on one sheet, six questions at a time. A part it cannot read is said so,
    the others still count."""
    sheet = Sheet.model_validate(made.body)
    task = made.task
    verdicts: dict[str, NightItem] = {}
    missing, variety, errors = [], [], []
    for start in range(0, len(sheet.items), CHUNK):
        part = sheet.model_copy(update={"items": sheet.items[start:start + CHUNK]})
        messages = prompt.compile(subject=task.get("subject", made.subject_code), kind=KIND_NAMES.get(made.kind, made.kind),
                                  minutes=task.get("target_minutes", sheet.estimated_minutes),
                                  sources=_sources_text(made.sources), sheet=render(part))
        try:
            with tracing.observe("night_judge", made.trace_id, input={"questions": [i.id for i in part.items]}):
                verdict = models.structured(ROLE, messages, NightVerdict, tracing.callbacks())
        except (ModelError, ValidationError) as error:
            errors.append(str(error)[:200])
            continue
        wanted = {item.id for item in part.items}
        verdicts |= {item.id: item for item in verdict.items if item.id in wanted}
        missing += [verdict.missing.strip()] if verdict.missing.strip() else []
        variety.append(verdict.variety)
    judged = [verdicts[item.id] for item in sheet.items if item.id in verdicts]
    prompts_of = {item.id: item.prompt for item in sheet.items}
    findings = [
        Finding(item_id=v.id, prompt=prompts_of[v.id][:240], failed=[c for c in CRITERIA if not getattr(v, c)],
                problem=v.problem.strip()[:400])
        for v in judged if not all(getattr(v, c) for c in CRITERIA)
    ]
    return NightReview(
        checked=len(judged),
        passed=sum(1 for v in judged if all(getattr(v, c) for c in CRITERIA)),
        rates={c: round(sum(1 for v in judged if getattr(v, c)) / len(judged), 3) for c in CRITERIA} if judged else {},
        variety=round(sum(variety) / len(variety)) if variety else None,
        missing=" ".join(dict.fromkeys(missing))[:400],
        findings=findings,
        error=("; ".join(errors))[:300] if errors else "",
    )


def _cached(conn: psycopg.Connection, made: Made, model: str) -> NightReview | None:
    row = conn.execute("SELECT review FROM agent.night_reviews WHERE sheet_id = %s AND judge_model = %s "
                       "AND sheet_updated_at = %s", (made.id, model, made.updated_at)).fetchone()
    if row is None:
        return None
    review = NightReview.model_validate(row[0])
    return None if review.error and not review.checked else review  # failed entirely: read it again


def _keep(conn: psycopg.Connection, made: Made, day: date, model: str, review: NightReview) -> None:
    conn.execute(
        "INSERT INTO agent.night_reviews (sheet_id, day, judge_model, sheet_updated_at, review) "
        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (sheet_id) DO UPDATE SET day = EXCLUDED.day, "
        "judge_model = EXCLUDED.judge_model, sheet_updated_at = EXCLUDED.sheet_updated_at, review = EXCLUDED.review, "
        "created_at = now(), sent_to_langfuse_at = NULL",
        (made.id, day, model, made.updated_at, Jsonb(review.model_dump(mode="json"))),
    )


# --------------------------------------------------------------------------- the report


def _sheet_quality(made: Made, review: NightReview | None) -> SheetQuality:
    task = made.task
    sheet = made.body or {}
    asked_minutes = int(task.get("target_minutes") or 0)
    asked_items = 0
    if task and made.kind in formats.FORMATS:
        asked_items = formats.FORMATS[made.kind].item_count(asked_minutes, making.chars(made.sources), task.get("items"))
    items = len(sheet.get("items", []))
    score = round(100 * review.passed / review.checked) if review and review.checked else None
    return SheetQuality(
        id=made.id, subject=task.get("subject") or made.subject_code, kind=made.kind, title=sheet.get("title", "")[:200],
        status=made.status, requested=bool(task.get("request_id")), reason=made.reason[:600],
        minutes_asked=asked_minutes, minutes_made=int(sheet.get("estimated_minutes") or 0), items=items,
        attempts=made.attempts, left_out=max(0, asked_items - items) if items else 0,
        sources=list(dict.fromkeys(made.labels.values()))[:30], night=review, score=score,
    )


def child_day(conn: psycopg.Connection, day: date) -> ChildDay:
    local = "(({column} AT TIME ZONE 'Europe/Paris')::date = %s)"
    answered, right = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE correct) FROM feedback.attempts "
        f"WHERE role = 'child' AND {local.format(column='coalesce(answered_at, created_at)')}", (day,),
    ).fetchone()
    finished = conn.execute(f"SELECT count(*) FROM feedback.finishes WHERE {local.format(column='finished_at')}",
                            (day,)).fetchone()[0]
    reports = [f"{reason}{f' : {comment}' if comment else ''}"[:200] for reason, comment in conn.execute(
        f"SELECT reason, comment FROM feedback.reports WHERE {local.format(column='created_at')} ORDER BY id", (day,))]
    return ChildDay(answered=answered, right=right, finished=finished, reports=reports[:30])


def _share(part: float, whole: float) -> float | None:
    return round(part / whole, 3) if whole else None


def indicators(sheets: list[SheetQuality], child: ChildDay) -> dict[str, float | int | None]:
    made = [s for s in sheets if s.status != "abstained"]
    read = [s.night for s in made if s.night and s.night.checked]
    checked = sum(r.checked for r in read)
    found = {
        "sheets": len(sheets), "made": len(made), "abstained": len(sheets) - len(made),
        "questions": sum(s.items for s in made), "left_out": sum(s.left_out for s in made),
        "checked": checked, "passed": _share(sum(r.passed for r in read), checked),
        "minutes": _share(sum(s.minutes_made for s in made), sum(s.minutes_asked for s in made if s.minutes_asked)),
        "child_right": _share(child.right, child.answered),
    }
    for name in CRITERIA:
        found[name] = _share(sum(r.rates.get(name, 0) * r.checked for r in read), checked)
    return found


def _title(day: date, sheets: list[SheetQuality], found: dict) -> tuple[str, str]:
    when = fr_day(day)
    if not sheets:
        return f"Qualité du {when} : aucune fiche faite", "Aucune fiche n'a été faite ce jour-là."
    made, abstained = found["made"], found["abstained"]
    head = f"Qualité du {when} : {made} fiche(s)" + (f", {abstained} abandon(s)" if abstained else "")
    if found["passed"] is not None:
        head += f", {round(100 * found['passed'])} % de questions sans problème"
    problems = [f"{s.subject} {f.item_id} : {f.problem}" for s in sheets if s.night for f in s.night.findings if f.problem]
    reasons = [f"{s.subject} : {s.reason}" for s in sheets if s.status == "abstained" and s.reason]
    body = " · ".join(problems[:3] + reasons[:2]) or "Rien à signaler."
    return head[:160], body[:600]


def report(conn: psycopg.Connection, day: date, models: Any | None, *, judge_model: str,
           progress: Callable[[str], None] = print, until: datetime | None = None) -> QualityReport:
    """Everything of that day. Without `models`, the code's figures only (no night judge). Past
    `until`, no sheet is read any more: a big model on the processor would slow the laptop down
    during the day; the sheets already read keep their reading."""
    prompt = prompts.get(PROMPT) if models is not None else None
    sheets, stopped = [], 0
    for made in made_on(conn, day):
        review = None
        if made.status != "abstained" and made.body and prompt is not None:
            review = _cached(conn, made, judge_model)
            if review is None and until is not None and datetime.now().astimezone() >= until:
                stopped += 1
            elif review is None:
                started = datetime.now()
                progress(f"{made.id} : relecture de {len(made.body.get('items', []))} questions…")
                review = read_sheet(models, made, prompt)
                _keep(conn, made, day, judge_model, review)
                seconds = (datetime.now() - started).total_seconds()
                progress(f"{made.id} : {review.passed}/{review.checked} questions sans problème ({seconds:.0f} s)"
                         + (f", erreur : {review.error}" if review.error else ""))
        sheets.append(_sheet_quality(made, review))
    child = child_day(conn, day)
    found = indicators(sheets, child)
    title, summary = _title(day, sheets, found)
    if stopped:
        progress(f"Relecture arrêtée à l'heure limite : {stopped} fiche(s) sans relecture.")
        summary = f"{stopped} fiche(s) pas relue(s) : la relecture s'arrête à 7 h. " + summary
    return QualityReport(day=day, generated_at=datetime.now().astimezone(), judge_model=judge_model if models else "",
                         title=title, summary=summary, sheets=sheets, child=child, indicators=found)


# ------------------------------------------------------------------------------ Langfuse


def scores_of(made: Made, quality: SheetQuality) -> list[tuple[str, float, str]]:
    """(name, value, comment) for one sheet: what a Langfuse dashboard averages by day, subject or model."""
    found: list[tuple[str, float, str]] = []
    review = quality.night
    if review and review.checked:
        found.append(("night.score", float(quality.score or 0), f"{review.passed}/{review.checked} sans problème"))
        for name in CRITERIA:
            if name in review.rates:
                problems = "; ".join(f"{f.item_id} : {f.problem}" for f in review.findings if name in f.failed)
                found.append((SCORE_NAMES[name], review.rates[name], problems[:500]))
        if review.variety:
            found.append(("night.variety", float(review.variety), review.missing[:500]))
    if quality.minutes_asked and quality.minutes_made:
        found.append(("sheet.minutes_ratio", round(quality.minutes_made / quality.minutes_asked, 3),
                      f"{quality.minutes_made} min sur {quality.minutes_asked} demandées"))
    found.append(("sheet.left_out", float(quality.left_out), f"{quality.items} questions gardées"))
    return found


def send_scores(conn: psycopg.Connection, day: date, quality: QualityReport) -> int | None:
    """The figures of each sheet on its trace, and how many were sent: 0 when every sheet of the day
    was abandoned. Langfuse stopped: None, nothing is marked, the next night sends them."""
    if tracing.client() is None or not tracing.reachable():
        return None
    by_id = {s.id: s for s in quality.sheets}
    sent = 0
    for made in made_on(conn, day):
        if made.id not in by_id or made.status == "abstained":
            continue
        metadata = {"subject": made.subject_code, "format": made.kind, "model": made.model, "rule": made.rule_id,
                    "prompt_version": made.prompt_version, "judge_model": quality.judge_model, "day": day.isoformat()}
        for name, value, comment in scores_of(made, by_id[made.id]):
            tracing.score(made.trace_id, name, value, comment or None, score_id=f"skoolathome-night-{made.id}-{name}",
                          metadata=metadata)
            sent += 1
    tracing.flush()
    conn.execute("UPDATE agent.night_reviews SET sent_to_langfuse_at = now() WHERE day = %s", (day,))
    return sent


def judge_model(conf: config.Config | None = None) -> str | None:
    conf = conf or config.load()
    return conf.model(ROLE).model if ROLE in conf.models else None
