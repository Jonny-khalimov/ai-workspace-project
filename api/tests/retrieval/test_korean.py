"""Kiwi keyword analysis: the same function for documents and queries."""

import threading
from pathlib import Path

import pytest

from core.retrieval import korean
from core.retrieval.korean import load_analyzer, to_search_terms, to_tsquery_text, unique_terms


def test_question_keeps_compound_and_parts_drops_particles_and_endings() -> None:
    terms = to_search_terms("연차휴가는 며칠입니까?")
    assert {"연차휴가", "연차", "휴가", "며칠"} <= set(terms)
    for grammar in ("는", "이", "ㅂ니까", "ᆸ니까", "?"):  # particle, copula, ending, punctuation
        assert grammar not in terms


def test_document_and_query_terms_match() -> None:
    doc = set(to_search_terms("제10조(연차휴가) ① 회사는 1년간 80퍼센트 이상 출근한 직원에게 15일의 유급휴가를 준다."))
    for question in ("연차휴가는 며칠입니까?", "연차는 며칠이에요?", "유급휴가", "휴가 15일"):
        query = set(to_search_terms(question)) - {"며칠"}  # 며칠 is not in the text
        assert query and query <= doc, question


def test_compound_written_together_matches_its_parts_and_whole() -> None:
    # 유급휴가 is split by Kiwi here; the joined compound is still indexed.
    assert {"유급", "휴가", "유급휴가"} <= set(to_search_terms("유급휴가를 준다"))
    # User-dictionary compound: kept as one word AND indexed with its parts.
    assert to_search_terms("경조사휴가")[:3] == ["경조사휴가", "경조사", "휴가"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("제12조", {"제12조", "12조", "12"}),
        ("제12조(경조사휴가)에 따른다", {"제12조", "12조"}),
        ("80%", {"80퍼센트", "80"}),
        ("80퍼센트 이상", {"80퍼센트", "80"}),
        ("15일의 유급휴가", {"15일", "15"}),
        ("1,000원", {"1000원", "1000"}),
    ],
)
def test_numbers_units_and_articles_stay_searchable(text: str, expected: set[str]) -> None:
    assert expected <= set(to_search_terms(text))


def test_percent_sign_and_word_give_the_same_term() -> None:
    assert "80퍼센트" in to_search_terms("80%") and "80퍼센트" in to_search_terms("80퍼센트")


def test_foreign_words_lowercased_hanja_kept() -> None:
    terms = to_search_terms("Slack과 API를 쓴다. 年次")
    assert {"slack", "api", "年次"} <= set(terms)


def test_light_verbs_and_filler_nouns_dropped() -> None:
    terms = to_search_terms("휴가를 받을 수 있나요?")
    assert "받" in terms  # a meaningful verb stem stays
    assert "있" not in terms and "수" not in terms


@pytest.mark.slow  # Step 14: >1 s (second Kiwi model / child process); skipped by plain `pytest`
def test_user_dictionary_changes_kiwis_split(tmp_path: Path) -> None:
    plain = tmp_path / "empty.txt"
    plain.write_text("# nothing\n", encoding="utf-8")
    custom = tmp_path / "dict.txt"
    custom.write_text("출장정산\n", encoding="utf-8")

    without = load_analyzer(plain).kiwi.tokenize("출장정산")
    with_dict = load_analyzer(custom)
    assert [t.form for t in without] == ["출장", "정산"]
    assert [t.form for t in with_dict.kiwi.tokenize("출장정산")] == ["출장정산"]
    assert with_dict.compound_parts == {"출장정산": ("출장", "정산")}


def test_project_user_dictionary_is_loaded() -> None:
    assert korean.get_analyzer().compound_parts["연차휴가"] == ("연차", "휴가")


def test_kiwi_loads_once(monkeypatch: pytest.MonkeyPatch) -> None:
    loads: list[int] = []
    real_load = korean.load_analyzer

    def counting_load(*args: object, **kwargs: bool) -> korean.KoreanAnalyzer:
        loads.append(1)
        return real_load(**kwargs)

    monkeypatch.setattr(korean, "_analyzer", None)
    monkeypatch.setattr(korean, "load_analyzer", counting_load)
    threads = [threading.Thread(target=to_search_terms, args=("연차휴가",)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    to_search_terms("또 한 번")
    assert len(loads) == 1


def test_tsquery_text_is_quoted_or_query() -> None:
    assert to_tsquery_text(["연차", "휴가", "연차"]) == "'연차' | '휴가'"
    assert unique_terms(["a", "b", "a"]) == ["a", "b"]


# ---- Kiwi without the multi-word dictionary (KIWI_LOAD_MULTI_DICT=false, the default) ------


def _fixture_texts() -> list[str]:
    """Every chunk of every test fixture and eval-corpus document, as stored in content_morphs."""
    from typing import cast

    from core.ingestion.chunking.chunker import chunk_document
    from core.ingestion.models import FileType
    from core.ingestion.registry import parse_document
    from tests.fixtures import make_fixtures as mf

    files: list[tuple[str, bytes]] = [
        ("pdf", mf.make_pdf()), ("docx", mf.make_docx()), ("xlsx", mf.make_xlsx()), ("hwpx", mf.make_hwpx()),
        ("docx", mf.make_rules_docx()), ("docx", mf.make_rules_v2_docx()), ("pdf", mf.make_rules_pdf()),
    ]
    fixtures = Path(__file__).resolve().parent.parent / "fixtures"
    corpus = Path(__file__).resolve().parents[2] / "evals" / "corpus" / "files"
    files += [(p.suffix[1:], p.read_bytes()) for p in sorted([*fixtures.glob("sample*.hwp"), *corpus.iterdir()])]
    texts: list[str] = []
    for file_type, data in files:
        document = parse_document(data, cast(FileType, file_type), "fixture")
        texts += [c.content for c in chunk_document(document)]
    return texts


@pytest.mark.slow  # loads two Kiwi models and parses ~15 documents
def test_without_multi_dict_the_search_terms_are_identical() -> None:
    """Pins the memory saving: Kiwi without its multi-word dictionary uses ~150 MB less and must
    give EXACTLY the same terms on our documents. If a kiwipiepy upgrade changes that, this fails
    and we decide again (stored content_morphs and queries must keep using the same terms)."""
    texts = _fixture_texts()
    assert len(texts) > 100  # the real corpus, not a few sentences
    with_multi = load_analyzer(load_multi_dict=True)
    without = load_analyzer(load_multi_dict=False)
    for text in texts:
        expected = list(korean._terms(with_multi.kiwi.tokenize(text), with_multi.compound_parts))
        actual = list(korean._terms(without.kiwi.tokenize(text), without.compound_parts))
        assert actual == expected, text[:80]


def test_the_shared_analyzer_follows_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[bool] = []
    monkeypatch.setattr(korean, "_analyzer", None)
    monkeypatch.setattr(korean, "load_analyzer", lambda **kw: calls.append(kw["load_multi_dict"]) or "analyzer")
    korean.get_analyzer()
    assert calls == [False]  # the default: KIWI_LOAD_MULTI_DICT=false
