"""
- This module parses the task text into lines and answer fields.
- This module grades the answers of one attempt.
- This module finds and rewrites the image references in a task text.
- FORMAT_HELP describes the format, and it is the source of truth.
"""
from __future__ import annotations

import re

FORMAT_HELP = """\
Formát textu úlohy (jeden riadok = jeden riadok v aplikácii):

  # Nadpis                        -> nadpis
  Obyčajný text                   -> text
  3 · 4 = [12]                    -> políčko, správna odpoveď 12 (prst alebo klávesnica)
  [12|dvanásť]                    -> viac správnych odpovedí
  [?]                             -> políčko bez kľúča (kontroluje AI alebo rodič)
  b{i|*y}t                        -> tlačidlá i / y, hviezdička označuje správnu voľbu
  {i|y|í|*ý}                      -> viac volieb
  [[Napíš vetu.]]                 -> veľká plocha: písanie prstom alebo klávesnicou
  [[Zakrúžkuj trojuholníky. | obr1]] -> kreslenie prstom na obrázok obr1
  ![Tri jablká](obr1)             -> obrázok
  ![Tri jablká](obr1 =120)        -> obrázok s výškou 120 px
  prázdny riadok                  -> medzera

Obrázok je meno z parametra images, img:<id> z upload_image alebo https URL.
Hodnota v images je SVG text, data URL, base64 alebo https URL.
Políčka môžu byť kdekoľvek v riadku a v jednom riadku ich môže byť viac.
Odpoveď z veľkej plochy a odpoveď písanú prstom server neopraví sám (stav manual).
"""

# Order matters: an image and [[...]] must match before [...].
_TOKEN = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\((?P<src>[^)\s]+)(?:\s*=(?P<height>\d{1,4}))?\)"
    r"|\[\[(?P<draw>.*?)\]\]"
    r"|\[(?P<blank>[^\[\]]*)\]"
    r"|\{(?P<choice>[^{}]*)\}"
)
_REF = re.compile(r"^[\w.:/\-?=&%~+#]+$")


def _norm(value: str) -> str:
    value = (value or "").strip().lower().replace(",", ".")
    return re.sub(r"\s+", " ", value)


def _split_draw(inner: str) -> tuple[str, str | None]:
    """Return (label, background reference) of a [[...]] token."""
    if "|" in inner:
        label, ref = inner.rsplit("|", 1)
        ref = ref.strip()
        if ref and _REF.match(ref):
            return label.strip(), ref
    return inner.strip(), None


def parse(content: str) -> tuple[list[dict], dict]:
    """Return (lines, key).

    lines: [{"kind": "heading"|"line"|"empty", "segments": [...]}]
      segment: {"t": "text", "text": str}
             | {"t": "image", "src": str, "alt": str, "height": int | None}
             | {"t": "blank", "id": str, "choices": [str] | None, "size": int}
             | {"t": "draw", "id": str, "label": str, "bg": str | None}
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
            pos = m.end()
            if m.group("src") is not None:
                height = int(m.group("height")) if m.group("height") else None
                segments.append({"t": "image", "src": m.group("src"), "alt": m.group("alt").strip(),
                                 "height": height})
                preview_parts.append("[obrázok]")
                continue
            counter += 1
            fid = f"p{counter}"
            if m.group("draw") is not None:
                label, bg = _split_draw(m.group("draw"))
                segments.append({"t": "draw", "id": fid, "label": label, "bg": bg})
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
        if pos < len(line):
            segments.append({"t": "text", "text": line[pos:]})
            preview_parts.append(line[pos:])

        preview = "".join(preview_parts).strip()
        for seg in segments:
            if seg["t"] in ("blank", "draw"):
                key[seg["id"]]["line"] = preview
        lines.append({"kind": kind, "segments": segments})

    return lines, key


def image_refs(content: str) -> list[str]:
    """Return the image references of the text in order, without duplicates."""
    refs: list[str] = []
    for m in _TOKEN.finditer(content or ""):
        ref = m.group("src")
        if m.group("draw") is not None:
            ref = _split_draw(m.group("draw"))[1]
        if ref and ref not in refs:
            refs.append(ref)
    return refs


def rewrite_refs(content: str, mapping: dict[str, str]) -> str:
    """Replace the image references of the text with mapping[ref]."""
    def sub(m: re.Match) -> str:
        if m.group("src") is not None and m.group("src") in mapping:
            height = f" ={m.group('height')}" if m.group("height") else ""
            return f"![{m.group('alt')}]({mapping[m.group('src')]}{height})"
        if m.group("draw") is not None:
            label, ref = _split_draw(m.group("draw"))
            if ref in mapping:
                return f"[[{label} | {mapping[ref]}]]"
        return m.group(0)
    return _TOKEN.sub(sub, content or "")


def grade(key: dict, answers: dict, locked: list | None = None) -> dict:
    """Return {"fields": {id: status}, "correct": n, "auto": n, "manual": n, "empty": n, "locked": [id]}.

    status: "correct" | "wrong" | "manual" | "empty"
    answers: {id: {"mode": "choice"|"text"|"draw", "value": str}}
    locked: fields found correct in the previous, returned attempt; they stay correct.
    """
    locked = [fid for fid in (locked or []) if fid in key]
    fields: dict[str, str] = {}
    for fid, k in key.items():
        a = answers.get(fid) or {}
        mode = a.get("mode")
        value = a.get("value") or ""
        if fid in locked:
            fields[fid] = "correct"
        elif not mode or (mode != "draw" and not value.strip()):
            fields[fid] = "empty"
        elif mode == "draw" or k["manual"]:
            fields[fid] = "manual"
        else:
            ok = _norm(value) in {_norm(x) for x in k["answers"]}
            fields[fid] = "correct" if ok else "wrong"
    return {
        "fields": fields,
        "correct": sum(1 for s in fields.values() if s == "correct"),
        "auto": sum(1 for k in key.values() if not k["manual"]),
        "manual": sum(1 for s in fields.values() if s == "manual"),
        "empty": sum(1 for s in fields.values() if s == "empty"),
        "locked": locked,
    }


def effective(fields: dict, marks: dict | None) -> dict:
    """Return the field statuses after the review marks.

    marks: {id: {"status": "correct"|"wrong", "note": str}}
    """
    out = dict(fields)
    for fid, m in (marks or {}).items():
        if fid in out and m.get("status") in ("correct", "wrong"):
            out[fid] = m["status"]
    return out


def counts(fields: dict) -> dict:
    """Return the number of fields for each status."""
    out = {"correct": 0, "wrong": 0, "manual": 0, "empty": 0}
    for s in fields.values():
        out[s] = out.get(s, 0) + 1
    out["total"] = len(fields)
    return out
