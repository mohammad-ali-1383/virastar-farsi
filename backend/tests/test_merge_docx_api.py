"""Tests for ``POST /api/v1/merge-docx`` (`word-merge-spec.md`)."""

from __future__ import annotations

import base64
import io
import json
import zipfile

import pytest
from docx import Document
from docx.oxml.ns import qn
from fastapi.testclient import TestClient

import app.routers.merge_docx as merge_router
from app.errors import INVALID_INPUT, InvalidMergeInputError, MergeTooLargeError
from app.schemas import ExportOptions
from app.services.docx_export import DOCX_MEDIA_TYPE
from app.services.docx_merge import (
    MAX_CHAPTERS,
    MERGE_FILENAME,
    DocxMergeService,
    extract_paragraphs,
)

MERGE_URL = "/api/v1/merge-docx"

DOCX_MIME = DOCX_MEDIA_TYPE

# A valid 1x1 PNG, used where only the image format matters.
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

INVALID_MERGE_MESSAGE = InvalidMergeInputError.message
TOO_LARGE_MESSAGE = MergeTooLargeError.message


# --- Helpers --------------------------------------------------------------- #


def _docx(paragraphs: list[str]) -> bytes:
    """Build a real ``.docx`` file whose body contains ``paragraphs``."""
    document = Document()
    for text in paragraphs:
        document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _chapters(*titles: str) -> list[dict[str, object]]:
    return [{"title": title, "file_index": index} for index, title in enumerate(titles)]


def _files(*contents: bytes) -> list[tuple[str, tuple[str, bytes, str]]]:
    return [
        ("chapter_files", (f"chapter-{index}.docx", content, DOCX_MIME))
        for index, content in enumerate(contents)
    ]


def _post(
    client: TestClient,
    chapters: object,
    contents: list[bytes],
    *,
    options: object | None = None,
    filenames: list[str] | None = None,
):
    files = [
        (
            "chapter_files",
            (
                filenames[index] if filenames is not None else f"chapter-{index}.docx",
                content,
                DOCX_MIME,
            ),
        )
        for index, content in enumerate(contents)
    ]
    data: dict[str, str] = {
        "chapters": chapters if isinstance(chapters, str) else json.dumps(chapters)
    }
    if options is not None:
        data["options"] = options if isinstance(options, str) else json.dumps(options)
    return client.post(MERGE_URL, data=data, files=files)


def _paragraphs(response) -> list[str]:
    return [paragraph.text for paragraph in Document(io.BytesIO(response.content)).paragraphs]


# The TOC page adds a title paragraph followed by one cached TOC entry per
# chapter; the chapter body starts at the first Heading 1 paragraph.
def _body_start(response) -> int:
    paragraphs = Document(io.BytesIO(response.content)).paragraphs
    return next(
        index
        for index, paragraph in enumerate(paragraphs)
        if paragraph.style.name == "Heading 1"
    )


def _body_paragraphs(response) -> list[str]:
    return _paragraphs(response)[_body_start(response):]


def _part(content: bytes, name: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return archive.read(name)


def _corrupt_document_xml(content: bytes) -> bytes:
    """Return the archive with a malformed main document part."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as source, zipfile.ZipFile(
        buffer, "w"
    ) as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "word/document.xml":
                data = b"<w:document"  # truncated XML
            target.writestr(item, data)
    return buffer.getvalue()


def _error(response) -> str:
    assert response.status_code == 400
    body = response.json()
    assert sorted(body) == ["error", "message"]
    assert body["error"] == INVALID_INPUT
    return body["message"]


# --- Success path ---------------------------------------------------------- #


def test_merge_returns_one_downloadable_docx(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول: مقدمه", "فصل دوم: مبانی"),
        [_docx(["متن اول", "خط دوم"]), _docx(["متن دوم"])],
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == DOCX_MEDIA_TYPE
    assert (
        response.headers["content-disposition"]
        == f'attachment; filename="{MERGE_FILENAME}"'
    )
    assert response.content[:2] == b"PK"


def test_titles_paragraphs_and_order_follow_the_request(client: TestClient) -> None:
    first = _docx(["اول-۱", "اول-۲", ""])
    second = _docx(["دوم-۱"])
    third = _docx(["سوم-۱", "سوم-۲"])

    response = _post(
        client,
        _chapters("فصل یک", "فصل دو", "فصل سه"),
        [first, second, third],
    )

    assert _body_paragraphs(response) == [
        "فصل یک",
        "اول-۱",
        "اول-۲",
        "",
        "—",
        "فصل دو",
        "دوم-۱",
        "—",
        "فصل سه",
        "سوم-۱",
        "سوم-۲",
    ]


def test_separators_appear_only_between_chapters(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("الف", "ب", "ج"),
        [_docx(["۱"]), _docx(["۲"]), _docx(["۳"])],
    )

    paragraphs = _body_paragraphs(response)
    assert paragraphs.count("—") == 2
    assert paragraphs[0] != "—"
    assert paragraphs[-1] != "—"
    # One separator paragraph, immediately before each chapter after the first.
    assert paragraphs[2] == "—"
    assert paragraphs[5] == "—"


def test_file_index_decides_the_order_not_the_upload_order(client: TestClient) -> None:
    # The UI order is B (file 1) then A (file 0); that is the output order.
    chapters = [
        {"title": "ب", "file_index": 1},
        {"title": "الف", "file_index": 0},
    ]
    response = _post(
        client,
        chapters,
        [_docx(["متن الف"]), _docx(["متن ب"])],
    )

    assert _body_paragraphs(response) == ["ب", "متن ب", "—", "الف", "متن الف"]


def test_titles_are_headings_with_complex_script_bold(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
    )

    body = _part(response.content, "word/document.xml")
    first_paragraph = Document(io.BytesIO(response.content)).paragraphs[_body_start(response)]
    runs = first_paragraph.runs
    assert len(runs) == 1
    rPr = runs[0]._r.find(qn("w:rPr"))
    assert rPr.find(qn("w:bCs")) is not None
    assert b"\xd9\x81\xd8\xb5\xd9\x84" in body  # «فصل» is stored as UTF-8

    # The title is visually right-aligned: "start" is the logical leading edge
    # of a bidi paragraph, whereas a physical "right" would render on the left.
    pPr = first_paragraph._p.find(qn("w:pPr"))
    assert pPr.find(qn("w:bidi")) is not None
    assert pPr.find(qn("w:jc")).get(qn("w:val")) == "start"

    # The em-dash separator is centered.
    separator = Document(io.BytesIO(response.content)).paragraphs[_body_start(response) + 2]
    separator_pPr = separator._p.find(qn("w:pPr"))
    assert separator_pPr.find(qn("w:jc")).get(qn("w:val")) == "center"


def test_correction_length_limit_does_not_apply_to_merge(client: TestClient) -> None:
    long_paragraph = "ا" * 5000
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx([long_paragraph]), _docx(["کوتاه"])],
    )

    assert response.status_code == 200
    assert _body_paragraphs(response)[1] == long_paragraph


def test_route_is_registered_and_documented(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    operation = schema["paths"][MERGE_URL]["post"]

    assert operation["responses"].keys() == {"200", "400", "500"}
    assert DOCX_MEDIA_TYPE in operation["responses"]["200"]["content"]


# --- Table of contents and headings --------------------------------------- #


def test_toc_shows_chapter_titles_before_the_chapters(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
    )

    paragraphs = Document(io.BytesIO(response.content)).paragraphs
    assert paragraphs[0].text == "فهرست مطالب"
    # The TOC entries are real paragraphs, not an empty field result.
    assert [
        paragraph.text.rstrip("\t") for paragraph in paragraphs[1:3]
    ] == ["فصل اول", "فصل دوم"]
    assert _body_start(response) == 3
    assert paragraphs[3].text == "فصل اول"
    assert paragraphs[3].style.name == "Heading 1"


def test_toc_field_has_cached_entries_and_asks_word_to_update(
    client: TestClient,
) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
    )

    paragraphs = Document(io.BytesIO(response.content)).paragraphs
    first_entry = paragraphs[1]._p.xml
    last_entry = paragraphs[2]._p.xml
    assert 'w:fldCharType="begin"' in first_entry
    assert 'w:fldCharType="separate"' in first_entry
    assert 'w:dirty="true"' in first_entry
    assert ' TOC \\o "1-1" \\h \\z \\u ' in first_entry
    assert 'w:fldCharType="end"' in last_entry
    # The TOC field ends before the chapter headings.
    assert 'w:fldCharType' not in paragraphs[3]._p.xml
    assert b"w:updateFields" in _part(response.content, "word/settings.xml")


def test_toc_entries_reference_chapter_bookmarks_with_page_fields(
    client: TestClient,
) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
    )

    document = Document(io.BytesIO(response.content))
    headings = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.style.name == "Heading 1"
    ]
    bookmarks = []
    for heading in headings:
        starts = heading._p.findall(qn("w:bookmarkStart"))
        assert len(starts) == 1
        bookmarks.append(starts[0].get(qn("w:name")))
    assert len(set(bookmarks)) == len(bookmarks) == 2

    entries = document.paragraphs[1:3]
    assert [entry.text.rstrip("\t") for entry in entries] == [
        "فصل اول",
        "فصل دوم",
    ]
    for entry, title, bookmark in zip(entries, ["فصل اول", "فصل دوم"], bookmarks):
        xml = entry._p.xml
        assert "w:fldCharType=\"begin\"" in xml
        assert "w:fldCharType=\"separate\"" in xml
        assert "w:fldCharType=\"end\"" in xml
        assert f' PAGEREF {bookmark} \\h ' in xml

        # The title is an internal Word hyperlink to the chapter bookmark,
        # placed before the tab and page reference.
        hyperlinks = entry._p.findall(qn("w:hyperlink"))
        assert len(hyperlinks) == 1
        assert hyperlinks[0].get(qn("w:anchor")) == bookmark
        assert "".join(
            node.text or "" for node in hyperlinks[0].iter(qn("w:t"))
        ) == title
        children = list(entry._p)
        hyperlink_index = children.index(hyperlinks[0])
        assert any(
            child.tag == qn("w:r") and child.find(qn("w:tab")) is not None
            for child in children[hyperlink_index + 1 :]
        )
    # No page number is guessed or hardcoded: the entry text is exactly the
    # chapter title (the cached PAGEREF result is empty), and Word fills in the
    # real page number from the bookmark when it updates fields.
    assert [entry.text.rstrip("\t") for entry in entries] == [
        heading.text for heading in headings
    ]


def test_chapter_titles_use_heading_1_in_selected_order(client: TestClient) -> None:
    chapters = [
        {"title": "ب", "file_index": 1},
        {"title": "الف", "file_index": 0},
    ]
    response = _post(client, chapters, [_docx(["متن الف"]), _docx(["متن ب"])])

    document = Document(io.BytesIO(response.content))
    headings = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.style.name == "Heading 1"
    ]
    assert [paragraph.text for paragraph in headings] == ["ب", "الف"]
    # The TOC entries follow the same selected order.
    assert [
        paragraph.text.rstrip("\t") for paragraph in document.paragraphs[1:3]
    ] == ["ب", "الف"]
    assert document.paragraphs[0].style.name != "Heading 1"


def test_first_chapter_heading_starts_on_a_new_page(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
    )

    document = Document(io.BytesIO(response.content))
    headings = [
        paragraph
        for paragraph in document.paragraphs
        if paragraph.style.name == "Heading 1"
    ]
    assert headings[0].paragraph_format.page_break_before is True
    assert all(
        paragraph.paragraph_format.page_break_before is not True
        for paragraph in headings[1:]
    )


# --- Formatting ------------------------------------------------------------ #


def test_selected_options_are_applied_to_the_merged_document(
    client: TestClient,
) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
        options={
            "font": "Tahoma",
            "font_size": 18,
            "line_spacing": 2,
            "alignment": "center",
            "margins": "wide",
            "page_numbers": True,
            "page_number_position": "right",
            "page_border": True,
        },
    )

    document = Document(io.BytesIO(response.content))
    section = document.sections[0]
    assert round(section.top_margin.cm, 2) == 3.5
    assert round(section.left_margin.cm, 2) == 3.5

    body = _part(response.content, "word/document.xml")
    assert b'w:pgBorders' in body
    first_rPr = document.paragraphs[_body_start(response)].runs[0]._r.find(qn("w:rPr"))
    rFonts = first_rPr.find(qn("w:rFonts"))
    assert rFonts.get(qn("w:cs")) == "Tahoma"
    assert first_rPr.find(qn("w:szCs")).get(qn("w:val")) == "36"

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        footers = [name for name in archive.namelist() if name.startswith("word/footer")]
        assert len(footers) == 1
        footer = archive.read(footers[0])
    assert b"PAGE" in footer
    assert b'w:jc w:val="start"' in footer


def test_header_image_is_repeated_in_the_section_header(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
        options={"header_image_base64": base64.b64encode(PNG_1X1).decode("ascii")},
    )

    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
        headers = [name for name in names if name.startswith("word/header")]
        media = [name for name in names if name.startswith("word/media/")]
        assert len(headers) == 1
        assert len(media) == 1
        assert b"w:drawing" in archive.read(headers[0])

    body = Document(io.BytesIO(response.content))
    assert len(body.sections[0]._sectPr.findall(qn("w:headerReference"))) == 1


def test_invalid_options_are_rejected(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
        options={"font": "Comic Sans"},
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


def test_malformed_options_json_is_rejected(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
        options="{not json",
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


# --- Validation ------------------------------------------------------------ #


@pytest.mark.parametrize("count", [0, 1], ids=["zero", "one"])
def test_fewer_than_two_chapters_are_rejected(client: TestClient, count: int) -> None:
    chapters = _chapters(*[f"فصل {index}" for index in range(count)])
    response = _post(client, chapters, [_docx(["متن"]) for _ in range(count)])

    assert _error(response) == INVALID_MERGE_MESSAGE


def test_more_than_twenty_chapters_are_rejected(client: TestClient) -> None:
    count = MAX_CHAPTERS + 1
    response = _post(
        client,
        _chapters(*[f"فصل {index}" for index in range(count)]),
        [_docx(["متن"]) for _ in range(count)],
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


@pytest.mark.parametrize(
    "title",
    ["", "   ", "\t\n"],
    ids=["empty", "spaces", "whitespace"],
)
def test_blank_titles_are_rejected(client: TestClient, title: str) -> None:
    response = _post(
        client,
        _chapters("فصل اول", title),
        [_docx(["متن"]), _docx(["متن"])],
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


def test_titles_are_trimmed_before_use(client: TestClient) -> None:
    response = _post(
        client,
        [
            {"title": "  فصل اول  ", "file_index": 0},
            {"title": "\tفصل دوم\n", "file_index": 1},
        ],
        [_docx(["متن"]), _docx(["متن"])],
    )

    assert _body_paragraphs(response)[0] == "فصل اول"
    assert "فصل دوم" in _body_paragraphs(response)


def test_missing_file_for_a_chapter_is_rejected(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"])],
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


def test_extra_file_is_rejected(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"]), _docx(["متن"])],
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


@pytest.mark.parametrize(
    "chapters",
    [
        pytest.param(
            [{"title": "الف", "file_index": 0}, {"title": "ب", "file_index": 0}],
            id="duplicate-index",
        ),
        pytest.param(
            [{"title": "الف", "file_index": 0}, {"title": "ب", "file_index": 2}],
            id="index-out-of-range",
        ),
        pytest.param(
            [{"title": "الف", "file_index": "0"}, {"title": "ب", "file_index": 1}],
            id="string-index",
        ),
        pytest.param(
            [{"title": "الف", "file_index": -1}, {"title": "ب", "file_index": 1}],
            id="negative-index",
        ),
        pytest.param(
            [{"file_index": 0}, {"title": "ب", "file_index": 1}],
            id="missing-title",
        ),
    ],
)
def test_invalid_chapter_metadata_is_rejected(
    client: TestClient, chapters: list[dict[str, object]]
) -> None:
    response = _post(client, chapters, [_docx(["متن"]), _docx(["متن"])])

    assert _error(response) == INVALID_MERGE_MESSAGE


@pytest.mark.parametrize(
    "chapters",
    [
        pytest.param("{not json", id="invalid-json"),
        pytest.param({"title": "الف"}, id="object-instead-of-array"),
        pytest.param("[]", id="json-empty-array"),
    ],
)
def test_malformed_chapters_field_is_rejected(
    client: TestClient, chapters: object
) -> None:
    response = _post(client, chapters, [_docx(["متن"]), _docx(["متن"])])

    assert _error(response) == INVALID_MERGE_MESSAGE


def test_missing_chapters_field_is_rejected(client: TestClient) -> None:
    response = client.post(
        MERGE_URL,
        files=_files(_docx(["متن"]), _docx(["متن"])),
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


def test_non_docx_extension_is_rejected_even_with_valid_content(
    client: TestClient,
) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
        filenames=["chapter-0.docx", "chapter-1.txt"],
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(b"this is not a docx", id="plain-text"),
        pytest.param(b"PK\x03\x04broken", id="broken-zip"),
        pytest.param(b"PK", id="zip-magic-only"),
        pytest.param(b"", id="empty"),
    ],
)
def test_unreadable_docx_content_is_rejected(
    client: TestClient, content: bytes
) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), content],
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


def test_a_docx_with_malformed_xml_is_rejected(client: TestClient) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _corrupt_document_xml(_docx(["متن"]))],
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


def test_a_zip_that_is_not_a_word_document_is_rejected(client: TestClient) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("hello.txt", "not a document")
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), buffer.getvalue()],
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


def test_missing_all_files_is_rejected(client: TestClient) -> None:
    response = client.post(
        MERGE_URL,
        data={"chapters": json.dumps(_chapters("فصل اول", "فصل دوم"))},
    )

    assert _error(response) == INVALID_MERGE_MESSAGE


# --- Resource limits ------------------------------------------------------- #


def test_oversized_chapter_file_is_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(merge_router, "MAX_CHAPTER_BYTES", 10)

    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
    )

    assert _error(response) == TOO_LARGE_MESSAGE


def test_oversized_total_request_is_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(merge_router, "MAX_TOTAL_BYTES", 10)

    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن"]), _docx(["متن"])],
    )

    assert _error(response) == TOO_LARGE_MESSAGE


# --- No LLM and no correction call ----------------------------------------- #


def test_merge_never_calls_the_correction_service(
    client: TestClient, stub_service, provider_transport
) -> None:
    response = _post(
        client,
        _chapters("فصل اول", "فصل دوم"),
        [_docx(["متن اول"]), _docx(["متن دوم"])],
    )

    assert response.status_code == 200
    assert stub_service.received == []
    assert provider_transport.requests == []


def test_merge_service_does_not_depend_on_the_correction_service() -> None:
    # The merger is constructible and usable with no provider or service wiring.
    service = DocxMergeService()
    content = _docx(["متن"])
    assert extract_paragraphs(content) == ["متن"]
    assert service.merge(
        chapters=[("الف", content), ("ب", content)], options=ExportOptions()
    )[:2] == b"PK"


def test_correction_endpoint_is_unaffected(client: TestClient, stub_service) -> None:
    # Regression: the existing correction contract still works after the router
    # was added.
    response = client.post(
        "/api/v1/correct", json={"text": "متن", "style": "preserve"}
    )

    assert response.status_code == 200
    assert response.json()["corrected_text"] == "متن"
    assert stub_service.received == ["متن"]
