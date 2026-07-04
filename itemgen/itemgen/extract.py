"""Vision extraction of one exemplar PDF page into structured JSON.

Each page is either a question (with a number + stem + options), a passage
(prose + figures, self-declaring its question range), an answer (restated
question + correct answer + per-option explanations + difficulty label +
AAMC Content & Skills codes), or simulation chrome to ignore.
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import config, llm

EXTRACT_PROMPT = """\
You are transcribing ONE page from an MCAT practice-test PDF (a simulation styled \
like the AAMC interface). Return STRICT JSON only. Transcribe everything VERBATIM, \
including chemistry/math/units/symbols exactly (e.g. 11-cis-retinal, H2O, Rf, \
Vmax). Do NOT invent, summarize, or answer anything.

IGNORE simulation chrome (it is NOT content): "Incorrect"/"Correct" banners, \
"Your Answer", "Correct Answer" grids, "Time Spent", flag/highlight/strike icons.

Return exactly this JSON object (use null for fields not present on the page):
{
  "page_type": "question" | "passage" | "answer" | "mixed" | "annotation" | "blank",
  "question_number": integer or null,          // from a "Question N" heading
  "stem": string or null,                        // the actual asked question, verbatim
  "options": [{"label":"A","text":"..."}] or null,
  "correct_answer": "A"|"B"|"C"|"D" or null,     // from "The correct answer is X"
  "solution": string or null,                    // overall solution text, verbatim
  "option_explanations": {"A":"...","B":"...","C":"...","D":"..."} or null,
  "difficulty": string or null,                  // from "Difficulty Level:" e.g. Easy/Medium/Difficult
  "content_skills": [string, ...] or null,       // codes under "Content & Skills", e.g. ["SIRS1","CC7C","FC7","PSY"]
  "passage_title": string or null,               // e.g. "Passage 1 (Questions 1-5)"
  "passage_questions_range": [start, end] or null,
  "passage_text": string or null,                // full passage prose, verbatim
  "figures": [{"caption":"...","description":"precise: axes+values / reaction scheme / structure SMILES-like / table cells"}] or null,
  "raw_text": string                             // ALL visible text on the page, verbatim
}
If the page shows multiple panels, capture the primary content in the fields and \
put everything visible in raw_text.
"""

EXTRACT_MULTI_PROMPT = """\
You are transcribing ONE page from an MCAT practice-test answer key (styled like \
the AAMC interface). This page contains ONE OR TWO answered questions stacked \
top-to-bottom. Return STRICT JSON only. Transcribe everything VERBATIM (chemistry/\
math/units/symbols exactly). Do NOT invent, summarize, or answer anything.

IGNORE simulation chrome: "Incorrect"/"Correct" banners, "Your Answer", "Time \
Spent", flag/highlight icons.

Each answered question is a block containing: a restated question stem, its \
options A-D, a line "Solution: The correct answer is X", per-option explanations \
(A/B/C/D), a "Difficulty Level:" label, and "Content & Skills:" codes. A shared \
passage may appear at the top and applies to BOTH questions on the page.

Return exactly:
{
  "passage_title": string or null,
  "passage_questions_range": [start, end] or null,
  "passage_text": string or null,               // full shared passage prose, verbatim
  "figures": [{"caption":"...","description":"..."}] or null,
  "items": [                                     // ONE object per answered question, TOP-TO-BOTTOM order
    {
      "stem": string,
      "options": [{"label":"A","text":"..."}],
      "correct_answer": "A"|"B"|"C"|"D",         // from "The correct answer is X"
      "solution": string or null,
      "option_explanations": {"A":"...","B":"...","C":"...","D":"..."},
      "difficulty": string or null,              // e.g. Easy/Moderate/Difficult/Expert
      "content_skills": [string, ...] or null    // e.g. ["SIRS1","CC7C","FC7","PSY"]
    }
  ],
  "raw_text": string                             // ALL visible text on the page, verbatim
}
Output one item per "The correct answer is" you see (1 or 2). Preserve order.
"""


def _page_path(page: int | str) -> Path:
    if isinstance(page, Path):
        return page
    if isinstance(page, str) and page.endswith(".png"):
        return Path(page)
    return config.PAGES_DIR / f"page_{int(page):03d}.png"


def extract_page(page: int | str, model: str | None = None) -> dict:
    path = _page_path(page)
    model = model or llm.resolve_openai_vision_model()
    data = llm.openai_vision_json(EXTRACT_PROMPT, path, model=model)
    try:
        data["_page"] = int(path.stem.split("_")[1])
    except Exception:
        data["_page"] = str(path.stem)
    data["_model"] = model
    return data


def _multi_dir() -> Path:
    return config.RAW_DIR.parent / "raw_multi"


def extract_page_multi(page: int, model: str | None = None) -> dict:
    """Extract a page known to hold 1-2 answered questions as an ordered list."""
    path = _page_path(page)
    model = model or llm.resolve_openai_vision_model()
    data = llm.openai_vision_json(EXTRACT_MULTI_PROMPT, path, model=model)
    data["_page"] = page
    data["_model"] = model
    return data


def extract_multi(pages: list[int], model: str | None = None, workers: int = 6) -> None:
    """Re-extract specific multi-question pages into data/exemplars/raw_multi/."""
    model = model or llm.resolve_openai_vision_model()
    out = _multi_dir()
    out.mkdir(parents=True, exist_ok=True)

    def work(pg: int) -> int:
        cache = out / f"page_{pg:03d}.json"
        if cache.exists():
            return pg
        for attempt in range(4):
            try:
                d = extract_page_multi(pg, model=model)
                cache.write_text(json.dumps(d, ensure_ascii=False, indent=1))
                return pg
            except Exception as e:
                if attempt == 3:
                    cache.write_text(json.dumps({"_page": pg, "_error": str(e)}))
                    return pg
                import time

                time.sleep(2 * (attempt + 1))
        return pg

    with ThreadPoolExecutor(max_workers=workers) as ex:
        for pg in as_completed([ex.submit(work, p) for p in pages]):
            n = pg.result()
            got = len(json.loads((out / f"page_{n:03d}.json").read_text()).get("items", []))
            print(f"  multi page {n}: {got} items", flush=True)


def extract_all(paths: list[Path], model: str | None = None, workers: int = 6) -> list[dict]:
    model = model or llm.resolve_openai_vision_model()
    config.RAW_DIR.mkdir(parents=True, exist_ok=True)
    results: dict[int, dict] = {}

    def work(p: Path) -> tuple[int, dict]:
        n = int(p.stem.split("_")[1])
        cache = config.RAW_DIR / f"{p.stem}.json"
        if cache.exists():
            return n, json.loads(cache.read_text())
        for attempt in range(4):
            try:
                d = extract_page(p, model=model)
                cache.write_text(json.dumps(d, ensure_ascii=False, indent=1))
                return n, d
            except Exception as e:  # transient (rate limit / network)
                if attempt == 3:
                    return n, {"_page": n, "_error": str(e)}
                import time

                time.sleep(2 * (attempt + 1))
        return n, {"_page": n, "_error": "unreachable"}

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(work, p) for p in paths]
        for fut in as_completed(futs):
            n, d = fut.result()
            results[n] = d
            done += 1
            if done % 20 == 0:
                print(f"  extracted {done}/{len(paths)} pages", flush=True)
    return [results[n] for n in sorted(results)]


def main() -> None:
    args = sys.argv[1:]
    if not args:
        print("usage: python -m itemgen.extract <page-number> ... | --all | --multi p1,p2,...")
        return
    if args[0] == "--multi":
        pages = [int(x) for x in args[1].split(",")] if len(args) > 1 else []
        print(f"# multi-extracting {len(pages)} pages into {_multi_dir()}")
        extract_multi(pages)
        print("DONE extract-multi")
        return
    if args == ["--all"]:
        paths = sorted(config.PAGES_DIR.glob("page_*.png"))
        if not paths:
            from .render import render_pdf

            paths = render_pdf(config.DEFAULT_PDF, config.PAGES_DIR)
        model = llm.resolve_openai_vision_model()
        print(f"# extracting {len(paths)} pages with {model} (cached in {config.RAW_DIR})")
        extract_all(paths, model=model, workers=6)
        errs = sum(
            1
            for p in config.RAW_DIR.glob("page_*.json")
            if "_error" in json.loads(p.read_text())
        )
        print(f"DONE extract-all ({errs} page errors)")
        return
    model = llm.resolve_openai_vision_model()
    print(f"# extraction model: {model}\n")
    for a in args:
        d = extract_page(int(a), model=model)
        print(f"===== page {a} =====")
        print(json.dumps(d, ensure_ascii=False, indent=2))
        print()


if __name__ == "__main__":
    main()
