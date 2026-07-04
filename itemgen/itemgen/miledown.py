"""MileDown MCAT deck ingestion (SPEC §5) — the content spine.

Reads the .apkg directly (unzip → `collection.anki2` SQLite + `media` map), parses
cloze notes into (statement-with-blank, deleted-term) KnowledgeElements, groups by
the `MileDown::Subject::Topic` tag hierarchy into Concepts, seeds S1 distractors
from sibling deleted-terms, and inventories images (read for knowledge later via
vision §17 — never re-emitted). Self-contained (no pylib dependency).

Outputs to reference/miledown/ (gitignored): knowledge_elements.jsonl,
concepts.json, distractor_seeds.json, media_inventory.json, MILEDOWN_REPORT.md.
"""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import zipfile
from collections import defaultdict
from pathlib import Path

from . import config

APKG = Path(
    os.environ.get("ITEMGEN_MILEDOWN_APKG")
    or (Path.home() / "Downloads" / "MileDown's MCAT Anki Deck.apkg")
)

_CLOZE = re.compile(r"\{\{c(\d+)::(.*?)\}\}", re.S)
_IMG = re.compile(r'<img[^>]+src="([^"]+)"', re.I)
_TAG = re.compile(r"<[^>]+>")


def _strip(t: str) -> str:
    t = _TAG.sub(" ", t or "")
    t = html.unescape(t).replace("\xa0", " ")
    return re.sub(r"\s+", " ", t).strip()


def _parse_clozes(text: str) -> list[dict]:
    """One KnowledgeElement per cloze ordinal: that ord blanked, others revealed."""
    markers = [(int(m.group(1)), m.group(2)) for m in _CLOZE.finditer(text)]
    if not markers:
        return []
    kes = []
    for target in sorted({o for o, _ in markers}):
        def repl(m: re.Match) -> str:
            o, content = int(m.group(1)), m.group(2)
            ans = content.split("::")[0]
            hint = content.split("::")[1] if "::" in content else None
            return f"[{hint}]" if (o == target and hint) else ("____" if o == target else ans)

        statement = _strip(_CLOZE.sub(repl, text))
        terms = [c.split("::")[0] for o, c in markers if o == target]
        terms = [_strip(t) for t in terms if _strip(t)]
        if statement and terms:
            kes.append({"statement": statement, "key_term": terms[0], "all_terms": terms})
    return kes


def _open_db() -> sqlite3.Connection:
    raw = config.DATA / "miledown_raw"
    raw.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(str(APKG)) as z:
        z.extract("collection.anki2", str(raw))
        (raw / "media.json").write_bytes(z.read("media"))
    con = sqlite3.connect(str(raw / "collection.anki2"))
    con.row_factory = sqlite3.Row
    return con


def ingest() -> dict:
    con = _open_db()
    try:
        media_map = json.loads((config.DATA / "miledown_raw" / "media.json").read_text())
        n_media = len(media_map)

        concepts: dict[str, dict] = {}
        kes_all = []
        distractor_seeds: dict[str, list] = defaultdict(list)
        integration = 0

        for row in con.execute("select tags, flds from notes"):
            tags = [t for t in row["tags"].strip().split() if t.startswith("MileDown::")]
            if not tags:
                continue
            if len(tags) >= 2:
                integration += 1
            flds = row["flds"].split("\x1f")
            text, extra = flds[0], (flds[1] if len(flds) > 1 else "")
            n_imgs = len(_IMG.findall(text)) + len(_IMG.findall(extra))
            kes = _parse_clozes(text)

            for tag in tags:
                seg = tag.split("::")
                subject = seg[1] if len(seg) > 1 else "Unknown"
                c = concepts.setdefault(tag, {
                    "concept": tag, "subject": subject,
                    "topic": seg[2] if len(seg) > 2 else (seg[1] if len(seg) > 1 else ""),
                    "n_notes": 0, "n_knowledge_elements": 0, "n_images": 0, "sample_terms": [],
                })
                c["n_notes"] += 1
                c["n_images"] += n_imgs
                c["n_knowledge_elements"] += len(kes)
                for ke in kes:
                    ke2 = {**ke, "concept": tag, "subject": subject}
                    kes_all.append(ke2)
                    distractor_seeds[tag].append(ke["key_term"])
                    if len(c["sample_terms"]) < 8:
                        c["sample_terms"].append(ke["key_term"])

        # sibling distractor seeds: distinct terms per concept
        seeds = {k: sorted(set(v)) for k, v in distractor_seeds.items()}

        out = config.ROOT / "reference" / "miledown"
        out.mkdir(parents=True, exist_ok=True)
        with (out / "knowledge_elements.jsonl").open("w") as f:
            for ke in kes_all:
                f.write(json.dumps(ke, ensure_ascii=False) + "\n")
        (out / "concepts.json").write_text(json.dumps(sorted(concepts.values(), key=lambda c: c["concept"]), ensure_ascii=False, indent=2))
        (out / "distractor_seeds.json").write_text(json.dumps(seeds, ensure_ascii=False, indent=2))
        (out / "media_inventory.json").write_text(json.dumps(
            {"n_media": n_media, "by_ext": _ext_counts(media_map)}, ensure_ascii=False, indent=2))

        by_subject = defaultdict(lambda: [0, 0])
        for c in concepts.values():
            by_subject[c["subject"]][0] += 1
            by_subject[c["subject"]][1] += c["n_knowledge_elements"]
        rep = {
            "notes": con.execute("select count(*) from notes").fetchone()[0],
            "concepts (leaf tags)": len(concepts),
            "knowledge_elements": len(kes_all),
            "distractor_seed_concepts": len(seeds),
            "integration_notes (>=2 tags)": integration,
            "media_files": n_media,
            "by_subject (concepts, KEs)": {k: v for k, v in sorted(by_subject.items())},
        }
        (out / "MILEDOWN_REPORT.md").write_text(
            "# MileDown ingestion report\n\n" + "\n".join(f"- {k}: {v}" for k, v in rep.items())
        )
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return rep
    finally:
        con.close()


def _ext_counts(media_map: dict) -> dict:
    from collections import Counter
    c = Counter((fn.rsplit(".", 1)[-1].lower() if "." in fn else "?") for fn in media_map.values())
    return dict(c)


PROMPT_IMG_KNOWLEDGE = """\
This is an image from an MCAT study flashcard. Return STRICT JSON describing the \
teachable CONCEPT/DATA/RELATIONSHIPS it depicts (not a verbatim layout transcription). \
{"concept_described": "...", "knowledge_statement": "one factual sentence a tutor \
would teach from this", "key_terms": ["..."]}"""


def vision_sample(n: int = 15) -> dict:
    """De-risk + cost-estimate reading the deck's images for knowledge (vision).
    Reads n images end-to-end; extrapolates cost to the full deck."""
    import urllib.parse

    from . import llm

    con = _open_db()
    media_map = json.loads((config.DATA / "miledown_raw" / "media.json").read_text())
    rev = {v: k for k, v in media_map.items()}  # filename -> numbered entry
    pairs, seen = [], set()
    for row in con.execute("select tags, flds from notes"):
        tags = [t for t in row["tags"].split() if t.startswith("MileDown::")]
        if not tags:
            continue
        for fld in row["flds"].split("\x1f"):
            for fn in _IMG.findall(fld):
                fn2 = urllib.parse.unquote(fn)
                if fn2 in rev and fn2 not in seen:
                    seen.add(fn2)
                    pairs.append((fn2, tags[0]))
    con.close()

    raw = config.DATA / "miledown_raw"
    out = config.ROOT / "reference" / "miledown"
    kes = []
    with zipfile.ZipFile(str(APKG)) as z:
        for fn, concept in pairs[:n]:
            ext = fn.rsplit(".", 1)[-1].lower() if "." in fn else "png"
            tmp = raw / f"_img.{ext}"
            tmp.write_bytes(z.read(rev[fn]))
            try:
                r = llm.openai_vision_json(PROMPT_IMG_KNOWLEDGE, tmp)
                kes.append({"image": fn, "concept": concept, **r})
            except Exception as e:  # noqa: BLE001
                kes.append({"image": fn, "concept": concept, "_error": str(e)[:120]})
    (out / "image_knowledge_sample.json").write_text(json.dumps(kes, ensure_ascii=False, indent=2))
    ok = sum(1 for k in kes if not k.get("_error"))
    rep = {"images_referenced_in_deck": len(pairs), "sampled": len(kes), "ok": ok,
           "note": f"full-deck vision pass ~= {len(pairs)} images"}
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    if kes:
        print("sample:", json.dumps(kes[0], ensure_ascii=False)[:320])
    return rep


if __name__ == "__main__":
    import sys

    if sys.argv[1:2] == ["vision"]:
        vision_sample()
    else:
        ingest()
