"""The FastAPI application. Every route is under /api; the PWA is served from web/dist."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

import hashlib
import hmac
import os
import secrets
import time
from datetime import timedelta
from urllib.parse import quote

import psycopg
import segno
from fastapi import Cookie, Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from psycopg import errors as pg_errors
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

from skoolathome.api import auth, nip98, pdf, push
from skoolathome.api.auth import COOKIE_NAME, Device, current_device, get_conn, parent_device
from skoolathome.correction import check
from skoolathome.progress import ItemProgress
from skoolathome.schema.explanation import ExplanationAnswer, ExplanationRequest, Helped
from skoolathome.schema.home import Home
from skoolathome.schema.quality import QualityReport
from skoolathome.schema.instruction import (
    ALLOWED_REPLIES,
    InstructionReply,
    InstructionUpdate,
    NewInstruction,
    PublishedRule,
)
from skoolathome.schema.request import NewRequest, RequestUpdate, ReviewedPages, Transcription
from skoolathome.schema.review import Annotation, WeeklyReview
from skoolathome.schema.sheet import Sheet

SCHOOL_TIMEZONE = ZoneInfo("Europe/Paris")

app = FastAPI(title="skoolathome", docs_url=None, redoc_url=None, openapi_url=None)

NOT_MIGRATED = "online database not migrated: run `skoolathome api migrate`"


@app.exception_handler(pg_errors.UndefinedTable)
@app.exception_handler(pg_errors.UndefinedColumn)
async def not_migrated(request: Request, error: psycopg.Error) -> JSONResponse:
    """The deployed code expects a table or a column Neon does not have yet: the migrations were
    not run after the push. Said plainly, instead of a bare 500, to the laptop's log and the PWA."""
    return JSONResponse(status_code=503, content={"detail": NOT_MIGRATED})


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PairRequest(Body):
    code: str | None = Field(default=None, max_length=200)   # bootstrap code, first parent device only
    token: str | None = Field(default=None, max_length=200)  # one-time token from a QR code
    label: str = Field(default="", max_length=60)


class PairingTokenRequest(Body):
    role: Literal["parent", "child"]
    label: str = Field(min_length=1, max_length=60)


class AttemptRequest(Body):
    sheet_id: str
    item_id: str
    mode: Literal["solo", "together"] = "solo"
    response: str | list[str] | bool | None = None
    rating: Literal["good", "partial", "bad"] | None = None  # together mode: the parent's verdict
    hints_used: int = Field(default=0, ge=0, le=20)
    client_id: str | None = Field(default=None, max_length=64)  # set by the browser, for retries
    answered_at: datetime | None = None
    trace_id: str | None = Field(default=None, max_length=64)  # the sheet's trace, sent back by the PWA (T22)

    @model_validator(mode="after")
    def _has_an_answer(self) -> AttemptRequest:
        if self.response is None and self.rating is None:
            raise ValueError("response or rating required")
        if self.rating is not None and self.mode != "together":
            raise ValueError("a rating is given in together mode only")
        return self


class ReportRequest(Body):
    sheet_id: str
    item_id: str | None = None
    reason: Literal["wrong_answer", "not_covered", "unclear", "too_hard", "too_easy"]
    comment: str = Field(default="", max_length=500)
    client_id: str | None = Field(default=None, max_length=64)
    trace_id: str | None = Field(default=None, max_length=64)


class FinishRequest(Body):
    client_id: str = Field(min_length=8, max_length=64)


class BatchRequest(Body):
    sheets: list[Sheet] = Field(default=[], max_length=50)
    requests: list[RequestUpdate] = Field(default=[], max_length=50)  # what became of the parent's requests
    instructions: list[InstructionUpdate] = Field(default=[], max_length=50)  # questions, proposals, rules saved
    rules: list[PublishedRule] | None = Field(default=None, max_length=100)  # every rule: replaces the list
    review: WeeklyReview | None = None  # the weekly review (T24)

    @model_validator(mode="after")
    def _not_empty(self) -> BatchRequest:
        if not self.sheets and not self.requests and not self.instructions and self.rules is None and self.review is None:
            raise ValueError("a batch needs a sheet, a request or instruction update, the rules or a review")
        return self


class EveningReport(Body):
    """The laptop's end-of-evening report (T17): « OK : 3 fiches, contrôle jeudi » or « KO : motif »."""

    run_date: date
    status: Literal["ok", "ko"]
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=600)
    details: dict = {}


class AgentNotice(Body):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=400)
    url: str = Field(default="/", max_length=200, pattern=r"^/")
    tag: str = Field(default="agent", max_length=64)


class PushKeys(Body):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class PushSubscription(Body):
    model_config = ConfigDict(extra="ignore")  # browsers add expirationTime
    endpoint: str = Field(max_length=1000, pattern=r"^https://")
    keys: PushKeys


SCHOOL_DAYS = range(0, 5)  # Monday to Friday; school holidays are not known online
DEFAULT_ABSENCE_HOURS = 36


def today():
    return datetime.now(SCHOOL_TIMEZONE).date()


def _device_json(device: Device) -> dict:
    return {"id": device.id, "role": device.role, "label": device.label}


# ------------------------------------------------------------------ devices


@app.post("/api/pair")
def pair(body: PairRequest, response: Response, conn: psycopg.Connection = Depends(get_conn)) -> dict:
    if body.token:
        device, session = auth.pair_with_token(conn, body.token)
    elif body.code:
        device, session = auth.pair_with_bootstrap_code(conn, body.code, body.label or "Parent")
    else:
        raise HTTPException(422, "code or token required")
    auth.set_session_cookie(response, session)
    return _device_json(device)


@app.get("/api/me")
def me(device: Device = Depends(current_device)) -> dict:
    return _device_json(device)


@app.post("/api/pairing-tokens")
def create_pairing_token(
    body: PairingTokenRequest,
    request: Request,
    device: Device = Depends(parent_device),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    return _pairing(request, auth.create_pairing_token(conn, device, body.role, body.label))


def _pairing(request: Request, code: str) -> dict:
    # The code travels in the fragment (#…): browsers never send it to a server or write it in logs.
    url = f"{_origin(request)}/#/pair/{code}"
    qr = segno.make(url, error="m").svg_inline(scale=6, border=2, dark="#111", light="#fff")
    minutes = int(auth.PAIRING_TOKEN_LIFETIME.total_seconds() // 60)
    return {"code": code, "url": url, "qr_svg": qr, "expires_in_minutes": minutes}


def _origin(request: Request) -> str:
    """The address the family uses, also behind Vercel's proxy."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc))
    return f"{proto}://{host}"


@app.post("/api/agent/pairing-tokens")
def agent_pairing_token(
    body: PairingTokenRequest,
    request: Request,
    agent: nip98.Agent = Depends(nip98.require_agent),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """`skoolathome pair` on the laptop: a code for a new device, without the bootstrap code nor
    another device. Signed by the bunker, like every call of the laptop."""
    return _pairing(request, auth.create_pairing_token(conn, None, body.role, body.label))


@app.get("/api/devices")
def list_devices(device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    rows = conn.execute(
        "SELECT id, role, label, created_at, last_seen_at FROM devices "
        "WHERE revoked_at IS NULL ORDER BY created_at"
    ).fetchall()
    return [
        {"id": r[0], "role": r[1], "label": r[2], "created_at": r[3], "last_seen_at": r[4], "is_this_device": r[0] == device.id}
        for r in rows
    ]


@app.delete("/api/devices/{device_id}", status_code=204)
def revoke_device(
    device_id: str, device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)
) -> None:
    if device_id == device.id:
        raise HTTPException(409, "this device cannot revoke itself")
    done = conn.execute(
        "UPDATE devices SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL RETURNING id", (device_id,)
    ).fetchone()
    if done is None:
        raise HTTPException(404, "unknown device")
    conn.execute("DELETE FROM push_subscriptions WHERE device_id = %s", (device_id,))


# ------------------------------------------------------------------- sheets


def item_progress(conn: psycopg.Connection, sheet_ids: list[str]) -> dict[tuple[str, str], ItemProgress]:
    """Counters per (sheet, item), over every device: the sheet can be started on one, finished on another."""
    rows = conn.execute(
        "SELECT sheet_id, item_id, "
        "  count(*) FILTER (WHERE mode = 'solo' AND correct), "
        "  count(*) FILTER (WHERE mode = 'solo' AND NOT correct), "
        "  (array_agg(rating ORDER BY id DESC) FILTER (WHERE rating IS NOT NULL))[1] "
        "FROM attempts WHERE sheet_id = ANY(%s) GROUP BY sheet_id, item_id",
        (sheet_ids,),
    ).fetchall()
    return {(r[0], r[1]): ItemProgress(solo_right=r[2], solo_wrong=r[3], rating=r[4]) for r in rows}


def sheet_progress(sheet: dict, counters: dict[tuple[str, str], ItemProgress]) -> dict[str, dict]:
    return {
        item["id"]: counters.get((sheet["id"], item["id"]), ItemProgress()).as_json(item["type"])
        for item in sheet["items"]
    }


@app.get("/api/sheets")
def list_sheets(device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    """Sheets whose display date has come and that the parent did not remove, most recent first,
    with the progress made on each and a link to their PDF."""
    rows = conn.execute(
        "SELECT id, subject, title, type, visible_from, due_by, body FROM sheets "
        "WHERE visible_from <= %s AND hidden_at IS NULL ORDER BY visible_from DESC, id LIMIT 60",
        (today(),),
    ).fetchall()
    counters = item_progress(conn, [r[0] for r in rows])
    key, now = _app_key(conn, DOCUMENTS_KEY), time.time()
    listed = []
    for sheet_id, subject, title, kind, visible_from, due_by, body in rows:
        progress = sheet_progress(body, counters).values()
        listed.append({
            "id": sheet_id, "subject": subject, "title": title, "type": kind,
            "visible_from": visible_from, "due_by": due_by,
            "estimated_minutes": body["estimated_minutes"], "items": len(body["items"]),
            "answered": sum(1 for p in progress if p["solo_done"] or p["rating"]),
            "correct": sum(1 for p in progress if p["solo_right"] or p["rating"] == "good"),
            "to_review": sum(1 for p in progress if p["to_review"]),
            "pdf": sheet_pdf_link(key, sheet_id, now),
        })
    return listed


def _load_sheet(conn: psycopg.Connection, sheet_id: str) -> dict:
    row = conn.execute(
        "SELECT body FROM sheets WHERE id = %s AND visible_from <= %s", (sheet_id, today())
    ).fetchone()
    if row is None:
        raise HTTPException(404, "unknown sheet")
    return row[0]


@app.get("/api/sheets/{sheet_id}")
def get_sheet(
    sheet_id: str, device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    # Every device receives the parent guide: in together mode the parent reads it on the
    # tablet. The page shows it only after a tap.
    return {**_load_sheet(conn, sheet_id), "pdf": sheet_pdf_link(_app_key(conn, DOCUMENTS_KEY), sheet_id, time.time())}


@app.delete("/api/sheets/{sheet_id}", status_code=204)
def hide_sheet(sheet_id: str, device: Device = Depends(parent_device),
               conn: psycopg.Connection = Depends(get_conn)) -> Response:
    """« Retirer » : the sheet leaves the list of every device. Its answers stay, for the laptop and
    the weekly review; the laptop never publishes it again under the same id."""
    if conn.execute("UPDATE sheets SET hidden_at = coalesce(hidden_at, now()) WHERE id = %s",
                    (sheet_id,)).rowcount == 0:
        raise HTTPException(404, "unknown sheet")
    return Response(status_code=204)


@app.post("/api/sheets/{sheet_id}/restore")
def restore_sheet(sheet_id: str, device: Device = Depends(parent_device),
                  conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Undo « Retirer »."""
    if conn.execute("UPDATE sheets SET hidden_at = NULL WHERE id = %s", (sheet_id,)).rowcount == 0:
        raise HTTPException(404, "unknown sheet")
    return {"ok": True}


def sheet_pdf_link(key: bytes, sheet_id: str, now: float) -> str:
    """The sheet's PDF, openable for two days without a session, like a teacher's file: on the
    iPad, it opens in Safari, which does not share the installed app's cookies."""
    expires = (int(now) // 3600 + 1) * 3600 + DOCUMENT_LINK_SECONDS
    signature = _document_signature(key, f"sheet:{sheet_id}", expires)
    return f"/api/pdf/sheets/{quote(sheet_id, safe='')}?expires={expires}&sig={signature}"


@app.get("/api/pdf/sheets/{sheet_id}")
def get_sheet_pdf(sheet_id: str, expires: int = 0, sig: str = "", conn: psycopg.Connection = Depends(get_conn),
                  session: str | None = Cookie(default=None, alias=COOKIE_NAME)) -> Response:
    """The sheet to print: questions with room to answer, the correction on its own page. Never
    401 (see get_document)."""
    valid = (sig and expires >= time.time()
             and hmac.compare_digest(sig, _document_signature(_app_key(conn, DOCUMENTS_KEY), f"sheet:{sheet_id}",
                                                              expires)))
    if not valid:
        try:
            current_device(conn, session)
        except HTTPException:
            raise HTTPException(403, "link expired: open the sheet again from the app") from None
    sheet = Sheet.model_validate(_load_sheet(conn, sheet_id))
    return Response(content=pdf.sheet_pdf(sheet), media_type="application/pdf", headers={
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(pdf.file_name(sheet))}",
        "Cache-Control": "private, max-age=3600",
        "X-Content-Type-Options": "nosniff",
    })


@app.get("/api/sheets/{sheet_id}/progress")
def get_progress(
    sheet_id: str, device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    sheet = _load_sheet(conn, sheet_id)
    return sheet_progress(sheet, item_progress(conn, [sheet_id]))


@app.post("/api/attempts", status_code=201)
def create_attempt(
    body: AttemptRequest, device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    """Stores an answer. The server corrects it again: it never trusts the browser's verdict."""
    sheet = _load_sheet(conn, body.sheet_id)
    item = next((i for i in sheet["items"] if i["id"] == body.item_id), None)
    if item is None:
        raise HTTPException(404, "unknown item")
    if body.rating is not None:
        correct = body.rating == "good"  # the parent's verdict wins over the typed answer
    else:
        correct = check(
            item["check"]["mode"], item["answer"], body.response,
            variants=item.get("variants"), tolerance=item["check"].get("tolerance", "0"),
        )
    conn.execute(
        "INSERT INTO attempts (sheet_id, item_id, device_id, mode, response, correct, rating, hints_used, "
        "client_id, answered_at, trace_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (client_id) WHERE client_id IS NOT NULL DO NOTHING",
        (body.sheet_id, body.item_id, device.id, body.mode,
         None if body.response is None else Jsonb(body.response),
         correct, body.rating, body.hints_used, body.client_id, body.answered_at, _trace(sheet, body.trace_id)),
    )
    return {"correct": correct}


def _trace(sheet: dict, sent: str | None) -> str | None:
    """The sheet's own trace wins: the browser's copy may come from an older version of the sheet."""
    return sheet.get("trace_id") or sent


@app.post("/api/reports", status_code=201)
def create_report(
    body: ReportRequest, device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    sheet = _load_sheet(conn, body.sheet_id)
    conn.execute(
        "INSERT INTO reports (sheet_id, item_id, device_id, reason, comment, client_id, trace_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (client_id) WHERE client_id IS NOT NULL DO NOTHING",
        (body.sheet_id, body.item_id, device.id, body.reason, body.comment, body.client_id,
         _trace(sheet, body.trace_id)),
    )
    return {"ok": True}


@app.post("/api/sheets/{sheet_id}/finish")
def finish_sheet(
    sheet_id: str,
    body: FinishRequest,
    device: Device = Depends(current_device),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """The student finished the sheet alone: tell the parent, with a link to the first point to review."""
    sheet = _load_sheet(conn, sheet_id)
    progress = sheet_progress(sheet, item_progress(conn, [sheet_id]))
    score = sum(1 for p in progress.values() if p["solo_right"])
    review = [item["id"] for item in sheet["items"] if progress[item["id"]]["to_review"]]
    total = len(sheet["items"])
    inserted = conn.execute(
        "INSERT INTO sheet_finishes (client_id, sheet_id, device_id, score, total, to_review) "
        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (client_id) DO NOTHING RETURNING client_id",
        (body.client_id, sheet_id, device.id, score, total, Jsonb(review)),
    ).fetchone()
    if inserted is not None:  # first time this run is reported: notify once
        points = f", {len(review)} point{'s' if len(review) > 1 else ''} à voir ensemble" if review else ""
        push.send(conn, {
            "title": f"{sheet['subject']} : fiche terminée",
            "body": f"Fini : {score}/{total}{points}",
            "url": f"/#/sheet/{sheet_id}/review" if review else "/",
            "tag": f"finish-{sheet_id}",
        }, roles=("parent",))
    return {"score": score, "total": total, "to_review": review}


# ------------------------------------------------------------------ requests


def _request_json(row) -> dict:
    return {"id": row[0], "subject": row[1], "kind": row[2], "focus": row[3], "items": row[4],
            "created_at": row[5], "status": row[6], "sheet_id": row[7], "reason": row[8], "minutes": row[9],
            "photos": row[10], "pages": row[11]}


_REQUEST_COLUMNS = "id, subject, kind, focus, items, created_at, status, sheet_id, reason, minutes, photos, pages"
# Not made yet: the home page does not suggest asking for the same subject again.
WAITING_STATUSES = ("photos", "reading", "to_review", "pending")
PHOTO_MAX_BYTES = 2_000_000  # the PWA sends 1024 pixels in JPEG: about 200 KB
PHOTO_DAYS = 7               # a photo never read (laptop off) is not kept longer


@app.post("/api/requests", status_code=201)
def create_request(
    body: NewRequest, device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    """A sheet asked for by the parent: made at the laptop's next run. With photos of the notebook,
    it waits for them, then for the laptop to read them and the parent to check the text."""
    row = conn.execute(
        "INSERT INTO sheet_requests (id, subject, kind, focus, items, minutes, photos, status, ready_at, created_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, CASE WHEN %s THEN NULL ELSE now() END, %s) "
        f"RETURNING {_REQUEST_COLUMNS}",
        (f"pwa-{secrets.token_hex(6)}", body.subject, body.kind, body.focus.strip(), body.items, body.minutes,
         body.photos, "photos" if body.photos else "pending", bool(body.photos), device.id),
    ).fetchone()
    return _request_json(row)


@app.get("/api/requests")
def list_requests(device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    rows = conn.execute(f"SELECT {_REQUEST_COLUMNS} FROM sheet_requests ORDER BY created_at DESC LIMIT 20").fetchall()
    return [_request_json(row) for row in rows]


def _waiting_request(conn: psycopg.Connection, request_id: str, status: str) -> tuple:
    row = conn.execute("SELECT status, photos FROM sheet_requests WHERE id = %s FOR UPDATE", (request_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "unknown request")
    if row[0] != status:
        raise HTTPException(409, f"the request is {row[0]}, not {status}")
    return row


@app.put("/api/requests/{request_id}/photos/{position}")
async def put_request_photo(
    request_id: str, position: int, request: Request, device: Device = Depends(parent_device),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """One photo of the notebook, in JPEG (the PWA makes it 1024 pixels). Sent again, it replaces
    the first one. The last one announced hands the request to the laptop."""
    if request.headers.get("content-type", "").split(";")[0].strip() != "image/jpeg":
        raise HTTPException(415, "a photo is sent as image/jpeg")
    content = await request.body()
    if len(content) > PHOTO_MAX_BYTES:
        raise HTTPException(413, "photo too large")
    if not content.startswith(b"\xff\xd8\xff"):
        raise HTTPException(422, "not a JPEG image")
    with conn.transaction():
        _, photos = _waiting_request(conn, request_id, "photos")
        if not 1 <= position <= photos:
            raise HTTPException(422, f"photo {position} of {photos}")
        conn.execute("INSERT INTO request_photos (request_id, position, body) VALUES (%s, %s, %s) "
                     "ON CONFLICT (request_id, position) DO UPDATE SET body = EXCLUDED.body, received_at = now()",
                     (request_id, position, content))
        received = conn.execute("SELECT count(*) FROM request_photos WHERE request_id = %s", (request_id,)).fetchone()[0]
        status = "reading" if received >= photos else "photos"
        row = conn.execute(f"UPDATE sheet_requests SET status = %s WHERE id = %s RETURNING {_REQUEST_COLUMNS}",
                           (status, request_id)).fetchone()
    return _request_json(row)


@app.post("/api/requests/{request_id}/pages")
def review_request_pages(
    request_id: str, body: ReviewedPages, device: Device = Depends(parent_device),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """The text of the photos, checked and corrected by the parent: the sheet is written from it."""
    with conn.transaction():
        _waiting_request(conn, request_id, "to_review")
        read = conn.execute("SELECT pages FROM sheet_requests WHERE id = %s", (request_id,)).fetchone()[0] or []
        if len(body.pages) != len(read):
            raise HTTPException(422, f"{len(read)} pages expected")
        pages = [{**page, "text": text} for page, text in zip(read, body.pages, strict=True)]
        row = conn.execute(
            "UPDATE sheet_requests SET pages = %s, status = 'pending', ready_at = now() WHERE id = %s "
            f"RETURNING {_REQUEST_COLUMNS}", (Jsonb(pages), request_id),
        ).fetchone()
    return _request_json(row)


@app.post("/api/requests/{request_id}/cancel")
def cancel_request(
    request_id: str, device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """A request with photos given up before the sheet is written: its photos are deleted. Once
    pending, the laptop may already be writing it: too late."""
    with conn.transaction():
        row = conn.execute(
            "UPDATE sheet_requests SET status = 'abstained', reason = 'Annulée.', handled_at = now() "
            f"WHERE id = %s AND status IN ('photos', 'reading', 'to_review') RETURNING {_REQUEST_COLUMNS}",
            (request_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(409, "only a request waiting for its photos or their review can be cancelled")
        conn.execute("DELETE FROM request_photos WHERE request_id = %s", (request_id,))
    return _request_json(row)


@app.get("/api/agent/requests/{request_id}/photos/{position}")
def get_request_photo(request_id: str, position: int, agent: nip98.Agent = Depends(nip98.require_agent),
                      conn: psycopg.Connection = Depends(get_conn)) -> Response:
    """A photo for the laptop to read."""
    row = conn.execute("SELECT body FROM request_photos WHERE request_id = %s AND position = %s",
                       (request_id, position)).fetchone()
    if row is None:
        raise HTTPException(404, "unknown photo")
    return Response(content=bytes(row[0]), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/agent/requests/{request_id}/pages")
def put_request_pages(request_id: str, body: Transcription, agent: nip98.Agent = Depends(nip98.require_agent),
                      conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """What the laptop read on the photos: the photos are deleted, the parent checks the text."""
    with conn.transaction():
        row = conn.execute(
            "UPDATE sheet_requests SET pages = %s, status = 'to_review' WHERE id = %s AND status = 'reading' "
            "RETURNING subject", (Jsonb([page.model_dump() for page in body.pages]), request_id),
        ).fetchone()
        if row is None:
            raise HTTPException(409, "no request waiting for its photos to be read")
        conn.execute("DELETE FROM request_photos WHERE request_id = %s", (request_id,))
    unread = sum(1 for page in body.pages if page.problem)
    push.send(conn, {
        "title": "Révisions : photos lues, à relire",
        "body": f"{row[0]} : vérifie le texte des photos avant que la fiche soit écrite"
                + (f" ({unread} photo(s) mal lue(s))" if unread else "") + ".",
        "url": "/#/requests", "tag": f"request-{request_id}",
    }, roles=("parent",))
    return {"ok": True}


# -------------------------------------------------------------- instructions (T21)

_INSTRUCTION_COLUMNS = ("id, text, rule, created_at, status, question, summary, proposal, rule_id, rule_version, "
                        "reason, waiting, updated_at, origin, facts")


def _instruction_json(row) -> dict:
    return dict(zip(_INSTRUCTION_COLUMNS.split(", "), row))


@app.post("/api/instructions", status_code=201)
def create_instruction(
    body: NewInstruction, device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    """An instruction in plain French, or a rule written in the form: read at the laptop's next run."""
    row = conn.execute(
        f"INSERT INTO instructions (id, text, rule, created_by) VALUES (%s, %s, %s, %s) RETURNING {_INSTRUCTION_COLUMNS}",
        (f"ins-{secrets.token_hex(6)}", body.text.strip(), Jsonb(body.rule) if body.rule else None, device.id),
    ).fetchone()
    return _instruction_json(row)


@app.get("/api/instructions")
def list_instructions(device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    rows = conn.execute(f"SELECT {_INSTRUCTION_COLUMNS} FROM instructions ORDER BY created_at DESC LIMIT 20").fetchall()
    return [_instruction_json(row) for row in rows]


@app.post("/api/instructions/{instruction_id}/reply", status_code=201)
def reply_instruction(
    instruction_id: str,
    body: InstructionReply,
    device: Device = Depends(parent_device),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """[Valider], [Modifier], [Annuler], or an answer to the agent's question. One reply per pause:
    the next one waits for the laptop's answer."""
    with conn.transaction():
        found = conn.execute("SELECT status, waiting FROM instructions WHERE id = %s FOR UPDATE",
                             (instruction_id,)).fetchone()
        if found is None:
            raise HTTPException(404, "unknown instruction")
        status, waiting = found
        if waiting or body.kind not in ALLOWED_REPLIES.get(status, set()):
            raise HTTPException(409, f"cannot {body.kind} an instruction that is {'waiting' if waiting else status}")
        conn.execute(
            "INSERT INTO instruction_replies (instruction_id, kind, text, rule, created_by) VALUES (%s, %s, %s, %s, %s)",
            (instruction_id, body.kind, body.text.strip(), Jsonb(body.rule) if body.rule else None, device.id),
        )
        row = conn.execute(
            f"UPDATE instructions SET waiting = true, updated_at = now() WHERE id = %s RETURNING {_INSTRUCTION_COLUMNS}",
            (instruction_id,),
        ).fetchone()
    return _instruction_json(row)


@app.get("/api/rules")
def list_rules(device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    """The agent's rules, as the laptop last sent them."""
    rows = conn.execute("SELECT id, version, status, summary, body, received_at FROM rules "
                        "ORDER BY status <> 'active', id").fetchall()
    return [{"id": r[0], "version": r[1], "status": r[2], "summary": r[3], "body": r[4], "received_at": r[5]}
            for r in rows]


# ------------------------------------------------------- « Je n'ai pas compris » (T29)

_EXPLANATION_COLUMNS = "id, sheet_id, item_id, question, status, explanation, reason, created_at, answered_at, helped"


def _explanation_json(row) -> dict:
    return dict(zip(_EXPLANATION_COLUMNS.split(", "), row))


@app.post("/api/explanations", status_code=201)
def ask_explanation(
    body: ExplanationRequest, device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    """A question not understood: queued for the laptop. Asked twice, the waiting request is kept."""
    sheet = _load_sheet(conn, body.sheet_id)
    if not any(item["id"] == body.item_id for item in sheet["items"]):
        raise HTTPException(404, "unknown item")
    waiting = conn.execute(f"SELECT {_EXPLANATION_COLUMNS} FROM explanations WHERE sheet_id = %s AND item_id = %s "
                           "AND status = 'pending'", (body.sheet_id, body.item_id)).fetchone()
    if waiting is not None:
        return _explanation_json(waiting)
    row = conn.execute(
        f"INSERT INTO explanations (id, sheet_id, item_id, device_id, question) VALUES (%s, %s, %s, %s, %s) "
        f"RETURNING {_EXPLANATION_COLUMNS}",
        (f"exp-{secrets.token_hex(6)}", body.sheet_id, body.item_id, device.id, body.question.strip()),
    ).fetchone()
    return _explanation_json(row)


@app.get("/api/explanations")
def list_explanations(
    sheet_id: str | None = None, device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)
) -> list[dict]:
    rows = conn.execute(
        f"SELECT {_EXPLANATION_COLUMNS} FROM explanations WHERE %(s)s::text IS NULL OR sheet_id = %(s)s "
        "ORDER BY created_at DESC LIMIT 30", {"s": sheet_id},
    ).fetchall()
    return [_explanation_json(row) for row in rows]


@app.get("/api/explanations/{explanation_id}")
def get_explanation(
    explanation_id: str, device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    row = conn.execute(f"SELECT {_EXPLANATION_COLUMNS} FROM explanations WHERE id = %s", (explanation_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "unknown explanation")
    return _explanation_json(row)


@app.post("/api/explanations/{explanation_id}/helped")
def explanation_helped(
    explanation_id: str, body: Helped, device: Device = Depends(current_device),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """« Ça m'a aidé ? » Oui / Toujours pas. The laptop reads it with the feedback."""
    row = conn.execute(
        "UPDATE explanations SET helped = %s, helped_at = now() WHERE id = %s AND status = 'done' "
        f"RETURNING {_EXPLANATION_COLUMNS}", (body.helped, explanation_id),
    ).fetchone()
    if row is None:
        raise HTTPException(409, "no explanation to rate")
    return _explanation_json(row)


@app.get("/api/agent/queue")
def agent_queue(agent: nip98.Agent = Depends(nip98.require_agent),
                conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """What waits for the laptop, in one signed call every few minutes: the explanations to write,
    the sheets the parent asked for (made at once, without waiting for the evening), and the photos
    of the notebook to read."""
    requests_waiting = [r[0] for r in conn.execute(
        "SELECT id FROM sheet_requests WHERE status = 'pending' ORDER BY created_at LIMIT 20").fetchall()]
    conn.execute("DELETE FROM request_photos WHERE received_at < now() - make_interval(days => %s)", (PHOTO_DAYS,))
    to_read = [{"id": r[0], "photos": r[1]} for r in conn.execute(
        "SELECT id, photos FROM sheet_requests WHERE status = 'reading' ORDER BY created_at LIMIT 5").fetchall()]
    return {"explanations": pending_explanations(agent, conn), "requests": requests_waiting, "photos": to_read}


@app.get("/api/agent/explanations")
def pending_explanations(
    agent: nip98.Agent = Depends(nip98.require_agent), conn: psycopg.Connection = Depends(get_conn)
) -> list[dict]:
    """What the laptop has to explain, oldest first."""
    rows = conn.execute("SELECT id, sheet_id, item_id, question, created_at FROM explanations WHERE status = 'pending' "
                        "ORDER BY created_at LIMIT 10").fetchall()
    return [{"id": r[0], "sheet_id": r[1], "item_id": r[2], "question": r[3], "created_at": r[4]} for r in rows]


@app.post("/api/agent/explanations/{explanation_id}")
def answer_explanation(
    explanation_id: str, body: ExplanationAnswer, agent: nip98.Agent = Depends(nip98.require_agent),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """The explanation (or why there is none), then a notification to every device."""
    row = conn.execute(
        "UPDATE explanations e SET status = %s, explanation = %s, reason = %s, answered_at = now() "
        "FROM sheets s WHERE e.id = %s AND s.id = e.sheet_id RETURNING s.subject, s.body, e.item_id",
        (body.status, Jsonb(body.explanation.model_dump(mode="json")) if body.explanation else None, body.reason,
         explanation_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "unknown explanation")
    subject, sheet, item_id = row
    prompt = next((i["prompt"] for i in sheet["items"] if i["id"] == item_id), "")
    push.send(conn, {
        "title": "Révisions : explication prête" if body.status == "done" else "Révisions : pas d'explication",
        "body": f"{subject} : « {prompt[:80]} »" if body.status == "done" else f"{subject} : {body.reason[:160]}",
        "url": f"/#/explanation/{explanation_id}", "tag": f"explanation-{explanation_id}",
    })
    return {"ok": True}


# ------------------------------------------------------------------ home page


def _home_files(body: dict) -> set[str]:
    """The files the page shows: the suggestions' lessons, and the agenda's (two weeks back)."""
    found = {d["sha256"] for s in body.get("suggestions", []) for lesson in s.get("lessons", [])
             for d in lesson.get("documents", []) if d.get("sha256")}
    return found | {d["sha256"] for day in body.get("agenda", []) for s in day.get("subjects", [])
                    for d in s.get("documents", []) if d.get("sha256")}


@app.put("/api/agent/home")
def put_home(body: Home, agent: nip98.Agent = Depends(nip98.require_agent),
             conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """The home page computed by the laptop after a collection: it replaces the previous one. The
    files of the previous page that this one does not show are removed."""
    page = body.model_dump(mode="json")
    with conn.transaction():
        conn.execute("INSERT INTO home (id, body) VALUES (1, %s) ON CONFLICT (id) DO UPDATE "
                     "SET body = EXCLUDED.body, received_at = now()", (Jsonb(page),))
        conn.execute("DELETE FROM documents WHERE NOT (sha256 = ANY(%s))", (sorted(_home_files(page)),))
    return {"ok": True}


@app.get("/api/home")
def get_home(device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """The page, with what changed online since: the progress of each suggested sheet, the sheets
    the parent asked for that are not made yet, and a link to each attached file."""
    row = conn.execute("SELECT body, received_at FROM home WHERE id = 1").fetchone()
    if row is None:
        return {"home": None}
    body, received = row
    ids = sorted({sheet for s in body.get("suggestions", []) for sheet in s.get("sheet_ids", [])})
    sheets = {}
    if ids:
        rows = conn.execute("SELECT id, title, body FROM sheets WHERE id = ANY(%s) AND visible_from <= %s "
                            "AND hidden_at IS NULL", (ids, today())).fetchall()
        counters = item_progress(conn, [r[0] for r in rows])
        for sheet_id, title, sheet in rows:
            progress = sheet_progress(sheet, counters).values()
            sheets[sheet_id] = {"id": sheet_id, "title": title, "items": len(sheet["items"]),
                                "answered": sum(1 for p in progress if p["solo_done"] or p["rating"]),
                                "correct": sum(1 for p in progress if p["solo_right"] or p["rating"] == "good")}
    requested = [r[0] for r in conn.execute(
        "SELECT DISTINCT subject FROM sheet_requests WHERE status = ANY(%s)", (list(WAITING_STATUSES),)).fetchall()]
    files = sorted(_home_files(body))
    documents = {}
    if files:
        key = _app_key(conn, DOCUMENTS_KEY)
        online = [r[0] for r in conn.execute("SELECT sha256 FROM documents WHERE sha256 = ANY(%s)", (files,))]
        documents = {sha: document_link(key, sha, time.time()) for sha in online}
    return {"home": body, "received_at": received, "sheets": sheets, "requested": requested,
            "documents": documents}


# ------------------------------------------------------------------ teachers' files

DOCUMENTS_KEY = "documents"
DOCUMENT_LINK_SECONDS = 2 * 86_400
DOCUMENT_MAX_BYTES = 4_500_000  # what Vercel takes in one request
# Shown in the browser: formats that cannot run a script. Anything else is downloaded, never
# rendered on this origin (an HTML or SVG file attached by mistake would run with the session).
INLINE_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif", ".webp": "image/webp"}


def _app_key(conn: psycopg.Connection, name: str) -> bytes:
    """A random key the API keeps for itself, made at its first use."""
    conn.execute("INSERT INTO app_keys (name, key) VALUES (%s, %s) ON CONFLICT (name) DO NOTHING",
                 (name, secrets.token_bytes(32)))
    return bytes(conn.execute("SELECT key FROM app_keys WHERE name = %s", (name,)).fetchone()[0])


def _document_signature(key: bytes, sha: str, expires: int) -> str:
    return hmac.new(key, f"{sha}:{expires}".encode(), hashlib.sha256).hexdigest()


def document_link(key: bytes, sha: str, now: float) -> str:
    """A link that opens the file for two days without a session: on the iPad, a file opens in
    Safari, which does not share the installed app's cookies. Rounded to the hour: the same link
    for an hour, which the browser can cache."""
    expires = (int(now) // 3600 + 1) * 3600 + DOCUMENT_LINK_SECONDS
    return f"/api/documents/{sha}?expires={expires}&sig={_document_signature(key, sha, expires)}"


class MissingDocuments(Body):
    sha256: list[str] = Field(max_length=100)


@app.post("/api/agent/documents/missing")
def missing_documents(body: MissingDocuments, agent: nip98.Agent = Depends(nip98.require_agent),
                      conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """Which of these files the laptop has to send: each one is sent once."""
    have = {r[0] for r in conn.execute("SELECT sha256 FROM documents WHERE sha256 = ANY(%s)", (body.sha256,))}
    return {"missing": [sha for sha in dict.fromkeys(body.sha256) if sha not in have]}


@app.put("/api/agent/documents/{sha}")
async def put_document(sha: str, request: Request, name: str = Query(min_length=1, max_length=160),
                       agent: nip98.Agent = Depends(nip98.require_agent),
                       conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """One file, as it is: its sha256 names it and is checked."""
    content = await request.body()  # already read for the signature: from the cache
    if len(content) > DOCUMENT_MAX_BYTES:
        raise HTTPException(413, "file too large")
    if hashlib.sha256(content).hexdigest() != sha:
        raise HTTPException(422, "sha256 does not match the file")
    kind = request.headers.get("content-type", "application/octet-stream").split(";")[0].strip()[:100]
    conn.execute("INSERT INTO documents (sha256, name, media_type, size, body) VALUES (%s, %s, %s, %s, %s) "
                 "ON CONFLICT (sha256) DO UPDATE SET name = EXCLUDED.name, received_at = now()",
                 (sha, name, kind or "application/octet-stream", len(content), content))
    return {"ok": True}


@app.get("/api/documents/{sha}")
def get_document(sha: str, expires: int = 0, sig: str = "", conn: psycopg.Connection = Depends(get_conn),
                 session: str | None = Cookie(default=None, alias=COOKIE_NAME)) -> Response:
    """A teacher's file: with a link of the home page (two days), or from a paired device. Never
    401 here: the PWA's service worker reads a 401 as a revoked device and forgets its data."""
    valid = (sig and expires >= time.time()
             and hmac.compare_digest(sig, _document_signature(_app_key(conn, DOCUMENTS_KEY), sha, expires)))
    if not valid:
        try:
            current_device(conn, session)
        except HTTPException:
            raise HTTPException(403, "link expired: open the file again from the app") from None
    row = conn.execute("SELECT name, body FROM documents WHERE sha256 = %s", (sha,)).fetchone()
    if row is None:
        raise HTTPException(404, "no such file: the home page changed since")
    name, content = row
    suffix = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    inline = INLINE_TYPES.get(suffix)
    disposition = "inline" if inline else "attachment"
    return Response(content=bytes(content), media_type=inline or "application/octet-stream", headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(name)}",
        "Cache-Control": "private, max-age=86400",
        "X-Content-Type-Options": "nosniff",
    })


@app.post("/api/agent/notify")
def notify(body: AgentNotice, agent: nip98.Agent = Depends(nip98.require_agent),
           conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """A notification from the laptop to the parent devices, e.g. a wrong answer reported on a
    prompt promoted less than two weeks ago, with the command to roll it back (T32)."""
    push.send(conn, {"title": body.title, "body": body.body, "url": body.url, "tag": body.tag}, roles=("parent",))
    return {"ok": True}


# --------------------------------------------------------- quality of the day before


@app.put("/api/agent/quality")
def put_quality(body: QualityReport, agent: nip98.Agent = Depends(nip98.require_agent),
                conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """The night's report on the day before. Sent after midnight: no notification, the parent reads
    it when they want."""
    conn.execute("INSERT INTO quality_reports (day, body) VALUES (%s, %s) ON CONFLICT (day) DO UPDATE "
                 "SET body = EXCLUDED.body, received_at = now()", (body.day, Jsonb(body.model_dump(mode="json"))))
    return {"ok": True}


@app.get("/api/quality")
def list_quality(device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    """The days with a report, the latest first, with their headline figure: a trend at a glance."""
    rows = conn.execute("SELECT day, body->>'title', body->'indicators' FROM quality_reports "
                        "ORDER BY day DESC LIMIT 30").fetchall()
    return [{"day": r[0], "title": r[1], "indicators": r[2] or {}} for r in rows]


@app.get("/api/quality/{day}")
def get_quality(day: str, device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """One day's report, or the latest one."""
    if day == "latest":
        row = conn.execute("SELECT body FROM quality_reports ORDER BY day DESC LIMIT 1").fetchone()
    else:
        try:
            wanted = date.fromisoformat(day)
        except ValueError:
            raise HTTPException(422, "a day is written YYYY-MM-DD") from None
        row = conn.execute("SELECT body FROM quality_reports WHERE day = %s", (wanted,)).fetchone()
    if row is None:
        raise HTTPException(404, "no report")
    return row[0]


# ------------------------------------------------------------- weekly review (T24)


@app.get("/api/weekly-reviews")
def list_reviews(device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)) -> list[dict]:
    rows = conn.execute("SELECT week, body->>'title', received_at FROM weekly_reviews ORDER BY week DESC LIMIT 12").fetchall()
    return [{"week": r[0], "title": r[1], "received_at": r[2]} for r in rows]


@app.get("/api/weekly-reviews/{week}")
def get_review(week: str, device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """A review (or the latest one), and which of its sheets the parent annotated already."""
    row = conn.execute("SELECT body FROM weekly_reviews WHERE week = %s OR %s = 'latest' ORDER BY week DESC LIMIT 1",
                       (week, week)).fetchone()
    if row is None:
        raise HTTPException(404, "no review")
    review = row[0]
    ids = [sheet["id"] for sheet in review.get("to_annotate", [])]
    done = [r[0] for r in conn.execute("SELECT DISTINCT sheet_id FROM annotations WHERE sheet_id = ANY(%s)",
                                       (ids,)).fetchall()]
    return {**review, "annotated": done}


@app.post("/api/annotations", status_code=201)
def annotate(body: Annotation, device: Device = Depends(parent_device), conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """The parent's verdict on each question of a sheet. Given again, the latest one counts."""
    sheet = _load_sheet(conn, body.sheet_id)
    known = {item["id"] for item in sheet["items"]}
    if any(item.item_id not in known for item in body.items):
        raise HTTPException(422, "unknown item")
    with conn.transaction():
        for item in body.items:
            conn.execute(
                "INSERT INTO annotations (sheet_id, item_id, device_id, ok, problem, comment) VALUES (%s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (sheet_id, item_id) DO UPDATE SET device_id = EXCLUDED.device_id, ok = EXCLUDED.ok, "
                "problem = EXCLUDED.problem, comment = EXCLUDED.comment, created_at = now()",
                (body.sheet_id, item.item_id, device.id, item.ok, None if item.ok else item.problem, item.comment.strip()),
            )
    return {"saved": len(body.items)}


# --------------------------------------------------------------- notifications


@app.get("/api/push/key")
def push_key(device: Device = Depends(current_device)) -> dict:
    return {"public_key": push.public_key()}


@app.post("/api/push/subscription", status_code=201)
def subscribe(
    body: PushSubscription, device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)
) -> dict:
    conn.execute(
        "INSERT INTO push_subscriptions (endpoint, device_id, p256dh, auth) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (endpoint) DO UPDATE SET device_id = EXCLUDED.device_id, "
        "p256dh = EXCLUDED.p256dh, auth = EXCLUDED.auth",
        (body.endpoint, device.id, body.keys.p256dh, body.keys.auth),
    )
    return {"ok": True}


@app.post("/api/push/test")
def push_test(device: Device = Depends(current_device), conn: psycopg.Connection = Depends(get_conn)) -> dict:
    """A notification to this device only, to check that it arrives."""
    return push.send(
        conn, {"title": "Révisions", "body": "Les notifications marchent sur cet appareil.", "url": "/"},
        device_id=device.id,
    )


def _check_cron_secret(authorization: str | None) -> None:
    """Vercel calls the scheduled task with `Authorization: Bearer <CRON_SECRET>`."""
    secret = os.environ.get("CRON_SECRET", "")
    expected = f"Bearer {secret}"
    if not secret or not authorization or not hmac.compare_digest(authorization.encode(), expected.encode()):
        raise HTTPException(401, "not the scheduled task")


@app.get("/api/cron/daily")
def daily(
    authorization: str | None = Header(default=None),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """Once a day: announce today's sheets, and alert the parent when nothing was published lately."""
    _check_cron_secret(authorization)
    day = today()
    claimed = conn.execute(
        "INSERT INTO daily_runs (day) VALUES (%s) ON CONFLICT (day) DO NOTHING RETURNING day", (day,)
    ).fetchone()
    if claimed is None:
        return {"day": day, "skipped": "already done today"}

    details: dict = {}
    subjects = [r[0] for r in conn.execute(
        "SELECT subject FROM sheets WHERE visible_from = %s ORDER BY subject", (day,)
    ).fetchall()]
    if subjects:
        count = len(subjects)
        details["sheets"] = push.send(conn, {
            "title": "Révisions",
            "body": f"{count} fiche{'s' if count > 1 else ''} t'attend{'ent' if count > 1 else ''} : "
                    + ", ".join(dict.fromkeys(subjects)),
            "url": "/",
            "tag": f"sheets-{day}",
        })

    hours = int(os.environ.get("SKOOLATHOME_ABSENCE_HOURS", DEFAULT_ABSENCE_HOURS))
    last = conn.execute("SELECT max(published_at) FROM sheets").fetchone()[0]
    if hours > 0 and last is not None and day.weekday() in SCHOOL_DAYS:
        silence = datetime.now(SCHOOL_TIMEZONE) - last
        if silence > timedelta(hours=hours):
            details["absence"] = push.send(conn, {
                "title": "Révisions : rien de nouveau",
                "body": f"Aucune fiche publiée depuis {int(silence.total_seconds() // 3600)} h. "
                        "Le portable est-il éteint, ou le traitement du soir en échec ?",
                "url": "/",
                "tag": "absence",
            }, roles=("parent",))

    conn.execute("UPDATE daily_runs SET details = %s WHERE day = %s", (Jsonb(details), day))
    return {"day": day, **details}


# ------------------------------------------------------------------ laptop (NIP-98)

# A row is handed out once its insert has surely committed: a slow transaction cannot slip
# behind the cursor.
FEEDBACK_SETTLE = timedelta(seconds=5)


@app.post("/api/batches", status_code=201)
def publish_batch(
    batch: BatchRequest,
    agent: nip98.Agent = Depends(nip98.require_agent),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """The evening's sheets, all or nothing. Each one shows from its own display date. With them:
    what became of the requests and instructions (the parent hears about them at once), the list
    of rules for the parent view, and the weekly review."""
    answered, instructed = [], []
    with conn.transaction():
        for sheet in batch.sheets:
            save_sheet(conn, sheet)
        for update in batch.requests:
            row = conn.execute(
                "UPDATE sheet_requests SET status = %s, sheet_id = %s, reason = %s, handled_at = now() "
                "WHERE id = %s RETURNING subject, focus",
                (update.status, update.sheet_id, update.reason, update.id),
            ).fetchone()
            if row is not None:
                answered.append((update, row))
        for change in batch.instructions:
            values = (change.status, change.question, change.summary, Jsonb(change.proposal) if change.proposal else None,
                      change.rule_id, change.rule_version, change.reason)
            if change.origin == "agent":  # a rule the agent proposes (T28): it starts here
                done = conn.execute(
                    "INSERT INTO instructions (id, text, origin, facts, status, question, summary, proposal, rule_id, "
                    "rule_version, reason) VALUES (%s, %s, 'agent', %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (id) DO UPDATE SET status = EXCLUDED.status, question = EXCLUDED.question, "
                    "summary = EXCLUDED.summary, proposal = EXCLUDED.proposal, rule_id = EXCLUDED.rule_id, "
                    "rule_version = EXCLUDED.rule_version, reason = EXCLUDED.reason, waiting = false, "
                    "updated_at = now() RETURNING id",
                    (change.id, change.text, Jsonb(change.facts), *values),
                ).fetchone()
            else:
                done = conn.execute(
                    "UPDATE instructions SET status = %s, question = %s, summary = %s, proposal = %s, rule_id = %s, "
                    "rule_version = %s, reason = %s, waiting = false, updated_at = now() WHERE id = %s RETURNING id",
                    (*values, change.id),
                ).fetchone()
            if done is not None:
                instructed.append(change)
        if batch.rules is not None:
            conn.execute("DELETE FROM rules")
            for rule in batch.rules:
                conn.execute("INSERT INTO rules (id, version, status, summary, body) VALUES (%s, %s, %s, %s, %s)",
                             (rule.id, rule.version, rule.status, rule.summary, Jsonb(rule.body)))
        if batch.review is not None:
            conn.execute("INSERT INTO weekly_reviews (week, body) VALUES (%s, %s) ON CONFLICT (week) DO UPDATE "
                         "SET body = EXCLUDED.body, received_at = now()",
                         (batch.review.week, Jsonb(batch.review.model_dump(mode="json"))))
    if batch.review is not None:
        push.send(conn, {"title": batch.review.title, "body": batch.review.body[:240],
                         "url": f"/#/review/{batch.review.week}", "tag": f"review-{batch.review.week}"},
                  roles=("parent",))
    for change in instructed:
        title, body = {
            "question": ("une question sur ta consigne", change.question),
            "proposed": ("l'agent propose une règle" if change.origin == "agent" else "consigne à valider",
                         change.summary),
            "saved": ("consigne enregistrée", change.summary),
            "failed": ("consigne pas comprise", change.reason),
        }.get(change.status, ("", ""))
        if title:
            push.send(conn, {"title": f"Révisions : {title}", "body": body[:240], "url": "/#/instructions",
                             "tag": f"instruction-{change.id}"}, roles=("parent",))
    for update, (subject, focus) in answered:
        what = f" : {focus}" if focus else ""
        push.send(conn, {
            "title": "Révisions : fiche demandée prête" if update.status == "done" else "Révisions : fiche demandée impossible",
            "body": f"{subject}{what}" if update.status == "done" else f"{subject}{what}. {update.reason[:200]}",
            "url": f"/#/sheet/{update.sheet_id}" if update.sheet_id else "/#/requests",
            "tag": f"request-{update.id}",
        }, roles=("parent",))
    return {"published": [sheet.id for sheet in batch.sheets], "requests": len(answered),
            "instructions": len(instructed), "rules": len(batch.rules or []),
            "review": batch.review.week if batch.review else None}


@app.get("/api/feedback")
def feedback(
    since: int = Query(default=0, ge=0, description="cursor returned by the previous call (microseconds)"),
    agent: nip98.Agent = Depends(nip98.require_agent),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """Answers, reports and finished sheets received since the cursor. Pass `until` back as `since`."""
    until = conn.execute(
        "SELECT (extract(epoch FROM now() - %s) * 1000000)::bigint", (FEEDBACK_SETTLE,)
    ).fetchone()[0]
    window = {"since": since, "until": max(until, since)}

    def received(column: str) -> str:
        return (f"{column} > timestamptz 'epoch' + %(since)s * interval '1 microsecond' "
                f"AND {column} <= timestamptz 'epoch' + %(until)s * interval '1 microsecond'")

    attempts = conn.execute(
        "SELECT a.id, a.sheet_id, a.item_id, d.role, a.mode, a.response, a.correct, a.rating, a.hints_used, "
        "a.answered_at, a.created_at, a.trace_id FROM attempts a JOIN devices d ON d.id = a.device_id "
        f"WHERE {received('a.created_at')} ORDER BY a.id",
        window,
    ).fetchall()
    reports = conn.execute(
        "SELECT r.id, r.sheet_id, r.item_id, d.role, r.reason, r.comment, r.created_at, r.trace_id "
        "FROM reports r JOIN devices d ON d.id = r.device_id "
        f"WHERE {received('r.created_at')} ORDER BY r.id",
        window,
    ).fetchall()
    # From when the request is ready: at once, or once the parent has checked the text of its photos.
    requests = conn.execute(
        "SELECT id, subject, kind, focus, items, created_at, minutes, pages FROM sheet_requests "
        f"WHERE {received('ready_at')} ORDER BY ready_at",
        window,
    ).fetchall()
    finishes = conn.execute(
        "SELECT f.client_id, f.sheet_id, d.role, f.score, f.total, f.to_review, f.finished_at, s.body->>'trace_id' "
        "FROM sheet_finishes f JOIN devices d ON d.id = f.device_id LEFT JOIN sheets s ON s.id = f.sheet_id "
        f"WHERE {received('f.finished_at')} ORDER BY f.finished_at",
        window,
    ).fetchall()
    instructions = conn.execute(
        f"SELECT id, text, rule, created_at FROM instructions WHERE {received('created_at')} ORDER BY created_at",
        window,
    ).fetchall()
    replies = conn.execute(
        "SELECT id, instruction_id, kind, text, rule, created_at FROM instruction_replies "
        f"WHERE {received('created_at')} ORDER BY id",
        window,
    ).fetchall()
    annotations = conn.execute(
        "SELECT id, sheet_id, item_id, ok, problem, comment, created_at FROM annotations "
        f"WHERE {received('created_at')} ORDER BY id",
        window,
    ).fetchall()
    helped = conn.execute(
        f"SELECT id, helped, helped_at FROM explanations WHERE {received('helped_at')} ORDER BY helped_at",
        window,
    ).fetchall()
    return {
        **window,
        "attempts": [
            {"id": r[0], "sheet_id": r[1], "item_id": r[2], "role": r[3], "mode": r[4], "response": r[5],
             "correct": r[6], "rating": r[7], "hints_used": r[8], "answered_at": r[9], "created_at": r[10],
             "trace_id": r[11]}
            for r in attempts
        ],
        "reports": [
            {"id": r[0], "sheet_id": r[1], "item_id": r[2], "role": r[3], "reason": r[4], "comment": r[5],
             "created_at": r[6], "trace_id": r[7]}
            for r in reports
        ],
        "finishes": [
            {"id": r[0], "sheet_id": r[1], "role": r[2], "score": r[3], "total": r[4], "to_review": r[5],
             "finished_at": r[6], "trace_id": r[7]}
            for r in finishes
        ],
        "requests": [
            {"id": r[0], "subject": r[1], "kind": r[2], "focus": r[3], "items": r[4], "created_at": r[5],
             "minutes": r[6], "pages": [page["text"] for page in r[7] or [] if page.get("text", "").strip()]}
            for r in requests
        ],
        "instructions": [{"id": r[0], "text": r[1], "rule": r[2], "created_at": r[3]} for r in instructions],
        "instruction_replies": [
            {"id": r[0], "instruction_id": r[1], "kind": r[2], "text": r[3], "rule": r[4], "created_at": r[5]}
            for r in replies
        ],
        "annotations": [
            {"id": r[0], "sheet_id": r[1], "item_id": r[2], "ok": r[3], "problem": r[4], "comment": r[5],
             "created_at": r[6]}
            for r in annotations
        ],
        "explanations": [{"id": r[0], "helped": r[1], "helped_at": r[2]} for r in helped],
    }


@app.post("/api/evening-reports", status_code=201)
def evening_report(
    report: EveningReport,
    agent: nip98.Agent = Depends(nip98.require_agent),
    conn: psycopg.Connection = Depends(get_conn),
) -> dict:
    """Kept for the parent view, and pushed at once to the parent devices. A second report for
    the same evening (a run started again) replaces the first one."""
    conn.execute(
        "INSERT INTO evening_reports (run_date, status, title, body, details) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (run_date) DO UPDATE SET status = EXCLUDED.status, title = EXCLUDED.title, "
        "body = EXCLUDED.body, details = EXCLUDED.details, received_at = now()",
        (report.run_date, report.status, report.title, report.body, Jsonb(report.details)),
    )
    sent = push.send(conn, {"title": report.title, "body": report.body, "url": "/",
                            "tag": f"evening-{report.run_date}"}, roles=("parent",))
    return {"push": sent}


def save_sheet(conn: psycopg.Connection, sheet: Sheet) -> None:
    """Insert or replace a sheet. Used by POST /api/batches, and by the seeding command."""
    conn.execute(
        "INSERT INTO sheets (id, student, subject, title, type, visible_from, due_by, body) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (id) DO UPDATE SET student = EXCLUDED.student, subject = EXCLUDED.subject, "
        "title = EXCLUDED.title, type = EXCLUDED.type, visible_from = EXCLUDED.visible_from, "
        "due_by = EXCLUDED.due_by, body = EXCLUDED.body, published_at = now()",
        (sheet.id, sheet.student, sheet.subject, sheet.title, sheet.type, sheet.visible_from, sheet.due_by,
         Jsonb(sheet.model_dump(mode="json"))),
    )


# The PWA. Declared last: every /api route above wins over the files.
app.frontend("/", directory="web/dist", check_dir=False)
