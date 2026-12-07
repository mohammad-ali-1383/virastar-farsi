"""Public Word chapter merge endpoint (`POST /api/v1/merge-docx`).

The request is ``multipart/form-data`` with two JSON string fields and the
uploaded files:

- ``chapters``: ``[{"title": "...", "file_index": 0}, ...]`` in the order the
  user sees in the interface. ``file_index`` refers to the position of the file
  in ``chapter_files``, so every title is associated with exactly one upload.
- ``options``: the formatting options of the Word export (an omitted field
  means the documented defaults).
- ``chapter_files``: one ``.docx`` file per chapter.

Every rule is enforced here as well as in the browser: chapter count, blank
titles, one-to-one metadata/file matching, the ``.docx`` extension, a readable
Word document behind each upload, and the per-file/total size limits. The
document is built in memory; no upload is kept and no provider is called.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile
from pydantic import ValidationError

from app.errors import (
    InvalidInputError,
    InvalidMergeInputError,
    MergeTooLargeError,
)
from app.schemas import ErrorResponse, ExportOptions, MergeChapter
from app.services.docx_export import DOCX_MEDIA_TYPE
from app.services.docx_merge import (
    MAX_CHAPTER_BYTES,
    MAX_CHAPTERS,
    MAX_TOTAL_BYTES,
    MERGE_FILENAME,
    MIN_CHAPTERS,
    DocxMergeService,
    get_docx_merge_service,
)

router = APIRouter(prefix="/api/v1", tags=["merge"])

ERROR_RESPONSES = {
    400: {"model": ErrorResponse, "description": "INVALID_INPUT"},
    500: {"model": ErrorResponse, "description": "INTERNAL_ERROR"},
}

CONTENT_DISPOSITION = f'attachment; filename="{MERGE_FILENAME}"'


def _parse_chapters(raw: str) -> list[MergeChapter]:
    """Parse the ``chapters`` form field into validated metadata.

    ``MergeChapter`` rejects a missing title, a non-string title, and a
    non-integer or negative ``file_index`` before any file is read.
    """
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidMergeInputError("chapters field is not valid JSON") from exc

    if not isinstance(payload, list):
        raise InvalidMergeInputError("chapters field is not a JSON array")

    chapters: list[MergeChapter] = []
    for item in payload:
        try:
            chapters.append(MergeChapter.model_validate(item))
        except ValidationError as exc:
            raise InvalidMergeInputError(
                "chapter metadata failed validation"
            ) from exc

    if not MIN_CHAPTERS <= len(chapters) <= MAX_CHAPTERS:
        raise InvalidMergeInputError(
            f"chapter count {len(chapters)} outside {MIN_CHAPTERS}..{MAX_CHAPTERS}"
        )

    titles = [chapter.title.strip() for chapter in chapters]
    if any(not title for title in titles):
        raise InvalidMergeInputError("a chapter title is empty")

    indexes = [chapter.file_index for chapter in chapters]
    # Every file is used exactly once: no duplicates, no gaps, none out of range.
    if sorted(indexes) != list(range(len(chapters))):
        raise InvalidMergeInputError("chapter file indexes do not match the uploads")

    for chapter, title in zip(chapters, titles):
        chapter.title = title

    return chapters


def _parse_options(raw: str) -> ExportOptions:
    """Parse the ``options`` form field with the Word export schema."""
    try:
        return ExportOptions.model_validate_json(raw)
    except ValidationError as exc:
        raise InvalidMergeInputError("merge options failed validation") from exc


def _read_upload(upload: UploadFile) -> bytes:
    """Read one upload, enforcing the extension and the per-file size limit."""
    filename = upload.filename or ""
    if not filename.lower().endswith(".docx"):
        raise InvalidMergeInputError("a chapter file is not a .docx upload")

    try:
        upload.file.seek(0)
        content = upload.file.read()
    except Exception as exc:  # a failed read is invalid input, never a 500
        raise InvalidMergeInputError(
            f"chapter upload could not be read ({type(exc).__name__})"
        ) from exc

    if len(content) == 0:
        raise InvalidMergeInputError("a chapter file is empty")
    if len(content) > MAX_CHAPTER_BYTES:
        raise MergeTooLargeError(
            f"chapter size {len(content)} > per-file limit {MAX_CHAPTER_BYTES}"
        )

    return content


@router.post(
    "/merge-docx",
    response_class=Response,
    responses={
        200: {
            "description": "Merged Word document.",
            "content": {DOCX_MEDIA_TYPE: {}},
        },
        **ERROR_RESPONSES,
    },
    summary="Merge Word chapters into one document",
)
def merge_docx(
    request: Request,
    chapters: str = Form(
        default="",
        description="JSON array of chapter titles and file indexes.",
    ),
    chapter_files: list[UploadFile] = File(
        default=[],
        description="One .docx file per chapter, in file_index order.",
    ),
    options: str = Form(
        default="{}",
        description="JSON object with the Word export formatting options.",
    ),
    service: DocxMergeService = Depends(get_docx_merge_service),
) -> Response:
    """Validate the chapter list and files, merge them, and return the file."""
    # Reject an oversized request before touching any upload. The exact size is
    # still checked below because Content-Length can be absent or inaccurate.
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError as exc:
            raise InvalidInputError("content-length is not a number") from exc
        if declared > MAX_TOTAL_BYTES:
            raise MergeTooLargeError(
                f"request size {declared} > total limit {MAX_TOTAL_BYTES}"
            )

    parsed_chapters = _parse_chapters(chapters)
    parsed_options = _parse_options(options)

    if len(chapter_files) != len(parsed_chapters):
        raise InvalidMergeInputError(
            f"{len(chapter_files)} files for {len(parsed_chapters)} chapters"
        )

    # Read one file at a time and stop as soon as the aggregate limit is crossed,
    # so an oversized request is rejected without buffering every upload.
    uploads: list[bytes] = []
    total_bytes = 0
    for upload in chapter_files:
        content = _read_upload(upload)
        total_bytes += len(content)
        if total_bytes > MAX_TOTAL_BYTES:
            raise MergeTooLargeError(
                f"chapter uploads {total_bytes} > total limit {MAX_TOTAL_BYTES}"
            )
        uploads.append(content)

    # `MergeChapter.file_index` is validated as a permutation of the upload
    # positions, so this rebuilds the user's displayed order exactly.
    ordered_chapters = [
        (chapter.title, uploads[chapter.file_index]) for chapter in parsed_chapters
    ]

    document = service.merge(chapters=ordered_chapters, options=parsed_options)

    return Response(
        content=document,
        media_type=DOCX_MEDIA_TYPE,
        headers={"Content-Disposition": CONTENT_DISPOSITION},
    )
