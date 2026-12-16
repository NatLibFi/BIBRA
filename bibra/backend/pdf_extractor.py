"""PDF content extraction using PyMuPDF and token-based chunk selection.

This module extracts metadata and selected text chunks from PDF documents,
using a scoring system to select the most informative content within a
token budget.
"""

import collections
import logging
from dataclasses import dataclass
from typing import Any

import pymupdf
import pymupdf4llm
import regex
import tiktoken

from bibra.backend.base import PDFExtractionError
from bibra.pages import resolve_page_indices

logger = logging.getLogger(__name__)

# Limit on how many tokens per document to include (approximately)
TOKEN_BUDGET: int = 1536
# Which OpenAI LLM tokenizer to use for counting approx tokens
TOKEN_MODEL: str = "gpt-4o-mini"
TOKEN_ENCODING = tiktoken.encoding_for_model(TOKEN_MODEL)
# PDF metadata fields not to include in extracted text
PDF_METADATA_SKIP: set[str] = {"format", "creator", "producer"}


def _comma_proportion(chunk: str) -> float:
    """Return the proportion of comma/semicolon characters in chunk."""
    if not chunk:
        return 0
    return (chunk.count(",") + chunk.count(";")) / len(chunk)


def _emph_proportion(chunk: str) -> float:
    """Return the proportion of emphasis characters in chunk."""
    if not chunk:
        return 0
    return (chunk.count("_") + chunk.count("*")) / len(chunk)


@dataclass(frozen=True)
class ChunkScore:
    """Informativeness score of a text chunk.

    Attributes:
        score: Numeric informativeness score; higher means more informative.
        feats: Set of detected feature tags (e.g. "year", "doi", "commas").
    """

    score: float
    feats: set[str]


def _chunk_score(chunk: str, page_num: int) -> ChunkScore | None:
    if not chunk.strip() or chunk == "-----":
        return None
    if "....." in chunk or ". . . . ." in chunk or "_ _ _ _ _" in chunk:
        return None
    if regex.match(r"^\W+$", chunk):
        return None

    score = -len(chunk) - 1000 * int(page_num / 2)
    feats: set[str] = set()

    if regex.search(r"(?<!\d)20\d\d(?!\d)", chunk):
        score += 500
        feats.add("year")
    if regex.search(r"\bdoi\b", chunk, regex.IGNORECASE):
        score += 1000
        feats.add("doi")
    if regex.search(r"\bisbn\b", chunk, regex.IGNORECASE):
        score += 1000
        feats.add("isbn")
    if regex.search(r"\bissn\b", chunk, regex.IGNORECASE):
        score += 1000
        feats.add("issn")
    if regex.search(r"\bhttps?\b", chunk, regex.IGNORECASE):
        score += 1000
        feats.add("http")
    if chunk.startswith("#"):
        score += 1000
        feats.add("headline")
    if _comma_proportion(chunk) > 0.01:
        score += 10000 * _comma_proportion(chunk)
        feats.add("commas")
    if _emph_proportion(chunk) > 0.01:
        score += 10000 * _emph_proportion(chunk)
        feats.add("emph")

    return ChunkScore(score, feats)


def _split_text(text: str) -> list[str]:
    """Split text into paragraphs using Markdown-style heading detection."""
    return regex.split(r"\n+(?=[#_*]*\p{Lu})", text, flags=regex.UNICODE)


def _count_tokens(text: str) -> int:
    """Approximate token count using the specified model's tokenizer."""
    return len(TOKEN_ENCODING.encode(text))


def extract_content(file_path: str, pages: list[int]) -> dict[str, Any]:
    """Extract and return PDF metadata and selected text chunks from a PDF file.

    Args:
        file_path: Path to the PDF file.
        pages: 1-based page numbers to extract (negative counts
            from the last page).

    Returns:
        A dict with keys:
            - "pdfinfo": dict of extracted metadata fields
            - "pages": list of dicts with "page" (int) and "text" (str) keys
            - "pages_requested": number of requested pages that existed in
                the document (0 means the selection was empty)

    Raises:
        PDFExtractionError: If the file cannot be read or processed as a
            PDF.
    """
    pdfinfo: dict[str, Any] = {}
    page_content: dict[int, list[str]] = collections.defaultdict(list)

    try:
        with pymupdf.open(file_path) as doc:
            # Extract metadata (skipping unwanted fields)
            for key in doc.metadata:
                if key not in PDF_METADATA_SKIP and doc.metadata.get(key):
                    pdfinfo[key] = doc.metadata.get(key)

            pages_to_extract = resolve_page_indices(pages, len(doc))

            if not pages_to_extract:
                # All requested pages are out of range; return no page text
                # rather than passing an empty list to pymupdf4llm.
                return {
                    "pdfinfo": pdfinfo,
                    "pages": [],
                    "pages_requested": 0,
                }

            # Extract text from selected pages
            page_texts = pymupdf4llm.to_markdown(
                doc,
                pages=pages_to_extract,
                page_chunks=True,
                show_progress=False,
                ignore_images=True,
                ignore_graphics=True,
                use_ocr=False,
            )
    except Exception as e:
        logger.exception("Failed to process PDF file: %s", file_path)
        raise PDFExtractionError(f"Failed to process PDF file: {file_path}: {e}") from e

    # Score all chunks
    all_chunks: list[dict[str, Any]] = []
    for page in page_texts:
        page_num = page.get("metadata", {}).get("page_number", 0)

        for chunk in _split_text(page["text"]):
            result = _chunk_score(chunk, page_num)
            if result is not None:
                all_chunks.append(
                    {
                        "text": chunk,
                        "page": page_num,
                        "score": result.score,
                        "feats": result.feats,
                        "index": len(all_chunks),
                        "length": _count_tokens(chunk),
                    }
                )

    # Select chunks within token budget
    selected_indices: set[int] = set()
    total_length = 0
    for chunk in sorted(all_chunks, key=lambda x: x["score"], reverse=True):
        if total_length + 1 + chunk["length"] <= TOKEN_BUDGET:
            selected_indices.add(chunk["index"])
            total_length += chunk["length"]

    # Group selected chunks by page
    for chunk in all_chunks:
        if chunk["index"] in selected_indices:
            page_content[chunk["page"]].append(chunk["text"])

    page_results: list[dict[str, Any]] = []
    for pageno in sorted(page_content.keys()):
        text = "\n".join(page_content[pageno])
        page_results.append({"page": pageno, "text": text})

    return {
        "pdfinfo": pdfinfo,
        "pages": page_results,
        "pages_requested": len(pages_to_extract),
    }
