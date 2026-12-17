"""Tests for the NuExtract backend module."""

import asyncio
import json
import os
import tempfile
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError
from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.models.openai import OpenAIChatModel

from bibra import __version__
from bibra.backend.base import ModelError, PDFExtractionError
from bibra.backend.config import GlobalLLMConfig
from bibra.backend.nuextract import (
    NuExtractBackend,
    NuExtractConfig,
)
from bibra.pages import DEFAULT_PAGES
from bibra.types import PublicationMetadata

TEST_PDF_PATH = os.path.join(
    os.path.dirname(__file__), "..", "cypress", "fixtures", "test-document.pdf"
)


class MockTextPart:
    """Mock TextPart from pydantic_ai."""

    def __init__(self, content: str):
        self.content = content


class MockRequestUsage:
    """Mock RequestUsage."""

    def __init__(self, input_tokens: int = 100, output_tokens: int = 200):
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class MockModelResponse:
    """Mock ModelResponse from pydantic_ai."""

    def __init__(self, parts: list[MockTextPart], **kwargs):
        self.parts = parts
        self.usage = kwargs.get("usage", MockRequestUsage())
        self.model_name = kwargs.get("model_name", "test-model")
        self.timestamp = kwargs.get(
            "timestamp",
            datetime(2026, 5, 6, 12, 3, 26, 843532, tzinfo=UTC),
        )
        self.provider_name = kwargs.get("provider_name", "openai")
        self.provider_url = kwargs.get("provider_url", "https://example.com/v1/")
        self.provider_details = kwargs.get("provider_details", {})
        self.provider_response_id = kwargs.get("provider_response_id", "test-id")
        self.finish_reason = kwargs.get("finish_reason", "stop")
        self.run_id = kwargs.get("run_id", "test-run-id")


class MockRunResult:
    """Mock run result from pydantic_ai Agent.run()."""

    def __init__(self, response: MockModelResponse, **kwargs):
        self.response = response
        self.output = kwargs.get("output", None)


def create_backend_with_mock_agent(mock_agent):
    """Create a NuExtractBackend instance with a pre-configured mock agent."""
    backend = NuExtractBackend.__new__(NuExtractBackend)
    backend.global_cfg = GlobalLLMConfig()
    backend.cfg = NuExtractConfig()
    backend.agent = mock_agent
    return backend


class TestNuExtractBackend:
    """Tests for the NuExtractBackend class."""

    def test_init_with_default_config(self):
        """Backend should init with default GlobalLLMConfig and NuExtractConfig."""
        backend = NuExtractBackend()
        assert backend.global_cfg is not None
        assert backend.cfg is not None
        assert backend.agent is not None

    def test_extract_returns_parsed_metadata(self):
        """Backend should properly parse valid JSON response from LLM."""
        metadata = {
            "language": "fi",
            "title": "Kustannus- ja jakeluketjun vaiheet",
            "creator": ["Laitinen, Antti"],
            "year": "2024",
            "publisher": ["Suomen yliopistojen kirjatoimisto"],
            "e-isbn": ["9789527159751"],
            "type_coar": "research report",
        }
        json_string = json.dumps(metadata)

        mock_response = MockModelResponse(
            parts=[MockTextPart(content=json_string)],
            model_name="nuextract3",
            provider_name="openai",
            provider_url="https://example.com/v1/",
            provider_details={"finish_reason": "stop"},
            provider_response_id="chatcmpl-test",
            finish_reason="stop",
            run_id="test-run-id",
        )

        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(return_value=mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        result = asyncio.run(backend.extract([TEST_PDF_PATH]))

        assert isinstance(result, PublicationMetadata)
        assert result.language == "fi"
        assert result.title == "Kustannus- ja jakeluketjun vaiheet"
        assert result.creator == ["Laitinen, Antti"]
        assert result.year == "2024"
        assert result.publisher == ["Suomen yliopistojen kirjatoimisto"]
        assert result.e_isbn == ["9789527159751"]
        assert result.type_coar == "research report"

    def test_extract_raises_on_llm_exception(self):
        """Backend should raise ModelError when the model returns malformed output."""

        async def raise_error(*args, **kwargs):
            raise UnexpectedModelBehavior("Failed to parse response")

        mock_agent = MagicMock()
        mock_agent.run = raise_error
        backend = create_backend_with_mock_agent(mock_agent)

        with (
            patch(
                "bibra.backend.nuextract._pdf_pages_to_binary_content",
                return_value=[MagicMock(media_type="image/png", data=b"fake")],
            ),
            pytest.raises(ModelError, match="Model call failed"),
        ):
            asyncio.run(backend.extract([TEST_PDF_PATH]))

    def test_extract_handles_empty_file_list(self):
        """Backend should return empty metadata when no files provided."""
        metadata = {"language": "en", "title": "Empty List Title"}
        json_string = json.dumps(metadata)
        mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(return_value=mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        result = asyncio.run(backend.extract([]))

        assert result is not None
        # No PDF files provided, so empty metadata is returned
        assert result.title is None

    def test_extract_handles_no_pdf_file(self):
        """Backend should return empty metadata when no PDF is found."""
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as txt:
            txt.write(b"text content")
            txt_path = txt.name

        try:
            metadata = {"language": "en", "title": "No PDF Title"}
            json_string = json.dumps(metadata)
            mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
            expected = PublicationMetadata.model_validate(metadata)
            mock_run_result = MockRunResult(response=mock_response, output=expected)

            mock_agent = MagicMock()
            mock_agent.run = AsyncMock(return_value=mock_run_result)

            backend = create_backend_with_mock_agent(mock_agent)

            result = asyncio.run(backend.extract([txt_path]))

            assert result is not None
            # No PDF file found, so empty metadata is returned
            assert result.title is None
        finally:
            os.unlink(txt_path)

    def test_extract_raises_on_pdf_conversion_failure(self):
        """Backend should raise PDFExtractionError when PDF conversion fails."""
        mock_agent = MagicMock()
        mock_agent.run = AsyncMock()

        backend = create_backend_with_mock_agent(mock_agent)

        with pytest.raises(PDFExtractionError):
            asyncio.run(backend.extract(["/nonexistent/path.pdf"]))

        mock_agent.run.assert_not_called()

    def test_extract_raises_on_model_error(self):
        """Backend should raise ModelError when the model call fails."""

        async def fail_run(*args, **kwargs):
            raise ModelAPIError("nuextract3", "upstream 500")

        mock_agent = MagicMock()
        mock_agent.run = fail_run
        backend = create_backend_with_mock_agent(mock_agent)

        with (
            patch(
                "bibra.backend.nuextract._pdf_pages_to_binary_content",
                return_value=[MagicMock(media_type="image/png", data=b"fake")],
            ),
            pytest.raises(ModelError, match="Model call failed"),
        ):
            asyncio.run(backend.extract([TEST_PDF_PATH]))

    def test_extract_handles_empty_pdf_pages(self):
        """Backend should return empty metadata when PDF has no extractable pages."""
        metadata = {"language": "en", "title": "Should Not Appear"}
        json_string = json.dumps(metadata)
        mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(return_value=mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        with patch(
            "bibra.backend.nuextract._pdf_pages_to_binary_content", return_value=[]
        ):
            result = asyncio.run(backend.extract([TEST_PDF_PATH]))

        assert result is not None
        assert result.title is None
        mock_agent.run.assert_not_called()

    def test_extract_raises_on_empty_selection(self):
        """Explicitly empty pages must raise, not fall back to configured pages."""
        mock_agent = MagicMock()
        mock_agent.run = AsyncMock()
        backend = create_backend_with_mock_agent(mock_agent)

        with pytest.raises(ValueError, match="No pages selected"):
            asyncio.run(backend.extract([TEST_PDF_PATH], pages=[]))

        mock_agent.run.assert_not_called()

    def test_extract_preserves_all_fields(self):
        """Backend should correctly handle all optional metadata fields."""
        metadata = {
            "language": "de",
            "title": "Titel auf Deutsch",
            "alt_title": ["Title in English"],
            "creator": ["Müller, Hans", "Schmidt, Anna"],
            "year": "2023",
            "publisher": ["Deutscher Verlag"],
            "doi": "10.1234/example.doi",
            "e-isbn": ["978-3-16-148410-0"],
            "p-isbn": ["978-3-16-148410-1"],
            "e-issn": "1234-5678",
            "p-issn": "8765-4321",
            "type_coar": "journal article",
        }
        json_string = json.dumps(metadata)

        mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(return_value=mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        with patch(
            "bibra.backend.nuextract._pdf_pages_to_binary_content",
            return_value=[MagicMock(media_type="image/png", data=b"fake")],
        ):
            result = asyncio.run(backend.extract([TEST_PDF_PATH]))

        assert result.language == "de"
        assert result.title == "Titel auf Deutsch"
        assert result.alt_title == ["Title in English"]
        assert result.creator == ["Müller, Hans", "Schmidt, Anna"]
        assert result.year == "2023"
        assert result.publisher == ["Deutscher Verlag"]
        assert result.doi == "10.1234/example.doi"
        assert result.e_isbn == ["978-3-16-148410-0"]
        assert result.p_isbn == ["978-3-16-148410-1"]
        assert result.e_issn == "1234-5678"
        assert result.p_issn == "8765-4321"
        assert result.type_coar == "journal article"

    def test_extract_with_instructions_passes_instructions(self):
        """Backend should pass instructions when NUEXTRACT_INSTRUCTIONS is set."""

        metadata = {"language": "en", "title": "Test Title"}
        json_string = json.dumps(metadata)
        mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(return_value=mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        backend.cfg = NuExtractConfig(instructions="Custom instructions")

        with patch(
            "bibra.backend.nuextract._pdf_pages_to_binary_content",
            return_value=[MagicMock(media_type="image/png", data=b"fake")],
        ):
            asyncio.run(backend.extract([TEST_PDF_PATH]))

        # Verify that run was called with instructions in chat_template_kwargs
        call_kwargs = mock_agent.run.call_args[1]
        extra_body = call_kwargs["model_settings"]["extra_body"]
        chat_template = extra_body["chat_template_kwargs"]
        assert "instructions" in chat_template
        assert chat_template["instructions"] == "Custom instructions"

    def test_extract_without_instructions_omits_instructions(self):
        """Backend should not pass instructions when NUEXTRACT_INSTRUCTIONS is empty."""

        metadata = {"language": "en", "title": "Test Title"}
        json_string = json.dumps(metadata)
        mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(return_value=mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        # Instructions are handled via config, no need to patch
        backend.cfg = NuExtractConfig(instructions="")

        with patch(
            "bibra.backend.nuextract._pdf_pages_to_binary_content",
            return_value=[MagicMock(media_type="image/png", data=b"fake")],
        ):
            asyncio.run(backend.extract([TEST_PDF_PATH]))

        # Verify that run was called without instructions in chat_template_kwargs
        call_kwargs = mock_agent.run.call_args[1]
        extra_body = call_kwargs["model_settings"]["extra_body"]
        chat_template = extra_body["chat_template_kwargs"]
        assert "instructions" not in chat_template

    def test_extract_with_thinking_sets_enable_thinking(self):
        """Backend should set enable_thinking=True when thinking=True."""

        metadata = {"language": "en", "title": "Test Title"}
        json_string = json.dumps(metadata)
        mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(return_value=mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        backend.cfg = NuExtractConfig(thinking=True)

        with patch(
            "bibra.backend.nuextract._pdf_pages_to_binary_content",
            return_value=[MagicMock(media_type="image/png", data=b"fake")],
        ):
            asyncio.run(backend.extract([TEST_PDF_PATH]))

        # Verify that run was called with enable_thinking=True in chat_template_kwargs
        call_kwargs = mock_agent.run.call_args[1]
        extra_body = call_kwargs["model_settings"]["extra_body"]
        chat_template = extra_body["chat_template_kwargs"]
        assert chat_template["enable_thinking"] is True

    def test_extract_without_thinking_sets_enable_thinking_false(self):
        """Backend should set enable_thinking=False when thinking=False."""

        metadata = {"language": "en", "title": "Test Title"}
        json_string = json.dumps(metadata)
        mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = AsyncMock(return_value=mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        backend.cfg = NuExtractConfig(thinking=False)

        with patch(
            "bibra.backend.nuextract._pdf_pages_to_binary_content",
            return_value=[MagicMock(media_type="image/png", data=b"fake")],
        ):
            asyncio.run(backend.extract([TEST_PDF_PATH]))

        # Verify that run was called with enable_thinking=False in chat_template_kwargs
        call_kwargs = mock_agent.run.call_args[1]
        extra_body = call_kwargs["model_settings"]["extra_body"]
        chat_template = extra_body["chat_template_kwargs"]
        assert chat_template["enable_thinking"] is False


class TestNuExtractConfigEmptyStrings:
    """Tests for empty-string override behavior with NuExtractConfig."""

    def test_model_empty_string_override(self, monkeypatch):
        """Config should accept empty string for model when explicitly provided."""
        monkeypatch.delenv("NUEXTRACT_MODEL", raising=False)
        cfg = NuExtractConfig(model="")
        assert cfg.model == ""

    def test_dpi_default(self, monkeypatch):
        """Config should default DPI to 170 when env var not set."""
        monkeypatch.delenv("NUEXTRACT_DPI", raising=False)
        cfg = NuExtractConfig()
        assert cfg.dpi == 170

    def test_dpi_explicit(self):
        """Config should accept explicit DPI value."""
        cfg = NuExtractConfig(dpi=200)
        assert cfg.dpi == 200

    def test_instructions_empty_string_override(self, monkeypatch):
        """Config should accept empty string for instructions."""
        monkeypatch.delenv("NUEXTRACT_INSTRUCTIONS", raising=False)
        cfg = NuExtractConfig(instructions="")
        assert cfg.instructions == ""

    def test_dpi_empty_string(self, monkeypatch):
        """Config should default DPI to 170 when NUEXTRACT_DPI is empty string."""
        monkeypatch.setenv("NUEXTRACT_DPI", "")
        cfg = NuExtractConfig()
        assert cfg.dpi == 170

    def test_dpi_none_string(self, monkeypatch):
        """Config should default DPI to 170 when NUEXTRACT_DPI is 'none'."""
        monkeypatch.setenv("NUEXTRACT_DPI", "none")
        cfg = NuExtractConfig()
        assert cfg.dpi == 170

    def test_dpi_invalid_string(self, monkeypatch):
        """Config should default DPI to 170 when NUEXTRACT_DPI is non-numeric."""
        monkeypatch.setenv("NUEXTRACT_DPI", "abc")
        cfg = NuExtractConfig()
        assert cfg.dpi == 170

    def test_dpi_whitespace_only(self, monkeypatch):
        """Config should default DPI to 170 when NUEXTRACT_DPI is whitespace."""
        monkeypatch.setenv("NUEXTRACT_DPI", "  ")
        cfg = NuExtractConfig()
        assert cfg.dpi == 170

    def test_dpi_negative_value(self, monkeypatch):
        """Config should fall back to default DPI when NUEXTRACT_DPI is negative."""
        monkeypatch.setenv("NUEXTRACT_DPI", "-100")
        cfg = NuExtractConfig()
        assert cfg.dpi == 170

    def test_dpi_zero_value(self, monkeypatch):
        """Config should fall back to default DPI when NUEXTRACT_DPI is zero."""
        monkeypatch.setenv("NUEXTRACT_DPI", "0")
        cfg = NuExtractConfig()
        assert cfg.dpi == 170

    def test_pages_default(self):
        """Config should default pages to first six + last two."""
        cfg = NuExtractConfig()
        assert cfg.pages == DEFAULT_PAGES

    def test_pages_list(self):
        """Config should accept an explicit list of pages."""
        cfg = NuExtractConfig(pages=[1, 2, 3, -1])
        assert cfg.pages == [1, 2, 3, -1]

    def test_pages_spec_string(self):
        """Config should accept a page specification string."""
        cfg = NuExtractConfig(pages="1-4,-2--1")
        assert cfg.pages == [1, 2, 3, 4, -2, -1]

    def test_pages_invalid_string(self):
        """Config should reject an invalid page specification string."""
        with pytest.raises(ValidationError):
            NuExtractConfig(pages="1,a")

    def test_pages_scalar_int(self):
        """Config should reject a scalar page value with ValidationError."""
        with pytest.raises(ValidationError):
            NuExtractConfig.model_validate({"pages": 1})

    def test_pages_fractional_item(self):
        """Config should reject fractional page numbers with ValidationError."""
        with pytest.raises(ValidationError):
            NuExtractConfig.model_validate({"pages": [2.9]})

    def test_pages_empty_list(self):
        """Config should reject an empty page list with ValidationError."""
        with pytest.raises(ValidationError):
            NuExtractConfig(pages=[])


class TestPdfPagesToBinaryContent:
    """Tests for the _pdf_pages_to_binary_content helper function."""

    def test_converts_pdf_to_binary_content(self):
        """Should convert PDF pages to BinaryContent objects."""
        from bibra.backend.nuextract import _pdf_pages_to_binary_content

        with patch("pymupdf.open") as mock_open:
            mock_doc = MagicMock()
            mock_page = MagicMock()
            mock_pix = MagicMock()
            mock_pix.tobytes.return_value = b"fake_png_data"
            mock_page.get_pixmap.return_value = mock_pix
            mock_doc.__enter__ = MagicMock(return_value=mock_doc)
            mock_doc.__exit__ = MagicMock(return_value=None)
            mock_doc.__iter__ = MagicMock(return_value=iter([mock_page]))
            mock_doc.__len__ = MagicMock(return_value=1)
            mock_doc.__getitem__ = MagicMock(
                side_effect=lambda idx: mock_page if idx in (0, -1) else None
            )
            mock_open.return_value = mock_doc

            contents = _pdf_pages_to_binary_content(
                "/fake/path.pdf", pages=DEFAULT_PAGES
            )

            assert len(contents) == 1
            assert contents[0].media_type == "image/png"
            assert contents[0].data == b"fake_png_data"
            mock_page.get_pixmap.assert_called_once_with(dpi=170, alpha=False)

    def test_handles_empty_pdf(self):
        """Should return empty list for PDF with no pages."""
        from bibra.backend.nuextract import _pdf_pages_to_binary_content

        with patch("pymupdf.open") as mock_open:
            mock_doc = MagicMock()
            mock_doc.__enter__ = MagicMock(return_value=mock_doc)
            mock_doc.__exit__ = MagicMock(return_value=None)
            mock_doc.__len__ = MagicMock(return_value=0)
            mock_open.return_value = mock_doc

            contents = _pdf_pages_to_binary_content(
                "/fake/path.pdf", pages=DEFAULT_PAGES
            )

            assert contents == []

    def test_uses_custom_dpi(self):
        """Should respect custom DPI parameter."""
        from bibra.backend.nuextract import _pdf_pages_to_binary_content

        with patch("pymupdf.open") as mock_open:
            mock_doc = MagicMock()
            mock_page = MagicMock()
            mock_pix = MagicMock()
            mock_pix.tobytes.return_value = b"fake_png_data"
            mock_page.get_pixmap.return_value = mock_pix
            mock_doc.__enter__ = MagicMock(return_value=mock_doc)
            mock_doc.__exit__ = MagicMock(return_value=None)
            mock_doc.__iter__ = MagicMock(return_value=iter([mock_page]))
            mock_doc.__len__ = MagicMock(return_value=1)
            mock_doc.__getitem__ = MagicMock(
                side_effect=lambda idx: mock_page if idx in (0, -1) else None
            )
            mock_open.return_value = mock_doc

            _pdf_pages_to_binary_content("/fake/path.pdf", dpi=300, pages=DEFAULT_PAGES)

            mock_page.get_pixmap.assert_called_once_with(dpi=300, alpha=False)

    def test_uses_custom_pages(self):
        """Should render only the requested pages."""
        from bibra.backend.nuextract import _pdf_pages_to_binary_content

        with patch("pymupdf.open") as mock_open:
            mock_doc = MagicMock()
            mock_page = MagicMock()
            mock_pix = MagicMock()
            mock_pix.tobytes.return_value = b"fake_png_data"
            mock_page.get_pixmap.return_value = mock_pix
            mock_doc.__enter__ = MagicMock(return_value=mock_doc)
            mock_doc.__exit__ = MagicMock(return_value=None)
            mock_doc.__len__ = MagicMock(return_value=10)
            mock_doc.__getitem__ = MagicMock(
                side_effect=lambda idx: mock_page if idx == 4 else None
            )
            mock_open.return_value = mock_doc

            contents = _pdf_pages_to_binary_content("/fake/path.pdf", pages=[5])

            assert len(contents) == 1
            mock_page.get_pixmap.assert_called_once_with(dpi=170, alpha=False)

    def test_custom_pages_deduplicated_and_sorted(self):
        """Requested pages should be deduplicated and sorted."""
        from bibra.backend.nuextract import _pdf_pages_to_binary_content

        with patch("pymupdf.open") as mock_open:
            mock_doc = MagicMock()
            mock_page = MagicMock()
            mock_pix = MagicMock()
            mock_pix.tobytes.return_value = b"fake_png_data"
            mock_page.get_pixmap.return_value = mock_pix
            mock_doc.__enter__ = MagicMock(return_value=mock_doc)
            mock_doc.__exit__ = MagicMock(return_value=None)
            mock_doc.__len__ = MagicMock(return_value=10)
            get_items: dict[int, MagicMock] = {}

            def _get_item(idx: int) -> MagicMock:
                get_items[idx] = mock_page
                return mock_page

            mock_doc.__getitem__ = MagicMock(side_effect=_get_item)
            mock_open.return_value = mock_doc

            contents = _pdf_pages_to_binary_content(
                "/fake/path.pdf", pages=[-1, 1, -10]
            )

            assert len(contents) == 2
            assert set(get_items) == {0, 9}


class TestNuExtractBackendExtraHeaders:
    """Tests that NuExtractBackend wires extra_headers into the OpenAI client."""

    def test_backend_passes_extra_headers_to_client(self, monkeypatch):
        """extra_headers should be passed to AsyncOpenAI as default_headers."""
        from openai import AsyncOpenAI

        monkeypatch.delenv("LLM_EXTRA_HEADERS", raising=False)
        captured = {}
        original_init = AsyncOpenAI.__init__

        def spy_init(self, *args, **kwargs):
            captured.update(kwargs)
            original_init(self, *args, **kwargs)

        monkeypatch.setattr(AsyncOpenAI, "__init__", spy_init)
        headers = {"X-Title": "BIBRA"}
        NuExtractBackend(
            global_cfg=GlobalLLMConfig(
                endpoint_url="http://localhost:8080/v1/",
                api_key="test-key",
                extra_headers=headers,
            )
        )
        assert captured["default_headers"] == headers

    def test_backend_passes_none_headers_to_client(self, monkeypatch):
        """Without extra_headers, default_headers should be None."""
        from openai import AsyncOpenAI

        monkeypatch.delenv("LLM_EXTRA_HEADERS", raising=False)
        captured = {}
        original_init = AsyncOpenAI.__init__

        def spy_init(self, *args, **kwargs):
            captured.update(kwargs)
            original_init(self, *args, **kwargs)

        monkeypatch.setattr(AsyncOpenAI, "__init__", spy_init)
        NuExtractBackend(
            global_cfg=GlobalLLMConfig(
                endpoint_url="http://localhost:8080/v1/",
                api_key="test-key",
            )
        )
        assert captured["default_headers"] is None

    def test_build_config_passes_extra_headers(self):
        """build_config should forward project.extra_headers to GlobalLLMConfig."""
        project = MagicMock()
        project.endpoint = "http://localhost:8080/v1/"
        project.api_key = "test-key"
        project.extra_headers = {"X-Title": "BIBRA"}
        project.extra = {}

        kwargs = NuExtractBackend.build_config(project)
        assert kwargs["global_cfg"].extra_headers == {"X-Title": "BIBRA"}


class TestNuExtractBackendUserAgent:
    """Tests that NuExtractBackend wires the User-Agent into model settings."""

    def test_backend_passes_user_agent_to_model_settings(self, monkeypatch):
        """user_agent should be set in the OpenAIChatModel default settings."""
        monkeypatch.delenv("BIBRA_USER_AGENT", raising=False)
        backend = NuExtractBackend(
            global_cfg=GlobalLLMConfig(
                endpoint_url="http://localhost:8080/v1/",
                api_key="test-key",
                user_agent="BIBRA/1.2.3",
            )
        )
        model = backend.agent.model
        assert isinstance(model, OpenAIChatModel)
        settings = model.settings
        assert settings is not None
        assert settings["extra_headers"] == {"User-Agent": "BIBRA/1.2.3"}

    def test_backend_default_user_agent_in_settings(self, monkeypatch):
        """Without an explicit user_agent, default 'BIBRA/<version>' is used."""
        monkeypatch.delenv("BIBRA_USER_AGENT", raising=False)
        backend = NuExtractBackend(
            global_cfg=GlobalLLMConfig(
                endpoint_url="http://localhost:8080/v1/",
                api_key="test-key",
            )
        )
        model = backend.agent.model
        assert isinstance(model, OpenAIChatModel)
        settings = model.settings
        assert settings is not None
        assert settings["extra_headers"] == {"User-Agent": f"BIBRA/{__version__}"}
