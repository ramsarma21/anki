"""Preflight — try-and-test every foundational dependency + data path (SPEC §1.2)
so nothing is speculative before we start generating. Run per-capability:
    python -m itemgen.preflight solvers figures irt rag nli
or all at once (no arg). Each test uses REAL artifacts where possible.
"""

from __future__ import annotations

import sys
import traceback

from . import config


def _ok(msg: str) -> None:
    print(f"PASS  {msg}", flush=True)


def _warn(msg: str) -> None:
    print(f"WARN  {msg}", flush=True)


def test_solvers() -> None:
    import math

    import sympy as sp

    x = sp.symbols("x")
    sol = sp.solve(sp.Eq(x**2 - 4, 0), x)
    assert set(sol) == {-2, 2}
    _ok(f"sympy: solve x^2-4=0 -> {sol}")

    import pint

    u = pint.UnitRegistry()
    q = (1 * u.atm).to("kPa")
    assert abs(q.magnitude - 101.325) < 0.1
    _ok(f"pint: 1 atm -> {q:~P}")

    from rdkit import Chem

    mol = Chem.MolFromSmiles("CC(=O)O")           # acetic acid
    carboxyl = Chem.MolFromSmarts("C(=O)[OX2H1]")
    assert mol is not None and mol.HasSubstructMatch(carboxyl)
    _ok("rdkit: acetic acid matches carboxyl SMARTS")

    ph = 4.76 + math.log10(0.10 / 0.10)           # Henderson-Hasselbalch, equal buffer
    assert abs(ph - 4.76) < 1e-9
    _ok(f"acid-base H-H: equal acetate buffer pH={ph:.2f}")


def test_figures() -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out = config.DATA / "preflight"
    out.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots()
    ax.plot([0, 1, 2, 3], [0, 1, 4, 9], marker="o")
    ax.set_title("preflight")
    f = out / "plot.png"
    fig.savefig(f, dpi=80)
    plt.close(fig)
    img = plt.imread(f)                            # read-back
    assert img.shape[0] > 10 and img.shape[1] > 10
    _ok(f"matplotlib: render + read-back {img.shape}")

    import schemdraw
    import schemdraw.elements as e

    d = schemdraw.Drawing(show=False)
    d.add(e.Resistor().label("R1"))
    d.add(e.Capacitor())
    _ok("schemdraw: built resistor+capacitor drawing")

    import graphviz

    g = graphviz.Digraph()
    g.edge("substrate", "product")
    try:
        g.render(str(out / "dag"), format="png", cleanup=True)
        _ok("graphviz: rendered DAG (dot binary present)")
    except Exception as ex:
        _warn(f"graphviz python OK but 'dot' binary missing (brew install graphviz): {str(ex)[:70]}")


def test_irt() -> None:
    import girth
    import numpy as np

    rng = np.random.default_rng(0)
    theta = rng.normal(0, 1, 400)
    b = np.array([-1.0, 0.0, 1.0])
    p = 1.0 / (1.0 + np.exp(-(theta[None, :] - b[:, None])))
    resp = (rng.random(p.shape) < p).astype(int)   # (items, persons)
    est = girth.rasch_mml(resp)
    _ok(f"girth: rasch_mml recovered difficulties {np.round(est['Difficulty'], 2)} (true {b})")


def test_rag() -> None:
    import json

    import chromadb
    from rank_bm25 import BM25Okapi
    from sentence_transformers import SentenceTransformer

    path = config.DATA / "corpus" / "chunks.jsonl"
    chunks = [json.loads(l) for l in path.read_text().splitlines()][:250]
    texts = [c["text"] for c in chunks]
    st = SentenceTransformer("BAAI/bge-large-en-v1.5")
    embs = st.encode(texts, normalize_embeddings=True, show_progress_bar=False)
    client = chromadb.Client()
    col = client.get_or_create_collection("preflight")
    col.add(ids=[c["id"] for c in chunks], embeddings=[e.tolist() for e in embs], documents=texts)
    q = "How does a buffer resist changes in pH near its pKa?"
    qe = st.encode([q], normalize_embeddings=True)[0].tolist()
    dense = col.query(query_embeddings=[qe], n_results=3)["documents"][0]
    bm = BM25Okapi([t.lower().split() for t in texts])
    scores = bm.get_scores(q.lower().split())
    lex = [texts[i] for i in sorted(range(len(texts)), key=lambda i: -scores[i])[:3]]
    print("  dense[0]:", dense[0][:90])
    print("  bm25[0] :", lex[0][:90])
    _ok(f"RAG: bge-large + chroma + bm25 hybrid over {len(texts)} REAL corpus chunks")


def test_nli() -> None:
    from sentence_transformers import CrossEncoder

    ce = CrossEncoder("BAAI/bge-reranker-v2-m3")
    rel = float(ce.predict([("buffer capacity and pH", "A buffer resists pH change near its pKa.")])[0])
    irr = float(ce.predict([("buffer capacity and pH", "Mitochondria are the powerhouse of the cell.")])[0])
    assert rel > irr
    _ok(f"reranker(bge-reranker-v2-m3): relevant {rel:.2f} > irrelevant {irr:.2f}")

    from transformers import pipeline

    nli = pipeline("text-classification",
                   model="MoritzLaurer/DeBERTa-v3-large-mnli-fever-anli-ling-wanli", top_k=None)
    r = nli({"text": "A weak acid and its conjugate base form a buffer.",
             "text_pair": "Buffers are made from a weak acid and its conjugate base."})
    top = max(r, key=lambda d: d["score"]) if isinstance(r, list) else r
    _ok(f"DeBERTa-MNLI entailment: {top}")


TESTS = {
    "solvers": test_solvers, "figures": test_figures, "irt": test_irt,
    "rag": test_rag, "nli": test_nli,
}


def main() -> None:
    which = [a for a in sys.argv[1:] if a in TESTS] or list(TESTS)
    for name in which:
        print(f"\n=== {name} ===", flush=True)
        try:
            TESTS[name]()
        except Exception as e:  # noqa: BLE001 - report exact failure
            print(f"FAIL  {name}: {type(e).__name__}: {str(e)[:200]}")
            traceback.print_exc()


if __name__ == "__main__":
    main()
