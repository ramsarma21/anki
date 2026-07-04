"""Render the (image-only) exemplar PDF to per-page PNGs for vision extraction."""

from __future__ import annotations

import sys
from pathlib import Path

import fitz  # pymupdf

from . import config


def render_pdf(pdf_path: Path, out_dir: Path, dpi: int = 200) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = fitz.open(pdf_path)
    paths: list[Path] = []
    for i, page in enumerate(doc):
        pix = page.get_pixmap(dpi=dpi)
        p = out_dir / f"page_{i + 1:03d}.png"
        pix.save(p)
        paths.append(p)
    doc.close()
    return paths


def main() -> None:
    pdf = config.DEFAULT_PDF
    if not pdf.exists():
        raise SystemExit(f"PDF not found: {pdf}")
    paths = render_pdf(pdf, config.PAGES_DIR)
    total_mb = sum(p.stat().st_size for p in paths) / 1e6
    print(f"Rendered {len(paths)} pages -> {config.PAGES_DIR} ({total_mb:.1f} MB)")
    print(f"first={paths[0].name} last={paths[-1].name}")


if __name__ == "__main__":
    sys.exit(main())
