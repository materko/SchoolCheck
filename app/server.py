"""
- This server gives the tablet web app and an MCP endpoint on one port.
- Claude uses the MCP endpoint (/mcp) to create tests and to read the answers.
- The tablet uses the REST endpoints (/api/...) to show tests and to send answers.
- SQLite in DATA_DIR keeps tests, answers and drawings.
- APP_TOKEN protects /mcp and the parent view.
- The server does not start when APP_TOKEN is empty.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import uvicorn
from mcp.server.fastmcp import FastMCP, Image
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

import markup

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
STATIC_DIR = Path(__file__).parent / "static"
APP_TOKEN = os.environ.get("APP_TOKEN", "").strip()
PORT = int(os.environ.get("PORT", "8080"))
MAX_IMAGE_BYTES = 3 * 1024 * 1024

DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "ulohy.db"


# ---------------------------------------------------------------- database

def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with closing(db()) as conn, conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                show_results INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS submissions (
                test_id INTEGER PRIMARY KEY REFERENCES tests(id) ON DELETE CASCADE,
                created_at REAL NOT NULL,
                answers TEXT NOT NULL,
                grading TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS drawings (
                test_id INTEGER NOT NULL REFERENCES submissions(test_id) ON DELETE CASCADE,
                field_id TEXT NOT NULL,
                png BLOB NOT NULL,
                PRIMARY KEY (test_id, field_id)
            );
            """
        )


def get_test_row(conn: sqlite3.Connection, test_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM tests WHERE id = ?", (test_id,)).fetchone()


def get_submission(conn: sqlite3.Connection, test_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM submissions WHERE test_id = ?", (test_id,)).fetchone()
    if not row:
        return None
    return {
        "created_at": row["created_at"],
        "answers": json.loads(row["answers"]),
        "grading": json.loads(row["grading"]),
    }


def fmt_time(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def summary_text(g: dict) -> str:
    wrong = sum(1 for s in g["fields"].values() if s == "wrong")
    return (f"správne {g['correct']}, nesprávne {wrong}, "
            f"na kontrolu {g['manual']}, nevyplnené {g['empty']}")


# ---------------------------------------------------------------- MCP

mcp = FastMCP(
    name="skolske-ulohy",
    instructions=(
        "Server pre školské úlohy na tablete. create_test pošle úlohu do tabletu. "
        "get_results vráti odpovede dieťaťa vrátane obrázkov odpovedí písaných prstom.\n\n"
        + markup.FORMAT_HELP
    ),
    host="0.0.0.0",
    port=PORT,
    stateless_http=True,
    json_response=True,
)


CREATE_TEST_DESCRIPTION = (
    "Vytvorí nový test. Test sa hneď zobrazí v tablete.\n"
    "title: názov testu, napríklad 'Násobilka 3 a 4'.\n"
    "content: text úlohy vo formáte nižšie.\n"
    "show_results: True = dieťa po odovzdaní vidí, čo má správne.\n\n"
    + markup.FORMAT_HELP
)


@mcp.tool(description=CREATE_TEST_DESCRIPTION)
def create_test(title: str, content: str, show_results: bool = True) -> str:
    lines, key = markup.parse(content)
    if not key:
        return "Chyba: text neobsahuje žiadne políčko ([..], {..} alebo [[..]]). Test som nevytvoril."
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO tests (title, content, show_results, created_at) VALUES (?, ?, ?, ?)",
            (title.strip() or "Test", content, 1 if show_results else 0, time.time()),
        )
        test_id = cur.lastrowid
    return f"Test {test_id} '{title}' je vytvorený. Počet políčok: {len(key)}."


@mcp.tool()
def list_tests() -> str:
    """Vypíše všetky testy, stav (čaká / odovzdané) a skóre."""
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM tests ORDER BY id DESC").fetchall()
        if not rows:
            return "Žiadne testy."
        out = []
        for r in rows:
            sub = get_submission(conn, r["id"])
            state = (f"odovzdané {fmt_time(sub['created_at'])}: {summary_text(sub['grading'])}"
                     if sub else "čaká na vypracovanie")
            out.append(f"#{r['id']} | {r['title']} | vytvorené {fmt_time(r['created_at'])} | {state}")
    return "\n".join(out)


@mcp.tool()
def get_test(test_id: int) -> str:
    """Vráti pôvodný text testu."""
    with closing(db()) as conn:
        r = get_test_row(conn, test_id)
    if not r:
        return f"Test {test_id} neexistuje."
    return f"# {r['title']}\n\n{r['content']}"


@mcp.tool()
def get_results(test_id: int, include_images: bool = True) -> list:
    """Vráti odpovede dieťaťa k testu: každé políčko, odpoveď, kľúč a stav.

    Odpovede písané prstom sa vrátia ako obrázky (include_images=True).
    Stav: correct = správne, wrong = nesprávne, manual = skontroluj podľa obrázka, empty = nevyplnené.
    """
    with closing(db()) as conn:
        r = get_test_row(conn, test_id)
        if not r:
            return [f"Test {test_id} neexistuje."]
        sub = get_submission(conn, test_id)
        if not sub:
            return [f"Test {test_id} '{r['title']}' ešte nie je odovzdaný."]
        drawings = {
            d["field_id"]: d["png"]
            for d in conn.execute("SELECT field_id, png FROM drawings WHERE test_id = ?", (test_id,))
        }
    _, key = markup.parse(r["content"])
    g = sub["grading"]
    head = [f"Test {test_id} '{r['title']}', odovzdané {fmt_time(sub['created_at'])}",
            f"Súhrn: {summary_text(g)}", ""]
    rows = []
    images: list = []
    for fid, k in key.items():
        a = sub["answers"].get(fid) or {}
        status = g["fields"].get(fid, "empty")
        if a.get("mode") == "draw":
            given = "napísané prstom (obrázok)" if fid in drawings else "napísané prstom (bez obrázka)"
        elif a.get("value"):
            given = f"'{a['value']}' ({'tlačidlo' if a.get('mode') == 'choice' else 'klávesnica'})"
        else:
            given = "-"
        expected = " / ".join(k["answers"]) if k["answers"] else "(bez kľúča)"
        rows.append(f"{fid} | {k.get('line', '')} | kľúč: {expected} | odpoveď: {given} | {status}")
        if include_images and fid in drawings:
            images.append(f"Obrázok {fid}: {k.get('line', '')} (kľúč: {expected})")
            images.append(Image(data=drawings[fid], format="png"))
    return ["\n".join(head + rows)] + images


@mcp.tool()
def delete_test(test_id: int) -> str:
    """Zmaže test aj s odpoveďami. Toto sa nedá vrátiť späť."""
    with closing(db()) as conn, conn:
        n = conn.execute("DELETE FROM tests WHERE id = ?", (test_id,)).rowcount
    return f"Test {test_id} je zmazaný." if n else f"Test {test_id} neexistuje."


@mcp.tool()
def reopen_test(test_id: int) -> str:
    """Zmaže odovzdané odpovede. Dieťa potom môže test vypracovať znova."""
    with closing(db()) as conn, conn:
        n = conn.execute("DELETE FROM submissions WHERE test_id = ?", (test_id,)).rowcount
    return f"Test {test_id} je znova otvorený." if n else f"Test {test_id} nemá odovzdané odpovede."


# ---------------------------------------------------------------- REST for the tablet

def is_parent(request: Request) -> bool:
    if "rodic" not in request.query_params:
        return False
    return not APP_TOKEN or request.query_params.get("t") == APP_TOKEN


@mcp.custom_route("/", methods=["GET"])
async def index(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@mcp.custom_route("/manifest.webmanifest", methods=["GET"])
async def manifest(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@mcp.custom_route("/icon.svg", methods=["GET"])
async def icon(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "icon.svg", media_type="image/svg+xml")


@mcp.custom_route("/api/tests", methods=["GET"])
async def api_list(request: Request) -> Response:
    parent = is_parent(request)
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM tests ORDER BY id DESC").fetchall()
        items = []
        for r in rows:
            sub = get_submission(conn, r["id"])
            item = {"id": r["id"], "title": r["title"], "created_at": r["created_at"],
                    "submitted": bool(sub)}
            if sub and (r["show_results"] or parent):
                g = sub["grading"]
                item["summary"] = {"correct": g["correct"], "manual": g["manual"],
                                   "wrong": sum(1 for s in g["fields"].values() if s == "wrong"),
                                   "empty": g["empty"]}
            items.append(item)
    return JSONResponse({"tests": items, "parent": parent})


@mcp.custom_route("/api/tests/{test_id:int}", methods=["GET"])
async def api_get(request: Request) -> Response:
    test_id = request.path_params["test_id"]
    parent = is_parent(request)
    with closing(db()) as conn:
        r = get_test_row(conn, test_id)
        if not r:
            return JSONResponse({"error": "not found"}, status_code=404)
        sub = get_submission(conn, test_id)
        drawn = [d["field_id"] for d in conn.execute(
            "SELECT field_id FROM drawings WHERE test_id = ?", (test_id,))]
    lines, key = markup.parse(r["content"])
    data = {"id": r["id"], "title": r["title"], "lines": lines, "parent": parent,
            "show_results": bool(r["show_results"]), "submission": None}
    if sub:
        reveal = bool(r["show_results"]) or parent
        data["submission"] = {
            "created_at": sub["created_at"],
            "answers": sub["answers"],
            "drawings": drawn,
            "fields": sub["grading"]["fields"] if reveal else None,
            "key": {fid: k["answers"] for fid, k in key.items()} if reveal else None,
        }
    return JSONResponse(data)


@mcp.custom_route("/api/tests/{test_id:int}/submit", methods=["POST"])
async def api_submit(request: Request) -> Response:
    test_id = request.path_params["test_id"]
    try:
        body = await request.json()
        raw_answers = body.get("answers") or {}
        assert isinstance(raw_answers, dict)
    except Exception:
        return JSONResponse({"error": "bad request"}, status_code=400)

    with closing(db()) as conn, conn:
        r = get_test_row(conn, test_id)
        if not r:
            return JSONResponse({"error": "not found"}, status_code=404)
        if get_submission(conn, test_id):
            return JSONResponse({"error": "already submitted"}, status_code=409)
        _, key = markup.parse(r["content"])

        answers: dict[str, dict] = {}
        pngs: dict[str, bytes] = {}
        for fid, a in raw_answers.items():
            if fid not in key or not isinstance(a, dict):
                continue
            mode = a.get("mode")
            if mode == "draw":
                img = str(a.get("image") or "")
                if "," in img:
                    img = img.split(",", 1)[1]
                try:
                    png = base64.b64decode(img, validate=True)
                except (binascii.Error, ValueError):
                    continue
                if not png.startswith(b"\x89PNG") or len(png) > MAX_IMAGE_BYTES:
                    continue
                pngs[fid] = png
                answers[fid] = {"mode": "draw"}
            elif mode in ("text", "choice"):
                answers[fid] = {"mode": mode, "value": str(a.get("value") or "")[:200]}

        grading = markup.grade(key, answers)
        conn.execute(
            "INSERT INTO submissions (test_id, created_at, answers, grading) VALUES (?, ?, ?, ?)",
            (test_id, time.time(), json.dumps(answers, ensure_ascii=False), json.dumps(grading)),
        )
        conn.executemany(
            "INSERT INTO drawings (test_id, field_id, png) VALUES (?, ?, ?)",
            [(test_id, fid, png) for fid, png in pngs.items()],
        )
    return JSONResponse({"ok": True})


@mcp.custom_route("/api/tests/{test_id:int}/img/{field_id}", methods=["GET"])
async def api_image(request: Request) -> Response:
    test_id = request.path_params["test_id"]
    field_id = request.path_params["field_id"]
    with closing(db()) as conn:
        row = conn.execute("SELECT png FROM drawings WHERE test_id = ? AND field_id = ?",
                           (test_id, field_id)).fetchone()
    if not row:
        return Response(status_code=404)
    return Response(row["png"], media_type="image/png")


# ---------------------------------------------------------------- token check for /mcp

class McpTokenGuard:
    """ASGI middleware: /mcp needs 'Authorization: Bearer APP_TOKEN' or '?token=APP_TOKEN'."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if APP_TOKEN and scope["type"] == "http" and scope["path"].startswith("/mcp"):
            headers = dict(scope.get("headers") or [])
            auth = headers.get(b"authorization", b"").decode()
            query = scope.get("query_string", b"").decode()
            ok = auth == f"Bearer {APP_TOKEN}" or f"token={APP_TOKEN}" in query.split("&")
            if not ok:
                await Response("unauthorized", status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def main() -> None:
    if not APP_TOKEN:
        raise SystemExit("APP_TOKEN chýba. Nastav APP_TOKEN v súbore .env alebo v prostredí.")
    init_db()
    app = mcp.streamable_http_app()
    uvicorn.run(McpTokenGuard(app), host="0.0.0.0", port=PORT, log_level="info")


if __name__ == "__main__":
    main()
