"""Extract resumes and organize resume and job description content."""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf as fitz
from pydantic import BaseModel, Field

RESUME_SECTIONS = (
    "Personal Information",
    "Summary / Objective",
    "Education",
    "Skills",
    "Projects",
    "Experience / Internships",
    "Certifications",
    "Achievements",
)

_SECTION_ALIASES = {
    "personal information": "Personal Information",
    "contact": "Personal Information",
    "contact information": "Personal Information",
    "summary": "Summary / Objective",
    "professional summary": "Summary / Objective",
    "profile": "Summary / Objective",
    "objective": "Summary / Objective",
    "career objective": "Summary / Objective",
    "education": "Education",
    "academic background": "Education",
    "skills": "Skills",
    "technical skills": "Skills",
    "core competencies": "Skills",
    "projects": "Projects",
    "personal projects": "Projects",
    "experience": "Experience / Internships",
    "work experience": "Experience / Internships",
    "professional experience": "Experience / Internships",
    "internships": "Experience / Internships",
    "internship experience": "Experience / Internships",
    "experience / internships": "Experience / Internships",
    "certifications": "Certifications",
    "certificates": "Certifications",
    "achievements": "Achievements",
    "awards": "Achievements",
}

_JD_SECTION_ALIASES = {
    "required skills": "required_skills",
    "requirements": "required_skills",
    "required": "required_skills",
    "technical requirements": "required_skills",
    "skills required": "required_skills",
    "must have": "required_skills",
    "must-have skills": "required_skills",
    "required qualifications": "qualifications",
    "qualifications": "qualifications",
    "minimum qualifications": "qualifications",
    "what we are looking for": "qualifications",
    "what we're looking for": "qualifications",
    "what you bring": "qualifications",
    "what you will bring": "qualifications",
    "what you'll bring": "qualifications",
    "preferred skills": "preferred_skills",
    "preferred qualifications": "preferred_skills",
    "nice to have": "preferred_skills",
    "skills and qualifications": "qualifications",
    "requirements and qualifications": "qualifications",
    "responsibilities": "responsibilities",
    "key responsibilities": "responsibilities",
    "core responsibilities": "responsibilities",
    "main responsibilities": "responsibilities",
    "primary responsibilities": "responsibilities",
    "job responsibilities": "responsibilities",
    "role responsibilities": "responsibilities",
    "your responsibilities": "responsibilities",
    "roles and responsibilities": "responsibilities",
    "roles & responsibilities": "responsibilities",
    "duties and responsibilities": "responsibilities",
    "duties": "responsibilities",
    "what you will do": "responsibilities",
    "what you'll do": "responsibilities",
}

_ROLE_TITLE_TERMS = (
    "engineer|developer|programmer|analyst|scientist|architect|consultant|specialist|"
    "administrator|designer|manager|researcher|technician|intern|director|coordinator|"
    "product owner|product manager|data scientist|software engineer"
)
_ROLE_LEVEL = r"(?:[ \t]+(?:I|II|III|IV|Junior|Senior|Lead|Principal))?"
# One word of a title: letters, digits and + # / & -, with dots only inside a
# word (".NET", "Node.js"), so a sentence-ending full stop ends the title.
_TITLE_WORD = r"\.?[A-Za-z0-9+#/&-]+(?:\.[A-Za-z0-9+#/&-]+)*"
_CAPITALISED_WORD = r"\.?[A-Z0-9][A-Za-z0-9+#/&-]*(?:\.[A-Za-z0-9+#/&-]+)*"
_PARENTHETICAL = r"(?:[ \t]*\([A-Za-z0-9+#/&. -]+\))?"
_ROLE_TITLE_LINE = re.compile(
    rf"^(?:{_TITLE_WORD}{_PARENTHETICAL}[ \t]+){{0,6}}(?:{_ROLE_TITLE_TERMS}){_ROLE_LEVEL}$",
    re.IGNORECASE,
)
_ROLE_IN_SENTENCE = re.compile(
    rf"\b(?:seeking|hiring|recruiting|need|looking[ \t]+for|"
    rf"as[ \t]+(?:an?|the|our(?:[ \t]+new)?))[ \t]+(?:an?[ \t]+)?"
    rf"((?:{_TITLE_WORD}{_PARENTHETICAL}[ \t]+){{0,5}}(?:{_ROLE_TITLE_TERMS}){_ROLE_LEVEL})\b",
    re.IGNORECASE,
)
# A title-cased phrase on one line ending in a role noun, e.g.
# "Machine Learning (ML) Engineer will ...". Every word before the role noun
# must be capitalised, so ordinary prose before the title is not captured.
_ROLE_TITLE_IN_TEXT = re.compile(
    rf"(?<![\w.])((?:{_CAPITALISED_WORD}{_PARENTHETICAL}[ \t]+){{1,4}}"
    rf"(?i:{_ROLE_TITLE_TERMS}){_ROLE_LEVEL})\b"
)
# Words that introduce a title rather than belong to it.
_TITLE_LEAD_IN = re.compile(
    r"^(?:(?:about[ \t]+(?:us|the[ \t]+(?:role|company|team))|job[ \t]+description|jd|"
    r"join[ \t]+(?:us|our[ \t]+team)[ \t]+as|as|we(?:'re|[ \t]+are)[ \t]+hiring)[ \t:,-]+)?"
    r"(?:(?:an?|the|our(?:[ \t]+new)?|experienced|talented|skilled|passionate|motivated|driven|"
    r"dedicated|enthusiastic|exceptional|highly)[ \t]+)*",
    re.IGNORECASE,
)
# Text that follows a title on the same line but is not part of it.
_TITLE_TRAILER = re.compile(
    r"[ \t]*(?:\||(?<=[a-z]{3})\.(?=\s|$)|[ \t]about[ \t]|"
    r"[ \t](?:location|company|department|salary|experience|type)[ \t]*:).*$",
    re.IGNORECASE | re.DOTALL,
)
_WORK_MODE_NOTE = re.compile(
    r"[ \t]*\((?:[ \t,/]*(?:remote|hybrid|on-?site|full-?time|part-?time|contract|"
    r"permanent|temporary))+[ \t]*\)",
    re.IGNORECASE,
)
_POSSESSIVE_BEFORE = re.compile(r"\b(?:our|your|their|my|his|her)[ \t]+$", re.IGNORECASE)
_RESPONSIBILITY_START = re.compile(
    r"^(?:(?:you(?:\s+will|'ll)?|responsible\s+for)\s+)?"
    r"(?:build|design|develop|lead|manage|analy[sz]e|create|maintain|implement|"
    r"deliver|support|collaborate|drive|own|coordinate|review|monitor|improve|"
    r"test|write|deploy|integrate|work)\b",
    re.IGNORECASE,
)
_REQUIREMENT_CUE = re.compile(
    r"\b(required|must have|must possess|proficient in|proficiency in|"
    r"experience with|experience in|hands-on experience|knowledge of|"
    r"working knowledge|familiarity with|familiar with|background in|"
    r"strong .* skills? in)\b",
    re.IGNORECASE,
)

class ResumeChunk(BaseModel):
    """A labelled section extracted from a resume."""

    section_name: str
    chunk_text: str
    source_document: str
    chunk_index: int = Field(ge=0)


class ResumeIngestion(BaseModel):
    """Extracted resume text, identified sections, and labelled chunks."""

    source_document: str
    raw_text: str
    sections: dict[str, str]
    chunks: list[ResumeChunk]


class JobDescription(BaseModel):
    """Original job description and information explicitly identified in it."""

    raw_text: str
    job_title: str | None = None
    required_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    qualifications: list[str] = Field(default_factory=list)


class CandidateProfile(BaseModel):
    """Candidate information collected from a resume and optional job description."""

    candidate_name: str | None = None
    skills: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    education: list[str] = Field(default_factory=list)
    experience: list[str] = Field(default_factory=list)
    target_role: str | None = None


def _validate_path(file_path: str | Path, extensions: set[str]) -> Path:
    """Validate a provided document path and its supported extension."""
    if not isinstance(file_path, (str, Path)) or not str(file_path).strip():
        raise ValueError("A document file path is required")
    path = Path(file_path)
    if path.suffix.lower() not in extensions:
        expected = " or ".join(sorted(extensions))
        raise ValueError(f"Expected a {expected} file")
    if not path.is_file():
        raise FileNotFoundError(path)
    return path


def extract_pdf_text(file_path: str | Path) -> list[dict[str, str | int]]:
    """Extract non-empty page text from a PDF, preserving page numbers."""
    path = _validate_path(file_path, {".pdf"})
    try:
        with fitz.open(path) as pdf:
            pages = [
                {"page": page_number, "text": page.get_text("text")}
                for page_number, page in enumerate(pdf, start=1)
                if page.get_text("text").strip()
            ]
    except (fitz.FileDataError, OSError) as exc:
        raise ValueError(f"Could not read PDF document: {path.name}") from exc

    if not pages:
        raise ValueError("PDF contains no extractable text")
    return pages


def extract_text_file(file_path: str | Path) -> str:
    """Read a UTF-8 text file and reject empty or unreadable input."""
    path = _validate_path(file_path, {".txt"})
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"Could not read text document: {path.name}") from exc
    if not text.strip():
        raise ValueError("Text document is empty")
    return text


def extract_resume_text(file_path: str | Path) -> str:
    """Extract and preserve all text from a supported PDF or TXT resume."""
    path = Path(file_path) if isinstance(file_path, (str, Path)) else file_path
    if not isinstance(path, Path) or path.suffix.lower() not in {".pdf", ".txt"}:
        raise ValueError("Resume must be a PDF or TXT file")
    if path.suffix.lower() == ".txt":
        return extract_text_file(path)
    pages = extract_pdf_text(path)
    return "\n".join(str(page["text"]) for page in pages)


def _canonical_heading(line: str, aliases: dict[str, str]) -> str | None:
    """Return a section name when a line consists only of a known heading."""
    normalized = line.strip().lower().replace("’", "'").replace("‘", "'")
    normalized = re.sub(r"^\s{0,3}#{1,6}\s*", "", normalized)
    normalized = re.sub(r"^\s*(?:[-*•▪◦]|\d+[.)])\s*", "", normalized)
    normalized = normalized.strip(" `*_#")
    normalized = re.sub(r"[\s:|]+$", "", normalized)
    normalized = re.sub(r"\s+", " ", normalized)
    return aliases.get(normalized)


def identify_resume_sections(text: str) -> dict[str, str]:
    """Split resume text at recognized headings; absent sections stay absent."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Resume text must be a non-empty string")

    sections: dict[str, list[str]] = {}
    current: str | None = None
    preamble: list[str] = []

    for line in text.splitlines():
        heading = _canonical_heading(line, _SECTION_ALIASES)
        if heading:
            current = heading
            sections.setdefault(current, [])
        elif current:
            sections[current].append(line)
        else:
            preamble.append(line)

    # Resumes commonly put name/contact details before the first labelled section.
    intro = "\n".join(preamble).strip()
    if intro:
        existing = "\n".join(sections.get("Personal Information", [])).strip()
        sections["Personal Information"] = ["\n".join(x for x in (intro, existing) if x)]

    return {
        name: value
        for name, lines in sections.items()
        if (value := "\n".join(lines).strip())
    }


def create_resume_chunks(
    sections: dict[str, str], source_document: str | Path
) -> list[ResumeChunk]:
    """Create one ordered, labelled chunk for each non-empty identified section."""
    if not isinstance(sections, dict):
        raise ValueError("Resume sections must be a mapping")
    source = str(source_document).strip()
    if not source:
        raise ValueError("A source document name is required")
    chunks = []
    for section_name, chunk_text in sections.items():
        if not isinstance(section_name, str) or not isinstance(chunk_text, str):
            raise ValueError("Section names and text must be strings")
        if chunk_text.strip():
            chunks.append(
                ResumeChunk(
                    section_name=section_name,
                    chunk_text=chunk_text.strip(),
                    source_document=source,
                    chunk_index=len(chunks),
                )
            )
    return chunks


def ingest_resume(file_path: str | Path) -> ResumeIngestion:
    """Extract a PDF or TXT resume and identify its available sections."""
    path = _validate_path(file_path, {".pdf", ".txt"})
    raw_text = extract_resume_text(path)
    sections = identify_resume_sections(raw_text)
    return ResumeIngestion(
        source_document=path.name,
        raw_text=raw_text,
        sections=sections,
        chunks=create_resume_chunks(sections, path.name),
    )


def _items_from_section(text: str, *, split_commas: bool = False) -> list[str]:
    """Turn section lines and simple delimited skill lists into readable items."""
    items = []
    for line in text.splitlines():
        cleaned = re.sub(r"^\s*(?:[-*•▪◦]|\d+[.)])\s*", "", line).strip()
        if not cleaned:
            continue
        delimiters = r"\s*[;,]\s*" if split_commas else r"\s*;\s*"
        parts = re.split(delimiters, cleaned)
        for part in parts:
            item = part.strip().rstrip(".") if split_commas else part.strip()
            if item:
                items.append(item)
    return items


# Labels that put a skills list on the same line, e.g. "Key Skills: Python, SQL".
# These are read only for the profile's skill list; they do not change how the
# resume is split into sections. "Languages" alone is left out because resumes
# often use it for spoken languages.
_INLINE_SKILL_LABELS = {
    "skills",
    "key skills",
    "technical skills",
    "core skills",
    "core competencies",
    "tech stack",
    "technologies",
    "technologies used",
    "tools",
    "tools and technologies",
    "tools & technologies",
    "programming languages",
}
_LABEL_LINE = re.compile(
    r"^\s*(?:[-*•▪◦]\s*)?(?P<label>[A-Za-z][A-Za-z &/]{0,40}?)\s*:\s*(?P<rest>.*)$"
)
# Multi-word skills kept together when a list is separated only by spaces.
_MULTIWORD_SKILLS = {
    "artificial intelligence",
    "machine learning",
    "deep learning",
    "data science",
    "data analysis",
    "data analytics",
    "data structures",
    "data visualization",
    "data cleaning",
    "data wrangling",
    "statistical analysis",
    "jupyter notebook",
    "jupyter notebooks",
    "project management",
    "exploratory data analysis",
    "predictive modeling",
    "computer vision",
    "natural language processing",
    "large language models",
    "generative ai",
    "prompt engineering",
    "react native",
    "spring boot",
    "google cloud",
    "power bi",
    "ms excel",
    "microsoft excel",
    "rest api",
    "rest apis",
    "sql server",
    "android studio",
    "visual studio code",
    "github actions",
    "version control",
    "unit testing",
    "web development",
    "app development",
    "mobile development",
    "object oriented programming",
    "problem solving",
}
# Words that name the list itself rather than a skill ("Project Management Skills").
_GENERIC_LIST_WORDS = {"skills", "skill", "tools", "technologies"}
_LIST_DELIMITERS = re.compile(r"\s*[,;|•▪·]\s*")
# Words that mark a sentence (a project description), not a list of skills.
_SENTENCE_WORDS = {
    "is", "are", "was", "were", "a", "an", "the", "to", "of", "for", "with",
    "which", "that", "this", "designed", "using", "built", "developed", "i", "my",
}  # fmt: skip
_TITLE_SEPARATOR = re.compile(r"\s[–—-]\s")
_MAX_SKILL_CONTINUATION_LINES = 3


def _words_of(text: str) -> list[str]:
    return re.findall(r"[A-Za-z0-9][A-Za-z0-9+#.'/-]*", text)


def _looks_like_skill_list(text: str) -> bool:
    """Whether text reads as a list of skills rather than a sentence or title."""
    words = _words_of(text)
    if not words or _TITLE_SEPARATOR.search(text):
        return False
    if any(word.casefold() in _SENTENCE_WORDS for word in words):
        return False
    # A trailing full stop is fine after a delimited list ("…, and Docker.").
    return not (text.rstrip().endswith(".") and not _LIST_DELIMITERS.search(text))


def _is_skill_continuation(line: str) -> bool:
    """Whether a line after a skills label continues the list.

    Wrapped skill lines are mostly capitalised names (Python, AWS, GitHub);
    anything else (a heading, another label, prose, a project title) ends it.
    """
    stripped = line.strip()
    if (
        not stripped
        or _canonical_heading(stripped, _SECTION_ALIASES)
        or _LABEL_LINE.match(stripped)
        or not _looks_like_skill_list(stripped)
    ):
        return False
    words = [word for word in _words_of(stripped) if word.casefold() not in {"and"}]
    named = sum(word[0].isupper() or word[0].isdigit() for word in words)
    return bool(words) and len(words) <= 20 and named / len(words) >= 0.7


def _split_space_separated(text: str) -> list[str]:
    """Split "Python Flutter Machine Learning" into skills, keeping known phrases."""
    words = text.split()
    items: list[str] = []
    index = 0
    while index < len(words):
        for size in (4, 3, 2):
            phrase = words[index : index + size]
            if len(phrase) == size and " ".join(phrase).casefold() in _MULTIWORD_SKILLS:
                items.append(" ".join(phrase))
                index += size
                break
        else:
            word = words[index]
            if word.startswith("(") and word.endswith(")") and items:
                # "Analysis (EDA)": an abbreviation belongs to the skill before it.
                items[-1] = f"{items[-1]} {word}"
            elif word == "&" and items and index + 1 < len(words):
                # "Data Cleaning & Wrangling" stays one skill.
                items[-1] = f"{items[-1]} & {words[index + 1]}"
                index += 1
            elif word.casefold() not in {"and", "&"} | _GENERIC_LIST_WORDS:
                items.append(word)
            index += 1
    return items


def _split_skill_list(text: str) -> list[str]:
    """Split one skills list, delimited by commas/semicolons/pipes or by spaces."""
    if _LIST_DELIMITERS.search(text):
        parts = _LIST_DELIMITERS.split(text)
    else:
        parts = _split_space_separated(text)
    items = []
    for part in parts:
        item = re.sub(r"^(?:and|&)\s+", "", part.strip(), flags=re.IGNORECASE)
        item = item.rstrip(".").strip()
        if item and item.casefold() not in _GENERIC_LIST_WORDS:
            items.append(item)
    return items


def extract_inline_skills(text: str) -> list[str]:
    """Collect skills written after labels such as "Key Skills:" anywhere in a resume.

    A list may continue on the following lines when the label line is empty
    after the colon or ends with a delimiter. Every returned item is text from
    the resume itself; nothing is inferred.
    """
    lines = text.splitlines()
    skills: list[str] = []
    for index, line in enumerate(lines):
        match = _LABEL_LINE.match(line)
        if not match:
            continue
        label = re.sub(r"\s+", " ", match.group("label").strip().casefold())
        if label not in _INLINE_SKILL_LABELS:
            continue
        rest = match.group("rest").strip()
        parts = [rest] if rest and _looks_like_skill_list(rest) else []
        may_continue = not rest or rest.endswith((",", ";", "|"))
        if may_continue:
            for following in lines[index + 1 : index + 1 + _MAX_SKILL_CONTINUATION_LINES]:
                if not _is_skill_continuation(following):
                    break
                parts.append(following.strip())
                if not following.rstrip().endswith((",", ";", "|")) and rest:
                    break
        for part in parts:
            skills.extend(_split_skill_list(part.strip(" ,;|")))
    return skills


def _unique(items: list[str]) -> list[str]:
    """Drop repeats (ignoring case), keeping the first spelling and order."""
    seen: set[str] = set()
    result = []
    for item in items:
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            result.append(item)
    return result


def _candidate_name(personal_info: str | None) -> str | None:
    """Use an unambiguous name-like first contact line, otherwise return missing."""
    if not personal_info:
        return None
    for line in personal_info.splitlines():
        candidate = line.strip()
        if (
            candidate
            and not re.search(r"@|https?://|www\.|\+?\d[\d ()-]{5,}", candidate, re.IGNORECASE)
            and re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,58}", candidate)
            and len(candidate.split()) in {2, 3, 4}
        ):
            return candidate
    return None


def create_candidate_profile(
    resume: ResumeIngestion, job_description: JobDescription | None = None
) -> CandidateProfile:
    """Build a profile from identified resume sections and an optional JD title."""
    if not isinstance(resume, ResumeIngestion):
        raise ValueError("A parsed resume is required")
    sections = resume.sections
    return CandidateProfile(
        candidate_name=_candidate_name(sections.get("Personal Information")),
        # A "Skills" section first, then labelled lines elsewhere ("Key Skills: …").
        skills=_unique(
            _items_from_section(sections.get("Skills", ""), split_commas=True)
            + extract_inline_skills(resume.raw_text)
        ),
        projects=_items_from_section(sections.get("Projects", "")),
        education=_items_from_section(sections.get("Education", "")),
        experience=_items_from_section(sections.get("Experience / Internships", "")),
        target_role=job_description.job_title if job_description else None,
    )


def _jd_heading(line: str) -> str | None:
    """Identify an explicit job-description section heading."""
    heading = _canonical_heading(line, _JD_SECTION_ALIASES)
    if heading:
        return heading
    return _canonical_heading(line, {"job title": "job_title"})


def _clean_title(candidate: str) -> str | None:
    """Trim lead-in words and trailing non-title text from a title candidate.

    Only removes text; the result is always a verbatim slice of the JD.
    """
    title = _TITLE_TRAILER.sub("", candidate.strip())
    title = _WORK_MODE_NOTE.sub("", title)
    title = _TITLE_LEAD_IN.sub("", title, count=1)
    # Keep a leading dot (".NET Developer"); drop stray punctuation elsewhere.
    return title.strip(" \t").lstrip(",:;-").rstrip(" \t.,:;-") or None


def _infer_explicit_role(text: str) -> str | None:
    """Extract a role only from a role cue or an unambiguous title-like phrase."""
    for match in _ROLE_IN_SENTENCE.finditer(text):
        title = _clean_title(match.group(1))
        if title:
            return title

    opening_lines = [line.strip() for line in text.splitlines() if line.strip()][:3]
    for line in opening_lines:
        candidate = re.sub(
            r"^(?:(?:job\s+)?title|role|position|job\s+description|jd)\s*[-:]\s*",
            "",
            line,
            flags=re.IGNORECASE,
        )
        candidate = _WORK_MODE_NOTE.sub("", candidate).strip()
        if _ROLE_TITLE_LINE.fullmatch(candidate):
            title = _clean_title(candidate)
            if title:
                return title

    # Some JDs embed a title in prose without a role heading or hiring cue,
    # for example "Machine Learning (ML) Engineer will ...". Only accept a
    # title-cased phrase containing a recognized role noun in this fallback,
    # and skip one that names someone else's role ("Our Engineering Manager").
    for match in _ROLE_TITLE_IN_TEXT.finditer(text):
        title = _clean_title(match.group(1))
        if not title:
            continue
        title_start = match.start(1) + match.group(1).find(title)
        if _POSSESSIVE_BEFORE.search(text[:title_start]):
            continue
        return title
    return None


def parse_job_description(text: str) -> JobDescription:
    """Parse explicit title/section labels and conservative unlabelled JD evidence."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Job description must be a non-empty string")

    raw_text = text
    values: dict[str, list[str]] = {"job_title": []}
    current: str | None = None
    for line in text.splitlines():
        title_match = re.match(
            r"^\s*(?:(?:job\s+)?title|role|position)\s*[:\-]\s*(.+?)\s*$",
            line,
            re.IGNORECASE,
        )
        if title_match:
            values["job_title"] = [title_match.group(1)]
            current = None
            continue

        label_match = re.match(r"^\s*([^:]{1,60})\s*:\s*(.*?)\s*$", line)
        if label_match:
            inline_heading = _jd_heading(label_match.group(1))
            if inline_heading:
                current = inline_heading if not label_match.group(2) else None
                values.setdefault(inline_heading, [])
                if label_match.group(2):
                    values[inline_heading].append(label_match.group(2))
                continue

        heading = _jd_heading(line)
        if heading:
            current = heading
            values.setdefault(current, [])
            continue
        if current:
            values[current].append(line)
            continue

        # Unlabelled JDs commonly use bullets and short prose. Keep only
        # requirement/responsibility lines with explicit linguistic cues.
        line_items = re.split(r"(?<=[.!?])\s+", line.strip())
        for line_item in line_items:
            is_bullet = bool(re.match(r"^\s*(?:[-*•▪◦]|\d+[.)])\s*", line_item))
            item = re.sub(r"^\s*(?:[-*•▪◦]|\d+[.)])\s*", "", line_item).strip()
            if not item:
                continue
            if _REQUIREMENT_CUE.search(item):
                values.setdefault("required_skills", []).append(item)
            elif _RESPONSIBILITY_START.search(item):
                values.setdefault("responsibilities", []).append(item)
            elif is_bullet:
                # Unheaded bullet items are explicit JD statements even when
                # the author omitted a requirements heading.
                values.setdefault("qualifications", []).append(item)

    def items_for(name: str) -> list[str]:
        return _items_from_section(
            "\n".join(values.get(name, [])),
            split_commas=name in {"required_skills", "preferred_skills"},
        )

    labelled_title = _clean_title("\n".join(values["job_title"]))
    title = labelled_title or _infer_explicit_role(raw_text)
    return JobDescription(
        raw_text=raw_text,
        job_title=title,
        required_skills=items_for("required_skills"),
        preferred_skills=items_for("preferred_skills"),
        responsibilities=items_for("responsibilities"),
        qualifications=items_for("qualifications"),
    )


def format_ingestion_summary(profile: CandidateProfile, resume: ResumeIngestion) -> str:
    """Return a compact, human-readable summary of ingested candidate data."""
    skills = ", ".join(profile.skills) if profile.skills else "None identified"
    return (
        f"Candidate: {profile.candidate_name or 'Not identified'}\n"
        f"Skills: {skills}\n"
        f"Projects: {len(profile.projects)}\n"
        f"Target role: {profile.target_role or 'Not provided'}\n"
        f"Resume chunks: {len(resume.chunks)}"
    )
