import codecs
import inspect
import zipfile
from io import BytesIO

import pytest
from docx import Document
from pypdf import PdfWriter

from app.documents.extract import (
    MAX_DOCUMENT_BYTES,
    MAX_TEXT_CHARACTERS,
    DocumentExtractionResult,
    DocumentParseError,
    DocumentValidationError,
    EmptyTextFileError,
    NoExtractableTextError,
    TextControlCharacterError,
    TextEncodingError,
    TextLengthError,
    UnsupportedDocumentTypeError,
    extract_document,
)


def test_pdf_text_is_extracted():
    result = extract_document(_pdf_pages(["Contract alpha"]), "pdf")

    assert result == DocumentExtractionResult(
        text="Contract alpha",
        file_type="pdf",
        page_count=1,
        paragraph_count=None,
    )


def test_multipage_pdf_keeps_every_page():
    result = extract_document(_pdf_pages(["page-one", "page-two"]), "PDF")

    assert result.text == "page-one\npage-two"
    assert result.page_count == 2
    assert result.paragraph_count is None


def test_empty_pdf_input_is_rejected():
    with pytest.raises(DocumentValidationError, match="不能为空"):
        extract_document(b"", "pdf")


def test_damaged_pdf_is_rejected():
    with pytest.raises(DocumentParseError, match="PDF 无法解析"):
        extract_document(b"%PDF-1.4\nbroken\n%%EOF\n", "pdf")


def test_encrypted_pdf_is_rejected():
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.encrypt("secret")
    payload = BytesIO()
    writer.write(payload)

    with pytest.raises(DocumentParseError, match="已加密"):
        extract_document(payload.getvalue(), "pdf")


def test_pdf_without_text_is_rejected():
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    payload = BytesIO()
    writer.write(payload)

    with pytest.raises(NoExtractableTextError):
        extract_document(payload.getvalue(), "pdf")


def test_oversized_document_is_rejected():
    payload = b"%PDF" + b"0" * MAX_DOCUMENT_BYTES

    with pytest.raises(DocumentValidationError, match="超出限制"):
        extract_document(payload, "pdf")

    with pytest.raises(DocumentValidationError, match="超出限制"):
        extract_document(b"a" * (MAX_DOCUMENT_BYTES + 1), "txt")


def test_docx_paragraph_is_extracted():
    result = extract_document(_docx(paragraphs=["合同正文"]), "docx")

    assert "合同正文" in result.text
    assert result.file_type == "docx"
    assert result.page_count is None
    assert result.paragraph_count is not None
    assert result.paragraph_count >= 1


def test_docx_table_text_is_extracted():
    result = extract_document(_docx(table=(("甲方", "乙方"),)), "docx")

    assert "甲方" in result.text
    assert "乙方" in result.text
    assert "\t" in result.text


def test_utf8_txt_is_decoded_and_newlines_are_normalized():
    source = "甲方：应于 2026 年付款，金额￥1,000.50。\r\n乙方：承担保密义务。\r特殊字符🙂\n"
    result = extract_document(source.encode("utf-8"), "txt")

    assert result.text == source.replace("\r\n", "\n").replace("\r", "\n")
    assert result.file_type == "txt"
    assert result.source_encoding == "utf-8"
    assert "￥1,000.50。" in result.text
    assert "🙂" in result.text


def test_utf8_bom_is_removed_and_encoding_is_recorded():
    result = extract_document(codecs.BOM_UTF8 + "合同正文。\r\n".encode("utf-8"), "txt")

    assert result.text == "合同正文。\n"
    assert not result.text.startswith("\ufeff")
    assert result.source_encoding == "utf-8-sig"


def test_gb18030_chinese_txt_is_decoded_strictly():
    source = "甲方应于2026年12月31日前付款，乙方承担保密义务。"
    result = extract_document(source.encode("gb18030"), "TXT")

    assert result.text == source
    assert result.source_encoding == "gb18030"


def test_invalid_txt_encoding_and_invalid_bom_fail_without_replacement():
    with pytest.raises(TextEncodingError, match="编码无法识别"):
        extract_document(b"\xff\xff\x81", "txt")
    with pytest.raises(TextEncodingError, match="编码无法识别"):
        extract_document(codecs.BOM_UTF8 + b"\xff", "txt")


def test_empty_and_whitespace_only_txt_are_rejected():
    with pytest.raises(DocumentValidationError, match="不能为空"):
        extract_document(b"", "txt")
    with pytest.raises(EmptyTextFileError, match="为空或只包含空白"):
        extract_document(" \t\r\n\r ".encode("utf-8"), "txt")


def test_txt_character_limit_and_control_characters_are_enforced():
    with pytest.raises(TextLengthError, match="处理长度限制"):
        extract_document(b"a" * (MAX_TEXT_CHARACTERS + 1), "txt")
    with pytest.raises(TextControlCharacterError, match="控制字符"):
        extract_document(b"clause\x01text", "txt")


def test_txt_parser_rejects_non_text_file_signatures():
    with pytest.raises(DocumentValidationError, match="不一致"):
        extract_document(b"%PDF-1.4", "txt")


def test_empty_docx_input_is_rejected():
    with pytest.raises(DocumentValidationError, match="不能为空"):
        extract_document(b"", "docx")


def test_docx_without_document_xml_is_rejected():
    payload = BytesIO()
    with zipfile.ZipFile(payload, "w") as package:
        package.writestr("word/other.xml", "<root/>")

    with pytest.raises(DocumentValidationError, match="document.xml"):
        extract_document(payload.getvalue(), "docx")


def test_damaged_docx_is_rejected():
    with pytest.raises(DocumentParseError, match="DOCX 无法解析"):
        extract_document(b"PK\x03\x04not-a-zip", "docx")


def test_unsupported_type_is_rejected():
    with pytest.raises(UnsupportedDocumentTypeError):
        extract_document(b"\xd0\xcf\x11\xe0", "doc")


def test_declared_type_must_match_content():
    pdf = _pdf_pages(["only-pdf"])
    docx = _docx(paragraphs=["only-docx"])

    with pytest.raises(DocumentValidationError, match="不一致"):
        extract_document(pdf, "docx")
    with pytest.raises(DocumentValidationError, match="不一致"):
        extract_document(docx, "pdf")
    with pytest.raises(DocumentValidationError, match="不一致"):
        extract_document(_pdf_pages(["not text"]), "txt")


def test_non_bytes_input_is_rejected():
    with pytest.raises(DocumentValidationError, match="bytes"):
        extract_document("not-bytes", "pdf")  # type: ignore[arg-type]
    with pytest.raises(DocumentValidationError, match="bytes"):
        extract_document(bytearray(b"%PDF"), "pdf")  # type: ignore[arg-type]


def test_result_exposes_the_agreed_fields():
    result = extract_document(_pdf_pages(["fields"]), "pdf")

    assert set(DocumentExtractionResult.__dataclass_fields__) == {
        "text",
        "file_type",
        "page_count",
        "paragraph_count",
        "source_encoding",
    }
    assert isinstance(result.text, str)
    assert result.file_type == "pdf"


def test_parser_does_not_depend_on_storage_or_services():
    import app.documents.extract as extract

    source = inspect.getsource(extract)
    for name in ("minio", "psycopg", "redis", "fastapi", "httpx", "sqlalchemy"):
        assert name not in source


def _pdf_pages(texts: list[str]) -> bytes:
    objects: list[bytes] = []
    font_id = 3 + len(texts) * 2
    kids = " ".join(f"{3 + index * 2} 0 R" for index in range(len(texts)))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(texts)} >>".encode())
    for index, text in enumerate(texts):
        content_id = 4 + index * 2
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Contents {content_id} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>"
            ).encode()
        )
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    header = b"%PDF-1.4\n"
    body = b""
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(header) + len(body))
        body += f"{number} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref_at = len(header) + len(body)
    xref = [f"xref\n0 {len(objects) + 1}\n".encode(), b"0000000000 65535 f \n"]
    xref.extend(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return header + body + b"".join(xref) + trailer


def _docx(*, paragraphs: list[str] | None = None, table: tuple[tuple[str, ...], ...] | None = None) -> bytes:
    document = Document()
    for paragraph in paragraphs or []:
        document.add_paragraph(paragraph)
    if table is not None:
        rows = document.add_table(rows=len(table), cols=len(table[0]))
        for row_index, row in enumerate(table):
            for column_index, value in enumerate(row):
                rows.cell(row_index, column_index).text = value
    payload = BytesIO()
    document.save(payload)
    return payload.getvalue()
