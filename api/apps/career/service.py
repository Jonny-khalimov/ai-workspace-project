"""The career page without HTTP: files and texts -> one signed report. Everything stays in memory."""

import asyncio
import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app.config import Settings
from apps.career.schemas import CareerReport, LetterReview, SignedReport
from core.career.advice import advise
from core.career.engine import CareerEngine
from core.career.letter import review_letter, split_items
from core.career.matching import match
from core.career.portfolio.review import review_portfolio, wanted_skills
from core.career.portfolio.sources import Collected, pdf_material, render_pdf
from core.career.privacy import mask_lines, raw_lines
from core.career.questions import interview_questions
from core.career.reading import (
    drop_injections,
    posting_lines,
    prepare_resume,
    read_file,
    read_pictures,
    read_posting,
    read_profile,
)
from core.db import DbPool
from core.ingestion.errors import FileLimitError, UnsupportedFileError
from core.ingestion.images import check_image, clean_images, detect_image
from core.ingestion.isolation import run_isolated
from core.ingestion.models import ParsedDocument
from core.llm.gateway import LLMGateway
from core.observability.page_events import PageEvents
from core.security.guard import GuardScanner
from core.security.signing import Signer
from core.security.turnstile import FakeVerifier, TurnstileVerifier, Verifier

logger = logging.getLogger(__name__)
MB = 1024 * 1024
MAX_POSTING_IMAGE_MB, MAX_MEGAPIXELS = 4, 25


def today_in_korea() -> date:
    return datetime.now(ZoneInfo("Asia/Seoul")).date()


class PostingUnreadableError(Exception):
    """No requirement was found: probably not a job posting."""


@dataclass
class Upload:
    data: bytes
    filename: str


@dataclass
class CareerInput:
    resume: Upload
    letter_file: Upload | None = None
    letter_text: str = ""
    posting_files: list[Upload] = field(default_factory=list)  # one document, or screenshots
    posting_text: str = ""
    links: list[str] = field(default_factory=list)
    portfolio_pdf: Upload | None = None

    @property
    def uploads(self) -> list[Upload]:
        return [u for u in (self.resume, self.letter_file, self.portfolio_pdf, *self.posting_files) if u]


@dataclass
class Parsed:
    """The files as text. Local work only: nothing was sent to a model yet."""

    resume: ParsedDocument
    letter: ParsedDocument | None
    posting: ParsedDocument | None
    posting_images: list[bytes]


def split_links(text: str) -> list[str]:
    return list(dict.fromkeys(x for x in re.split(r"[\s,]+", text) if x))


class CareerService:
    def __init__(self, settings: Settings, gateway: LLMGateway, pool: DbPool, engine: CareerEngine, *,
                 verifier: Verifier | None = None, today: Callable[[], date] = today_in_korea) -> None:
        self.settings, self.gateway, self.engine, self.today = settings, gateway, engine, today
        self.events = PageEvents(pool, "career_events")
        fake = settings.llm_mode == "fake"
        secret = settings.turnstile_secret_key.get_secret_value() if settings.turnstile_secret_key else None
        self.signer = Signer.from_secret(None if fake else secret, settings.career_session_hours * 3600, b"ai-workspace/career/v1")
        # None = real mode without a secret key: the page says "not configured" instead of being open to bots.
        self.verifier: Verifier | None = verifier or (FakeVerifier() if fake else TurnstileVerifier(secret, "career") if secret else None)

    async def aclose(self) -> None:
        if self.verifier:
            await self.verifier.aclose()

    # --- files ---

    def check_input(self, x: CareerInput) -> None:
        """Cheap checks, before anything is counted or parsed. Raises an IngestionError."""
        s = self.settings
        if sum(len(u.data) for u in x.uploads) > s.career_max_total_mb * MB or any(len(u.data) > s.career_max_file_mb * MB for u in x.uploads):
            raise FileLimitError(f"The files are too large (max {s.career_max_file_mb} MB each, {s.career_max_total_mb} MB together).")
        if len(x.letter_text) > s.career_max_text_chars or len(x.posting_text) > s.career_max_text_chars:
            raise FileLimitError(f"A text is too long (max {s.career_max_text_chars:,} characters).")
        if not x.posting_files and len(x.posting_text.strip()) < 30:
            raise FileLimitError("Please paste the job posting or upload it.")
        if len(x.links) > s.portfolio_max_links or any(len(link) > 500 for link in x.links):
            raise FileLimitError(f"Too many portfolio links (max {s.portfolio_max_links}).")
        if x.portfolio_pdf and b"%PDF-" not in x.portfolio_pdf.data[:1024]:
            raise UnsupportedFileError("The portfolio file must be a PDF.")
        if detect_image(x.resume.data):
            raise UnsupportedFileError("Please upload the resume as PDF, DOCX, HWP or HWPX. Personal data in a picture cannot be removed safely.")
        images = [u for u in x.posting_files if detect_image(u.data)]
        if len(x.posting_files) > (s.career_max_posting_images if len(images) == len(x.posting_files) else 1):
            raise FileLimitError(f"Upload the posting as one file or as up to {s.career_max_posting_images} pictures.")
        for image in images:
            check_image(image.data, max_bytes=MAX_POSTING_IMAGE_MB * MB, max_pixels=MAX_MEGAPIXELS * 1_000_000)

    async def parse(self, x: CareerInput) -> Parsed:
        s = self.settings

        async def document(u: Upload | None) -> ParsedDocument | None:
            return await read_file(u.data, u.filename, self.engine.parse_limits, s.parse_max_workers) if u else None

        images = [u.data for u in x.posting_files if detect_image(u.data)]
        file = x.posting_files[0] if x.posting_files and not images else None
        resume, letter, posting = await asyncio.gather(document(x.resume), document(x.letter_file), document(file))
        if images:
            images = await run_isolated(clean_images, images, timeout_s=s.parse_timeout_s, memory_mb=s.parse_memory_mb, max_workers=s.parse_max_workers)
        assert resume is not None
        return Parsed(resume, letter, posting, images)

    # --- report ---

    async def report(self, x: CareerInput, parsed: Parsed) -> SignedReport:
        gateway, scanner = self.gateway, self.engine.scanner()
        resume, dropped = await prepare_resume(parsed.resume, scanner, blind=False)
        name = resume.identity.name

        raw_posting = x.posting_text
        if parsed.posting_images:
            raw_posting += "\n" + await read_pictures(gateway, parsed.posting_images)
        elif parsed.posting:
            raw_posting += "\n" + "\n".join(t for t, _ in raw_lines(parsed.posting))
        clean_posting, n = await drop_injections(scanner, posting_lines(raw_posting))
        dropped += n
        posting_text = "\n".join(line.text for line in clean_posting)

        letter_raw = raw_lines(parsed.letter) if parsed.letter else [(t, None) for t in x.letter_text.splitlines() if t.strip()]
        letter_lines, n = await drop_injections(scanner, mask_lines(letter_raw, blind=False, section="letter", name=name).lines)
        dropped += n
        items = split_items("\n".join(line.text for line in letter_lines))

        posting, profile = await asyncio.gather(
            read_posting(gateway, posting_text), read_profile(gateway, resume.lines, len(resume.identity.links)))
        if not posting.requirements:
            raise PostingUnreadableError
        result = match(posting.requirements, resume.lines, min_years=posting.min_years, education=posting.education,
                       today=self.today(), weights=self.engine.weights)

        # Links from the resume count too: the person wrote them there for exactly this purpose.
        links = list(dict.fromkeys([*x.links, *resume.identity.links]))[: self.settings.portfolio_max_links]
        collected = await self._portfolio(links, x.portfolio_pdf, wanted_skills(posting), name, scanner)
        for_questions = {ref: (m.title, text) for m in collected.materials for ref, text in m.texts.items() if not ref.endswith((":files", ":description"))}

        resume_text = "\n".join(line.text for line in resume.lines)
        advice, letter, questions, portfolio = await asyncio.gather(
            advise(gateway, posting, result, resume.lines, resume.removed),
            review_letter(gateway, items, resume_text, posting_text),
            interview_questions(gateway, posting, result, resume.lines, outlines=True, portfolio=for_questions),
            review_portfolio(gateway, collected.materials, collected.coverage, posting) if links or x.portfolio_pdf else asyncio.sleep(0, None),
        )
        feedback = {f.id: f for f in letter}
        report = CareerReport(
            id=secrets.token_hex(8), created_at=datetime.now(UTC), posting=posting, profile=profile, match=result, advice=advice,
            letter=[LetterReview(item=i, feedback=feedback.get(i.id)) for i in items], portfolio=portfolio, questions=questions,
            lines=resume.lines, removed=resume.removed, injection_flagged=dropped > 0,
        )  # fmt: skip
        # Sign what the browser will send back: the JSON after one round trip.
        report = CareerReport.model_validate_json(report.model_dump_json())
        return SignedReport(report=report, signature=self.signer.sign_report(report))

    async def _portfolio(self, links: list[str], pdf: Upload | None, wanted: frozenset[str], name: str | None,
                         scanner: GuardScanner | None) -> Collected:
        s = self.settings
        collected = await self.engine.portfolio_reader(scanner).read(links, wanted, name=name) if links else Collected()
        if pdf:
            total, images, texts = await run_isolated(render_pdf, pdf.data, s.portfolio_max_pdf_pages, name, timeout_s=s.parse_timeout_s,
                                                      memory_mb=s.parse_memory_mb, max_workers=s.parse_max_workers)
            material, coverage = pdf_material(total, images, texts, name)
            collected.materials.append(material)
            collected.coverage.append(coverage)
        return collected
