"""Focused A4 tests for upload safety and service-level data preparation."""

from stat import S_IMODE

import pymupdf as fitz
import pytest

from backend.app.core.config import Settings
from backend.app.services.document_service import (
    DocumentProcessingError,
    process_resume_upload,
)
from backend.app.services.interview_preparation_service import prepare_interview_data
from backend.app.services.question_service import (
    QuestionGenerationFailure,
    generate_grounded_questions,
)
from modules.document_ingestion import ingest_resume


def test_upload_service_processes_txt_and_uses_generated_safe_path(tmp_path) -> None:
    """TXT extraction reuses Phase 2 and ignores client path components."""
    content = b"Ada Lovelace\nSKILLS\nPython\nPROJECTS\nBuilt a parser.\n"

    stored = process_resume_upload(
        r"../../private\resume.TXT", content, uploads_directory=tmp_path / "uploads"
    )

    assert stored.original_filename == "resume.TXT"
    assert stored.file_type == "txt"
    assert stored.resume.source_document == "resume.TXT"
    assert stored.resume.sections["Skills"] == "Python"
    assert stored.relative_path.endswith(".txt")
    stored_path = tmp_path / "uploads" / stored.relative_path
    assert stored_path.read_bytes() == content
    assert S_IMODE(stored_path.stat().st_mode) == 0o600


def test_upload_service_extracts_pdf_and_removes_corrupt_file(tmp_path) -> None:
    """PDF extraction uses the existing parser and failed files are cleaned up."""
    pdf = fitz.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Ada Lovelace\nPROJECTS\nBuilt a parser")
    content = pdf.tobytes()
    pdf.close()

    stored = process_resume_upload("resume.pdf", content, uploads_directory=tmp_path / "pdfs")
    assert "Built a parser" in stored.resume.sections["Projects"]

    broken_directory = tmp_path / "broken"
    with pytest.raises(ValueError, match="Could not read PDF"):
        process_resume_upload("bad.pdf", b"not a PDF", uploads_directory=broken_directory)
    assert list(broken_directory.iterdir()) == []


@pytest.mark.parametrize(
    ("filename", "content", "status_code"),
    [
        ("resume.docx", b"content", 415),
        ("resume.txt", b"", 400),
        ("resume.txt", b"x" * (10 * 1024 * 1024 + 1), 413),
    ],
)
def test_upload_service_rejects_unsupported_empty_and_large_files(
    tmp_path, filename, content, status_code
) -> None:
    with pytest.raises(DocumentProcessingError) as error:
        process_resume_upload(filename, content, uploads_directory=tmp_path)

    assert error.value.status_code == status_code
    assert list(tmp_path.iterdir()) == []


def test_interview_preparation_reuses_phase2_parsing_without_guessing(tmp_path) -> None:
    resume_path = tmp_path / "resume.txt"
    resume_path.write_text("Ada Lovelace\nSKILLS\nPython\nPROJECTS\nBuilt a parser", encoding="utf-8")
    resume = ingest_resume(resume_path)

    jd, profile, summary = prepare_interview_data(
        resume,
        "Job Title: Data Engineer\nRequired Skills:\n- Python, SQL\nResponsibilities:\n- Build pipelines",
    )

    assert jd.required_skills == ["Python", "SQL"]
    assert profile.candidate_name == "Ada Lovelace"
    assert profile.skills == ["Python"]
    assert profile.target_role == "Data Engineer"
    assert profile.experience == []
    assert "Projects: 1" in summary


def test_question_service_maps_mocked_invalid_groq_output(tmp_path, monkeypatch) -> None:
    """Invalid output from the existing Groq generator becomes a safe service error."""
    import groq

    from backend.app.services import question_service

    resume_path = tmp_path / "resume.txt"
    resume_path.write_text("Ada Lovelace\nSKILLS\nPython", encoding="utf-8")
    resume = ingest_resume(resume_path)
    jd, profile, _summary = prepare_interview_data(resume, "Job Title: Data Engineer")
    monkeypatch.setattr(groq, "Groq", lambda **_kwargs: object())

    def invalid_output(*_args, **_kwargs):
        raise ValueError("controlled malformed model response")

    monkeypatch.setattr(question_service, "generate_interview_questions", invalid_output)
    with pytest.raises(QuestionGenerationFailure, match="invalid structured"):
        generate_grounded_questions(
            resume,
            profile,
            jd,
            settings=Settings(_env_file=None, groq_api_key="test-key"),
            max_questions=4,
        )


def test_question_service_logs_grounding_failure_without_resume_content(
    tmp_path, monkeypatch, caplog
) -> None:
    """Diagnostic logs identify grounding errors without logging their private evidence."""
    import logging

    import groq

    from backend.app.services import question_service
    from modules.question_generation import GroundingError

    resume_path = tmp_path / "resume.txt"
    resume_path.write_text("PROJECTS\nA private project description", encoding="utf-8")
    resume = ingest_resume(resume_path)
    jd, profile, _summary = prepare_interview_data(resume, "Job Title: Engineer")
    monkeypatch.setattr(groq, "Groq", lambda **_kwargs: object())

    def invalid_grounding(*_args, **_kwargs):
        raise GroundingError(
            "PRIVATE_RESUME_CONTENT must not enter logs",
            generated_question_count=3,
            rejected_question_count=2,
            rejection_categories={"unsupported_resume_evidence": 1, "unsupported_jd_evidence": 1},
        )

    monkeypatch.setattr(question_service, "generate_interview_questions", invalid_grounding)
    caplog.set_level(logging.WARNING, logger="backend.app.services.question_service")

    with pytest.raises(QuestionGenerationFailure) as failure:
        generate_grounded_questions(
            resume,
            profile,
            jd,
            settings=Settings(_env_file=None, groq_api_key="test-key"),
            max_questions=4,
        )

    assert failure.value.failure_stage == "grounding_validation"
    assert "stage=grounding_validation" in caplog.text
    assert "exception_type=GroundingError" in caplog.text
    assert "resume_evidence_items=1" in caplog.text
    assert "jd_evidence_items=0" in caplog.text
    assert "generated_questions=3" in caplog.text
    assert "rejected_questions=2" in caplog.text
    assert "unsupported_resume_evidence:1" in caplog.text
    assert "unsupported_jd_evidence:1" in caplog.text
    assert "PRIVATE_RESUME_CONTENT" not in caplog.text


def test_question_service_logs_provider_status_without_error_body(
    tmp_path, monkeypatch, caplog
) -> None:
    """Provider status is logged for diagnosis while the API body stays private."""
    import logging

    import groq
    import httpx

    from backend.app.services import question_service

    resume_path = tmp_path / "resume.txt"
    resume_path.write_text("PROJECTS\nBuilt a small application", encoding="utf-8")
    resume = ingest_resume(resume_path)
    jd, profile, _summary = prepare_interview_data(resume, "Job Title: Engineer")
    monkeypatch.setattr(groq, "Groq", lambda **_kwargs: object())
    response = httpx.Response(
        400,
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
        json={"error": "PRIVATE_PROVIDER_BODY"},
    )
    provider_error = groq.APIStatusError(
        "PRIVATE_PROVIDER_BODY", response=response, body={"error": "PRIVATE_PROVIDER_BODY"}
    )

    def provider_failure(*_args, **_kwargs):
        raise provider_error

    monkeypatch.setattr(question_service, "generate_interview_questions", provider_failure)
    caplog.set_level(logging.WARNING, logger="backend.app.services.question_service")

    with pytest.raises(QuestionGenerationFailure) as failure:
        generate_grounded_questions(
            resume,
            profile,
            jd,
            settings=Settings(_env_file=None, groq_api_key="test-key"),
            max_questions=4,
        )

    assert failure.value.failure_stage == "provider_request"
    assert failure.value.provider_status == 400
    assert "exception_type=APIStatusError" in caplog.text
    assert "provider_status=400" in caplog.text
    assert "PRIVATE_PROVIDER_BODY" not in caplog.text



def test_every_interview_requests_at_most_five_questions() -> None:
    from pydantic import ValidationError as SchemaValidationError

    from backend.app.schemas.questions import INTERVIEW_QUESTION_COUNT, QuestionGenerationRequest

    fields = QuestionGenerationRequest.model_fields["max_questions"]
    assert INTERVIEW_QUESTION_COUNT == 5
    assert fields.default == 5
    request = {
        "resume": {"source_document": "resume.txt", "raw_text": "x", "sections": {}, "chunks": []},
        "job_description": "Build data systems",
    }
    assert QuestionGenerationRequest.model_validate(request).max_questions == 5
    with pytest.raises(SchemaValidationError) as error:
        QuestionGenerationRequest.model_validate({**request, "max_questions": 6})
    assert [item["loc"] for item in error.value.errors()] == [("max_questions",)]
