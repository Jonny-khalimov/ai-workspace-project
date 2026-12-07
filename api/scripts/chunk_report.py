"""Chunk every fixture and print quality numbers. Offline: no database, no API calls.

Run from api/:  uv run python scripts/chunk_report.py
"""

import statistics
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow `import app`, `import core`

from app.config import get_settings  # noqa: E402
from apps.documents.processing import chunk_settings  # noqa: E402
from core.ingestion.chunking import chunk_document  # noqa: E402
from core.ingestion.chunking.legal import article_marker  # noqa: E402
from core.ingestion.detect import detect_type  # noqa: E402
from core.ingestion.registry import parse_document  # noqa: E402
from tests.fixtures.make_fixtures import MAKERS, RULES_MAKERS  # noqa: E402

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"


def fixtures() -> list[tuple[str, bytes]]:
    files = [(f"연차휴가-generated.{ext}", make()) for ext, make in MAKERS.items()]
    files += [(f"취업규칙-generated.{ext}", make()) for ext, make in RULES_MAKERS.items()]
    files += [(name, (FIXTURES / name).read_bytes()) for name in ("sample.hwp", "sample-report.hwp")]
    return files


def main() -> None:
    settings = chunk_settings(get_settings())
    print(
        f"Settings: target={settings.target_chars} max={settings.max_chars} "
        f"min={settings.min_chars} overlap={settings.overlap_sentences} sentence(s)\n"
    )
    for name, data in fixtures():
        file_type = detect_type(data)
        assert file_type is not None, name
        # Title as the app sets it: the file name without extension ("취업규칙.docx" -> "취업규칙").
        doc = parse_document(data, file_type, name.rsplit(".", 1)[0].removesuffix("-generated"))
        chunks = chunk_document(doc, settings)
        sizes = [c.char_count for c in chunks]
        small = [c.chunk_index for c in chunks if c.chunk_type == "text" and c.char_count < settings.min_chars]
        over = [c.chunk_index for c in chunks if c.char_count > settings.max_chars]
        print(f"=== {name}")
        print(
            f"  chunks={len(chunks)}  chars min/avg/max={min(sizes)}/{statistics.mean(sizes):.0f}/{max(sizes)}  "
            f"tables={sum(c.chunk_type == 'table' for c in chunks)}  "
            f"tokens≈{sum(c.token_estimate for c in chunks)}"
        )
        print(f"  under min ({settings.min_chars}): {len(small)} {small}")
        print(f"  over max ({settings.max_chars}): {len(over)} {over}")
        if any(article_marker(c.heading_path[-1]) for c in chunks):  # documents with 제N조
            merged = chunk_document(doc, replace(settings, merge_small_articles=True))
            small_merged = sum(c.chunk_type == "text" and c.char_count < settings.min_chars for c in merged)
            print(f"  with CHUNK_MERGE_SMALL_ARTICLES=true: chunks={len(merged)}  under min: {small_merged}")
        for chunk in chunks[:3]:
            path = " > ".join(chunk.heading_path)
            preview = chunk.content.replace("\n", " ⏎ ")
            print(f"  #{chunk.chunk_index} {chunk.chunk_type:5s} {chunk.char_count:4d}c [{path}] {preview[:70]}…")
        print()


if __name__ == "__main__":
    main()
