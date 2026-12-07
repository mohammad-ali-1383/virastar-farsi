"""Merge text-only Word chapters into one Word document (`word-merge-spec.md`).

Document assembly only: paragraph text is extracted in document order from each
uploaded ``.docx`` and written under the user-supplied chapter title. No LLM,
provider, or text-correction code is involved, and nothing is written to disk.

Formatting is not reimplemented here. The merged document is created with the
same helpers as ``POST /api/v1/export-docx`` (`docx_export.py`), so the selected
font, size, spacing, alignment, margins, page numbers, page border, and optional
letterhead image behave identically in both features.
"""

from __future__ import annotations

import zipfile
from collections.abc import Sequence
from io import BytesIO
from typing import Final

from docx import Document

from app.errors import InvalidMergeInputError, MergeTooLargeError
from app.schemas import ExportOptions
from app.services.docx_export import (
    add_body_paragraph,
    finalize_document,
    new_formatted_document,
)

# Public response metadata (`word-merge-spec.md` → Backend API).
MERGE_FILENAME: Final = "virastar-merged.docx"

# Chapter limits (`word-merge-spec.md` → Validation and Resource Limits).
MIN_CHAPTERS: Final = 2
MAX_CHAPTERS: Final = 20

# Conservative limits for the hosting environment: one chapter file may be up to
# 10 MiB and the whole request up to 40 MiB. Text-only documents are normally far
# smaller, so these values accept real books while keeping memory bounded.
MAX_CHAPTER_BYTES: Final = 10 * 1024 * 1024
MAX_TOTAL_BYTES: Final = 40 * 1024 * 1024

# A `.docx` is a ZIP container. The declared uncompressed size is checked before
# `python-docx` unpacks it, which guards against a small upload expanding into an
# enormous document.
MAX_UNCOMPRESSED_BYTES: Final = 100 * 1024 * 1024

# Inserted between consecutive chapters, never before the first or after the last.
CHAPTER_SEPARATOR: Final = "—"


def _open_chapter(content: bytes):
    """Return the parsed Word document, or raise the documented error.

    The bytes, not the filename, decide whether the upload is a real Word
    document: a renamed file, a truncated ZIP, or any other archive fails here.
    """
    try:
        with zipfile.ZipFile(BytesIO(content)) as archive:
            uncompressed = sum(info.file_size for info in archive.infolist())
    except Exception as exc:  # any unreadable upload is a clean 400
        raise InvalidMergeInputError(
            f"uploaded chapter is not a readable docx archive ({type(exc).__name__})"
        ) from exc

    if uncompressed > MAX_UNCOMPRESSED_BYTES:
        raise MergeTooLargeError(
            f"chapter uncompressed size {uncompressed} > limit {MAX_UNCOMPRESSED_BYTES}"
        )

    try:
        return Document(BytesIO(content))
    except Exception as exc:  # malformed XML, missing parts, wrong package, ...
        raise InvalidMergeInputError(
            f"uploaded chapter is not a readable docx document ({type(exc).__name__})"
        ) from exc


def extract_paragraphs(content: bytes) -> list[str]:
    """Extract the ordinary body paragraphs of one chapter, in document order.

    Paragraph boundaries and text are kept exactly as stored; empty paragraphs
    stay empty. Tables, images, and other complex content are not extracted,
    which is the documented limitation of the feature.
    """
    return [paragraph.text for paragraph in _open_chapter(content).paragraphs]


class DocxMergeService:
    """Assembles one Word document from ordered ``(title, bytes)`` chapters."""

    def merge(
        self, *, chapters: Sequence[tuple[str, bytes]], options: ExportOptions
    ) -> bytes:
        """Return the merged ``.docx`` file as bytes.

        ``chapters`` is already validated and ordered exactly as the user sees
        it. Each title becomes a bold heading paragraph, followed by the source
        document's paragraphs, with an em-dash separator only between chapters.
        """
        document, section = new_formatted_document(options)

        for position, (title, content) in enumerate(chapters):
            if position > 0:
                add_body_paragraph(
                    document, CHAPTER_SEPARATOR, options, justification="center"
                )

            # "start" is the logical leading edge; in a bidi paragraph Word
            # mirrors a physical "right" to the visual left.
            add_body_paragraph(
                document, title, options, justification="start", bold=True
            )

            for text in extract_paragraphs(content):
                add_body_paragraph(document, text, options)

        return finalize_document(document, section, options)


def get_docx_merge_service() -> DocxMergeService:
    """FastAPI dependency returning the chapter merger."""
    return DocxMergeService()
