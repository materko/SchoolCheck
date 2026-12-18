"""
- This server gives the tablet app, the admin app and an MCP endpoint on one port.
- Claude uses /mcp with the header 'Authorization: Bearer MCP_TOKEN' to create tests and to review them.
- A paired tablet uses /api/device/... with its own tablet token.
- The admin uses /admin and /api/admin/...; the reverse proxy (Authelia) sets the header Remote-User.
- The server does not start when MCP_TOKEN is empty.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import images
import logging
import math
import os
import time
from collections import deque
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP, Image
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse

import events
import markup
import store

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
STATIC_DIR = Path(__file__).parent / "static"
MCP_TOKEN = os.environ.get("MCP_TOKEN", "").strip()
PORT = int(os.environ.get("PORT", "8080"))
ADMIN_HEADER = os.environ.get("ADMIN_USER_HEADER", "Remote-User")
ADMIN_USERS = {u.strip().lower() for u in os.environ.get("ADMIN_USERS", "").split(",") if u.strip()}
DEV_ADMIN_USER = os.environ.get("DEV_ADMIN_USER", "").strip()
MAX_PNG_BYTES = 3 * 1024 * 1024
EVENTS_PING = 25  # seconds between keep-alive lines of the tablet stream
MAX_BODY_BYTES = 40 * 1024 * 1024
STATIC_FILES = {"common.js": "text/javascript", "common.css": "text/css", "icon.svg": "image/svg+xml",
                "manifest.webmanifest": "application/manifest+json"}

# Version of the tablet app: a hash of its files. The tablet gets it in the hello event of its stream
# and reloads itself when it changes, because an app on the home screen has no reload in the browser.
APP_VERSION = hashlib.sha256(b"".join(
    (STATIC_DIR / n).read_bytes() for n in ("index.html", "common.js", "common.css"))).hexdigest()[:12]

log = logging.getLogger("schoolcheck")
_pair_failures: deque[float] = deque()

STATUS_SK = {"assigned": "čaká na vypracovanie", "submitted": "odovzdané, čaká na kontrolu",
             "returned": "vrátené na prepracovanie", "approved": "schválené"}
FIELD_SK = {"correct": "správne", "wrong": "nesprávne", "manual": "na kontrolu", "empty": "nevyplnené"}


def fmt_time(ts: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "-"


def summary_text(fields: dict) -> str:
    c = markup.counts(fields)
    return (f"správne {c['correct']}, nesprávne {c['wrong']}, "
            f"na kontrolu {c['manual']}, nevyplnené {c['empty']}")


# ---------------------------------------------------------------- MCP

mcp = FastMCP(
    name="schoolcheck",
    instructions=(
        "SchoolCheck: úlohy pre žiakov na tablete. list_students ukáže žiakov. "
        "create_test pošle úlohu žiakovi do tabletu. get_results vráti odpovede vrátane obrázkov "
        "písaných prstom. review_test úlohu schváli (approved) alebo vráti na prepracovanie (returned).\n\n"
        + markup.FORMAT_HELP
    ),
    host="0.0.0.0",
    port=PORT,
    stateless_http=True,
    json_response=True,
    max_request_body_size=MAX_BODY_BYTES,
)


def _student_or_error(student: str) -> dict:
    s = store.find_student(student)
    if not s:
        names = ", ".join(x["name"] for x in store.list_students()) or "(žiadni)"
        raise store.StoreError(f"žiak '{student}' neexistuje. Žiaci: {names}")
    return s


@mcp.tool()
def list_students() -> str:
    """Vypíše žiakov: ID, meno, počet tabletov, otvorené úlohy a úlohy na kontrolu."""
    rows = store.list_students()
    if not rows:
        return "Žiadni žiaci. Admin ich vytvorí v /admin."
    return "\n".join(f"#{s['id']} | {s['name']} | tablety {s['devices']} | otvorené {s['open_tests']} | "
                     f"na kontrolu {s['to_review']}" for s in rows)


@mcp.tool(description=(
    "Vytvorí novú úlohu pre žiaka. Úloha sa zobrazí v jeho tablete.\n"
    "student: meno alebo ID žiaka (pozri list_students).\n"
    "title: názov, napríklad 'Násobilka 3 a 4'.\n"
    "content: text úlohy vo formáte nižšie.\n"
    "images: voliteľne {meno: zdroj}; zdroj je SVG text, data URL, base64 alebo https URL. "
    "V texte sa na obrázok odkáž ![popis](meno) alebo [[popis | meno]].\n"
    "show_results: True = žiak po odovzdaní vidí, čo má správne; kľúč uvidí až po schválení.\n\n"
    + markup.FORMAT_HELP))
def create_test(student: str, title: str, content: str, images: dict[str, str] | None = None,
                show_results: bool = True) -> str:
    try:
        s = _student_or_error(student)
        t = store.create_test(s["id"], title, content, show_results, images)
    except store.StoreError as e:
        return f"Chyba: {e}. Úlohu som nevytvoril."
    _, key = markup.parse(t["content"])
    return f"Úloha {t['id']} '{t['title']}' pre žiaka {s['name']} je vytvorená. Počet políčok: {len(key)}."


@mcp.tool()
def upload_image(source: str) -> str:
    """Uloží obrázok a vráti odkaz img:<id> pre text úlohy. source: SVG text, data URL, base64 alebo https URL."""
    try:
        data, mime = images.load(source)
    except ValueError as e:
        return f"Chyba: {e}"
    return store.put_image(data, mime)


@mcp.tool()
def get_mistakes(student: str, only_open: bool = False) -> str:
    """Vráti štatistiku chýb žiaka zo všetkých úloh a pokusov (aj z prvých pokusov schválených úloh).

    Použi ju pred opakovacou úlohou: chybné slová daj žiakovi znova, v nových vetách.
    Riadok = slovo (alebo vybrané slovo, alebo riadok príkladu) | koľkokrát zle z koľkých | čo žiak napísal |
    či naposledy zle alebo už dobre | v ktorých úlohách.
    only_open: True = iba to, čo mal naposledy zle (ešte to nevie).
    Počítajú sa iba políčka s výsledkom (správne/nesprávne, aj podľa kontroly); nevyplnené a neskontrolované nie.
    """
    try:
        s = _student_or_error(student)
    except store.StoreError as e:
        return f"Chyba: {e}"
    rows = [r for r in store.mistakes(s["id"]) if not (only_open and r["last_ok"])]
    if not rows:
        return f"{s['name']}: žiadne chyby." if not only_open else f"{s['name']}: nič, čo by mal naposledy zle."
    out = [f"Chyby žiaka {s['name']} ({len(rows)} položiek, najprv to, čo mal naposledy zle):"]
    for r in rows:
        given = ", ".join(r["given"]) or "-"
        tests = ", ".join(f"#{t['id']}" for t in r["tests"])
        out.append(f"{r['item']} | zle {r['wrong']}× z {r['seen']} | napísal: {given} | "
                   f"{'teraz už dobre' if r['last_ok'] else 'naposledy zle'}, posledná chyba {fmt_time(r['last_wrong'])} | "
                   f"úlohy {tests} | {r['context']}")
    return "\n".join(out)


@mcp.tool()
def list_tests(student: str = "", status: str = "") -> str:
    """Vypíše úlohy, najnovšie zmenené prvé.

    student: meno alebo ID žiaka (prázdne = všetci).
    status: assigned | submitted | returned | approved (prázdne = všetky). submitted = čaká na kontrolu.
    """
    try:
        sid = _student_or_error(student)["id"] if student.strip() else None
    except store.StoreError as e:
        return f"Chyba: {e}"
    if status and status not in store.STATUSES:
        return f"Chyba: status musí byť jeden z {', '.join(store.STATUSES)}."
    rows = store.list_tests(sid, status or None)
    if not rows:
        return "Žiadne úlohy."
    out = []
    for t in rows:
        line = (f"#{t['id']} | {t['student_name']} | {t['title']} | {t['status']} ({STATUS_SK[t['status']]}) | "
                f"pokusy {t['attempts']} | zmenené {fmt_time(t['updated_at'])}")
        if t["attempts"]:
            a = store.latest_attempt(t["id"])
            line += f" | {summary_text(a['fields'])}"
        out.append(line)
    return "\n".join(out)


@mcp.tool()
def get_test(test_id: int) -> str:
    """Vráti text úlohy (obrázky sú ako img:<id>)."""
    t = store.get_test(test_id)
    if not t:
        return f"Úloha {test_id} neexistuje."
    return f"# {t['title']}\nŽiak: {t['student_name']} | stav: {t['status']}\n\n{t['content']}"


@mcp.tool()
def get_results(test_id: int, include_images: bool = True) -> list:
    """Vráti posledný pokus žiaka: každé políčko, odpoveď, kľúč, automatický stav a značku kontroly.

    Odpovede písané prstom sa vrátia ako obrázky (include_images=True).
    Stav políčka: correct, wrong, manual (skontroluj podľa obrázka alebo textu), empty.
    Po kontrole zavolaj review_test.
    """
    t = store.get_test(test_id)
    if not t:
        return [f"Úloha {test_id} neexistuje."]
    a = store.latest_attempt(test_id)
    if not a:
        return [f"Úloha {test_id} '{t['title']}' ešte nie je odovzdaná (stav {t['status']})."]
    _, key = markup.parse(t["content"])
    pngs = store.drawings(a["id"]) if include_images else {}
    marks = (a["review"] or {}).get("marks") or {}
    head = [f"Úloha {test_id} '{t['title']}', žiak {t['student_name']}, stav {t['status']} ({STATUS_SK[t['status']]})",
            f"Pokus {a['n']}, odovzdané {fmt_time(a['submitted_at'])}",
            f"Súhrn: {summary_text(a['fields'])}"]
    if a["review"]:
        rv = a["review"]
        head.append(f"Kontrola: {rv['decision']} ({rv['reviewer']}, {fmt_time(rv['created_at'])}): {rv['feedback'] or '-'}")
    head.append("")
    rows, out_images = [], []
    for fid, k in key.items():
        ans = a["answers"].get(fid) or {}
        if ans.get("mode") == "draw":
            given = "napísané prstom (obrázok)" if fid in a["drawings"] else "napísané prstom (bez obrázka)"
        elif ans.get("value"):
            given = f"'{ans['value']}' ({'tlačidlo' if ans['mode'] == 'choice' else 'klávesnica'})"
        else:
            given = "-"
        expected = " / ".join(k["answers"]) if k["answers"] else "(bez kľúča)"
        auto = a["grading"]["fields"].get(fid, "empty")
        if fid in a["grading"].get("locked", []):
            auto = "correct (dobre už v minulom pokuse, netreba kontrolovať)"
        row = f"{fid} | {k.get('line', '')} | kľúč: {expected} | odpoveď: {given} | auto: {auto}"
        if fid in marks:
            row += f" | značka: {marks[fid].get('status', '-')} {marks[fid].get('note', '')}".rstrip()
        rows.append(row)
        if fid in pngs:
            out_images.append(f"Obrázok {fid}: {k.get('line', '')} (kľúč: {expected})")
            out_images.append(Image(data=pngs[fid], format="png"))
    return ["\n".join(head + rows)] + out_images


@mcp.tool()
def review_test(test_id: int, decision: str, feedback: str = "",
                marks: dict[str, str] | None = None, notes: dict[str, str] | None = None) -> str:
    """Skontroluje posledný pokus úlohy.

    decision: approved = schválené (OK), returned = vrátené žiakovi na prepracovanie.
    feedback: správa pre žiaka po slovensky, krátko a povzbudivo.
    marks: voliteľne {políčko: correct|wrong}, napríklad {"p3": "correct", "p7": "wrong"}.
      Označ hlavne políčka so stavom manual. Značka prepíše automatický stav.
    notes: voliteľne {políčko: krátka rada pre žiaka}, napríklad {"p7": "Pozri sa na dĺžeň."}.
    """
    combined: dict[str, dict] = {}
    for fid, status in (marks or {}).items():
        combined.setdefault(fid, {})["status"] = status
    for fid, note in (notes or {}).items():
        combined.setdefault(fid, {})["note"] = note
    try:
        t = store.review(test_id, decision, feedback, combined, "AI")
    except store.StoreError as e:
        return f"Chyba: {e}"
    a = store.latest_attempt(test_id)
    return f"Úloha {test_id} je {STATUS_SK[t['status']]}. {summary_text(a['fields'])}."


@mcp.tool()
def delete_test(test_id: int) -> str:
    """Zmaže úlohu aj so všetkým, čo k nej patrí: pokusy, kresby, kontroly a obrázky, ktoré nepoužíva iná úloha. Toto sa nedá vrátiť späť."""
    return f"Úloha {test_id} je zmazaná." if store.delete_test(test_id) else f"Úloha {test_id} neexistuje."


# ---------------------------------------------------------------- helpers for HTTP

def json_error(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


async def read_json(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        raise store.StoreError("chybný JSON") from None
    if not isinstance(body, dict):
        raise store.StoreError("chybný JSON")
    return body


def admin_user(request: Request) -> str | None:
    if DEV_ADMIN_USER:
        return DEV_ADMIN_USER
    user = request.headers.get(ADMIN_HEADER, "").strip()
    if not user or (ADMIN_USERS and user.lower() not in ADMIN_USERS):
        return None
    return user


def device_of(request: Request) -> dict | None:
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    return store.device_by_token(auth[7:].strip())


def route(path: str, methods: list[str], who: str):
    """Register an HTTP route. who: public | device | admin. Map StoreError to HTTP 400."""
    def deco(fn):
        async def handler(request: Request) -> Response:
            if who == "admin":
                user = admin_user(request)
                if not user:
                    return json_error("prístup len pre admina (Authelia)", 403)
                request.state.user = user
            elif who == "device":
                dev = device_of(request)
                if not dev:
                    return json_error("tablet nie je spárovaný", 401)
                request.state.device = dev
            try:
                return await fn(request)
            except store.StoreError as e:
                return json_error(str(e), 400)
        mcp.custom_route(path, methods=methods)(handler)
        return fn
    return deco


def page(name: str) -> FileResponse:
    return FileResponse(STATIC_DIR / name, headers={
        "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY"})


def image_response(img: dict | None) -> Response:
    if not img:
        return Response(status_code=404)
    return Response(img["data"], media_type=img["mime"], headers={
        "Cache-Control": "private, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox"})


def png_response(png: bytes | None) -> Response:
    if png is None:
        return Response(status_code=404)
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=3600",
                                                          "X-Content-Type-Options": "nosniff"})


def decode_png(value) -> bytes | None:
    img = str(value or "")
    if "," in img:
        img = img.split(",", 1)[1]
    try:
        png = base64.b64decode(img, validate=True)
    except (binascii.Error, ValueError):
        return None
    if not png.startswith(b"\x89PNG") or len(png) > MAX_PNG_BYTES:
        return None
    return png


def clean_strokes(value) -> list | None:
    """Return the strokes rounded to 0.1, or None for bad or too large data."""
    if not isinstance(value, list) or len(value) > 400:
        return None
    out, total = [], 0
    for stroke in value:
        if not isinstance(stroke, list):
            return None
        total += len(stroke)
        if total > 40_000:
            return None
        pts = []
        for p in stroke:
            if (not isinstance(p, list) or len(p) != 2
                    or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in p)):
                return None
            pts.append([round(p[0], 1), round(p[1], 1)])
        out.append(pts)
    return out


def clean_answers(key: dict, raw: dict) -> tuple[dict, dict]:
    answers: dict[str, dict] = {}
    pngs: dict[str, bytes] = {}
    for fid, a in raw.items():
        if fid not in key or not isinstance(a, dict):
            continue
        kind, mode = key[fid]["kind"], a.get("mode")
        if mode == "draw":
            png = decode_png(a.get("image"))
            if png is None:
                continue
            entry: dict = {"mode": "draw"}
            strokes = clean_strokes(a.get("strokes"))
            if strokes:
                entry["strokes"] = strokes
            answers[fid], pngs[fid] = entry, png
        elif mode == "text":
            answers[fid] = {"mode": "text", "value": str(a.get("value") or "")[:2000 if kind == "draw" else 200]}
        elif mode == "choice" and kind != "draw":
            answers[fid] = {"mode": "choice", "value": str(a.get("value") or "")[:200]}
    return answers, pngs


# ---------------------------------------------------------------- pages

@mcp.custom_route("/", methods=["GET"])
async def index(request: Request) -> Response:
    return page("index.html")


@mcp.custom_route("/admin", methods=["GET"])
async def admin_page(request: Request) -> Response:
    if not admin_user(request):
        return Response("Prístup len pre admina cez Authelia.", status_code=403)
    return page("admin.html")


@mcp.custom_route("/static/{name}", methods=["GET"])
async def static_file(request: Request) -> Response:
    name = request.path_params["name"]
    if name not in STATIC_FILES:
        return Response(status_code=404)
    return FileResponse(STATIC_DIR / name, media_type=STATIC_FILES[name], headers={"Cache-Control": "no-cache"})


@mcp.custom_route("/manifest.webmanifest", methods=["GET"])
async def manifest(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(request: Request) -> Response:
    return JSONResponse({"ok": True})


# ---------------------------------------------------------------- tablet API

@route("/api/device/pair", ["POST"], "public")
async def device_pair(request: Request) -> Response:
    now = time.time()
    while _pair_failures and now - _pair_failures[0] > 600:
        _pair_failures.popleft()
    if len(_pair_failures) >= 10:
        return json_error("veľa chybných pokusov; skús to o 10 minút", 429)
    body = await read_json(request)
    result = store.pair(str(body.get("code") or ""), str(body.get("name") or ""))
    if not result:
        _pair_failures.append(now)
        return json_error("kód je nesprávny alebo už neplatí", 400)
    token, student = result
    return JSONResponse({"token": token, "student": {"id": student["id"], "name": student["name"]}})


@route("/api/device/me", ["GET"], "device")
async def device_me(request: Request) -> Response:
    d = request.state.device
    return JSONResponse({"student": {"id": d["student_id"], "name": d["student_name"]}, "device": d["name"]})


def _device_test(request: Request, test_id: int) -> dict:
    t = store.get_test(test_id)
    if not t or t["student_id"] != request.state.device["student_id"]:
        raise store.StoreError("úloha neexistuje")
    return t


@route("/api/device/tests", ["GET"], "device")
async def device_tests(request: Request) -> Response:
    items = []
    for t in store.list_tests(request.state.device["student_id"]):
        item = {k: t[k] for k in ("id", "title", "status", "created_at", "updated_at", "attempts")}
        if t["show_results"] and t["status"] in ("submitted", "approved") and t["attempts"]:
            item["summary"] = markup.counts(store.latest_attempt(t["id"])["fields"])
        items.append(item)
    return JSONResponse({"tests": items})


@route("/api/device/tests/{test_id:int}", ["GET"], "device")
async def device_test(request: Request) -> Response:
    t = _device_test(request, request.path_params["test_id"])
    lines, key = markup.parse(t["content"])
    status, show = t["status"], bool(t["show_results"])
    data = {"id": t["id"], "title": t["title"], "lines": lines, "status": status, "show_results": show,
            "attempt": None, "review": None, "fields": None, "key": None,
            "locked": store.locked_fields(t["id"]) if status == "returned" else []}
    a = store.latest_attempt(t["id"])
    if a:
        data["attempt"] = {"id": a["id"], "n": a["n"], "submitted_at": a["submitted_at"],
                           "answers": a["answers"], "drawings": a["drawings"]}
        rv = a["review"]
        if rv and status in ("returned", "approved"):
            data["review"] = {"decision": rv["decision"], "feedback": rv["feedback"], "created_at": rv["created_at"],
                              "notes": {f: m["note"] for f, m in rv["marks"].items() if m.get("note")}}
        if status == "returned" or (show and status in ("submitted", "approved")):
            data["fields"] = a["fields"]
        if show and status == "approved":
            data["key"] = {fid: k["answers"] for fid, k in key.items()}
    return JSONResponse(data)


def event_stream(request: Request, key: int | str, allowed=lambda: True) -> Response:
    """A stream of changes of tests (text/event-stream) for the hub key. allowed() is checked at every ping."""
    async def stream():
        q = events.hub.subscribe(key)
        try:
            yield events.sse({"kind": "hello", "version": APP_VERSION})
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=EVENTS_PING)
                except asyncio.TimeoutError:
                    # a ping keeps proxies from closing the stream
                    if await request.is_disconnected() or not allowed():
                        return
                    yield b": ping\n\n"
                    continue
                yield events.sse(ev)
        finally:
            events.hub.unsubscribe(key, q)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@route("/api/device/events", ["GET"], "device")
async def device_events(request: Request) -> Response:
    """A stream of changes for the tablet. The tablet then reloads only what changed."""
    # an unpaired tablet loses the stream
    return event_stream(request, request.state.device["student_id"], lambda: device_of(request))


@route("/api/admin/events", ["GET"], "admin")
async def admin_events(request: Request) -> Response:
    """A stream of changes of all tests for the admin page. The open task list then reloads."""
    return event_stream(request, events.ADMIN)


@route("/api/device/tests/{test_id:int}/submit", ["POST"], "device")
async def device_submit(request: Request) -> Response:
    t = _device_test(request, request.path_params["test_id"])
    body = await read_json(request)
    raw = body.get("answers") or {}
    if not isinstance(raw, dict):
        return json_error("chybné odpovede")
    _, key = markup.parse(t["content"])
    answers, pngs = clean_answers(key, raw)
    try:
        attempt_id = store.submit(t["id"], answers, pngs)
    except store.StoreError as e:
        return json_error(str(e), 409)
    return JSONResponse({"ok": True, "attempt_id": attempt_id})


@route("/api/device/attempts/{attempt_id:int}/img/{field_id}", ["GET"], "device")
async def device_drawing(request: Request) -> Response:
    a = store.get_attempt(request.path_params["attempt_id"])
    if not a:
        return Response(status_code=404)
    _device_test(request, a["test_id"])
    return png_response(store.get_drawing(a["id"], request.path_params["field_id"]))


@route("/api/device/images/{image_id}", ["GET"], "device")
async def device_image(request: Request) -> Response:
    return image_response(store.get_image(request.path_params["image_id"]))


# ---------------------------------------------------------------- admin API

@route("/api/admin/me", ["GET"], "admin")
async def admin_me(request: Request) -> Response:
    return JSONResponse({"user": request.state.user, "format_help": markup.FORMAT_HELP})


@route("/api/admin/settings", ["GET", "PUT"], "admin")
async def admin_settings(request: Request) -> Response:
    if request.method == "PUT":
        body = await read_json(request)
        store.set_setting("notify_url", events.check_url(str(body.get("notify_url") or "")))
    url, source = events.notify_url()
    return JSONResponse({"notify_url": url, "notify_source": source, "notify_token": bool(events.NOTIFY_TOKEN)})


@route("/api/admin/settings/test", ["POST"], "admin")
async def admin_settings_test(request: Request) -> Response:
    url, _ = events.notify_url()
    if not url:
        raise store.StoreError("adresa pre notifikácie nie je nastavená")
    err = await asyncio.to_thread(events.send_test, url)
    if err:
        raise store.StoreError("správa sa neodoslala: " + err)
    return JSONResponse({"ok": True})


@route("/api/admin/students", ["GET", "POST"], "admin")
async def admin_students(request: Request) -> Response:
    if request.method == "POST":
        body = await read_json(request)
        return JSONResponse(store.create_student(str(body.get("name") or "")))
    students = store.list_students(include_archived=True)
    for s in students:
        s["device_list"] = store.list_devices(s["id"])
    return JSONResponse({"students": students})


@route("/api/admin/students/{student_id:int}", ["PATCH", "DELETE"], "admin")
async def admin_student(request: Request) -> Response:
    sid = request.path_params["student_id"]
    if request.method == "DELETE":
        return JSONResponse({"ok": store.delete_student(sid)})
    body = await read_json(request)
    return JSONResponse(store.update_student(
        sid, name=body.get("name"), archived=body.get("archived") if "archived" in body else None))


@route("/api/admin/students/{student_id:int}/mistakes", ["GET"], "admin")
async def admin_mistakes(request: Request) -> Response:
    sid = request.path_params["student_id"]
    if not store.get_student(sid):
        return json_error("žiak neexistuje", 404)
    return JSONResponse({"mistakes": store.mistakes(sid)})


@route("/api/admin/students/{student_id:int}/pair", ["POST"], "admin")
async def admin_pair(request: Request) -> Response:
    return JSONResponse(store.create_pair_code(request.path_params["student_id"]))


@route("/api/admin/devices/{device_id:int}", ["DELETE"], "admin")
async def admin_device(request: Request) -> Response:
    return JSONResponse({"ok": store.delete_device(request.path_params["device_id"])})


@route("/api/admin/tests", ["GET", "POST"], "admin")
async def admin_tests(request: Request) -> Response:
    if request.method == "POST":
        body = await read_json(request)
        try:
            sid = int(body.get("student_id"))
        except (TypeError, ValueError):
            raise store.StoreError("vyber žiaka") from None
        t = store.create_test(sid, str(body.get("title") or ""), str(body.get("content") or ""),
                              bool(body.get("show_results", True)))
        return JSONResponse({"id": t["id"]})
    q = request.query_params
    sid = int(q["student"]) if q.get("student", "").isdigit() else None
    status = q.get("status") if q.get("status") in store.STATUSES else None
    items = store.list_tests(sid, status)
    for t in items:
        if t["attempts"]:
            t["summary"] = markup.counts(store.latest_attempt(t["id"])["fields"])
    return JSONResponse({"tests": items})


@route("/api/admin/tests/delete", ["POST"], "admin")
async def admin_tests_delete(request: Request) -> Response:
    body = await read_json(request)
    ids = body.get("ids")
    if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise store.StoreError("ids musí byť zoznam čísel úloh")
    return JSONResponse({"deleted": store.delete_tests(ids)})


@route("/api/admin/tests/{test_id:int}", ["GET", "DELETE"], "admin")
async def admin_test(request: Request) -> Response:
    tid = request.path_params["test_id"]
    if request.method == "DELETE":
        return JSONResponse({"ok": store.delete_test(tid)})
    t = store.get_test(tid)
    if not t:
        return json_error("úloha neexistuje", 404)
    lines, key = markup.parse(t["content"])
    t.update(lines=lines, key=key)
    return JSONResponse({"test": t, "attempts": store.attempts(tid)})


@route("/api/admin/tests/{test_id:int}/review", ["POST"], "admin")
async def admin_review(request: Request) -> Response:
    body = await read_json(request)
    marks = body.get("marks") or {}
    if not isinstance(marks, dict) or not all(isinstance(m, dict) for m in marks.values()):
        raise store.StoreError("chybné značky")
    t = store.review(request.path_params["test_id"], str(body.get("decision") or ""),
                     str(body.get("feedback") or ""), marks, request.state.user)
    return JSONResponse({"status": t["status"]})


@route("/api/admin/preview", ["POST"], "admin")
async def admin_preview(request: Request) -> Response:
    body = await read_json(request)
    content = str(body.get("content") or "")
    lines, key = markup.parse(content)
    missing = [r for r in markup.image_refs(content)
               if r.startswith("img:") and not store.image_exists(r)]
    return JSONResponse({"lines": lines, "fields": len(key), "missing_images": missing})


@route("/api/admin/images", ["POST"], "admin")
async def admin_upload(request: Request) -> Response:
    body = await read_json(request)
    try:
        data, mime = images.load(str(body.get("source") or ""))
    except ValueError as e:
        raise store.StoreError(str(e)) from None
    return JSONResponse({"ref": store.put_image(data, mime)})


@route("/api/admin/images/{image_id}", ["GET"], "admin")
async def admin_image(request: Request) -> Response:
    return image_response(store.get_image(request.path_params["image_id"]))


@route("/api/admin/attempts/{attempt_id:int}/img/{field_id}", ["GET"], "admin")
async def admin_drawing(request: Request) -> Response:
    return png_response(store.get_drawing(request.path_params["attempt_id"], request.path_params["field_id"]))


# ---------------------------------------------------------------- guards

class Guard:
    """ASGI middleware: /mcp needs 'Authorization: Bearer MCP_TOKEN'; a large body gets 413.

    An admin path must arrive unencoded. The proxy then sends it through Authelia for sure.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope["path"]
            if path.startswith(("/admin", "/api/admin")):
                raw = scope.get("raw_path") or path.encode()
                if not raw.startswith((b"/admin", b"/api/admin")) or b"%" in raw:
                    await Response("bad path", status_code=400)(scope, receive, send)
                    return
            headers = dict(scope.get("headers") or [])
            length = headers.get(b"content-length", b"0")
            if length.isdigit() and int(length) > MAX_BODY_BYTES:
                await Response("request too large", status_code=413)(scope, receive, send)
                return
            if scope["path"].startswith("/mcp"):
                auth = headers.get(b"authorization", b"").decode("latin-1")
                if not hmac.compare_digest(auth.encode(), f"Bearer {MCP_TOKEN}".encode()):
                    await Response("unauthorized", status_code=401)(scope, receive, send)
                    return
        await self.app(scope, receive, send)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    if not MCP_TOKEN:
        raise SystemExit("MCP_TOKEN chýba. Nastav MCP_TOKEN v súbore .env alebo v prostredí.")
    if DEV_ADMIN_USER:
        log.warning("DEV_ADMIN_USER je nastavený: /admin je otvorený bez Authelia. Iba pre vývoj!")
    store.init(DATA_DIR)
    store.listeners.append(events.on_change)
    _, source = events.notify_url()
    log.info({"admin": "Notifikácie o odovzdaní: adresa z admina (Nastavenia).",
              "env": "Notifikácie o odovzdaní: adresa z NOTIFY_URL."}.get(source, "Notifikácie o odovzdaní sú vypnuté."))
    app = mcp.streamable_http_app()
    # The tablet keeps a stream open; without a limit uvicorn waits for it at stop and Docker kills it.
    uvicorn.run(Guard(app), host="0.0.0.0", port=PORT, log_level="info", timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
