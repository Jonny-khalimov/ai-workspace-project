from pathlib import Path

from core.career.legal import get_legal

API = Path(__file__).parents[2]


def test_every_rule_has_an_official_source_and_both_languages() -> None:
    legal = get_legal()
    assert all(s.url.startswith("https://www.law.go.kr/") for s in legal.sources.values())
    for id_, rule in legal.rules.items():
        assert rule.articles and rule.enforced_by and rule.text.ko and rule.text.en, id_


def test_the_rules_that_name_code_name_code_that_exists() -> None:
    sql = "\n".join(p.read_text() for p in (API.parent / "supabase" / "migrations").glob("*career*.sql"))
    assert "purge_expired_applicants" in sql and "consent_confirmed_by" in sql
    for rule in get_legal().rules.values():
        for word in rule.enforced_by.replace(",", " ").split():
            if word.startswith("core/") and word.endswith(".py"):
                assert (API / word).is_file(), word
