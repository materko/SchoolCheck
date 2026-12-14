"""
- This module parses the task text into lines and answer fields.
- This module grades the answers of one submission.
- The format is described in FORMAT_HELP.
"""
from __future__ import annotations

import re

FORMAT_HELP = """\
Formát textu úlohy (jeden riadok = jeden riadok v aplikácii):

  # Nadpis              -> nadpis
  3 · 4 = [12]          -> políčko, správna odpoveď 12 (dieťa píše prstom alebo na klávesnici)
  [12|dvanásť]          -> viac správnych odpovedí
  [?]                   -> políčko bez kľúča, rodič kontroluje sám
  b{i|*y}t              -> tlačidlá i / y, hviezdička označuje správnu voľbu
  {i|y|í|*ý}            -> viac volieb
  [[Napíš vetu.]]       -> veľká plocha na písanie prstom (vždy kontroluje rodič)
  prázdny riadok        -> medzera

Políčka [..] aj {..} môžu byť kdekoľvek v riadku a v jednom riadku ich môže byť viac.
Odpovede nakreslené prstom kontroluje rodič podľa obrázka.
"""

# [[...]] must match before [...]
_TOKEN = re.compile(r"\[\[(?P<draw>.*?)\]\]|\[(?P<blank>[^\[\]]*)\]|\{(?P<choice>[^{}]*)\}")


def _norm(value: str) -> str:
    value = (value or "").strip().lower().replace(",", ".")
    return re.sub(r"\s+", " ", value)


def parse(content: str) -> tuple[list[dict], dict]:
    """Return (lines, key).

    lines: [{"kind": "heading"|"line"|"empty", "segments": [...]}]
      segment: {"t": "text", "text": str}
             | {"t": "blank", "id": str, "choices": [str] | None, "size": int}
             | {"t": "draw", "id": str, "label": str}
    key: {field_id: {"answers": [str], "manual": bool, "kind": "blank"|"choice"|"draw", "line": str}}
    """
    lines: list[dict] = []
    key: dict[str, dict] = {}
    counter = 0

    for raw in (content or "").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if not line.strip():
            lines.append({"kind": "empty", "segments": []})
            continue
        kind = "line"
        if line.lstrip().startswith("#"):
            kind = "heading"
            line = line.lstrip().lstrip("#").strip()

        segments: list[dict] = []
        preview_parts: list[str] = []
        pos = 0
        for m in _TOKEN.finditer(line):
            if m.start() > pos:
                text = line[pos:m.start()]
                segments.append({"t": "text", "text": text})
                preview_parts.append(text)
            counter += 1
            fid = f"p{counter}"
            if m.group("draw") is not None:
                label = m.group("draw").strip()
                segments.append({"t": "draw", "id": fid, "label": label})
                key[fid] = {"answers": [], "manual": True, "kind": "draw"}
                preview_parts.append(f"[[{label}]]")
            elif m.group("blank") is not None:
                inner = m.group("blank").strip()
                answers = [a.strip() for a in inner.split("|") if a.strip()]
                manual = not answers or answers == ["?"]
                if manual:
                    answers = []
                size = max([len(a) for a in answers] + [2])
                segments.append({"t": "blank", "id": fid, "choices": None, "size": size})
                key[fid] = {"answers": answers, "manual": manual, "kind": "blank"}
                preview_parts.append("___")
            else:
                options = [o.strip() for o in m.group("choice").split("|") if o.strip()]
                correct = [o[1:].strip() for o in options if o.startswith("*")]
                choices = [o.lstrip("*").strip() for o in options]
                size = max([len(c) for c in choices] + [1])
                segments.append({"t": "blank", "id": fid, "choices": choices, "size": size})
                key[fid] = {"answers": correct, "manual": not correct, "kind": "choice"}
                preview_parts.append("_")
            pos = m.end()
        if pos < len(line):
            segments.append({"t": "text", "text": line[pos:]})
            preview_parts.append(line[pos:])

        preview = "".join(preview_parts).strip()
        for seg in segments:
            if seg["t"] != "text":
                key[seg["id"]]["line"] = preview
        lines.append({"kind": kind, "segments": segments})

    return lines, key


def grade(key: dict, answers: dict) -> dict:
    """Return {"fields": {id: status}, "correct": n, "auto": n, "manual": n, "empty": n}.

    status: "correct" | "wrong" | "manual" | "empty"
    answers: {id: {"mode": "choice"|"text"|"draw", "value": str}}
    """
    fields: dict[str, str] = {}
    for fid, k in key.items():
        a = answers.get(fid) or {}
        mode = a.get("mode")
        value = a.get("value") or ""
        if not mode or (mode != "draw" and not value.strip()):
            fields[fid] = "empty"
        elif mode == "draw" or k["manual"]:
            fields[fid] = "manual"
        else:
            ok = _norm(value) in {_norm(x) for x in k["answers"]}
            fields[fid] = "correct" if ok else "wrong"
    auto = sum(1 for k in key.values() if not k["manual"])
    return {
        "fields": fields,
        "correct": sum(1 for s in fields.values() if s == "correct"),
        "auto": auto,
        "manual": sum(1 for s in fields.values() if s == "manual"),
        "empty": sum(1 for s in fields.values() if s == "empty"),
    }
