"""
- This module keeps students, tablets, images, tests, attempts and reviews in SQLite.
- The MCP tools, the tablet API and the admin API use the functions of this module.
- A test has the status assigned, submitted, returned or approved.
- The database keeps only the SHA-256 hash of a tablet token.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Callable

import images
import markup

STATUSES = ("assigned", "submitted", "returned", "approved")
PAIR_SECONDS = 15 * 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE,
    archived INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_seen REAL
);
CREATE TABLE IF NOT EXISTS pair_codes (
    code TEXT PRIMARY KEY,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS images (
    id TEXT PRIMARY KEY,
    mime TEXT NOT NULL,
    data BLOB NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    show_results INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'assigned',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    test_id INTEGER NOT NULL REFERENCES tests(id) ON DELETE CASCADE,
    n INTEGER NOT NULL,
    submitted_at REAL NOT NULL,
    answers TEXT NOT NULL,
    grading TEXT NOT NULL,
    UNIQUE (test_id, n)
);
CREATE TABLE IF NOT EXISTS drawings (
    attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    field_id TEXT NOT NULL,
    png BLOB NOT NULL,
    PRIMARY KEY (attempt_id, field_id)
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    decision TEXT NOT NULL,
    feedback TEXT NOT NULL,
    marks TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS tests_student ON tests(student_id, status);
"""

_db_path: Path | None = None


class StoreError(ValueError):
    """The request breaks a rule of the data, and the message says which rule."""


def init(data_dir: Path) -> None:
    global _db_path
    data_dir.mkdir(parents=True, exist_ok=True)
    _db_path = data_dir / "schoolcheck.db"
    with closing(db()) as conn, conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(_db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # Deleted rows are overwritten with zeros, so a deleted test does not stay in the file.
    conn.execute("PRAGMA secure_delete = ON")
    return conn


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> float:
    return time.time()


# ---------------------------------------------------------------- settings

def get_setting(key: str) -> str | None:
    """None = the admin never saved the key (the caller then uses its default)."""
    with closing(db()) as conn:
        r = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return r["value"] if r else None


def set_setting(key: str, value: str) -> None:
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))


# ---------------------------------------------------------------- students

def list_students(include_archived: bool = False) -> list[dict]:
    with closing(db()) as conn:
        rows = conn.execute(
            """SELECT s.*,
                      (SELECT COUNT(*) FROM devices d WHERE d.student_id = s.id) AS devices,
                      (SELECT COUNT(*) FROM tests t WHERE t.student_id = s.id
                         AND t.status IN ('assigned', 'returned')) AS open_tests,
                      (SELECT COUNT(*) FROM tests t WHERE t.student_id = s.id
                         AND t.status = 'submitted') AS to_review
               FROM students s WHERE ? OR s.archived = 0 ORDER BY s.name""",
            (1 if include_archived else 0,)).fetchall()
    return [dict(r) for r in rows]


def get_student(student_id: int) -> dict | None:
    with closing(db()) as conn:
        r = conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()
    return dict(r) if r else None


def find_student(ref: str | int) -> dict | None:
    """Find a student by ID or by name (case-insensitive)."""
    with closing(db()) as conn:
        r = None
        if isinstance(ref, int) or str(ref).strip().isdigit():
            r = conn.execute("SELECT * FROM students WHERE id = ?", (int(ref),)).fetchone()
        if not r:
            r = conn.execute("SELECT * FROM students WHERE name = ?", (str(ref).strip(),)).fetchone()
    return dict(r) if r else None


def create_student(name: str) -> dict:
    name = (name or "").strip()
    if not name or len(name) > 60:
        raise StoreError("meno žiaka musí mať 1 až 60 znakov")
    try:
        with closing(db()) as conn, conn:
            cur = conn.execute("INSERT INTO students (name, created_at) VALUES (?, ?)", (name, _now()))
    except sqlite3.IntegrityError:
        raise StoreError(f"žiak '{name}' už existuje") from None
    return get_student(cur.lastrowid)


def update_student(student_id: int, name: str | None = None, archived: bool | None = None) -> dict:
    if not get_student(student_id):
        raise StoreError("žiak neexistuje")
    with closing(db()) as conn, conn:
        if name is not None:
            name = name.strip()
            if not name or len(name) > 60:
                raise StoreError("meno žiaka musí mať 1 až 60 znakov")
            try:
                conn.execute("UPDATE students SET name = ? WHERE id = ?", (name, student_id))
            except sqlite3.IntegrityError:
                raise StoreError(f"žiak '{name}' už existuje") from None
        if archived is not None:
            conn.execute("UPDATE students SET archived = ? WHERE id = ?", (1 if archived else 0, student_id))
    return get_student(student_id)


def delete_student(student_id: int) -> bool:
    """Delete the student with tablets, tests and the images no other test uses."""
    with closing(db()) as conn, conn:
        refs = [r for (c,) in conn.execute("SELECT content FROM tests WHERE student_id = ?", (student_id,))
                for r in markup.image_refs(c)]
        ok = conn.execute("DELETE FROM students WHERE id = ?", (student_id,)).rowcount > 0
        if ok:
            _purge_images(conn, refs)
        return ok


# ---------------------------------------------------------------- tablets

def create_pair_code(student_id: int) -> dict:
    if not get_student(student_id):
        raise StoreError("žiak neexistuje")
    now = _now()
    with closing(db()) as conn, conn:
        conn.execute("DELETE FROM pair_codes WHERE expires_at < ?", (now,))
        while True:
            code = f"{secrets.randbelow(10 ** 6):06d}"
            try:
                conn.execute("INSERT INTO pair_codes (code, student_id, expires_at) VALUES (?, ?, ?)",
                             (code, student_id, now + PAIR_SECONDS))
                break
            except sqlite3.IntegrityError:
                continue
    return {"code": code, "expires_at": now + PAIR_SECONDS}


def pair(code: str, device_name: str) -> tuple[str, dict] | None:
    """Exchange a pairing code for a tablet token. Return (token, student) or None."""
    code = (code or "").strip()
    now = _now()
    with closing(db()) as conn, conn:
        r = conn.execute("SELECT * FROM pair_codes WHERE code = ? AND expires_at >= ?", (code, now)).fetchone()
        if not r:
            return None
        conn.execute("DELETE FROM pair_codes WHERE code = ?", (code,))
        token = secrets.token_urlsafe(32)
        name = (device_name or "").strip()[:60] or "Tablet"
        conn.execute("INSERT INTO devices (student_id, name, token_hash, created_at, last_seen) VALUES (?, ?, ?, ?, ?)",
                     (r["student_id"], name, _hash(token), now, now))
    return token, get_student(r["student_id"])


def device_by_token(token: str) -> dict | None:
    if not token:
        return None
    now = _now()
    with closing(db()) as conn, conn:
        r = conn.execute(
            """SELECT d.*, s.name AS student_name, s.archived FROM devices d
               JOIN students s ON s.id = d.student_id WHERE d.token_hash = ?""", (_hash(token),)).fetchone()
        if not r or r["archived"]:
            return None
        if not r["last_seen"] or now - r["last_seen"] > 60:
            conn.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (now, r["id"]))
    return dict(r)


def list_devices(student_id: int) -> list[dict]:
    with closing(db()) as conn:
        rows = conn.execute("SELECT id, student_id, name, created_at, last_seen FROM devices "
                            "WHERE student_id = ? ORDER BY id", (student_id,)).fetchall()
    return [dict(r) for r in rows]


def delete_device(device_id: int) -> bool:
    with closing(db()) as conn, conn:
        return conn.execute("DELETE FROM devices WHERE id = ?", (device_id,)).rowcount > 0


# ---------------------------------------------------------------- images

def put_image(data: bytes, mime: str) -> str:
    """Store an image and return its reference img:<id>. The same bytes give the same ID."""
    image_id = hashlib.sha256(data).hexdigest()[:24]
    with closing(db()) as conn, conn:
        conn.execute("INSERT OR IGNORE INTO images (id, mime, data, created_at) VALUES (?, ?, ?, ?)",
                     (image_id, mime, data, _now()))
    return f"img:{image_id}"


def get_image(image_id: str) -> dict | None:
    with closing(db()) as conn:
        r = conn.execute("SELECT mime, data FROM images WHERE id = ?", (image_id,)).fetchone()
    return dict(r) if r else None


def image_exists(ref: str) -> bool:
    return ref.startswith("img:") and get_image(ref[4:]) is not None


def resolve_images(content: str, named: dict[str, str] | None = None) -> str:
    """Store the images of a task text and return the text with img:<id> references.

    named: {name: source} from the images parameter. A source is SVG, a data URL, base64 or a URL.
    """
    named = named or {}
    mapping: dict[str, str] = {}
    for ref in markup.image_refs(content):
        if ref.startswith("img:"):
            if not image_exists(ref):
                raise StoreError(f"obrázok {ref} neexistuje")
            continue
        if ref in named:
            source = named[ref]
        elif ref.lower().startswith(("http://", "https://")):
            source = ref
        else:
            raise StoreError(f"obrázok '{ref}' nie je v parametri images")
        try:
            data, mime = images.load(source)
        except ValueError as e:
            raise StoreError(f"obrázok '{ref}': {e}") from None
        mapping[ref] = put_image(data, mime)
    return markup.rewrite_refs(content, mapping) if mapping else content


# ---------------------------------------------------------------- tests

# ---------------------------------------------------------------- change listeners

# Called after a test changes: fn(kind, test). kind: created | submitted | reviewed | deleted.
# The server sends the change to the tablet and the notification from here.
listeners: list[Callable[[str, dict], None]] = []


def _emit(kind: str, test: dict | None) -> None:
    if not test:
        return
    for fn in listeners:
        try:
            fn(kind, test)
        except Exception:  # a broken listener must not break the change itself
            logging.getLogger("schoolcheck").exception("listener %s zlyhal", kind)


def create_test(student_id: int, title: str, content: str, show_results: bool = True,
                named_images: dict[str, str] | None = None) -> dict:
    if not get_student(student_id):
        raise StoreError("žiak neexistuje")
    if len(content or "") > 100_000:
        raise StoreError("text testu je dlhší ako 100 000 znakov")
    _, key = markup.parse(content)
    if not key:
        raise StoreError("text neobsahuje žiadne políčko ([..], {..} alebo [[..]])")
    content = resolve_images(content, named_images)
    now = _now()
    with closing(db()) as conn, conn:
        cur = conn.execute(
            "INSERT INTO tests (student_id, title, content, show_results, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'assigned', ?, ?)",
            (student_id, (title or "").strip()[:120] or "Úloha", content, 1 if show_results else 0, now, now))
    t = get_test(cur.lastrowid)
    _emit("created", t)
    return t


def get_test(test_id: int) -> dict | None:
    with closing(db()) as conn:
        r = conn.execute("SELECT t.*, s.name AS student_name FROM tests t "
                         "JOIN students s ON s.id = t.student_id WHERE t.id = ?", (test_id,)).fetchone()
    return dict(r) if r else None


def list_tests(student_id: int | None = None, status: str | None = None) -> list[dict]:
    sql = ("SELECT t.id, t.student_id, s.name AS student_name, t.title, t.status, t.show_results, "
           "t.created_at, t.updated_at, (SELECT COUNT(*) FROM attempts a WHERE a.test_id = t.id) AS attempts "
           "FROM tests t JOIN students s ON s.id = t.student_id WHERE 1 = 1")
    args: list = []
    if student_id is not None:
        sql += " AND t.student_id = ?"
        args.append(student_id)
    if status:
        sql += " AND t.status = ?"
        args.append(status)
    sql += " ORDER BY t.updated_at DESC"
    with closing(db()) as conn:
        return [dict(r) for r in conn.execute(sql, args).fetchall()]


def delete_tests(test_ids: list[int]) -> int:
    """Delete tests with their attempts, drawings, reviews and the images no other test uses.

    Return how many tests were deleted.
    """
    ids = sorted({int(i) for i in test_ids})
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    with closing(db()) as conn, conn:
        gone = [dict(r) for r in conn.execute(
            "SELECT t.*, s.name AS student_name FROM tests t JOIN students s ON s.id = t.student_id "
            f"WHERE t.id IN ({marks})", ids).fetchall()]
        conn.execute(f"DELETE FROM tests WHERE id IN ({marks})", ids)
        _purge_images(conn, [r for t in gone for r in markup.image_refs(t["content"])])
    for t in gone:
        _emit("deleted", t)
    return len(gone)


def delete_test(test_id: int) -> bool:
    return delete_tests([test_id]) == 1


def _purge_images(conn: sqlite3.Connection, refs: list[str]) -> None:
    """Delete the images of deleted tests that no test uses any more.

    Also delete unused images older than one day: an upload that never went into a test.
    A newer unused image can still be waiting for create_test.
    """
    for ref in {r for r in refs if r.startswith("img:")}:
        if not conn.execute("SELECT 1 FROM tests WHERE instr(content, ?) > 0 LIMIT 1", (ref,)).fetchone():
            conn.execute("DELETE FROM images WHERE id = ?", (ref[4:],))
    conn.execute("DELETE FROM images WHERE created_at < ? AND NOT EXISTS "
                 "(SELECT 1 FROM tests t WHERE instr(t.content, 'img:' || images.id) > 0)", (_now() - 86400,))


# ---------------------------------------------------------------- attempts and reviews

def submit(test_id: int, answers: dict, pngs: dict[str, bytes]) -> int:
    """Store an attempt and set the status submitted. Return the attempt ID."""
    t = get_test(test_id)
    if not t:
        raise StoreError("test neexistuje")
    _, key = markup.parse(t["content"])
    answers, pngs = dict(answers), dict(pngs)
    locked = locked_fields(test_id) if t["status"] == "returned" else []
    if locked:
        # What was right in the returned attempt stays: the old answer, the old picture, the status correct.
        prev = latest_attempt(test_id)
        old_pngs = drawings(prev["id"])
        for fid in locked:
            answers.pop(fid, None)
            pngs.pop(fid, None)
            if fid in prev["answers"]:
                answers[fid] = prev["answers"][fid]
            if fid in old_pngs:
                pngs[fid] = old_pngs[fid]
    grading = markup.grade(key, answers, locked)
    now = _now()
    with closing(db()) as conn, conn:
        n = conn.execute("UPDATE tests SET status = 'submitted', updated_at = ? "
                         "WHERE id = ? AND status IN ('assigned', 'returned')", (now, test_id)).rowcount
        if not n:
            raise StoreError("test už je odovzdaný")
        attempt_n = conn.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM attempts WHERE test_id = ?",
                                 (test_id,)).fetchone()[0]
        cur = conn.execute("INSERT INTO attempts (test_id, n, submitted_at, answers, grading) VALUES (?, ?, ?, ?, ?)",
                           (test_id, attempt_n, now, json.dumps(answers, ensure_ascii=False), json.dumps(grading)))
        attempt_id = cur.lastrowid
        conn.executemany("INSERT INTO drawings (attempt_id, field_id, png) VALUES (?, ?, ?)",
                         [(attempt_id, fid, png) for fid, png in pngs.items()])
    _emit("submitted", {**t, "status": "submitted", "attempt_n": attempt_n, "fields": grading["fields"]})
    return attempt_id


def locked_fields(test_id: int) -> list[str]:
    """Return the fields of a returned test that the review left correct. The pupil can not change them."""
    a = latest_attempt(test_id)
    if not a or not a["review"] or a["review"]["decision"] != "returned":
        return []
    return [fid for fid, s in a["fields"].items() if s == "correct"]


def _attempt(r: sqlite3.Row, conn: sqlite3.Connection) -> dict:
    a = dict(r)
    a["answers"] = json.loads(a["answers"])
    a["grading"] = json.loads(a["grading"])
    a["drawings"] = [d[0] for d in conn.execute("SELECT field_id FROM drawings WHERE attempt_id = ?", (a["id"],))]
    rv = conn.execute("SELECT * FROM reviews WHERE attempt_id = ? ORDER BY id DESC LIMIT 1", (a["id"],)).fetchone()
    a["review"] = None
    if rv:
        a["review"] = dict(rv)
        a["review"]["marks"] = json.loads(rv["marks"])
    a["fields"] = markup.effective(a["grading"]["fields"], a["review"]["marks"] if a["review"] else None)
    return a


def attempts(test_id: int) -> list[dict]:
    """Return all attempts of a test, the newest last, each with its latest review."""
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM attempts WHERE test_id = ? ORDER BY n", (test_id,)).fetchall()
        return [_attempt(r, conn) for r in rows]


def latest_attempt(test_id: int) -> dict | None:
    with closing(db()) as conn:
        r = conn.execute("SELECT * FROM attempts WHERE test_id = ? ORDER BY n DESC LIMIT 1", (test_id,)).fetchone()
        return _attempt(r, conn) if r else None


def get_attempt(attempt_id: int) -> dict | None:
    with closing(db()) as conn:
        r = conn.execute("SELECT * FROM attempts WHERE id = ?", (attempt_id,)).fetchone()
        return _attempt(r, conn) if r else None


def get_drawing(attempt_id: int, field_id: str) -> bytes | None:
    with closing(db()) as conn:
        r = conn.execute("SELECT png FROM drawings WHERE attempt_id = ? AND field_id = ?",
                         (attempt_id, field_id)).fetchone()
    return r[0] if r else None


def drawings(attempt_id: int) -> dict[str, bytes]:
    with closing(db()) as conn:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT field_id, png FROM drawings WHERE attempt_id = ?", (attempt_id,))}


def mistakes(student_id: int) -> list[dict]:
    """Return what the pupil got wrong, over all attempts of all tests (first attempts too), most wrong first.

    One row per item (a word, a chosen word or a line, see markup.field_items), case ignored:
      {"item", "wrong", "seen", "given": [wrong answers], "last_wrong", "last_ok": bool (the latest
       answer was right), "context": a line where it was wrong, "tests": [{"id", "title"}]}
    Only fields with a result count: correct or wrong, also by the review marks. Empty and unchecked fields
    do not count, nor locked fields (a copy of the right answer from the attempt before).
    """
    with closing(db()) as conn:
        tests = conn.execute("SELECT id, title, content FROM tests WHERE student_id = ? ORDER BY id",
                             (student_id,)).fetchall()
        rows: dict[str, dict] = {}
        for t in tests:
            lines, key = markup.parse(t["content"])
            for r in conn.execute("SELECT * FROM attempts WHERE test_id = ? ORDER BY n", (t["id"],)).fetchall():
                a = _attempt(r, conn)
                locked = set(a["grading"].get("locked") or [])
                items = markup.field_items(lines, key, a["answers"])
                for fid, status in a["fields"].items():
                    if fid in locked or status not in ("correct", "wrong") or fid not in items:
                        continue
                    it = items[fid]
                    row = rows.setdefault(it["item"].lower(), {
                        "item": it["item"], "wrong": 0, "seen": 0, "given": [], "last_wrong": None,
                        "last_at": 0.0, "last_ok": True, "context": "", "tests": []})
                    row["seen"] += 1
                    if a["submitted_at"] >= row["last_at"]:
                        row["last_at"], row["last_ok"], row["item"] = a["submitted_at"], status == "correct", it["item"]
                    if status == "wrong":
                        row["wrong"] += 1
                        if it["given"] and it["given"] not in row["given"]:
                            row["given"].append(it["given"])
                        row["last_wrong"] = max(row["last_wrong"] or 0, a["submitted_at"])
                        row["context"] = it["context"]
                        if not any(x["id"] == t["id"] for x in row["tests"]):
                            row["tests"].append({"id": t["id"], "title": t["title"]})
    out = [r for r in rows.values() if r["wrong"]]
    for r in out:
        del r["last_at"]
    out.sort(key=lambda r: (r["last_ok"], -r["wrong"], -(r["last_wrong"] or 0)))
    return out


def review(test_id: int, decision: str, feedback: str, marks: dict, reviewer: str) -> dict:
    """Review the latest attempt. decision: approved = OK, returned = rework."""
    if decision not in ("approved", "returned"):
        raise StoreError("decision musí byť approved alebo returned")
    t = get_test(test_id)
    if not t:
        raise StoreError("test neexistuje")
    a = latest_attempt(test_id)
    if not a or t["status"] == "assigned":
        raise StoreError("test ešte nie je odovzdaný")
    _, key = markup.parse(t["content"])
    clean: dict[str, dict] = {}
    for fid, m in (marks or {}).items():
        if fid not in key:
            raise StoreError(f"políčko {fid} v teste nie je")
        status = m.get("status") if m.get("status") in ("correct", "wrong") else None
        note = str(m.get("note") or "").strip()[:300]
        if status or note:
            clean[fid] = {k: v for k, v in (("status", status), ("note", note)) if v}
    now = _now()
    with closing(db()) as conn, conn:
        conn.execute("INSERT INTO reviews (attempt_id, decision, feedback, marks, reviewer, created_at) "
                     "VALUES (?, ?, ?, ?, ?, ?)",
                     (a["id"], decision, (feedback or "").strip()[:2000], json.dumps(clean, ensure_ascii=False),
                      reviewer[:60], now))
        conn.execute("UPDATE tests SET status = ?, updated_at = ? WHERE id = ?", (decision, now, test_id))
    t = get_test(test_id)
    _emit("reviewed", t)
    return t
