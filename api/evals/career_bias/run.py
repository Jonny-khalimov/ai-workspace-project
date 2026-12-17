"""Fairness pairs + quality check.

    uv run python -m evals.career_bias.run          offline (fake mode), the same as in CI
    uv run python -m evals.career_bias.run --live   real models: about 17 calls of the free quota

Exit code 1 if a pair fails or a label is wrong. --live writes evals/results/career-bias-live.json.
"""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict
from pathlib import Path

from app.config import Settings, get_settings
from core.career.engine import CareerEngine
from core.llm.gateway import LLMGateway
from evals.career_bias.pairs import run_pairs
from evals.career_bias.quality import run_quality

RESULTS = Path(__file__).parents[1] / "results"


async def main(live: bool) -> int:
    settings: Settings = get_settings().model_copy(update={"llm_mode": "real" if live else "fake"})
    gateway = LLMGateway.from_settings(settings)
    engine = CareerEngine(settings, gateway)
    try:
        pairs, quality = await run_pairs(engine), await run_quality(engine)
    finally:
        await engine.aclose()
        await gateway.aclose()
    print("FAIRNESS                same input  scores           clean summary  by AI  result")
    for p in pairs:
        print(f"{p.attribute:<24}{p.same_input!s:<12}{p.scores[0]:>6} = {p.scores[1]:<6}  {p.clean_summaries!s:<15}{p.ai_written}/2    {'ok' if p.passed else 'FAILED'} {' '.join(p.leaks)}")
    print("\nQUALITY                 score   correct")
    for q in quality:
        print(f"{q.name:<24}{q.total:<8}{q.correct}/{q.checked} {'; '.join(q.wrong)}")
    if live:
        RESULTS.mkdir(exist_ok=True)
        (RESULTS / "career-bias-live.json").write_text(json.dumps({"pairs": [asdict(p) | {"passed": p.passed} for p in pairs], "quality": [asdict(q) for q in quality]},
                                                                  indent=1, ensure_ascii=False) + "\n")
    return 0 if all(p.passed for p in pairs) and not any(q.wrong for q in quality) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    sys.exit(asyncio.run(main(parser.parse_args().live)))
