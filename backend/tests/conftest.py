"""Shared test setup: keep every backend test away from the real uploads folder.

The application stores resumes in ``<project>/uploads`` (``UPLOADS_DIRECTORY``).
Tests must never write there, because that folder holds real user files.
"""

from collections.abc import Generator
from pathlib import Path

import pytest

from backend.app.services import document_service
from backend.app.voice import context as voice_context

# Built from the project root, so it stays correct while tests patch the setting.
REAL_UPLOADS_DIRECTORY = document_service.PROJECT_ROOT / "uploads"


def _real_upload_names() -> set[str]:
    if not REAL_UPLOADS_DIRECTORY.is_dir():
        return set()
    return {path.name for path in REAL_UPLOADS_DIRECTORY.iterdir()}


@pytest.fixture(autouse=True)
def isolated_uploads_directory(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Send every upload made by a test to its own temporary folder.

    pytest creates the folder and removes old ones itself. A test that needs a
    specific folder can still patch ``UPLOADS_DIRECTORY`` again; this only sets
    the default.
    """
    uploads = tmp_path_factory.mktemp("uploads")
    monkeypatch.setattr(document_service, "UPLOADS_DIRECTORY", uploads)
    monkeypatch.setattr(voice_context, "UPLOADS_DIRECTORY", uploads)
    return uploads


@pytest.fixture(autouse=True, scope="session")
def real_uploads_directory_is_untouched() -> Generator[None, None, None]:
    """Fail the run if any test added or removed a file in the real uploads folder."""
    before = _real_upload_names()
    yield
    after = _real_upload_names()
    added, removed = sorted(after - before), sorted(before - after)
    assert not added and not removed, (
        f"Tests changed the real uploads folder: {len(added)} added, {len(removed)} removed"
    )
