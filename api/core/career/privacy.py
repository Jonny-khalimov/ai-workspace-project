"""Personal data out, BEFORE any AI call. Plain rules, no AI: the text must not leave this process first.

    always          name, phone, email, address, 주민등록번호, birth date, age, family, links, photo
                    (a photo never gets this far: our parsers only return text), and every labelled
                    detail such as "성별: 남", "혼인여부: 미혼", "종교: ..."
    blind=True      also the whole block above the first heading, the same details without a label
    (the HR tool)   ("군필", "기혼"; military service tells the sex), the NAMES of schools, and the
                    years in 학력 (they tell the age)

What a school line keeps is the LEVEL and the subject: "서울가상대학교 컴퓨터공학과 학사" becomes
"[대학교] 컴퓨터공학과 학사", because a posting may ask for a degree but never for a school.

`identity` (name, contact, links) goes back to the caller: the public page drops it, the HR tool keeps
it in its own table. Everything else that is removed is NOT returned and NOT stored.
"""

import re
import unicodedata
from dataclasses import dataclass, field

from core.career.schemas import Line, Section
from core.ingestion.models import ParsedDocument
from core.security.pii import mask_document_ids

NAME = "[이름]"
REMOVED = "[삭제]"

# --- labels: "성별: 남", "| 성별 | 남 |" -----------------------------------------------------------

_NAME_LABELS = r"성\s*명|이\s*름|한\s*글\s*이\s*름|영\s*문\s*이\s*름|영문명|지원자명|한글|한문|한자|영문|name|full name"
_CONTACT_LABELS = (
    r"생\s*년\s*월\s*일|생\s*일|출생(?:년도|연도)?|연\s*령|나\s*이|만\s*나이|주민\s*등록\s*번호|주민번호|외국인\s*등록\s*번호|여권\s*번호"
    r"|주\s*소|현\s*주소|거주지|연\s*락\s*처|전화(?:\s*번호)?|휴대\s*폰(?:\s*번호)?|휴대\s*전화|핸드폰|비상\s*연락처|이메일|e-?mail|메일"
    r"|가족\s*(?:사항|관계)?|부모|부친|모친|배우자|자녀|형제|호주|사진"
    r"|date of birth|birth\s*(?:date|day)|dob|age|address|phone(?: number)?|mobile|tel|contact|family|parents|children|spouse|photo"
)
_BLIND_LABELS = (
    r"성\s*별|결혼(?:\s*여부)?|혼인(?:\s*여부)?|기혼|미혼|출신\s*지(?:역)?|본\s*적|고\s*향|등록\s*기준지|국\s*적|종\s*교|신\s*앙"
    r"|신\s*장|키|체\s*중|몸무게|혈액형|시\s*력|신체\s*(?:조건|사항)|병\s*역(?:\s*사항)?|군\s*필(?:\s*여부)?|군\s*별|장애(?:\s*(?:여부|등급))?|보훈(?:\s*(?:여부|대상))?"
    r"|재\s*산|주거\s*(?:형태|사항)|건강(?:\s*상태)?|병\s*력|임신(?:\s*여부)?|정당|노조"
    r"|gender|sex|marital(?: status)?|married|single|nationality|hometown|place of birth|birthplace|religion|height|weight"
    r"|blood type|military(?: service)?|disability|pregnan\w*|health"
)
_is_name_label = re.compile(rf"^\s*(?:{_NAME_LABELS})\s*[:：]?\s*$", re.I)
_is_contact_label = re.compile(rf"^\s*(?:{_CONTACT_LABELS})\s*[:：]?\s*$", re.I)
_is_blind_label = re.compile(rf"^\s*(?:{_BLIND_LABELS})\s*[:：]?\s*$", re.I)
_name_pair = re.compile(rf"^\s*(?:{_NAME_LABELS})\s*(?:\([^)]*\))?\s*[:：]\s*(?P<value>.+)$", re.I)
_contact_pair = re.compile(rf"^\s*(?:{_CONTACT_LABELS})\s*(?:\([^)]*\))?\s*[:：]\s*\S.*$", re.I)
_blind_pair = re.compile(rf"^\s*(?:{_BLIND_LABELS})\s*(?:\([^)]*\))?\s*[:：]\s*\S.*$", re.I)

# "a@b.c Date of birth: 1995": a label in the middle of a line starts a new piece.
_before_label = re.compile(rf"\s+(?=(?:{_NAME_LABELS}|{_CONTACT_LABELS}|{_BLIND_LABELS})\s*[:：])", re.I)

# --- values without a label -----------------------------------------------------------------------

_URL = re.compile(r"(?i)\b(?:https?://|www\.)[^\s|<>\"')\]]+|\b(?:github|gitlab|linkedin|notion|velog|behance|dribbble)"
                  r"\.(?:com|io|site|so|net)/[^\s|<>\"')\]]*|\b[\w-]+\.(?:github\.io|notion\.site|tistory\.com|vercel\.app)\b[^\s|<>\"')\]]*")
_EMAIL = re.compile(r"[\w.%+-]+(?:\*{2,})?@[\w.-]+\.[A-Za-z]{2,}")
_BIRTH = re.compile(r"(?:\b|(?<=[가-힣\s(]))(?:19[3-9]\d|200\d|201\d)\s*[년.\-/]\s*\d{1,2}\s*[월.\-/]\s*\d{1,2}\s*일?\s*생?|(?:19[3-9]\d|200\d)\s*년\s*생|\b\d{2}\s*년\s*생")
_RRN = re.compile(r"(?<!\d)\d{6}\s*[-–]\s*[0-9*●]{7}(?!\d)")  # also with an impossible date: never let one through
_AGE = re.compile(r"(?:만\s*)?\d{2}\s*세(?![기트대])|\b\d{2}\s*(?:years old|yrs? old|y/o)\b|\baged? \d{2}\b", re.I)
_ADDRESS = re.compile(
    r"(?:(?:서울|부산|대구|인천|광주|대전|울산|세종)(?:특별자치시|특별시|광역시|시)?|(?:경기|강원|충청[남북]|충[남북]|전라[남북]|전[남북]|경상[남북]|경[남북]|제주)(?:특별자치도|도)?)"
    r"\s+[가-힣]+(?:시|군|구)(?:\s+[가-힣0-9·]+(?:시|군|구|읍|면|동|리|로|길|가))+(?:\s*\d+(?:-\d+)?(?:번지|번길|길)?)?(?:[\s,]*[가-힣0-9]*(?:아파트|빌라|오피스텔)?\s*\d*동?\s*\d+호)?"
)
_BLIND_VALUES = re.compile(
    r"(?<![가-힣])(?:남성|여성|남자|여자|기혼|미혼|군필|미필|육군|해군|공군|해병대|만기\s*전역|병장\s*(?:만기)?\s*(?:전역|제대)?|기독교|천주교|불교|원불교)(?![가-힣]{2})"
    r"|(?<![가-힣])[가-힣]{2,6}\s*출신(?![가-힣]*학)|\b(?:male|female|unmarried|married|divorced|christian|buddhist|catholic|muslim)\b", re.I)

# Longest names first: 대학원 before 대학교, 전문대학 before 대학.
_SCHOOL_KO = re.compile(r"(?:[가-힣A-Za-z·]+\s?){0,1}?[가-힣A-Za-z·]+(?P<kind>대학원|전문대학교?|대학교|고등학교|과학고|외고|대학|여고|공고|상고|여대)(?:교)?(?:\s*\([가-힣]+캠퍼스\)|\s*[가-힣]+캠퍼스)?")
_SCHOOL_EN = re.compile(r"\b(?:[A-Z][\w&.'-]*\s+){1,5}(?P<kind>University|College|Institute of Technology|High School)(?:\s+of(?:\s+[A-Z][\w&.'-]*){1,4})?(?:,\s*[A-Z][a-z]+)?"
                        r"|\b(?P<kind2>University) of(?:\s+[A-Z][\w&.'-]*){1,4}|\b(?:KAIST|POSTECH|UNIST|GIST|DGIST|MIT|SNU)\b|(?:카이스트|포스텍|유니스트|지스트)")
_KIND = {"대학원": "[대학원]", "전문대학": "[전문대학]", "전문대학교": "[전문대학]", "고등학교": "[고등학교]", "과학고": "[고등학교]",
         "외고": "[고등학교]", "여고": "[고등학교]", "공고": "[고등학교]", "상고": "[고등학교]", "High School": "[고등학교]"}
_YEARS_IN_EDUCATION = re.compile(
    r"(?:19|20)\d{2}\s*(?:[년.\-/]\s*\d{1,2}(?!\d)\s*월?\.?)?(?:\s*[~∼–-]\s*(?:(?:19|20)\d{2}\s*(?:[년.\-/]\s*\d{1,2}(?!\d)\s*월?\.?)?|현재|재학|present))?"
    r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\[기간\]", re.I)
_CLASS_OF = re.compile(r"\b\d{2}\s*학번")

# --- sections -------------------------------------------------------------------------------------

_HEADINGS: tuple[tuple[str, Section | None], ...] = (
    (r"가족\s*(?:사항|관계)|family(?: background)?|personal (?:details|information)|인적\s*사항|개인\s*정보|기본\s*(?:정보|사항)|신상\s*정보|병역(?:\s*사항)?|신체\s*사항", None),
    (r"자기\s*소개서?|cover letter|지원\s*동기|성장\s*과정|입사\s*후\s*포부", "letter"),
    (r"(?:경력|근무|직무|실무)\s*(?:사항|경력|경험|내역|기술서?)?|work\s*experience|(?:professional )?experience|employment(?: history)?|career(?: history)?", "career"),
    (r"(?:주요|개인|팀|사이드|토이)?\s*(?:프로젝트|projects?)(?:\s*(?:경험|사항|이력))?|(?:personal|side|key|selected) projects", "projects"),
    (r"(?:보유|사용|핵심)?\s*(?:기술|스킬)(?:\s*(?:스택|사항|역량))?|(?:technical )?skills?(?: ?(?:&|and) ?tools)?|tech(?:nical|nology)?\s*stack", "skills"),
    (r"학력(?:\s*사항)?|education(?:al background)?|academic background", "education"),
    (r"자격(?:증|\s*사항|\s*면허)?(?:\s*(?:및|/|·)\s*(?:수상|면허|어학))?|certificat(?:es?|ions?)|수상(?:\s*(?:경력|내역|이력))?|awards?", "certificates"),
    (r"어학(?:\s*(?:능력|성적|사항))?|외국어(?:\s*능력)?|languages?", "languages"),
    (r"링크|포트폴리오(?:\s*링크)?|links?|portfolio", "links"),
    (r"자기\s*pr|한\s*줄\s*소개|소개|요약|summary|profile|about(?: me)?|기타(?:\s*사항)?|교육(?:\s*(?:이수|사항))?|대외\s*활동|활동", "other"),
)
_HEADING = [(re.compile(rf"^[\s\d.()\[\]【】<>■□▶●◆◎○※#*-]*(?:{p})[\s:：\[\]【】<>■□#*-]*$", re.I), section) for p, section in _HEADINGS]
PRIVATE_SECTION = re.compile(r"가족|family|병역|신체", re.I)
_PRIVATE_LIMIT = 12  # lines: a wrong guess must not swallow half of a resume


def heading_section(text: str) -> tuple[bool, Section | None]:
    """(is it a heading?, its section). None = a block of personal details."""
    if len(text) <= 40:
        for pattern, section in _HEADING:
            if pattern.match(text):
                return True, section
    return False, None


@dataclass
class Identity:
    """Who the resume is about. Never sent to a model and never logged."""

    name: str | None = None
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


@dataclass
class MaskedResume:
    lines: list[Line]
    identity: Identity
    removed: list[str]  # kinds only ("age", "family"), for the UI: never the values


# --- name -----------------------------------------------------------------------------------------

_TITLE = r"이\s*력\s*서|경\s*력\s*기\s*술\s*서|자\s*기\s*소\s*개\s*서|입\s*사\s*지\s*원\s*서|포\s*트\s*폴\s*리\s*오|resume|résumé|cv|curriculum vitae|portfolio"
_KO_NAME = re.compile(r"^[가-힣](?:\s?[가-힣]){1,3}$")
_EN_NAME = re.compile(r"^[A-Z][a-z]+(?:[\s-][A-Z][a-z]*\.?){1,3}$")
_NOT_NAMES = re.compile(r"개발자|엔지니어|디자이너|기획자|마케터|매니저|담당|지원|경력|학력|기술|소개|인적|프로젝트|developer|engineer|designer|manager|resume|summary|profile|skills", re.I)


def _as_name(value: str) -> str | None:
    value = re.sub(rf"(?i)\(.*?\)|\b(?:{_TITLE})\b|{_TITLE}", " ", value)
    value = re.sub(r"[\s_\-–|·:：]+", " ", value).strip()
    if _NOT_NAMES.search(value):
        return None
    return value if _KO_NAME.match(value) or _EN_NAME.match(value) else None


def find_name(lines: list[str]) -> str | None:
    """A labelled name anywhere, else a line among the first five that is only a name."""
    for line in lines:
        for cell in line.split(" | "):
            if (match := _name_pair.match(cell)) and (name := _as_name(re.split(r"[/,(]", match["value"])[0])):
                return name
    for line in lines[:5]:
        for cell in (line, *re.split(r"\s+[|/–-]\s+", line)):
            if name := _as_name(cell):
                return name
    return None


def _name_pattern(name: str) -> re.Pattern[str]:
    if re.search(r"[가-힣]", name):
        syllables = name.replace(" ", "")
        body = r"\s?".join(map(re.escape, syllables))
        return re.compile(rf"(?<![가-힣]){body}" if len(syllables) > 2 else rf"(?<![가-힣]){body}(?![가-힣]{{2}})")
    words = name.split()
    both = r"[\s,.-]+".join(map(re.escape, words))
    turned = r"[\s,.-]+".join(map(re.escape, reversed(words)))
    parts = "|".join(re.escape(w) for w in words if len(w) >= 3)
    return re.compile(rf"(?i:\b(?:{both}|{turned})\b)" + (rf"|\b(?:{parts})\b" if parts else ""))


# --- tables and lines -----------------------------------------------------------------------------


def _is_label(cell: str) -> bool:
    return bool(_is_name_label.match(cell) or _is_contact_label.match(cell) or _is_blind_label.match(cell))


def _table_lines(markdown: str) -> list[str]:
    """Rows of a Markdown table as text. Personal details are often a table: "| 성명 | 홍길동 | 성별 | 남 |"
    becomes "성명: 홍길동 | 성별: 남", and a header row of labels is joined with the row below it."""
    rows = [[c.strip() for c in r.strip().strip("|").split("|")] for r in markdown.splitlines() if r.strip()]
    rows = [r for r in rows if not all(re.fullmatch(r":?-{2,}:?", c) or not c for c in r)]
    result: list[str] = []
    header: list[str] | None = None
    for row in rows:
        filled = [c for c in row if c]
        if len(filled) >= 2 and all(_is_label(c) for c in filled):
            header = row
            continue
        if header is not None and len(header) == len(row):
            result.append(" | ".join(f"{h}: {c}" if h else c for h, c in zip(header, row, strict=True) if c))
            continue
        header = None
        cells: list[str] = []
        i = 0
        while i < len(row):
            if _is_label(row[i]) and i + 1 < len(row):
                if row[i + 1]:
                    cells.append(f"{row[i].rstrip(':： ')}: {row[i + 1]}")
                i += 2
            else:
                if row[i]:
                    cells.append(row[i])
                i += 1
        if cells:
            result.append(" | ".join(cells))
    return result


def raw_lines(doc: ParsedDocument) -> list[tuple[str, int | None]]:
    lines: list[tuple[str, int | None]] = []
    for block in doc.blocks:
        texts = _table_lines(block.text) if block.type == "table" else block.text.splitlines()
        for text in texts:
            text = re.sub(r"[ \t]+", " ", unicodedata.normalize("NFC", text)).strip()
            if text:
                lines.append((text, block.page_number))
    return lines


def _split_cells(text: str) -> list[str]:
    """Pieces that may each be one "label: value" pair."""
    parts = re.split(r"\s+[|·/]\s+|\s{2,}|,\s+(?=[가-힣A-Za-z ]{1,16}\s*[:：])", text)
    return [piece for part in parts for piece in _before_label.split(part)]


class _Masker:
    def __init__(self, name: str | None, *, blind: bool) -> None:
        self.blind = blind
        self.identity = Identity(name=name)
        self.name = _name_pattern(name) if name else None
        self.removed: dict[str, None] = {}

    def _drop(self, pattern: re.Pattern[str], replacement: str, text: str, kind: str) -> str:
        new, count = pattern.subn(replacement, text)
        if count:
            self.removed[kind] = None
        return new

    def _link(self, match: re.Match[str]) -> str:
        url = match.group(0).rstrip(".,;")
        if url not in self.identity.links:
            self.identity.links.append(url)
        self.removed["links"] = None
        return f"[링크 {self.identity.links.index(url) + 1}]"

    def _school(self, match: re.Match[str]) -> str:
        self.removed["school"] = None
        groups = match.groupdict()
        kind = groups.get("kind") or groups.get("kind2") or ""
        return _KIND.get(kind, "[대학교]")

    def line(self, text: str, section: Section) -> str:
        cells = []
        for cell in _split_cells(text):
            if _contact_pair.match(cell):
                self.removed["contact"] = None
                self._remember(cell)
                continue
            if _name_pair.match(cell) and _is_name_label.match(cell.split(":")[0].split("：")[0]):
                self.removed["name"] = None
                continue
            if _blind_pair.match(cell):
                self.removed["protected"] = None
                continue
            cells.append(cell)
        text = " | ".join(c for c in cells if c.strip())
        self._remember(text)
        text = _EMAIL.sub("[이메일]", text)
        text = _URL.sub(self._link, text)
        text = mask_document_ids(_RRN.sub(REMOVED, text))
        if self.name:
            text = self._drop(self.name, NAME, text, "name")
        text = self._drop(_ADDRESS, REMOVED, text, "address")
        if section in ("header", "other", "letter"):  # elsewhere a full date is the date of a job or a certificate
            text = self._drop(_BIRTH, REMOVED, text, "birth")
        text = self._drop(_AGE, REMOVED, text, "birth")
        if self.blind:
            text = _SCHOOL_KO.sub(self._school, text)
            text = _SCHOOL_EN.sub(self._school, text)
            text = self._drop(_BLIND_VALUES, REMOVED, text, "protected")
            text = self._drop(_CLASS_OF, REMOVED, text, "birth")
            if section == "education":
                text = self._drop(_YEARS_IN_EDUCATION, "[기간]", text, "birth")
        return re.sub(r"\s+", " ", re.sub(r"\s*\|[\s|]*", " | ", text)).strip(" |")

    def _remember(self, text: str) -> None:
        for email in _EMAIL.findall(text):
            if email not in self.identity.emails:
                self.identity.emails.append(email)
        for phone in re.findall(r"(?<![\d-])0\d{1,2}[-.\s]?\d{3,4}[-.\s]?\d{4}(?![\d-])", text):
            if phone not in self.identity.phones:
                self.identity.phones.append(phone)


def mask_lines(raw: list[tuple[str, int | None]], *, blind: bool, section: Section = "header",
               name: str | None = None) -> MaskedResume:
    """`section`: where the text starts ("letter" for a 자기소개서). `name`: known from another file."""
    name = name or (find_name([t for t, _ in raw]) if section == "header" else None)
    masker = _Masker(name, blind=blind)
    lines: list[Line] = []
    private = 0  # lines left in a "가족사항" block
    for text, page in raw:
        is_heading, found = heading_section(text)
        if is_heading:
            if found is None:
                private = _PRIVATE_LIMIT if PRIVATE_SECTION.search(text) else 0
                if private:
                    masker.removed["family" if re.search(r"가족|family", text, re.I) else "protected"] = None
                section = "header"
                continue  # "인적사항" says nothing, and "가족사항" goes with its content
            private = 0
            section = found
        elif private:
            private -= 1
            masker._remember(text)
            continue
        masked = masker.line(text, section)
        # Nothing but placeholders left: the line is gone, and nobody can see that something was there.
        if re.sub(r"\[(?:이름|삭제|이메일|PHONE|ID|ACCOUNT|기간)\]|[\W\d_]", "", masked) or "[링크" in masked:
            lines.append(Line(n=len(lines) + 1, text=masked, section=section, page=page))
    if blind and any(line.section in ("career", "projects", "skills", "education") for line in lines):
        # The top of a resume is who somebody is, not what they can do.
        lines = [line.model_copy(update={"n": n}) for n, line in enumerate((x for x in lines if x.section != "header"), start=1)]
    return MaskedResume(lines=lines, identity=masker.identity, removed=list(masker.removed))


def mask_resume(doc: ParsedDocument, *, blind: bool) -> MaskedResume:
    return mask_lines(raw_lines(doc), blind=blind)


def mask_text(text: str, *, name: str | None = None, blind: bool = False) -> str:
    """Free text (자기소개서, a question): the same rules, line by line."""
    masker = _Masker(name, blind=blind)
    return "\n".join(masker.line(line, "letter") if line.strip() else "" for line in text.splitlines())


# --- output check ---------------------------------------------------------------------------------

_PROTECTED_WORDS = re.compile(
    r"성별|남성|여성|남자|여자|나이|연령|\d{2}\s*세(?![기트대])|[2-6]0대(?=\s*(?:초반|중반|후반|남|여|우대|이하|이상|지원|만|의?\s*$))|젊은|생년|\d{2}\s*년생|기혼|미혼|결혼|혼인|배우자|자녀|임신|출산|육아"
    r"|출신\s*지|(?:서울|부산|대구|인천|광주|대전|울산|세종|경기|강원|충[청남북]|전[라남북]|경[상남북]|제주|호남|영남|수도권|지방)[도시]?\s*출신|고향|출신\s*학교|출신\s*대학|명문|종교|기독교|불교|천주교|국적|병역|군필|외모|용모|체중|신장\s*\d|장애인|장애\s*(?:여부|등급)|가족\s*(?:관계|사항)|부모님"
    r"|[가-힣]{2,}대학교|\b(?:gender|male|female|woman|man|age|aged|years old|young|married|marital|pregnan\w*|religio\w*"
    r"|hometown|nationality|ethnic\w*|racial|disabilit\w*|military service|prestigious|his|her|he|she)\b", re.I)


def mentions_protected(text: str) -> bool:
    """For texts that the AI wrote about an applicant: such a text is dropped, never shown."""
    return bool(_PROTECTED_WORDS.search(text))
