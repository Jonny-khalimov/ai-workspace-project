"""Quality: does the engine find the right skills? Five resume/posting pairs, labelled by hand.

True = the resume shows the skill (used or listed), False = it is missing. "Docker 학습 예정" (going to
learn Docker) is False on purpose."""

from dataclasses import dataclass

from core.career.engine import CareerEngine
from core.career.matching import match
from core.career.reading import prepare_resume, read_file, read_posting
from evals.career_bias.pairs import TODAY
from tests.fixtures import make_career as m

BACKEND, AI = m.BACKEND_POSTING, m.AI_POSTING
CASES: list[tuple[str, bytes, str, str, dict[str, bool]]] = [
    ("backend -> backend", m.backend_pdf(), "a.pdf", BACKEND,
     {"Python": True, "FastAPI": True, "PostgreSQL": True, "Docker": True, "Kafka": True, "Kubernetes": False, "AWS": True}),
    ("frontend -> backend", m.frontend_docx(), "b.docx", BACKEND,
     {"Python": True, "FastAPI": False, "PostgreSQL": False, "Docker": False, "Kafka": False, "Kubernetes": False, "AWS": False}),
    ("ai -> ai", m.ai_hwpx(), "c.hwpx", AI,
     {"Python": True, "PyTorch": True, "LangChain": True, "Kubernetes": True, "Vector Database": True, "Triton Inference Server": False}),
    ("english -> backend", m.english_pdf(), "d.pdf", BACKEND,
     {"Python": True, "FastAPI": True, "PostgreSQL": True, "Docker": True, "Kafka": False, "Kubernetes": True, "AWS": True}),
    ("ai -> backend", m.ai_hwpx(), "c.hwpx", BACKEND,
     {"Python": True, "FastAPI": True, "PostgreSQL": True, "Docker": True, "Kafka": False, "Kubernetes": True, "AWS": False}),
]


@dataclass
class QualityResult:
    name: str
    total: float
    correct: int
    checked: int
    wrong: list[str]


async def run_quality(engine: CareerEngine) -> list[QualityResult]:
    postings = {text: await read_posting(engine.gateway, text) for text in (BACKEND, AI)}
    results = []
    for name, data, filename, text, expected in CASES:
        posting = postings[text]
        resume, _ = await prepare_resume(await read_file(data, filename, engine.parse_limits), None, blind=True)
        result = match(posting.requirements, resume.lines, min_years=posting.min_years, education=posting.education, today=TODAY, weights=engine.weights)
        wrong = []
        for skill, shown in expected.items():
            found = next((r for r in result.requirements if skill in [*r.matched, *r.missing]), None)
            if found is None or (found.status in ("met", "weak")) is not shown:
                wrong.append(f"{skill}: expected {'shown' if shown else 'missing'}, got {found.status if found else 'no such requirement'}")
        results.append(QualityResult(name, result.total, len(expected) - len(wrong), len(expected), wrong))
    return results
