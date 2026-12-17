"""What the FakeProvider "says" for the career assistant (LLM_MODE=fake, Feature 5).

Simple rules that read the same prompt as a real model: lines "L12 [career] text", headings and
bullets. So the offline tests run the real pipeline with any resume, not only with one sample.
It cannot see, so every posting screenshot shows BACKEND_POSTING.
"""

import json
import re
from typing import Any

BACKEND_POSTING = """백엔드 개발자 채용
회사: 가상페이

담당 업무
- 결제 API 설계와 개발
- 대용량 트래픽 처리와 성능 개선

자격 요건
- 경력 3년 이상의 백엔드 개발 경험
- Python 또는 Java 개발 경험
- FastAPI 또는 Django 사용 경험
- PostgreSQL 등 관계형 데이터베이스 사용 경험
- Docker 컨테이너 환경 경험
- 학사 이상
- 원활한 의사소통 능력

우대 사항
- Kafka 기반 이벤트 처리 경험
- 쿠버네티스 운영 경험
- AWS 클라우드 경험
- 결제 도메인 경험

문의: 채용담당 02-123-4567, recruit@example.com"""

_LINE = re.compile(r"^L(\d+) \[(\w+)\] (.*)$", re.M)
_PERIOD = re.compile(r"(?:[A-Z][a-z]{2} )?\d{4}(?:\.\d{1,2})?\s*[~-]\s*(?:현재|Present|(?:[A-Z][a-z]{2} )?\d{4}(?:\.\d{1,2})?)")
_HEADING = re.compile(r"^(?:담당|주요)\s*업무|^(?:자격|필수)\s*요건|^우대|responsibilities|requirements|preferred|nice to have", re.I)


def _after(text: str, label: str, end: str = "\n\n") -> str:
    body = text.split(label, 1)[1] if label in text else ""
    return body.split(end, 1)[0]


def _lines(user: str) -> list[tuple[int, str, str]]:
    return [(int(n), section, text) for n, section, text in _LINE.findall(user)]


def resume_extraction(user: str) -> dict[str, Any]:
    result: dict[str, list[Any]] = {k: [] for k in ("education", "career", "projects", "skills", "certificates", "languages")}
    previous = ""
    for n, section, raw in _lines(user):
        bullet = bool(re.match(r"^[•\-*]\s", raw))
        text = re.sub(r"^[•\-*]\s*", "", raw)
        heading, previous = section != previous, section  # the first line of a section is its heading
        if heading or section not in result:
            continue
        if section == "career":
            if period := _PERIOD.search(text):
                parts = [p.strip() for p in re.split(r"\||,", text[: period.start()]) if p.strip()]
                result["career"].append({"company": parts[0], "role": parts[1] if len(parts) > 1 else "", "period": period[0], "achievements": [], "lines": [n]})
            elif result["career"]:
                result["career"][-1]["achievements"].append(text)
                result["career"][-1]["lines"].append(n)
        elif section == "projects":
            # The lists of Word and HWP lose their bullets: a sentence belongs to the project above it.
            if result["projects"] and (bullet or re.search(r"(?:습니다|명)\.?$", text)):
                result["projects"][-1]["results"].append(text)
                result["projects"][-1]["lines"].append(n)
            else:
                result["projects"].append({"name": re.sub(r"\s*\(.*\)$", "", text), "results": [], "lines": [n]})
        elif section == "skills":
            result["skills"] += [s.strip() for s in text.split(",")]
        else:
            result[section].append({"text": text, "lines": [n]})
    return result


def posting_extraction(user: str) -> dict[str, Any]:
    text = user.split("JOB POSTING:\n", 1)[-1]
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    result: dict[str, Any] = {"title": lines[0] if lines else "", "company": "", "duties": [], "requirements": [], "min_years": None}
    part = ""
    for line in lines:
        if company := re.match(r"(?:회사|company)\s*:\s*(.+)", line, re.I):
            result["company"] = company[1]
        elif _HEADING.search(line) and not line.startswith("-"):
            part = "duties" if re.search(r"업무|responsib", line, re.I) else "preferred" if re.search(r"우대|prefer|nice", line, re.I) else "required"
        elif line.startswith("-") or line.startswith("•"):
            item = line.lstrip("-• ").strip()
            if part == "duties":
                result["duties"].append(item)
            elif part:
                # "Triton Inference Server": capitalized words in a row are the name of one tool.
                named = re.findall(r"[A-Z][\w.+#]*(?: [A-Z][\w.+#]*)+", item)
                result["requirements"].append({"text": item, "required": part == "required", "skills": named, "match": "any" if re.search(r"또는|\bor\b", item) else "all"})
            if part == "required" and (years := re.search(r"(\d+)\s*년|(\d+)\+? years", item)):
                result["min_years"] = int(years[1] or years[2])
    return result


def letter_feedback(user: str) -> dict[str, Any]:
    items = re.findall(r'<item id="(\w+)" title="([^"]*)" limit="(\d*)">\n(.*?)\n</item>', user, re.S)
    return {"items": [{
        "id": id_, "good_ko": "경험을 자신의 말로 설명한 점이 좋습니다.", "good_en": "It is good that you explain the experience in your own words.",
        "improve_ko": "결과를 숫자로 보여 주고 공고의 업무와 연결하세요.", "improve_en": "Show the result with a number and connect it to the duties in the posting.",
        "rewrite": f"{text.splitlines()[0]} [구체적 수치 입력]",
    } for id_, _, _, text in items]}


def career_advice(user: str) -> dict[str, Any]:
    gaps = json.loads(_after(user, "NOT MET:\n") or "[]")
    line = next((x for x in _lines(user) if x[1] == "career" and re.match(r"^[•-]", x[2]) and not re.search(r"\d", x[2])), None)
    improvements = [{
        "kind": "numbers", "title_ko": "성과를 숫자로 보여 주세요", "title_en": "Show the result with a number",
        "detail_ko": "이 문장에는 결과가 없습니다. 얼마나 좋아졌는지 적으세요.", "detail_en": "This line has no result. Say how much better it became.",
        "refs": [f"L{line[0]}"], "example": f"{line[2].lstrip('•- ').rstrip('.')} ([구체적 수치 입력])",
    }] if line else []
    return {"gaps": [{
        "id": g["id"], "show_ko": f"{', '.join(g['missing'])} 경험이 있다면 관련 프로젝트 문장에 직접 적으세요.",
        "show_en": f"If you have used {', '.join(g['missing'])}, name it in the sentence about that project.",
        "learn_ko": f"{', '.join(g['missing'])}로 작은 예제를 만들고 README와 함께 공개하세요.",
        "learn_en": f"Build a small example with {', '.join(g['missing'])} and publish it with a README.",
    } for g in gaps], "improvements": improvements}


def interview_questions(system: str, user: str) -> dict[str, Any]:
    lines = [x for x in _lines(user) if x[1] in ("career", "projects") and len(x[2]) > 15]
    portfolio = re.findall(r"^((?:repo|site|pdf)\d+:\S+) \(([^)]*)\)", _after(user, "PORTFOLIO:\n"), re.M)
    outline = 'always ""' not in system
    found = []
    for n, _, text in lines[:5]:
        short = text.lstrip("•- ")[:80]
        found.append(("project", f"\"{short}\" 작업에서 가장 어려웠던 점은 무엇이었습니까?", f'What was the hardest part of "{short}"?', [f"L{n}"], short))
    for ref, title in portfolio[:3]:
        found.append(("project", f"'{title}' 프로젝트의 구조를 왜 그렇게 설계했습니까?", f"Why did you design '{title}' the way it is?", [ref], title))
    for ko, en in (("팀에서 의견이 달랐던 경험을 말씀해 주세요.", "Tell me about a disagreement in your team."), ("일정이 늦어졌던 경험과 대응을 말씀해 주세요.", "Tell me about a delay and what you did."),
                   ("피드백을 받고 바꾼 점을 말씀해 주세요.", "Tell me what you changed after feedback.")):
        found.append(("behavioral", ko, en, [], ""))
    found.append(("company", "이 공고의 업무 중 가장 기여할 수 있는 일은 무엇입니까?", "Which duty in this posting could you help with most?", [], ""))
    for gap in json.loads(_after(user, "NOT MET:\n") or "[]")[:2]:
        names = ", ".join(gap["missing"] or [gap["text"]])
        found.append(("gap", f"{names}이(가) 필요한 업무를 맡으면 어떻게 준비하시겠습니까?", f"How would you prepare for work that needs {names}?", [], ""))
    return {"questions": [{
        "group": group, "question_ko": ko, "question_en": en, "why_ko": "실제 경험의 깊이를 확인하려는 질문입니다.", "why_en": "It checks how deep the real experience is.",
        "good_ko": "상황, 행동, 결과를 구체적으로 설명합니다.", "good_en": "The situation, the action and the result, in concrete terms.",
        "outline_ko": f"1) 상황: {basis or '[경험 입력]'} 2) 내가 한 일: [맡은 역할 입력] 3) 결과: [구체적 수치 입력]" if outline else "",
        "outline_en": f"1) Situation: {basis or '[your experience]'} 2) What I did: [your role] 3) Result: [add a number]" if outline else "", "refs": refs,
    } for group, ko, en, refs, basis in found]}


def hiring_summary(user: str) -> dict[str, Any]:
    results = json.loads(_after(user, "RULE RESULTS:\n") or "[]")
    cited = next((x for x in _lines(user) if x[1] == "career" and len(x[2]) > 20), None)
    return {
        "summary_ko": "지원자는 이력서에 적힌 업무 경험이 있으며, 공고의 일부 요건을 충족합니다.", "summary_en": "The applicant has the work experience listed in the resume and meets some of the requirements.",
        "strengths": [{"ko": cited[2].lstrip("•- "), "en": f"From the resume: {cited[2].lstrip('•- ')}", "refs": [f"L{cited[0]}"]}] if cited else [],
        "gaps": [{"ko": f"{r['text']}: 이력서에서 확인되지 않습니다.", "en": f"{r['text']}: not shown in the resume.", "refs": []} for r in results if r["status"] == "missing"][:3],
    }


def portfolio_rubric(user: str) -> dict[str, Any]:
    projects = re.findall(r'<project id="(\w+)" kind="(\w+)" title="([^"]*)".*?</project>', user, re.S)
    bodies = re.findall(r"<project .*?</project>", user, re.S)
    result: dict[str, Any] = {"projects": [], "strengths": [], "improvements": [], "recommendations": []}
    for (id_, _, title), body in zip(projects, bodies, strict=True):
        refs = re.findall(r'<source id="([^"]+)">', body)[:1]
        good = body.count(": good")
        result["projects"].append({"id": id_, "scores": [
            {"criterion": c, "score": min(5, 2 + good // 3), "comment_ko": "자료에서 확인한 내용을 기준으로 평가했습니다.", "comment_en": "Judged by what the sources show.", "refs": refs}
            for c in ("impact", "depth", "relevance", "documentation", "completeness", "ownership")]})
        if good >= 5:
            result["strengths"].append({"ko": f"{title}은(는) 목적과 사용 방법을 잘 설명합니다.", "en": f"{title} explains its purpose and how to use it well.", "refs": refs})
        else:
            result["improvements"].append({"ko": f"{title}은(는) 무엇을 해결하는지 알기 어렵습니다.", "en": f"It is hard to see what {title} solves.", "refs": refs})
    result["summary_ko"], result["summary_en"] = "공개된 자료를 기준으로 강점과 보완할 점을 정리했습니다.", "Here are the strong points and what to improve, based on the public material."
    return result


_SOURCE = re.compile(r'<source id="([^"]+)">(.*?)</source>', re.S)
_TOPICS = ((("부족", "missing", "gap"), "gap."), (("점수", "score"), "match.total"), (("면접", "interview"), "question."), (("경력", "experience", "years"), "match.experience"))


def career_answer(system: str, user: str) -> dict[str, Any]:
    sources = dict(_SOURCE.findall(user))
    question = user.split("QUESTION:", 1)[-1].lower()
    prefix = next((p for words, p in _TOPICS if any(w in question for w in words)), None)
    cited = next((s for s in sources if prefix and s.startswith(prefix)), None)
    if cited is None:
        return {"found": False, "answer": "", "citations": []}
    fact = " ".join(sources[cited].split())[:300]
    return {"found": True, "answer": f"According to your report: {fact}" if "ANSWER LANGUAGE: English" in system else f"보고서에 따르면 {fact}", "citations": [cited]}


# schema name -> rule(system, user)
CAREER_RULES = {
    "ResumeExtraction": lambda s, u: resume_extraction(u), "PostingExtraction": lambda s, u: posting_extraction(u),
    "PictureText": lambda s, u: {"text": BACKEND_POSTING}, "LetterFeedback": lambda s, u: letter_feedback(u),
    # The second try for a refused rewrite: the person's own text again.
    "LetterRewrites": lambda s, u: {"items": [{"id": i, "rewrite": text} for i, text in
                                              re.findall(r'<item id="(c\d+)"[^>]*>\nITEM: (.*?)\nREWRITE: ', u, re.S)]},
    "CareerAdvice": lambda s, u: career_advice(u), "InterviewQuestions": interview_questions, "HiringSummary": lambda s, u: hiring_summary(u),
    "PortfolioRubric": lambda s, u: portfolio_rubric(u), "CareerAnswer": career_answer,
}  # fmt: skip
