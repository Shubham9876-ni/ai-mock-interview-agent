"""Focused tests for resume and job description ingestion."""

import pymupdf as fitz
import pytest

from modules.document_ingestion import (
    CandidateProfile,
    create_candidate_profile,
    create_resume_chunks,
    extract_pdf_text,
    extract_resume_text,
    extract_text_file,
    format_ingestion_summary,
    identify_resume_sections,
    ingest_resume,
    parse_job_description,
)


@pytest.fixture
def resume_text() -> str:
    return (
        "Ada Lovelace\nada@example.test\n"
        "SUMMARY\nSoftware engineer focused on reliable systems.\n"
        "EDUCATION\nBSc, Computing, Example University\n"
        "SKILLS\nPython, SQL\n"
        "PROJECTS\n- Forecasting dashboard\n- Data quality toolkit\n"
        "EXPERIENCE\n- Engineer at Example Co.\n"
    )


def make_pdf(path, text: str) -> None:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    document.save(path)
    document.close()


def test_pdf_text_extraction(tmp_path, resume_text):
    pdf_path = tmp_path / "resume.pdf"
    make_pdf(pdf_path, resume_text)

    pages = extract_pdf_text(pdf_path)
    extracted = extract_resume_text(pdf_path)

    assert len(pages) == 1
    assert "Ada Lovelace" in pages[0]["text"]
    assert "Python, SQL" in extracted


def test_txt_text_extraction(tmp_path, resume_text):
    text_path = tmp_path / "resume.txt"
    text_path.write_text(resume_text, encoding="utf-8")

    assert extract_text_file(text_path) == resume_text
    assert extract_resume_text(text_path) == resume_text


def test_resume_section_identification(resume_text):
    sections = identify_resume_sections(resume_text)

    assert sections["Personal Information"].startswith("Ada Lovelace")
    assert "focused on reliable systems" in sections["Summary / Objective"]
    assert "Python, SQL" in sections["Skills"]
    assert "Forecasting dashboard" in sections["Projects"]
    assert "Experience / Internships" in sections
    assert "Certifications" not in sections


def test_chunks_keep_labels_source_and_stable_indexes():
    chunks = create_resume_chunks(
        {"Skills": "Python", "Projects": "Dashboard"}, "resume.pdf"
    )

    assert [chunk.section_name for chunk in chunks] == ["Skills", "Projects"]
    assert [chunk.chunk_index for chunk in chunks] == [0, 1]
    assert all(chunk.source_document == "resume.pdf" for chunk in chunks)
    assert chunks[1].chunk_text == "Dashboard"


def test_candidate_profile_creation(tmp_path, resume_text):
    path = tmp_path / "resume.txt"
    path.write_text(resume_text, encoding="utf-8")
    resume = ingest_resume(path)
    jd = parse_job_description("Job Title: Data Engineer\nRequired Skills\n- Python")

    profile = create_candidate_profile(resume, jd)

    assert isinstance(profile, CandidateProfile)
    assert profile.candidate_name == "Ada Lovelace"
    assert profile.skills == ["Python", "SQL"]
    assert profile.projects == ["Forecasting dashboard", "Data quality toolkit"]
    assert profile.education == ["BSc, Computing, Example University"]
    assert profile.experience == ["Engineer at Example Co."]
    assert profile.target_role == "Data Engineer"


def test_job_description_parsing_preserves_text_and_missing_fields():
    text = (
        "Job Title: Platform Engineer\n"
        "Required Skills:\n- Python, Linux\n"
        "Preferred Skills\n- Kubernetes\n"
        "Responsibilities:\n- Build deployment tooling\n"
        "Qualifications:\n- Three years of experience\n"
    )

    jd = parse_job_description(text)

    assert jd.raw_text == text
    assert jd.job_title == "Platform Engineer"
    assert jd.required_skills == ["Python", "Linux"]
    assert jd.preferred_skills == ["Kubernetes"]
    assert jd.responsibilities == ["Build deployment tooling"]
    assert jd.qualifications == ["Three years of experience"]
    assert parse_job_description("Role details without labelled sections").job_title is None


def test_unformatted_job_description_extracts_cued_role_and_verbatim_evidence():
    text = (
        "We are looking for a Senior Data Analyst to join our product team.\n"
        "Required: Python, SQL.\n"
        "You will analyze product metrics and present findings."
    )

    jd = parse_job_description(text)

    assert jd.raw_text == text
    assert jd.job_title == "Senior Data Analyst"
    assert jd.required_skills == ["Python", "SQL"]
    assert jd.responsibilities == ["You will analyze product metrics and present findings."]


def test_unformatted_jd_extracts_embedded_title_with_parenthetical_acronym():
    jd = parse_job_description(
        "Machine Learning (ML) Engineer will build model-serving systems and APIs."
    )

    assert jd.job_title == "Machine Learning (ML) Engineer"


def test_unlabelled_standalone_title_and_common_jd_headings_are_supported():
    jd = parse_job_description(
        "Senior Backend Engineer\n"
        "What you'll do:\n- Build and maintain Python services.\n"
        "What you'll bring:\n- Experience with SQL."
    )

    assert jd.job_title == "Senior Backend Engineer"
    assert jd.responsibilities == ["Build and maintain Python services."]
    assert jd.qualifications == ["Experience with SQL."]


def test_unheaded_jd_bullets_are_retained_as_verbatim_evidence():
    jd = parse_job_description(
        "Senior Backend Engineer\n- Python\n- SQL\n- Build and maintain APIs"
    )

    assert jd.job_title == "Senior Backend Engineer"
    assert jd.qualifications == ["Python", "SQL"]
    assert jd.responsibilities == ["Build and maintain APIs"]


@pytest.mark.parametrize("suffix, content", [(".pdf", b""), (".txt", b" \n")])
def test_empty_documents_are_rejected(tmp_path, suffix, content):
    path = tmp_path / f"empty{suffix}"
    if suffix == ".pdf":
        # A valid PDF with a blank page has no extractable text.
        document = fitz.open()
        document.new_page()
        document.save(path)
        document.close()
    else:
        path.write_bytes(content)

    with pytest.raises(ValueError):
        extract_resume_text(path)


def test_invalid_extensions_and_malformed_input_are_rejected(tmp_path):
    path = tmp_path / "resume.docx"
    path.write_text("not supported", encoding="utf-8")
    with pytest.raises(ValueError, match="PDF or TXT"):
        extract_resume_text(path)
    with pytest.raises(ValueError, match="non-empty"):
        identify_resume_sections("  ")
    with pytest.raises(ValueError, match="non-empty"):
        parse_job_description("")
    with pytest.raises(ValueError, match="Could not read PDF"):
        bad_pdf = tmp_path / "broken.pdf"
        bad_pdf.write_text("not a PDF", encoding="utf-8")
        extract_resume_text(bad_pdf)


def test_missing_candidate_name_and_sections_are_not_invented(tmp_path):
    path = tmp_path / "minimal.txt"
    path.write_text("SKILLS\nGo\n", encoding="utf-8")

    resume = ingest_resume(path)
    profile = create_candidate_profile(resume)

    assert "Education" not in resume.sections
    assert profile.candidate_name is None
    assert profile.skills == ["Go"]
    assert profile.projects == []
    assert profile.target_role is None


def test_unreadable_and_missing_resume_files_are_rejected(tmp_path):
    invalid_utf8 = tmp_path / "invalid.txt"
    invalid_utf8.write_bytes(b"\xff\xfe")
    with pytest.raises(ValueError, match="Could not read text"):
        extract_text_file(invalid_utf8)
    with pytest.raises(FileNotFoundError):
        extract_resume_text(tmp_path / "missing.txt")


def test_mult_page_unicode_resume_keeps_text_and_section_boundaries(tmp_path):
    path = tmp_path / "unicode.pdf"
    document = fitz.open()
    first = document.new_page()
    first.insert_text((72, 72), "Ada Lovelace\n## **Skills:**\nPython • SQL")
    second = document.new_page()
    second.insert_text((72, 72), "### Projects\n- Built café analytics — 2024")
    document.save(path)
    document.close()

    resume = ingest_resume(path)

    assert "Ada Lovelace" in resume.raw_text
    assert "café analytics" in resume.raw_text
    assert set(resume.sections) == {"Personal Information", "Skills", "Projects"}
    assert "Python" in resume.sections["Skills"]
    assert "café analytics" in resume.sections["Projects"]
    assert all(chunk.source_document == "unicode.pdf" for chunk in resume.chunks)


def test_heading_variants_and_sections_do_not_bleed_into_each_other():
    sections = identify_resume_sections(
        "**EDUCATION:**\nBSc Computer Science\n\n"
        "- Experience / Internships:\nIntern at Example Lab\n"
        "## Certifications\nCloud Certificate\n"
        "### Achievements:\nDean's List"
    )

    assert sections == {
        "Education": "BSc Computer Science",
        "Experience / Internships": "Intern at Example Lab",
        "Certifications": "Cloud Certificate",
        "Achievements": "Dean's List",
    }


def test_chunk_text_preserves_non_whitespace_content_and_indexes():
    chunks = create_resume_chunks(
        {"Skills": "  Python, SQL  ", "Projects": "  Built a dashboard.  "},
        "resume.txt",
    )

    assert [chunk.chunk_index for chunk in chunks] == [0, 1]
    assert [chunk.chunk_text for chunk in chunks] == ["Python, SQL", "Built a dashboard."]


def test_ingestion_summary_contains_requested_counts(tmp_path, resume_text):
    path = tmp_path / "resume.txt"
    path.write_text(resume_text, encoding="utf-8")
    resume = ingest_resume(path)
    jd = parse_job_description("Job Title: Data Engineer")
    profile = create_candidate_profile(resume, jd)

    summary = format_ingestion_summary(profile, resume)

    assert "Candidate: Ada Lovelace" in summary
    assert "Skills: Python, SQL" in summary
    assert "Projects: 2" in summary
    assert "Target role: Data Engineer" in summary
    assert f"Resume chunks: {len(resume.chunks)}" in summary
