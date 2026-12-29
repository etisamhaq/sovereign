"""Read the text out of uploaded PDF, Word and plain-text files.

Files are read in memory and never stored.
"""

from __future__ import annotations

import io
import logging
import zipfile
from typing import Iterator

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 500
#: A .docx is a zip file; refuse one that unpacks to something enormous.
MAX_UNPACKED_BYTES = 100 * 1024 * 1024
#: Stop reading here. Well above what one audit accepts, so the page can still
#: tell the user how much too long the document is.
MAX_TEXT_CHARS = 400_000


class DocumentError(ValueError):
    """The file can't be used. The message is written for the user."""


def extract_text(data: bytes, filename: str) -> str:
    """Return the text of a document, or raise ``DocumentError``."""
    if len(data) > MAX_FILE_BYTES:
        raise DocumentError('This file is larger than 10 MB. Upload a smaller one.')
    name = filename.lower()
    # Trust the content over the file name.
    if data.startswith(b'%PDF-'):
        chunks = _read_pdf(data)
    elif data.startswith(b'PK') and name.endswith('.docx'):
        chunks = _read_docx(data)
    elif name.endswith(('.txt', '.md')):
        chunks = _read_plain(data)
    elif name.endswith('.doc'):
        raise DocumentError('This is an old Word format. Save it as .docx and upload it again.')
    else:
        raise DocumentError('Upload a PDF, Word (.docx) or text file.')

    parts, length = [], 0
    try:
        for chunk in chunks:
            parts.append(chunk)
            length += len(chunk)
            if length >= MAX_TEXT_CHARS:
                break
    except DocumentError:
        raise
    except Exception as exc:
        logger.info('Could not read an uploaded document: %s', type(exc).__name__)
        raise DocumentError('This file could not be read. It may be damaged.') from exc

    text = '\n'.join(parts).replace('\x00', '').strip()
    if not text:
        raise DocumentError(
            'No text was found in this file. If it is a scan, upload a version with selectable text.'
        )
    return text


def _read_pdf(data: bytes) -> Iterator[str]:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    # Many PDFs are "encrypted" with an empty password and open normally.
    if reader.is_encrypted and not reader.decrypt(''):
        raise DocumentError('This PDF is password-protected. Remove the password and upload it again.')
    if len(reader.pages) > MAX_PDF_PAGES:
        raise DocumentError(f'This PDF has more than {MAX_PDF_PAGES} pages. Upload a shorter one.')
    for page in reader.pages:
        yield page.extract_text() or ''


def _read_docx(data: bytes) -> Iterator[str]:
    from docx import Document
    from docx.table import Table

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(info.file_size for info in archive.infolist()) > MAX_UNPACKED_BYTES:
            raise DocumentError('This Word file is too large to read.')
    for block in Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                # Merged cells are repeated by python-docx.
                yield ' | '.join(dict.fromkeys(cell.text.strip() for cell in row.cells if cell.text.strip()))
        else:
            yield block.text


def _read_plain(data: bytes) -> Iterator[str]:
    try:
        yield data.decode('utf-8-sig')
    except UnicodeDecodeError:
        yield data.decode('cp1252', errors='replace')
