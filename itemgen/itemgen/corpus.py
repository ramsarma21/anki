"""Corpus acquisition for RAG grounding (SPEC §4.2) — fetch + extract + chunk +
store open knowledge. Verified-runnable; writes a real sample to data/corpus/.

Khan Academy MCAT: the live site is Cloudflare-walled, but the **Internet
Archive Wayback Machine** holds ~8,350 archived KA MCAT snapshots (5,633
article/video pages), which are static + extractable. Wikipedia: REST API.
Both are agent-grounding/expertise sources (learn-not-copy); KA is CC BY-NC-SA,
Wikipedia CC BY-SA — recorded in provenance, never shipped verbatim.
"""

from __future__ import annotations

import json
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config

_CTX = ssl.create_default_context()
_CTX.check_hostname = False
_CTX.verify_mode = ssl.CERT_NONE
_UA = {"User-Agent": "MeerCAT-itemgen/1.0 (personal MCAT study tool; research use)"}

WIKI_TITLES = [
    "Glycolysis", "Citric_acid_cycle", "Enzyme_kinetics", "Michaelis–Menten_kinetics",
    "Acid_dissociation_constant", "Henderson–Hasselbalch_equation", "Amino_acid",
    "Action_potential", "Nernst_equation", "Le_Chatelier's_principle",
    "Operant_conditioning", "Classical_conditioning", "Nucleophilic_substitution",
    "Chromatography", "Thermodynamics", "Cellular_respiration", "Oxidative_phosphorylation",
    "DNA_replication", "Transcription_(biology)", "Translation_(biology)", "Osmosis",
    "Diffusion", "Chemical_equilibrium", "Redox", "Gibbs_free_energy", "Entropy",
    "Optics", "Doppler_effect", "Ideal_gas_law", "Titration",
]


def _get(url: str, timeout: int = 45, retries: int = 5) -> str:
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=_UA)
            return urllib.request.urlopen(req, timeout=timeout, context=_CTX).read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < retries - 1:
                time.sleep(2 * (attempt + 1))  # backoff on rate-limit
                continue
            raise
    raise RuntimeError("unreachable")


def _extract(html: str) -> str:
    try:
        import trafilatura

        t = trafilatura.extract(html, include_comments=False, include_tables=True)
        if t and len(t) > 200:
            return t
    except Exception:
        pass
    t = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def wayback_urls(prefix: str, limit: int = 4000) -> list[tuple[str, str]]:
    cdx = (
        f"http://web.archive.org/cdx/search/cdx?url={prefix}*&output=json"
        f"&filter=statuscode:200&filter=mimetype:text/html&collapse=urlkey&limit={limit}"
    )
    rows = json.loads(_get(cdx, timeout=90))
    return [(r[1], r[2]) for r in rows[1:]]  # (timestamp, original_url)


def fetch_wayback(timestamp: str, original: str) -> str:
    # the "id_" suffix returns the raw archived page (no Wayback banner/rewrite)
    return _extract(_get(f"http://web.archive.org/web/{timestamp}id_/{original}"))


def fetch_ka_mcat(n: int = 60, max_attempts: int = 220) -> list[dict]:
    """Collect n usable KA MCAT articles: iterate archived `/a/` snapshots until n
    parse (earliest snapshot per URL is most static/extractable)."""
    arts = [(ts, u) for ts, u in wayback_urls("khanacademy.org/test-prep/mcat") if "/a/" in u]
    docs, attempts = [], 0
    for ts, url in arts:
        if len(docs) >= n or attempts >= max_attempts:
            break
        attempts += 1
        try:
            txt = fetch_wayback(ts, url)
            if txt and len(txt) > 400:
                docs.append({"source": "khan_academy_mcat", "license": "CC BY-NC-SA",
                             "url": url, "wayback_ts": ts, "text": txt})
        except Exception:
            pass
        time.sleep(0.2)
    return docs


def fetch_wikipedia(titles: list[str]) -> list[dict]:
    """Full plain-text via the extracts API (handles redirects + odd titles;
    no HTML parsing needed) — reliable 1:1 unlike the REST html endpoint."""
    docs = []
    for t in titles:
        try:
            api = ("https://en.wikipedia.org/w/api.php?format=json&action=query"
                   "&prop=extracts&explaintext=1&redirects=1&titles=" + urllib.parse.quote(t))
            pages = json.loads(_get(api)).get("query", {}).get("pages", {})
            page = next(iter(pages.values()), {})
            txt = re.sub(r"\s+\n", "\n", page.get("extract", "") or "").strip()
            if txt and len(txt) > 400:
                docs.append({"source": "wikipedia", "license": "CC BY-SA 4.0",
                             "url": f"https://en.wikipedia.org/wiki/{urllib.parse.quote(t)}",
                             "title": page.get("title", t), "text": txt})
        except Exception:
            pass
        time.sleep(0.5)
    return docs


def fetch_pmc(queries: list[str], per_query: int = 4) -> list[dict]:
    """PubMed Central Open-Access subset via NCBI E-utilities (reliable JSON/XML).
    Used for §14 experimental-passage grounding (open studies only)."""
    docs, base = [], "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
    for q in queries:
        try:
            term = urllib.parse.quote(f'{q} AND open access[filter]')
            js = json.loads(_get(f"{base}/esearch.fcgi?db=pmc&retmode=json&retmax={per_query}&term={term}"))
            ids = js.get("esearchresult", {}).get("idlist", [])
        except Exception:
            continue
        for pmcid in ids:
            try:
                xml = _get(f"{base}/efetch.fcgi?db=pmc&id={pmcid}&retmode=xml")
                title = (re.search(r"<article-title>(.*?)</article-title>", xml, re.S) or [None, ""])[1]
                txt = _extract(xml)
                if txt and len(txt) > 600:
                    docs.append({"source": "pmc_oa", "license": "open-access (CC per-article)",
                                 "url": f"https://www.ncbi.nlm.nih.gov/pmc/articles/PMC{pmcid}/",
                                 "title": _strip_tags(title), "query": q, "text": txt})
            except Exception:
                pass
            time.sleep(0.4)
    return docs


def fetch_openstax(slugs: list[str], per_book: int = 8) -> list[dict]:
    """OpenStax (CC BY 4.0) book pages via the Wayback Machine (React live site
    doesn't static-extract; archived snapshots do for many pages)."""
    docs = []
    for slug in slugs:
        try:
            urls = [(ts, u) for ts, u in wayback_urls(f"openstax.org/books/{slug}/pages") if "/pages/" in u]
        except Exception:
            continue
        for ts, url in urls[:per_book]:
            try:
                txt = fetch_wayback(ts, url)
                if txt and len(txt) > 600:
                    docs.append({"source": "openstax", "license": "CC BY 4.0",
                                 "url": url, "wayback_ts": ts, "book": slug, "text": txt})
            except Exception:
                pass
            time.sleep(0.25)
    return docs


def _strip_tags(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t or "")).strip()


PMC_QUERIES = [
    "enzyme kinetics inhibition", "action potential neuron", "buffer pH titration",
    "protein folding stability", "gene expression regulation", "reaction rate catalysis",
]
OPENSTAX_SLUGS = ["biology-2e", "chemistry-2e", "college-physics-2e", "psychology-2e"]


def chunk(text: str, words: int = 250, overlap: int = 40) -> list[str]:
    w = text.split()
    step = max(1, words - overlap)
    return [" ".join(w[i:i + words]) for i in range(0, len(w), step) if w[i:i + words]]


def build_sample(n_ka: int = 60, with_pmc: bool = True, with_openstax: bool = True) -> dict:
    docs = fetch_ka_mcat(n_ka) + fetch_wikipedia(WIKI_TITLES)
    if with_pmc:
        docs += fetch_pmc(PMC_QUERIES)
    if with_openstax:
        docs += fetch_openstax(OPENSTAX_SLUGS)
    out = config.DATA / "corpus"
    out.mkdir(parents=True, exist_ok=True)
    chunks = []
    for k, d in enumerate(docs):
        for j, c in enumerate(chunk(d["text"])):
            chunks.append({
                "id": f"{d['source']}:{k}:{j}", "source": d["source"], "license": d["license"],
                "url": d.get("url"), "title": d.get("title"), "text": c,
            })
    with (out / "chunks.jsonl").open("w") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    (out / "docs_meta.json").write_text(json.dumps(
        [{k: v for k, v in d.items() if k != "text"} | {"chars": len(d["text"])} for d in docs],
        ensure_ascii=False, indent=2))

    from collections import Counter
    by_src = Counter(d["source"] for d in docs)
    rep = {
        "docs": len(docs), "by_source": dict(by_src), "chunks": len(chunks),
        "avg_chunk_words": round(sum(len(c["text"].split()) for c in chunks) / max(1, len(chunks)), 1),
        "ka_sample_urls": [d["url"] for d in docs if d["source"] == "khan_academy_mcat"][:3],
    }
    (out / "corpus_report.json").write_text(json.dumps(rep, ensure_ascii=False, indent=2))
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return rep


if __name__ == "__main__":
    build_sample()
