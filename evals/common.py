# Copyright: Ram Sarma (False Confidence Fix fork)
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Shared, dependency-free helpers for the Speedrun eval/proof scripts.

Everything here is deterministic (fixed seed) and offline (stdlib only), so any
grader can re-run a script and get the same numbers — the "re-runnable test
setup" the brief requires.

The scripts operate on the *shipped* question bank
(`rslib/src/confidence/mcat_questions.json`), which is the exact pool the app
serves for practice tests, so the evals measure the real product, not a mock.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

# The fixed seed used across every eval, so splits and samples are reproducible.
SEED = 7

REPO_ROOT = Path(__file__).resolve().parent.parent
BANK_PATH = REPO_ROOT / "rslib" / "src" / "confidence" / "mcat_questions.json"
REPORTS_DIR = Path(__file__).resolve().parent / "reports"

_STOPWORDS = {
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are",
    "was", "were", "be", "been", "which", "what", "that", "this", "these",
    "those", "with", "as", "at", "by", "from", "it", "its", "if", "than",
    "then", "will", "would", "following", "most", "likely", "best", "would",
}


@dataclass
class Question:
    id: int
    stem: str
    choices: list[str]
    correct_index: int
    subject: str
    topic: str
    subconcept: str
    skill: str
    difficulty: int
    target_elo: float
    source: str
    raw: dict[str, Any]

    @property
    def answer_text(self) -> str:
        if 0 <= self.correct_index < len(self.choices):
            return self.choices[self.correct_index]
        return ""


def load_bank(path: Path | None = None) -> list[Question]:
    """Load the shipped MCQ bank as `Question` objects."""
    p = path or BANK_PATH
    data = json.loads(p.read_text())
    out: list[Question] = []
    for it in data:
        choices = [c.get("text", "") for c in it.get("choices", [])]
        out.append(
            Question(
                id=int(it.get("id", 0)),
                stem=it.get("stem", ""),
                choices=choices,
                correct_index=int(it.get("correct_index", -1)),
                subject=it.get("subject", ""),
                topic=it.get("topic", ""),
                subconcept=it.get("subconcept", ""),
                skill=it.get("skill", ""),
                difficulty=int(it.get("difficulty", 0) or 0),
                target_elo=float(it.get("skill_demand", 0.0) or 0.0),
                source=it.get("source", ""),
                raw=it,
            )
        )
    return out


def normalize(text: str) -> str:
    """Lowercase, drop punctuation, collapse whitespace — for exact-copy checks."""
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokens(text: str, *, drop_stopwords: bool = True) -> list[str]:
    toks = normalize(text).split()
    if drop_stopwords:
        toks = [t for t in toks if t not in _STOPWORDS]
    return toks


def token_set(text: str) -> set[str]:
    return set(tokens(text))


def jaccard(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def ratio(a: str, b: str) -> float:
    """Character-level similarity of normalized strings (0..1)."""
    return SequenceMatcher(None, normalize(a), normalize(b)).ratio()


def similarity(a: str, b: str) -> float:
    """A robust near-copy score: max of token-Jaccard and char-ratio.

    Token Jaccard catches reordered/reworded copies; char ratio catches small
    edits. Taking the max makes the leakage check conservative (more likely to
    flag), which is what we want for an honesty gate.
    """
    return max(jaccard(token_set(a), token_set(b)), ratio(a, b))


def stable_bucket(key: str, seed: int = SEED) -> float:
    """Deterministic float in [0,1) from a string key — used for reproducible
    train/test splits that don't depend on list order or `random` state."""
    h = hashlib.sha256(f"{seed}:{key}".encode()).hexdigest()
    return int(h[:12], 16) / float(1 << 48)


def passage_groups(items: list[Question], threshold: float = 0.75) -> dict[int, int]:
    """Cluster items that share substantial stem text (e.g. CARS questions that
    hang off one reading passage) via union-find, and return item_id -> group_id.

    Grouping matters for an honest split: several distinct questions can share a
    passage, so they must land in the SAME train/test split or the passage
    leaks. Distinct standalone items each form their own singleton group.
    """
    parent = {q.id: q.id for q in items}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    ts = {q.id: token_set(q.stem) for q in items}
    n = len(items)
    for i in range(n):
        a = items[i]
        for j in range(i + 1, n):
            b = items[j]
            s = jaccard(ts[a.id], ts[b.id])
            if s >= 0.6:  # cheap prefilter before the expensive char diff
                s = max(s, ratio(a.stem, b.stem))
            if s >= threshold:
                union(a.id, b.id)
    return {q.id: find(q.id) for q in items}


def train_test_split(
    items: list[Question],
    test_frac: float = 0.25,
    seed: int = SEED,
    *,
    group_aware: bool = True,
) -> tuple[list[Question], list[Question]]:
    """Deterministic held-out split. Group-aware by default: items sharing a
    passage are kept together so nothing leaks across the split."""
    groups = passage_groups(items) if group_aware else {q.id: q.id for q in items}
    train, test = [], []
    for q in items:
        key = f"split:{groups[q.id]}"
        (test if stable_bucket(key, seed) < test_frac else train).append(q)
    return train, test


def write_report(name: str, payload: dict[str, Any]) -> Path:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORTS_DIR / name
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2))
    return out


def banner(title: str) -> None:
    print("=" * 72)
    print(title)
    print("=" * 72)
