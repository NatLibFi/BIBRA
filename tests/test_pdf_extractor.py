"""Tests for the PDF extractor module."""

import os

import pymupdf
import pytest

from bibra.backend.base import BackendError, PDFExtractionError
from bibra.backend.pdf_extractor import (
    PDF_METADATA_SKIP,
    TOKEN_BUDGET,
    TOKEN_MODEL,
    _chunk_score,
    _comma_proportion,
    _count_tokens,
    _emph_proportion,
    _split_text,
    extract_content,
)
from bibra.pages import DEFAULT_PAGES

FIXTURE_DIR = os.path.join(os.path.dirname(__file__), "..", "cypress", "fixtures")
SAMPLE_PDF = os.path.join(FIXTURE_DIR, "test-document.pdf")


class TestCommaProportion:
    """Tests for _comma_proportion function."""

    def test_empty_string(self):
        """Empty string should return 0."""
        assert _comma_proportion("") == 0

    def test_no_commas(self):
        """String without commas should return 0."""
        assert _comma_proportion("hello world") == 0

    def test_only_commas(self):
        """String of only commas should return 1."""
        assert _comma_proportion(",,,") == 1.0

    def test_mixed_semicolons(self):
        """String with commas and semicolons should count both."""
        result = _comma_proportion("a,b;c")
        assert result == 0.4  # 2 separators in 5 chars


class TestEmphProportion:
    """Tests for _emph_proportion function."""

    def test_empty_string(self):
        """Empty string should return 0."""
        assert _emph_proportion("") == 0

    def test_no_emphasis(self):
        """String without emphasis chars should return 0."""
        assert _emph_proportion("hello world") == 0

    def test_only_asterisks(self):
        """String of only asterisks should return 1."""
        assert _emph_proportion("***") == 1.0

    def test_mixed_emphasis(self):
        """String with both _ and * should count both."""
        result = _emph_proportion("a*b_c")
        assert result == 0.4  # 2 emph chars in 5 chars


class TestChunkScore:
    """Tests for _chunk_score function."""

    def test_empty_chunk(self):
        """Empty chunk should return None."""
        assert _chunk_score("", 0) is None

    def test_whitespace_only_chunk(self):
        """Whitespace-only chunk should return None."""
        assert _chunk_score("   ", 0) is None

    def test_dots_only_chunk(self):
        """Chunk with only dots should return None."""
        assert _chunk_score(".....", 0) is None

    def test_non_word_chunk(self):
        """Chunk with only non-word chars should return None."""
        assert _chunk_score("!!!", 0) is None

    def test_year_detection(self):
        """Chunk with a year should get +500 score and 'year' feat."""
        result = _chunk_score("Published in 2024", 0)
        assert result is not None
        assert "year" in result.feats

    def test_doi_detection(self):
        """Chunk with DOI should get +1000 score and 'doi' feat."""
        result = _chunk_score("DOI: 10.1234/test", 0)
        assert result is not None
        assert "doi" in result.feats

    def test_isbn_detection(self):
        """Chunk with ISBN should get +1000 score and 'isbn' feat."""
        result = _chunk_score("ISBN: 978-0-123456-78-9", 0)
        assert result is not None
        assert "isbn" in result.feats

    def test_issn_detection(self):
        """Chunk with ISSN should get +1000 score and 'issn' feat."""
        result = _chunk_score("ISSN: 1234-5678", 0)
        assert result is not None
        assert "issn" in result.feats

    def test_http_detection(self):
        """Chunk with URL should get +1000 score and 'http' feat."""
        result = _chunk_score("https://example.com", 0)
        assert result is not None
        assert "http" in result.feats

    def test_headline_detection(self):
        """Chunk starting with # should get +1000 score and 'headline' feat."""
        result = _chunk_score("# Introduction", 0)
        assert result is not None
        assert "headline" in result.feats

    def test_high_comma_proportion(self):
        """Chunk with high comma proportion should get bonus score."""
        result = _chunk_score("a,b,c,d,e,f,g", 0)
        assert result is not None
        assert "commas" in result.feats

    def test_high_emph_proportion(self):
        """Chunk with high emphasis proportion should get bonus score."""
        result = _chunk_score("*a*b*c*d*", 0)
        assert result is not None
        assert "emph" in result.feats

    def test_page_penalty(self):
        """Later pages should get a score penalty."""
        result0 = _chunk_score("Test content here", 0)
        result5 = _chunk_score("Test content here", 5)
        assert result0 is not None
        assert result5 is not None
        assert result5.score < result0.score  # later page has lower score


class TestSplitText:
    """Tests for _split_text function."""

    def test_single_paragraph(self):
        """Single paragraph should return as single element."""
        result = _split_text("Single paragraph")
        assert len(result) == 1
        assert result[0] == "Single paragraph"

    def test_split_on_heading(self):
        """Text with Markdown headings should split correctly."""
        text = "Intro\n# Heading\nContent after heading"
        result = _split_text(text)
        assert len(result) >= 2

    def test_split_on_uppercase(self):
        """Text with newline before uppercase should split."""
        text = "intro\nIntroduction follows"
        result = _split_text(text)
        assert len(result) >= 2


class TestCountTokens:
    """Tests for _count_tokens function."""

    def test_empty_string(self):
        """Empty string should return 0 tokens."""
        assert _count_tokens("") == 0

    def test_simple_text(self):
        """Simple text should return positive token count."""
        count = _count_tokens("hello world")
        assert count > 0

    def test_token_model(self):
        """Should use the configured token model."""
        assert TOKEN_MODEL == "gpt-4o-mini"


class TestExtractContent:
    """Tests for extract_content function."""

    def test_extract_content_returns_dict(self):
        """extract_content should return a dict."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=DEFAULT_PAGES)
        assert isinstance(result, dict)
        assert "pages_requested" in result

    def test_extract_content_has_pdfinfo(self):
        """Result should contain pdfinfo key."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=DEFAULT_PAGES)
        assert "pdfinfo" in result
        assert isinstance(result["pdfinfo"], dict)

    def test_extract_content_has_pages(self):
        """Result should contain pages key."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=DEFAULT_PAGES)
        assert "pages" in result
        assert isinstance(result["pages"], list)

    def test_extract_content_pages_have_required_keys(self):
        """Each page entry should have page and text keys."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=DEFAULT_PAGES)
        for page_entry in result["pages"]:
            assert "page" in page_entry
            assert "text" in page_entry
            assert isinstance(page_entry["page"], int)
            assert isinstance(page_entry["text"], str)

    def test_extract_content_pages_sorted(self):
        """Pages should be sorted by page number."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=DEFAULT_PAGES)
        page_numbers = [p["page"] for p in result["pages"]]
        assert page_numbers == sorted(page_numbers)

    def test_extract_content_pages_have_correct_numbers(self):
        """Pages should use pymupdf4llm's 1-indexed page_number."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=DEFAULT_PAGES)
        page_numbers = [p["page"] for p in result["pages"]]
        # PAGES = [0,1,2,3,4,5,-2,-1] → deduplicated/sorted = [0,1,2,3,4,5]
        # pymupdf4llm returns 1-indexed page_number, so result is [1,2,3,4,5,6]
        assert page_numbers == [1, 2, 3, 4, 5, 6]

    def test_extract_content_within_token_budget(self):
        """Total tokens should not exceed TOKEN_BUDGET."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=DEFAULT_PAGES)
        total_tokens = sum(_count_tokens(p["text"]) for p in result["pages"])
        assert total_tokens <= TOKEN_BUDGET

    def test_extract_content_skips_unwanted_metadata(self):
        """pdfinfo should not contain skipped metadata fields."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=DEFAULT_PAGES)
        for key in PDF_METADATA_SKIP:
            assert key not in result["pdfinfo"]

    def test_extract_content_nonexistent_file(self):
        """extract_content should raise PDFExtractionError for non-existent file."""
        with pytest.raises(PDFExtractionError, match="Failed to process PDF file"):
            extract_content("/nonexistent/file.pdf", pages=DEFAULT_PAGES)

    def test_extract_content_corrupt_file(self, tmp_path):
        """A file that is not a valid PDF should raise PDFExtractionError."""
        bad_pdf = tmp_path / "corrupt.pdf"
        bad_pdf.write_bytes(b"this is definitely not a pdf document")
        with pytest.raises(PDFExtractionError, match="Failed to process PDF file"):
            extract_content(str(bad_pdf), pages=DEFAULT_PAGES)

    def test_extract_content_error_is_backend_error(self, tmp_path):
        """PDFExtractionError should be a BackendError."""
        bad_pdf = tmp_path / "corrupt.pdf"
        bad_pdf.write_bytes(b"not a pdf")
        with pytest.raises(BackendError):
            extract_content(str(bad_pdf), pages=DEFAULT_PAGES)

    def test_extract_content_with_explicit_pages(self):
        """Explicit pages should limit the extracted page numbers."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=[1])
        page_numbers = [p["page"] for p in result["pages"]]
        assert page_numbers == [1]

    def test_extract_content_with_last_page(self):
        """Negative page numbers should count from the last page."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        with pymupdf.open(SAMPLE_PDF) as doc:
            last = len(doc)
        result = extract_content(SAMPLE_PDF, pages=[-1])
        page_numbers = [p["page"] for p in result["pages"]]
        assert page_numbers == [last]

    def test_extract_content_with_all_pages_out_of_range(self):
        """If no requested page exists in the document, no page text is
        returned (rather than an empty page list crashing pymupdf4llm)."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        with pymupdf.open(SAMPLE_PDF) as doc:
            n_pages = len(doc)
        result = extract_content(SAMPLE_PDF, pages=[n_pages + 1, -n_pages - 1])
        assert result["pages"] == []
        assert result["pages_requested"] == 0
        assert isinstance(result["pdfinfo"], dict)

    def test_extract_content_with_zero_page(self):
        """Page 0 is out of range and yields no page text."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=[0])
        assert result["pages"] == []
        assert result["pages_requested"] == 0

    def test_extract_content_pages_requested_counts_resolved_pages(self):
        """pages_requested should count the pages that exist in the document."""
        if not os.path.exists(SAMPLE_PDF):
            pytest.skip(f"Sample PDF not found: {SAMPLE_PDF}")
        result = extract_content(SAMPLE_PDF, pages=[1, 2])
        assert result["pages_requested"] == 2


class TestModuleConstants:
    """Tests for module-level constants."""

    def test_pages_contains_expected_values(self):
        """DEFAULT_PAGES should contain first 6 and last 2 pages."""
        assert 1 in DEFAULT_PAGES
        assert 6 in DEFAULT_PAGES
        assert -2 in DEFAULT_PAGES
        assert -1 in DEFAULT_PAGES

    def test_token_budget_positive(self):
        """TOKEN_BUDGET should be positive."""
        assert TOKEN_BUDGET > 0

    def test_pdf_metadata_skip_contains_expected_keys(self):
        """PDF_METADATA_SKIP should contain expected keys."""
        assert "format" in PDF_METADATA_SKIP
        assert "creator" in PDF_METADATA_SKIP
        assert "producer" in PDF_METADATA_SKIP
