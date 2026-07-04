"""Persistent hybrid RAG index over ALL gathered knowledge (SPEC §4.4/§4.5).

Indexes: corpus chunks (§4), MileDown knowledge-elements (§5), 229 reasoning
traces (§6.6), and mined L5 traces/distractors (§8.5/§16) into one persistent
chroma store (bge-large dense) + a docs dump for BM25, exposing a hybrid
`retrieve()` (dense + BM25 via reciprocal-rank fusion). This is the retrieval
artifact the generator + gauntlet skills call for grounding.
"""

from __future__ import annotations

import json
from collections import Counter
from functools import lru_cache

from . import config

CHROMA_DIR = config.DATA / "chroma"
DOCS_PATH = config.DATA / "chroma" / "docs.jsonl"
COLLECTION = "meercat"
EMBED_MODEL = "BAAI/bge-large-en-v1.5"


def _meta(source, kind, concept):
    return {"source": source or "", "kind": kind, "concept": concept or ""}


def _iter_docs():
    # 1. corpus chunks
    p = config.DATA / "corpus" / "chunks.jsonl"
    if p.exists():
        for line in p.read_text().splitlines():
            c = json.loads(line)
            yield c["id"], c["text"], _meta(c.get("source"), "corpus", None)
    # 2. MileDown knowledge elements (the seen-only spine)
    p = config.ROOT / "reference" / "miledown" / "knowledge_elements.jsonl"
    if p.exists():
        for i, line in enumerate(p.read_text().splitlines()):
            k = json.loads(line)
            txt = f"{k.get('statement', '')} (answer: {k.get('key_term', '')})"
            yield f"mile:{i}", txt, _meta("miledown", "knowledge_element", k.get("concept"))
    # 3. 229 first-party reasoning traces
    p = config.OUT_DIR / "traces.json"
    if p.exists():
        for t in json.loads(p.read_text()):
            txt = f"{t.get('stem', '')} {t.get('key_reasoning', '')}"
            concept = (t.get("concepts") or [None])[0]
            yield f"trace229:{t['id']}", txt.strip(), _meta("exemplars_229", "trace", concept)
    # 4. mined L5 traces + distractors
    for fn, kind in [("mined_traces.json", "mined_trace"), ("mined_distractors.json", "mined_distractor")]:
        p = config.DATA / "l5" / fn
        if p.exists():
            for i, d in enumerate(json.loads(p.read_text())):
                body = d.get("solution") or d.get("distractor") or ""
                if not body:
                    continue
                txt = f"{(d.get('stem') or '')[:200]} {body[:400]}".strip()
                yield f"{kind}:{i}", txt, _meta(d.get("source"), kind, d.get("concept"))


def build(batch: int = 128) -> dict:
    import chromadb
    from sentence_transformers import SentenceTransformer

    docs = list(_iter_docs())
    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    with DOCS_PATH.open("w") as f:
        for did, text, meta in docs:
            f.write(json.dumps({"id": did, "text": text, **meta}, ensure_ascii=False) + "\n")

    st = SentenceTransformer(EMBED_MODEL)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR))
    try:
        client.delete_collection(COLLECTION)
    except Exception:
        pass
    col = client.create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})
    for i in range(0, len(docs), batch):
        chunk = docs[i:i + batch]
        embs = st.encode([d[1] for d in chunk], normalize_embeddings=True, show_progress_bar=False)
        col.upsert(ids=[d[0] for d in chunk], embeddings=[e.tolist() for e in embs],
                   documents=[d[1] for d in chunk], metadatas=[d[2] for d in chunk])
        if (i // batch) % 20 == 0:
            print(f"  embedded {min(i + batch, len(docs))}/{len(docs)}", flush=True)

    rep = {"total_docs": len(docs), "by_kind": dict(Counter(d[2]["kind"] for d in docs)),
           "by_source": dict(Counter(d[2]["source"] for d in docs)),
           "distinct_concepts": len({d[2]["concept"] for d in docs if d[2]["concept"]}),
           "chroma": str(CHROMA_DIR)}
    (config.DATA / "reports").mkdir(parents=True, exist_ok=True)
    (config.DATA / "reports" / "index_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


@lru_cache(maxsize=1)
def _load_retriever():
    import chromadb
    from rank_bm25 import BM25Okapi
    from sentence_transformers import SentenceTransformer

    st = SentenceTransformer(EMBED_MODEL)
    col = chromadb.PersistentClient(path=str(CHROMA_DIR)).get_collection(COLLECTION)
    docs = [json.loads(l) for l in DOCS_PATH.read_text().splitlines()]
    bm25 = BM25Okapi([d["text"].lower().split() for d in docs])
    return st, col, docs, bm25


def retrieve(query: str, k: int = 8, rrf: int = 60) -> list[dict]:
    """Hybrid dense (chroma) + BM25, fused by reciprocal-rank fusion (§4.5)."""
    st, col, docs, bm25 = _load_retriever()
    qe = st.encode([query], normalize_embeddings=True)[0].tolist()
    dense = col.query(query_embeddings=[qe], n_results=k * 3)["ids"][0]
    scores = bm25.get_scores(query.lower().split())
    lex_idx = sorted(range(len(docs)), key=lambda i: -scores[i])[: k * 3]
    lex = [docs[i]["id"] for i in lex_idx]
    fused: dict[str, float] = {}
    for rank, did in enumerate(dense):
        fused[did] = fused.get(did, 0.0) + 1.0 / (rrf + rank)
    for rank, did in enumerate(lex):
        fused[did] = fused.get(did, 0.0) + 1.0 / (rrf + rank)
    by_id = {d["id"]: d for d in docs}
    top = sorted(fused, key=lambda i: -fused[i])[:k]
    return [by_id[i] for i in top]


def main() -> None:
    import sys

    if sys.argv[1:2] == ["query"]:
        for d in retrieve(" ".join(sys.argv[2:]) or "buffer pH near pKa"):
            print(f"[{d['kind']}/{d['source']}] {d['text'][:100]}")
    else:
        build()


if __name__ == "__main__":
    main()
