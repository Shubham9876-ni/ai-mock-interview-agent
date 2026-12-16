"""Focused tests for resume and job description ingestion."""

import pymupdf as fitz
import pytest

from modules.document_ingestion import (
    CandidateProfile,
    create_candidate_profile,
    create_resume_chunks,
    extract_inline_skills,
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


@pytest.mark.parametrize(
    "heading",
    ["Core Responsibilities", "Roles and Responsibilities", "Main responsibilities:", "## Job Responsibilities"],
)
def test_responsibility_heading_variants_capture_plain_sentence_lines(heading):
    # A JD from a real session: section headings with plain sentences, no bullets.
    jd = parse_job_description(
        "ML Engineer Role Description\n"
        "Summary\n"
        "This role partners closely with data scientists across the company.\n"
        f"{heading}\n"
        "Train and evaluate models using Python and PyTorch for classification tasks.\n"
        "Package models as FastAPI services and deploy them with Docker."
    )

    assert jd.responsibilities == [
        "Train and evaluate models using Python and PyTorch for classification tasks.",
        "Package models as FastAPI services and deploy them with Docker.",
    ]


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


# H5: skills written after a label such as "Key Skills:" -----------------------


def _profile_from_text(tmp_path, text: str) -> CandidateProfile:
    path = tmp_path / "resume.txt"
    path.write_text(text, encoding="utf-8")
    return create_candidate_profile(ingest_resume(path))


def test_inline_key_skills_line_inside_a_project_is_extracted(tmp_path):
    profile = _profile_from_text(
        tmp_path,
        "Asha Patil\n"
        "PROJECTS\n"
        "Crop Advisor – A mobile app for farmers\n"
        "Key Skills: Python Flutter Dart FastAPI Machine Learning\n"
        "Built a recommendation service for crop selection.\n",
    )

    assert profile.skills == ["Python", "Flutter", "Dart", "FastAPI", "Machine Learning"]


def test_inline_skills_split_on_delimiters_and_merge_with_skills_section(tmp_path):
    profile = _profile_from_text(
        tmp_path,
        "SKILLS\nPython, SQL\n"
        "PROJECTS\n"
        "Library Portal\n"
        "Technologies Used: Java, Spring Boot, MySQL, and Docker.\n"
        "Tech Stack: React | Node.js; python\n",
    )

    # The Skills section comes first; repeats are dropped ignoring case.
    assert profile.skills == ["Python", "SQL", "Java", "Spring Boot", "MySQL", "Docker", "React", "Node.js"]


def test_multiline_skills_after_an_empty_label_stop_at_the_description():
    text = (
        "Key Skills:\n"
        "Python Pandas Exploratory Data Analysis (EDA) Power BI\n"
        "GitHub Predictive Modeling\n"
        "Built a model that forecasts monthly sales for a retail store.\n"
        "Docker Kubernetes\n"
    )

    assert extract_inline_skills(text) == [
        "Python",
        "Pandas",
        "Exploratory Data Analysis (EDA)",
        "Power BI",
        "GitHub",
        "Predictive Modeling",
    ]


def test_list_ending_with_a_comma_continues_on_the_next_line():
    text = "Technical Skills: Python, SQL,\nDocker, AWS\nEXPERIENCE\nEngineer at Example Co.\n"

    assert extract_inline_skills(text) == ["Python", "SQL", "Docker", "AWS"]


def test_next_project_title_after_a_skills_line_is_not_a_skill():
    text = (
        "Key Skills: Python Dart\n"
        "Task Tracker – A web-based project and task manager\n"
        "Key Skills:\n"
        "Inventory Planner – a stock forecasting tool\n"
    )

    assert extract_inline_skills(text) == ["Python", "Dart"]


def test_missing_skills_stay_empty(tmp_path):
    profile = _profile_from_text(
        tmp_path,
        "Asha Patil\nEDUCATION\nMCA, Example University\nPROJECTS\n- Crop Advisor\n",
    )

    assert profile.skills == []


def test_unrelated_labels_and_prose_are_not_treated_as_skills():
    text = (
        "Email: asha@example.test\n"
        "Known Languages: English, Hindi, Marathi\n"
        "Aim: To study the working of a sensor.\n"
        "Skills: I enjoy working with teams to solve problems.\n"
        "The project improved my skills in communication.\n"
    )

    assert extract_inline_skills(text) == []


def test_inline_skill_labels_do_not_change_resume_sections(tmp_path):
    path = tmp_path / "resume.txt"
    path.write_text(
        "PROJECTS\nCrop Advisor\nKey Skills: Python Flutter\nBuilt an app.\n",
        encoding="utf-8",
    )

    resume = ingest_resume(path)

    # Grounding evidence still comes from the unchanged Projects section.
    assert resume.sections == {"Projects": "Crop Advisor\nKey Skills: Python Flutter\nBuilt an app."}
    assert create_candidate_profile(resume).skills == ["Python", "Flutter"]


# --- M1: job title extraction -------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Job Title: Senior Data Engineer About Us Acme builds tools", "Senior Data Engineer"),
        ("Title: Data Engineer. About us: we are Acme.", "Data Engineer"),
        ("Role: Data Scientist | About the company: Acme", "Data Scientist"),
        ("Role: Data Engineer | Location: Pune", "Data Engineer"),
        ("Position: QA Engineer (Remote)", "QA Engineer"),
        ("Role - Data Analyst", "Data Analyst"),
        ("Job Title: Machine Learning (ML) Engineer\nAbout us\nWe are great.", "Machine Learning (ML) Engineer"),
        ("Job Title: Senior Backend Engineer (Python)", "Senior Backend Engineer (Python)"),
        ("Title: Sr. Data Engineer", "Sr. Data Engineer"),
        ("Title: .NET Developer", ".NET Developer"),
        ("Job Title: New Grad Software Engineer", "New Grad Software Engineer"),
        ("Job Title: A/B Testing Analyst", "A/B Testing Analyst"),
    ],
)
def test_labelled_title_drops_trailing_text_but_keeps_the_title(text, expected):
    assert parse_job_description(text).job_title == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("As a Backend Engineer, you will build APIs in Python.", "Backend Engineer"),
        ("As a backend developer you will maintain services.", "backend developer"),
        ("As our new Product Manager, you will own the roadmap.", "Product Manager"),
        ("In this role as a Data Analyst you will report insights.", "Data Analyst"),
        ("We are seeking an experienced data engineer to join us.", "data engineer"),
        ("We are seeking an Experienced Data Engineer (Remote).", "Data Engineer"),
        ("Exciting opportunity for a Data Scientist at Acme.", "Data Scientist"),
        ("About Us: We are Acme. Senior Data Engineer to own pipelines.", "Senior Data Engineer"),
        ("About Us Acme builds tools. Data Engineer wanted.", "Data Engineer"),
        ("About Us\nWe build tools.\nData Analyst\nResponsibilities\n- Build dashboards", "Data Analyst"),
        ("About the Role: Senior Product Manager", "Senior Product Manager"),
        ("Join us as a Machine Learning (ML) Engineer to build models.", "Machine Learning (ML) Engineer"),
        ("We are looking for a Full Stack Developer (React/Node) to join our team.", "Full Stack Developer"),
    ],
)
def test_title_in_prose_excludes_lead_ins_and_company_text(text, expected):
    assert parse_job_description(text).job_title == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Frontend Developer", "Frontend Developer"),
        ("Machine Learning (ML) Engineer", "Machine Learning (ML) Engineer"),
        ("Senior Data Engineer - Acme Corp", "Senior Data Engineer"),
        ("Junior Python Developer (Full-time, Remote)", "Junior Python Developer"),
        ("We are hiring a Python Developer.", "Python Developer"),
        ("We're hiring: Backend Developer", "Backend Developer"),
        ("JD - Java Developer", "Java Developer"),
        ("Job Description: Python Developer", "Python Developer"),
        ("Hiring a Senior Software Engineer II to lead the team.", "Senior Software Engineer II"),
        ("Senior C# Developer", "Senior C# Developer"),
        ("Node.js Developer", "Node.js Developer"),
    ],
)
def test_short_and_one_line_job_descriptions(text, expected):
    assert parse_job_description(text).job_title == expected


@pytest.mark.parametrize(
    "text",
    [
        "We value curiosity and teamwork.",
        "We are recruiting talented engineers.",
        "Our Engineering Manager will mentor you.",
        "About Us: Acme is a Product Company that hires great people.",
        "Job Title: ",
    ],
)
def test_no_title_is_invented_without_evidence(text):
    assert parse_job_description(text).job_title is None


def test_extracted_title_is_a_verbatim_slice_of_the_job_description():
    text = "About Us\nAcme builds tools.\nAs a Machine Learning (ML) Engineer, you will ship models."

    jd = parse_job_description(text)

    assert jd.job_title == "Machine Learning (ML) Engineer"
    assert jd.job_title in text
    assert jd.raw_text == text
