"""
- Hub sends a change of a test to the open tablets of the student and to the open admin pages (Server-Sent Events).
- notify_submitted() sends a push message to the phone when a student hands in a test (for example ntfy).
- The admin page Nastavenia saves the address in the database; it wins over NOTIFY_URL from the environment.
- store.listeners calls on_change() after every change; it can run in the event loop or in a thread.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import urllib.parse
import urllib.request

import markup
import store

log = logging.getLogger("schoolcheck")

# NOTIFY_URL: for example https://ntfy.sh/<secret-topic>. Empty = no push message.
# It is only the default: the address saved in the admin (setting notify_url) wins, even an empty one.
NOTIFY_URL = os.environ.get("NOTIFY_URL", "").strip()
# NOTIFY_TOKEN: optional access token for your own ntfy server (header Authorization: Bearer).
NOTIFY_TOKEN = os.environ.get("NOTIFY_TOKEN", "").strip()
# PUBLIC_URL: for example https://schoolcheck.example.com; the message then opens the test in the admin.
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")


class Hub:
    """Keeps one queue for every open stream, grouped by key: a student id for tablets, ADMIN for the admin."""

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.subs: dict[int | str, set[asyncio.Queue]] = {}

    def subscribe(self, key: int | str) -> asyncio.Queue:
        self.loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self.subs.setdefault(key, set()).add(q)
        return q

    def unsubscribe(self, key: int | str, q: asyncio.Queue) -> None:
        s = self.subs.get(key)
        if s:
            s.discard(q)
            if not s:
                del self.subs[key]

    def publish(self, key: int | str, event: dict) -> None:
        loop = self.loop
        if not loop or key not in self.subs:
            return

        def deliver() -> None:
            for q in list(self.subs.get(key, ())):
                try:
                    q.put_nowait(event)
                except asyncio.QueueFull:  # a stuck stream loses events; the page reloads on reconnect
                    pass
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            deliver()
        else:
            loop.call_soon_threadsafe(deliver)


hub = Hub()
# key of the admin streams; they get the changes of all students
ADMIN = "admin"


def sse(event: dict) -> bytes:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode()


def notify_url() -> tuple[str, str]:
    """(address, source): source is admin, env or empty string when nothing is set."""
    saved = store.get_setting("notify_url")
    if saved is not None:
        return saved, "admin" if saved else ""
    return NOTIFY_URL, "env" if NOTIFY_URL else ""


def check_url(url: str) -> str:
    url = url.strip()
    if url and (not urllib.parse.urlsplit(url).netloc or not url.startswith(("https://", "http://"))):
        raise store.StoreError("adresa musí začínať https:// (napríklad https://ntfy.sh/moja-tema)")
    return url


def _post(url: str, body: str, title: str, click: str) -> str | None:
    """Send one message. Return None, or the error text."""
    params = {"title": title, "tags": "pencil"}
    if click:
        params["click"] = click
    full = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(full, data=body.encode(), method="POST",
                                 headers={"Content-Type": "text/plain; charset=utf-8"})
    if NOTIFY_TOKEN:
        req.add_header("Authorization", f"Bearer {NOTIFY_TOKEN}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read(1024)
    except Exception as e:
        log.warning("notifikácia sa neodoslala: %s", e)
        return str(e)
    return None


def send_test(url: str) -> str | None:
    click = f"{PUBLIC_URL}/admin#/settings" if PUBLIC_URL else ""
    return _post(url, "Skúšobná správa. Takto príde správa, keď žiak odovzdá úlohu.", "SchoolCheck: test", click)


def notify_submitted(test: dict) -> None:
    url, _ = notify_url()
    if not url:
        return
    c = markup.counts(test.get("fields") or {})
    n = test.get("attempt_n") or 1
    body = (f"{test['student_name']}: {test['title']}" + (f" (pokus {n})" if n > 1 else "") + "\n"
            f"správne {c['correct']}, nesprávne {c['wrong']}, na kontrolu {c['manual']}, nevyplnené {c['empty']}")
    click = f"{PUBLIC_URL}/admin#/t/{test['id']}" if PUBLIC_URL else ""
    # never block the request of the tablet
    threading.Thread(target=_post, args=(url, body, "SchoolCheck: odovzdaná úloha", click),
                     daemon=True).start()


def on_change(kind: str, test: dict) -> None:
    event = {"kind": kind, "id": test["id"], "status": test.get("status")}
    hub.publish(test["student_id"], event)
    hub.publish(ADMIN, {**event, "student_id": test["student_id"]})
    if kind == "submitted":
        notify_submitted(test)
