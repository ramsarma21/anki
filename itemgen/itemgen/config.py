"""Paths, env, and model configuration for the itemgen pipeline."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# itemgen/ (the package's parent), where .env lives.
ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

OPENAI_API_KEY = (os.environ.get("OPENAI_API_KEY") or "").strip()
ANTHROPIC_API_KEY = (os.environ.get("ANTHROPIC_API_KEY") or "").strip()

# Hugging Face token (gated datasets: Nalanda, GPQA). Export both env names the
# huggingface_hub library reads, so load_dataset() authenticates automatically.
HF_TOKEN = (os.environ.get("HF_TOKEN") or "").strip()
if HF_TOKEN:
    os.environ["HF_TOKEN"] = HF_TOKEN
    os.environ["HUGGING_FACE_HUB_TOKEN"] = HF_TOKEN

# Vision models: empty => auto-discover the best available at runtime
# (see llm.resolve_openai_vision_model / resolve_anthropic_vision_model).
OPENAI_VISION_MODEL = (os.environ.get("OPENAI_VISION_MODEL") or "").strip()
ANTHROPIC_VISION_MODEL = (os.environ.get("ANTHROPIC_VISION_MODEL") or "").strip()

DATA = ROOT / "data"
EXEMPLARS_DATA = DATA / "exemplars"
PAGES_DIR = EXEMPLARS_DATA / "pages"          # rendered PDF page images
RAW_DIR = EXEMPLARS_DATA / "raw"              # per-page extracted JSON
OUT_DIR = ROOT / "reference" / "mcat_exemplars"  # final structured exemplars
REPORTS_DIR = DATA / "reports"

# The 230-item PDF (image-only screenshots). Override with $ITEMGEN_EXEMPLAR_PDF.
DEFAULT_PDF = Path(
    os.environ.get("ITEMGEN_EXEMPLAR_PDF")
    or (Path.home() / "Downloads" / "Untitled document (8).pdf")
)


def require_keys() -> None:
    missing = [
        name
        for name, val in (
            ("OPENAI_API_KEY", OPENAI_API_KEY),
            ("ANTHROPIC_API_KEY", ANTHROPIC_API_KEY),
        )
        if not val
    ]
    if missing:
        raise SystemExit(
            f"Missing {', '.join(missing)} in itemgen/.env — paste your key(s) after the '='."
        )
