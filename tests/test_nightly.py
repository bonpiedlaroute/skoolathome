"""The quality of the day before: every sheet of that day read again by the night judge, the
code's figures, what the child did; sent to the parent's page and to Langfuse."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from psycopg.types.json import Jsonb

from skoolathome.agent import config, llm
from skoolathome.agent.llm import ModelError
from skoolathome.evaluation import nightly
from skoolathome.evaluation.nightly import NightItem, NightVerdict

SAMPLE = json.loads((Path(__file__).parent.parent / "examples" / "sheet-sample.json").read_text())
DAY = date(2026, 12, 1)


def store(conn, sheet_id: str, *, status: str = "published", items: int = 3, minutes: int = 20,
          reason: str = "", request: str | None = None) -> None:
    body = {**SAMPLE, "id": sheet_id, "items": SAMPLE["items"][:items]} if status != "abstained" else None
    task = {"id": sheet_id, "subject": "Mathématiques", "target_minutes": minutes, "items": None,
            **({"request_id": request} if request else {})}
    model_input = {"task": task, "sources": {"lesson:2026-12-01:MATHS": "Une fraction est un quotient. " * 20},
                   "labels": {"lesson:2026-12-01:MATHS": "ton cours du mardi 1/12"}}
    conn.execute(
        "INSERT INTO agent.sheets (id, run_date, task_id, student_id, subject_code, kind, status, body, reason, attempts, "
        "trace_id, model, prompt_version, release, model_input) VALUES (%s, %s, %s, '4242', 'MATHS', 'exercises', %s, %s, "
        "%s, 2, %s, 'ministral', 'v4', 'r', %s)",
        (sheet_id, DAY, sheet_id, status, Jsonb(body) if body else None, reason, f"trace-{sheet_id}", Jsonb(model_input)),
    )


class Judge:
    """Answers each call with every question of the part right, except those listed wrong."""

    def __init__(self, wrong: dict[str, str] | None = None, fail: bool = False) -> None:
        self.wrong, self.fail, self.calls = wrong or {}, fail, []

    def structured(self, role, messages, schema, callbacks):
        self.calls.append(messages[-1]["content"])
        if self.fail:
            raise ModelError("le moteur du modèle s'est arrêté net")
        ids = [line.split(" ")[0] for line in messages[-1]["content"].split("<fiche>")[1].splitlines()
               if line[:1] == "q"]
        return NightVerdict(missing="Les fractions égales ne sont pas travaillées.", variety=2, items=[
            NightItem(id=i, answer_correct=i not in self.wrong, grounded=True, useful=True, feasible=True,
                      problem=self.wrong.get(i, "")) for i in ids])


def test_the_day_before_is_read_again_and_counted(conn):
    store(conn, "s1", items=3)
    store(conn, "s2", status="abstained", reason="Trop peu de texte pour une fiche (80 caractères).", request="pwa-1")
    conn.execute("INSERT INTO feedback.attempts (id, sheet_id, item_id, role, mode, response, correct, answered_at, "
                 "created_at) VALUES (1, 's1', 'q1', 'child', 'solo', '\"3/6\"', true, '2026-12-01 18:00+01', now()), "
                 "(2, 's1', 'q2', 'child', 'solo', '\"4\"', false, '2026-12-01 18:05+01', now()), "
                 "(3, 's1', 'q3', 'child', 'solo', '\"4\"', true, '2026-11-30 18:05+01', now())")
    judge = Judge(wrong={"q2": "La correction dit que 2/4 est irréductible : c'est faux."})
    quality = nightly.report(conn, DAY, judge, judge_model="mistral-small3.2:24b", progress=lambda m: None)
    made, given_up = quality.sheets
    assert (made.night.checked, made.night.passed, made.score) == (3, 2, 67)
    assert made.night.rates["answer_correct"] == pytest.approx(0.667, abs=0.001) and made.night.variety == 2
    [finding] = made.night.findings
    assert finding.item_id == "q2" and finding.failed == ["answer_correct"] and "irréductible" in finding.problem
    assert made.sources == ["ton cours du mardi 1/12"] and made.minutes_asked == 20
    assert given_up.status == "abstained" and given_up.requested and given_up.night is None
    assert quality.indicators["abstained"] == 1 and quality.indicators["passed"] == pytest.approx(0.667, abs=0.001)
    assert (quality.child.answered, quality.child.right) == (2, 1)  # the answer of the 30th is another day
    assert quality.title == "Qualité du mardi 1/12 : 1 fiche(s), 1 abandon(s), 67 % de questions sans problème"
    assert "irréductible" in quality.summary and "Trop peu de texte" in quality.summary
    assert "<cours>" in judge.calls[0] and "Une fraction est un quotient" in judge.calls[0]

    # Run again: the sheet did not change, it is not read twice.
    again = Judge()
    assert nightly.report(conn, DAY, again, judge_model="mistral-small3.2:24b").sheets[0].score == 67
    assert again.calls == []


def test_a_long_sheet_is_read_six_questions_at_a_time_and_a_lost_part_still_counts(conn):
    store(conn, "s1", items=len(SAMPLE["items"]))
    judge = Judge()
    review = nightly.read_sheet(judge, nightly.made_on(conn, DAY)[0], nightly.prompts.get(nightly.PROMPT))
    assert len(judge.calls) == -(-len(SAMPLE["items"]) // nightly.CHUNK)
    assert review.checked == len(SAMPLE["items"]) and review.passed == review.checked
    broken = nightly.read_sheet(Judge(fail=True), nightly.made_on(conn, DAY)[0], nightly.prompts.get(nightly.PROMPT))
    assert broken.checked == 0 and "arrêté net" in broken.error


def test_past_seven_the_night_judge_reads_nothing_more(conn):
    store(conn, "s1")
    judge = Judge()
    passed = datetime.now().astimezone() - timedelta(minutes=1)
    quality = nightly.report(conn, DAY, judge, judge_model="m", until=passed, progress=lambda m: None)
    assert judge.calls == [] and quality.sheets[0].night is None
    assert quality.summary.startswith("1 fiche(s) pas relue(s)")


def test_without_the_night_judge_the_codes_figures_still_come(conn):
    store(conn, "s1")
    quality = nightly.report(conn, DAY, None, judge_model="")
    assert quality.sheets[0].night is None and quality.indicators["made"] == 1 and quality.judge_model == ""
    assert nightly.report(conn, date(2026, 11, 2), None, judge_model="").title.endswith("aucune fiche faite")


def test_the_scores_of_a_sheet_for_langfuse(conn):
    store(conn, "s1", items=3, minutes=20)
    quality = nightly.report(conn, DAY, Judge(wrong={"q1": "faux"}), judge_model="m")
    made = nightly.made_on(conn, DAY)[0]
    scores = {name: (value, comment) for name, value, comment in nightly.scores_of(made, quality.sheets[0])}
    assert scores["night.score"][0] == 67 and scores["night.answer_correct"] == (pytest.approx(0.667, abs=0.001), "q1 : faux")
    assert scores["night.variety"][0] == 2 and "sheet.minutes_ratio" in scores


def test_the_night_judge_runs_on_the_processor_through_ollamas_own_api(monkeypatch):
    seen = []

    def post(url, json, timeout):
        seen.append((url, json))
        verdict = NightVerdict(items=[], missing="", variety=3).model_dump_json()
        return httpx.Response(200, json={"message": {"content": verdict}, "done_reason": "stop"})

    monkeypatch.setattr(httpx, "post", post)
    models = llm.Models(config.load())
    got = models.structured("night_judge", [{"role": "user", "content": "x"}], NightVerdict, [])
    assert got.variety == 3
    [(url, body)] = seen
    assert url.endswith("/api/chat") and body["options"]["num_gpu"] == 0 and body["format"]["title"] == "NightVerdict"

    monkeypatch.setattr(httpx, "post", lambda url, json, timeout: httpx.Response(
        500, json={"error": "prediction aborted, token repeat limit reached"}))
    with pytest.raises(ModelError, match="répéter le même mot"):
        models.structured("night_judge", [{"role": "user", "content": "x"}], NightVerdict, [])
