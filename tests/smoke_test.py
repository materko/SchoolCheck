"""
- This script tests the full flow against a running server with an empty database.
- The admin creates a student and a pairing code, and a tablet pairs with the code.
- Claude creates a test through MCP, the tablet submits, Claude returns it, the tablet submits again, Claude approves.
- The script also checks the tokens: /mcp, /api/admin and /api/device refuse a request without them.
- Set SCHOOLCHECK_URL (default http://127.0.0.1:8080) and SCHOOLCHECK_MCP_TOKEN.
- Run the server without DEV_ADMIN_USER; the script sends the header Remote-User itself.
"""
import asyncio
import base64
import json
import os
import struct
import urllib.error
import urllib.request
import zlib

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

BASE = os.environ.get("SCHOOLCHECK_URL", "http://127.0.0.1:8080").rstrip("/")
TOKEN = os.environ.get("SCHOOLCHECK_MCP_TOKEN", "")
ADMIN = {"Remote-User": "tester"}

SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="150"><rect x="10" y="10" width="80" height="80" fill="#4a8"/><circle cx="200" cy="75" r="50" fill="#e74"/></svg>'

CONTENT = """# Násobilka
3 · 4 = [12]
20 : 5 = [4]

# Vybrané slová
b{i|*y}t, m{*i|y}lý
Pes [?] štekal.
![Tvary](tvary =100)
[[Zakrúžkuj kruh. | tvary]]
[[Napíš vetu o psovi.]]"""


def tiny_png() -> bytes:
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * 2 for _ in range(2))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def http(method, path, body=None, headers=None):
    req = urllib.request.Request(BASE + path, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req) as r:
            data = r.read()
            return r.status, (json.loads(data) if r.headers.get_content_type() == "application/json" else data)
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def ok(method, path, body=None, headers=None):
    status, data = http(method, path, body, headers)
    assert status == 200, (method, path, status, data)
    return data


def pair_tablet(student_name):
    s = ok("POST", "/api/admin/students", {"name": student_name}, ADMIN)
    code = ok("POST", f"/api/admin/students/{s['id']}/pair", {}, ADMIN)["code"]
    r = ok("POST", "/api/device/pair", {"code": code, "name": "Test tablet"})
    assert r["student"]["name"] == student_name
    assert http("POST", "/api/device/pair", {"code": code})[0] == 400, "a code works only once"
    return {"Authorization": "Bearer " + r["token"]}


async def main():
    # tokens
    assert http("POST", "/mcp", {})[0] == 401, "/mcp without token"
    assert http("GET", "/api/admin/students")[0] == 403, "/api/admin without Remote-User"
    assert http("GET", "/api/device/tests")[0] == 401, "/api/device without tablet token"
    assert http("GET", "/admin")[0] == 403, "/admin without Remote-User"
    assert http("GET", "/api/%61dmin/students", headers=ADMIN)[0] == 400, "encoded admin path"

    tab = pair_tablet("Žiak A")
    other = pair_tablet("Žiak B")
    img = "data:image/png;base64," + base64.b64encode(tiny_png()).decode()

    async with streamablehttp_client(BASE + "/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name for t in (await s.list_tools()).tools}
            assert {"list_students", "create_test", "get_results", "review_test", "upload_image", "get_mistakes"} <= tools, tools
            call = lambda name, args: s.call_tool(name, args)

            text = (await call("list_students", {})).content[0].text
            assert "Žiak A" in text and "Žiak B" in text, text
            bad = (await call("create_test", {"student": "Žiak A", "title": "x", "content": "![](chyba)\n[1]"})).content[0].text
            assert bad.startswith("Chyba"), bad
            msg = (await call("create_test", {"student": "Žiak A", "title": "Smoke test", "content": CONTENT,
                                              "images": {"tvary": SVG}})).content[0].text
            print(msg)
            test_id = int(msg.split()[1])

            # the tablet of student A sees the test without the key; student B does not see it
            test = ok("GET", f"/api/device/tests/{test_id}", headers=tab)
            assert test["key"] is None and "12" not in json.dumps(test["lines"]), "the key must not reach the tablet"
            assert http("GET", f"/api/device/tests/{test_id}", headers=other)[0] == 400, "other student"
            pic = next(sg for ln in test["lines"] for sg in ln["segments"] if sg["t"] == "image")
            assert pic["src"].startswith("img:") and pic["height"] == 100, pic
            st, svg = http("GET", "/api/device/images/" + pic["src"][4:], headers=tab)
            assert st == 200 and svg.startswith(b"<svg"), st

            # attempt 1
            ok("POST", f"/api/device/tests/{test_id}/submit", {"answers": {
                "p1": {"mode": "text", "value": "12"},
                "p2": {"mode": "draw", "image": img, "strokes": [[[1, 2], [3, 4]]]},
                "p3": {"mode": "choice", "value": "y"},
                "p4": {"mode": "choice", "value": "y"},
                "p6": {"mode": "draw", "image": img, "strokes": [[[5, 5]]]},
                "p7": {"mode": "text", "value": "Pes behá po dvore."},
            }}, tab)
            assert http("POST", f"/api/device/tests/{test_id}/submit", {"answers": {}}, tab)[0] == 409

            res = await call("get_results", {"test_id": test_id})
            text = res.content[0].text
            print(text)
            assert "správne 2, nesprávne 1, na kontrolu 3, nevyplnené 1" in text, text
            assert sum(1 for c in res.content if c.type == "image") == 2

            out = (await call("review_test", {"test_id": test_id, "decision": "returned",
                                               "feedback": "Oprav mi lý.", "marks": {"p2": "correct", "p6": "correct"},
                                               "notes": {"p4": "Mi-lý: po m píšeme i."}})).content[0].text
            assert "vrátené" in out, out
            test = ok("GET", f"/api/device/tests/{test_id}", headers=tab)
            assert test["status"] == "returned" and test["fields"]["p4"] == "wrong" and test["key"] is None
            assert test["review"]["notes"] == {"p4": "Mi-lý: po m píšeme i."}, test["review"]
            assert test["attempt"]["answers"]["p2"]["strokes"] == [[[1, 2], [3, 4]]]
            # what was right stays green and locked: the tablet can not change it
            assert test["locked"] == ["p1", "p2", "p3", "p6"], test["locked"]

            # attempt 2
            ok("POST", f"/api/device/tests/{test_id}/submit", {"answers": {
                "p1": {"mode": "text", "value": "12"}, "p2": {"mode": "text", "value": "4"},
                "p3": {"mode": "choice", "value": "y"}, "p4": {"mode": "choice", "value": "i"},
                "p5": {"mode": "text", "value": "hlasno"}, "p6": {"mode": "draw", "image": img},
                "p7": {"mode": "text", "value": "Pes behá."},
            }}, tab)
            res = await call("get_results", {"test_id": test_id})
            assert "netreba kontrolovať" in res.content[0].text, res.content[0].text
            assert sum(1 for c in res.content if c.type == "image") == 2, "p2 keeps the picture of attempt 1"
            a2 = ok("GET", f"/api/admin/tests/{test_id}", headers=ADMIN)["attempts"][-1]
            assert a2["answers"]["p2"]["mode"] == "draw" and a2["grading"]["fields"]["p2"] == "correct", a2
            assert a2["grading"]["locked"] == ["p1", "p2", "p3", "p6"], a2["grading"]
            out = (await call("review_test", {"test_id": test_id, "decision": "approved", "feedback": "Výborne!",
                                               "marks": {"p5": "correct", "p6": "correct", "p7": "correct"}})).content[0].text
            assert "správne 7" in out, out
            test = ok("GET", f"/api/device/tests/{test_id}", headers=tab)
            assert test["status"] == "approved" and test["key"]["p1"] == ["12"], test["status"]

            listing = (await call("list_tests", {"student": "Žiak A"})).content[0].text
            assert "approved" in listing and "pokusy 2" in listing, listing

            # mistake statistics: m{*i|y}lý was wrong in attempt 1 and right in attempt 2; locked fields do not count
            mistakes = (await call("get_mistakes", {"student": "Žiak A"})).content[0].text
            assert "milý | zle 1× z 2 | napísal: mylý | teraz už dobre" in mistakes, mistakes
            assert not any(line.startswith("byt") for line in mistakes.splitlines()), mistakes
            only_open = (await call("get_mistakes", {"student": "Žiak A", "only_open": True})).content[0].text
            assert "nič, čo by mal naposledy zle" in only_open, only_open
            sid = next(s["id"] for s in ok("GET", "/api/admin/students", headers=ADMIN)["students"] if s["name"] == "Žiak A")
            rows = ok("GET", f"/api/admin/students/{sid}/mistakes", headers=ADMIN)["mistakes"]
            assert [(r["item"], r["wrong"], r["seen"], r["last_ok"]) for r in rows] == [("milý", 1, 2, True)], rows

    detail = ok("GET", f"/api/admin/tests/{test_id}", headers=ADMIN)
    assert len(detail["attempts"]) == 2 and detail["attempts"][0]["review"]["decision"] == "returned"
    review = ok("POST", f"/api/admin/tests/{test_id}/review",
                {"decision": "returned", "feedback": "Ešte raz p7.", "marks": {"p7": {"status": "wrong", "note": "Celá veta."}}},
                {**ADMIN})
    assert review["status"] == "returned"
    assert ok("GET", f"/api/admin/tests/{test_id}", headers=ADMIN)["attempts"][-1]["review"]["reviewer"] == "tester"

    # delete: the test goes away with its attempts and its image
    image = "/api/admin/images/" + pic["src"][4:]
    assert http("GET", image, headers=ADMIN)[0] == 200
    assert http("POST", "/api/admin/tests/delete", {"ids": "all"}, ADMIN)[0] == 400, "ids must be a list"
    assert http("POST", "/api/admin/tests/delete", {"ids": [test_id]})[0] == 403, "delete without Remote-User"
    assert ok("POST", "/api/admin/tests/delete", {"ids": [test_id, 999999]}, ADMIN)["deleted"] == 1
    assert http("GET", f"/api/admin/tests/{test_id}", headers=ADMIN)[0] == 404
    assert http("GET", image, headers=ADMIN)[0] == 404, "the image of a deleted test must go away"
    assert http("GET", f"/api/device/tests/{test_id}", headers=tab)[0] != 200
    assert ok("POST", "/api/admin/tests/delete", {"ids": []}, ADMIN)["deleted"] == 0
    print("OK")


if __name__ == "__main__":
    asyncio.run(main())
