"""
- This script tests the full flow against a running server.
- It creates a test through MCP, sends answers through REST and reads the results through MCP.
- Set SKOLSKE_ULOHY_URL (default http://127.0.0.1:8080) and SKOLSKE_ULOHY_TOKEN.
- Run it against an empty development database, because it creates a test named 'Smoke test'.
"""
import asyncio
import base64
import json
import os
import struct
import urllib.request
import zlib

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

BASE = os.environ.get("SKOLSKE_ULOHY_URL", "http://127.0.0.1:8080").rstrip("/")
TOKEN = os.environ.get("SKOLSKE_ULOHY_TOKEN", "")
HEADERS = {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}

CONTENT = """# Násobilka
3 · 4 = [12]
20 : 5 = [4]

# Vybrané slová
b{i|*y}t, m{*i|y}lý
Pes [?] štekal.
[[Napíš vetu o psovi.]]"""


def tiny_png() -> bytes:
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * 2 for _ in range(2))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def http_json(path, body=None):
    req = urllib.request.Request(BASE + path, headers={"Content-Type": "application/json"},
                                 data=json.dumps(body).encode() if body is not None else None)
    return json.load(urllib.request.urlopen(req))


async def main():
    async with streamablehttp_client(BASE + "/mcp", headers=HEADERS) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = [t.name for t in (await s.list_tools()).tools]
            assert {"create_test", "get_results"} <= set(tools), tools
            msg = (await s.call_tool("create_test", {"title": "Smoke test", "content": CONTENT})).content[0].text
            print(msg)
            test_id = int(msg.split()[1])

            test = http_json(f"/api/tests/{test_id}")
            assert "answers" not in json.dumps(test["lines"]), "the answer key must not reach the tablet"

            img = "data:image/png;base64," + base64.b64encode(tiny_png()).decode()
            http_json(f"/api/tests/{test_id}/submit", {"answers": {
                "p1": {"mode": "text", "value": "12"},
                "p2": {"mode": "draw", "image": img},
                "p3": {"mode": "choice", "value": "y"},
                "p4": {"mode": "choice", "value": "y"},
                "p6": {"mode": "draw", "image": img},
            }})

            res = await s.call_tool("get_results", {"test_id": test_id})
            text = res.content[0].text
            print(text)
            assert "správne 2, nesprávne 1, na kontrolu 2, nevyplnené 1" in text
            assert sum(1 for c in res.content if c.type == "image") == 2
    print("OK")


if __name__ == "__main__":
    asyncio.run(main())
