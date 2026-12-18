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
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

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

# The Table of Contents field lists only chapter titles (Heading 1). Its cached
# result is populated with one entry per chapter (title plus a ``PAGEREF`` to
# the heading bookmark), so the entries are visible even in readers that do not
# update fields. The actual page numbers depend on Word's layout engine; Word
# resolves the ``PAGEREF`` fields and rebuilds the TOC when it updates fields.
TOC_TITLE: Final = "فهرست مطالب"
TOC_INSTRUCTION: Final = ' TOC \\o "1-1" \\h \\z \\u '
TOC_BOOKMARK_PREFIX: Final = "_Toc"
HEADING_STYLE: Final = "Heading 1"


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


def _request_toc_field_update(document) -> None:
    """Ask Word to update fields (the TOC) when the document is opened."""
    settings = document.settings.element
    if settings.find(qn("w:updateFields")) is not None:
        return

    update = OxmlElement("w:updateFields")
    update.set(qn("w:val"), "true")
    # ``w:updateFields`` precedes ``w:compat`` in the settings schema.
    compat = settings.find(qn("w:compat"))
    if compat is not None:
        compat.addprevious(update)
    else:
        settings.append(update)


def _toc_bookmark(position: int) -> str:
    """Return the stable bookmark name for the chapter at ``position``."""
    return f"{TOC_BOOKMARK_PREFIX}{position + 1:09d}"


def _append_field_char(paragraph, field_char_type: str, *, dirty: bool = False) -> None:
    """Append one ``w:fldChar`` marker run to ``paragraph``."""
    element = OxmlElement("w:fldChar")
    element.set(qn("w:fldCharType"), field_char_type)
    if dirty:
        element.set(qn("w:dirty"), "true")
    paragraph.add_run()._r.append(element)


def _append_instruction(paragraph, instruction: str) -> None:
    """Append one ``w:instrText`` instruction run to ``paragraph``."""
    element = OxmlElement("w:instrText")
    element.set(qn("xml:space"), "preserve")
    element.text = instruction
    paragraph.add_run()._r.append(element)


def _append_internal_hyperlink(paragraph, anchor: str, text: str) -> None:
    """Append ``text`` as an internal hyperlink to the bookmark ``anchor``."""
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("w:anchor"), anchor)
    hyperlink.set(qn("w:history"), "1")
    run = paragraph.add_run(text)
    paragraph._p.remove(run._r)
    hyperlink.append(run._r)
    paragraph._p.append(hyperlink)


def _append_page_reference(paragraph, bookmark: str) -> None:
    """Append a ``PAGEREF`` field pointing at a chapter heading bookmark.

    No page number is cached: the real starting page is computed by Word from
    the bookmark's position when fields are updated.
    """
    _append_field_char(paragraph, "begin")
    _append_instruction(paragraph, f" PAGEREF {bookmark} \\h ")
    _append_field_char(paragraph, "separate")
    _append_field_char(paragraph, "end")


def _add_toc_entry(
    document,
    options: ExportOptions,
    title: str,
    bookmark: str,
    *,
    first: bool,
    last: bool,
) -> None:
    """Add one cached TOC entry paragraph inside the TOC field result."""
    paragraph = add_body_paragraph(document, "", options, justification="start")
    if first:
        _append_field_char(paragraph, "begin", dirty=True)
        _append_instruction(paragraph, TOC_INSTRUCTION)
        _append_field_char(paragraph, "separate")

    _append_internal_hyperlink(paragraph, bookmark, title)
    paragraph.add_run()._r.append(OxmlElement("w:tab"))
    _append_page_reference(paragraph, bookmark)

    if last:
        _append_field_char(paragraph, "end")


def _add_table_of_contents(
    document, options: ExportOptions, titles: Sequence[str]
) -> None:
    """Add the TOC label and its populated field as the first page."""
    add_body_paragraph(
        document, TOC_TITLE, options, justification="center", bold=True
    )
    for position, title in enumerate(titles):
        _add_toc_entry(
            document,
            options,
            title,
            _toc_bookmark(position),
            first=position == 0,
            last=position == len(titles) - 1,
        )
    _request_toc_field_update(document)


def _add_bookmark(paragraph, bookmark_id: int, name: str) -> None:
    """Wrap the runs of ``paragraph`` in a named bookmark."""
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:id"), str(bookmark_id))
    start.set(qn("w:name"), name)
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), str(bookmark_id))

    p = paragraph._p
    pPr = p.find(qn("w:pPr"))
    if pPr is not None:
        pPr.addnext(start)
    else:
        p.insert(0, start)
    p.append(end)


def _apply_heading_style(document, paragraph) -> None:
    """Make ``paragraph`` a built-in Heading 1 while keeping its look.

    The direct run/paragraph formatting already applied stays in effect; the
    template heading's blue color and top spacing are overridden so the title
    looks as it did as a plain bold paragraph.
    """
    paragraph.style = document.styles[HEADING_STYLE]
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(0)
    for run in paragraph.runs:
        run.font.color.rgb = RGBColor(0, 0, 0)


class DocxMergeService:
    """Assembles one Word document from ordered ``(title, bytes)`` chapters."""

    def merge(
        self, *, chapters: Sequence[tuple[str, bytes]], options: ExportOptions
    ) -> bytes:
        """Return the merged ``.docx`` file as bytes.

        ``chapters`` is already validated and ordered exactly as the user sees
        it. The document starts with an automatic Table of Contents, then each
        title becomes a Heading 1 paragraph followed by the source document's
        paragraphs, with an em-dash separator only between chapters.
        """
        document, section = new_formatted_document(options)
        _add_table_of_contents(document, options, [title for title, _ in chapters])

        for position, (title, content) in enumerate(chapters):
            if position > 0:
                add_body_paragraph(
                    document, CHAPTER_SEPARATOR, options, justification="center"
                )

            # "start" is the logical leading edge; in a bidi paragraph Word
            # mirrors a physical "right" to the visual left.
            title_paragraph = add_body_paragraph(
                document, title, options, justification="start", bold=True
            )
            _apply_heading_style(document, title_paragraph)
            _add_bookmark(title_paragraph, position + 1, _toc_bookmark(position))
            if position == 0:
                # Start the chapter content on a new page after the TOC.
                title_paragraph.paragraph_format.page_break_before = True

            for text in extract_paragraphs(content):
                add_body_paragraph(document, text, options)

        return finalize_document(document, section, options)


def get_docx_merge_service() -> DocxMergeService:
    """FastAPI dependency returning the chapter merger."""
    return DocxMergeService()
