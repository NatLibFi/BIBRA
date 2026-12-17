"""Tests for the GreyLitLM backend module."""

import asyncio
import json
import os
import tempfile
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError
from pydantic_ai import UnexpectedModelBehavior
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.models.openai import OpenAIChatModel

from bibra import __version__
from bibra.backend.base import ModelError, PDFExtractionError
from bibra.backend.config import GlobalLLMConfig
from bibra.backend.greylitlm import GreyLitLMBackend, GreyLitLMConfig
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


def async_mock(return_value):
    """Create an async mock that returns the specified value."""

    async def inner(*args, **kwargs):
        return return_value

    return inner


def _sample_content(text: str = "Sample PDF content") -> dict:
    """Return a dict in the shape of extract_content's real return value."""
    return {
        "pdfinfo": {},
        "pages": [{"page": 1, "text": text}],
        "pages_requested": 1,
    }


def create_backend_with_mock_agent(mock_agent):
    """Create a GreyLitLMBackend instance with a pre-configured mock agent."""
    backend = GreyLitLMBackend.__new__(GreyLitLMBackend)
    backend.global_cfg = GlobalLLMConfig()
    backend.cfg = GreyLitLMConfig()
    backend._instructions = backend.cfg.instructions

    backend.agent = mock_agent
    return backend


class TestGreyLitLMBackend:
    """Tests for the GreyLitLMBackend class."""

    def test_init_with_default_config(self):
        """Backend should init with default GlobalLLMConfig and GreyLitLMConfig."""
        backend = GreyLitLMBackend()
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
            model_name="NatLibFi/gemma-3-4b-it-GreyLitLM-GGUF",
            provider_name="openai",
            provider_url="https://localhost:8000/v1/",
            provider_details={"finish_reason": "stop"},
            provider_response_id="chatcmpl-LRX5Pv0eNJ9LgNPKETf6ZCluil62YbKQ",
            finish_reason="stop",
            run_id="eb39170b-e7f3-4a16-bb90-350bc61053b0",
        )

        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        # Create a mock agent
        mock_agent = MagicMock()
        mock_agent.run = async_mock(mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = _sample_content()
            result = asyncio.run(backend.extract([TEST_PDF_PATH]))

        assert isinstance(result, PublicationMetadata)
        assert result.language == "fi"
        assert result.title == "Kustannus- ja jakeluketjun vaiheet"
        assert result.creator == ["Laitinen, Antti"]
        assert result.year == "2024"
        assert result.publisher == ["Suomen yliopistojen kirjatoimisto"]
        assert result.e_isbn == ["9789527159751"]
        assert result.type_coar == "research report"
        assert result.doi is None
        assert result.p_isbn == []

    def test_extract_raises_on_invalid_json(self):
        """Backend should raise ModelError when the model returns invalid JSON."""
        # With structured output (output_type=PublicationMetadata), pydantic_ai
        # will raise UnexpectedModelBehavior if it cannot parse the response.

        async def raise_error(*args, **kwargs):
            raise UnexpectedModelBehavior("Failed to parse response")

        mock_agent = MagicMock()
        mock_agent.run = raise_error
        backend = create_backend_with_mock_agent(mock_agent)

        with (
            patch("bibra.backend.greylitlm.extract_content") as mock_extract,
            pytest.raises(ModelError, match="Model call failed"),
        ):
            mock_extract.return_value = _sample_content()
            asyncio.run(backend.extract([TEST_PDF_PATH]))

    def test_extract_handles_multiple_text_parts(self):
        """Backend should extract content from the first TextPart it finds."""
        metadata = {
            "language": "en",
            "title": "Test Title",
        }
        json_string = json.dumps(metadata)

        mock_response = MockModelResponse(
            parts=[
                MockTextPart(content=json_string),
                MockTextPart(content="more ignored"),
            ],
        )
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = async_mock(mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = _sample_content()
            result = asyncio.run(backend.extract([TEST_PDF_PATH]))

        assert result.language == "en"
        assert result.title == "Test Title"

    def test_extract_handles_response_without_parts_attribute(self):
        """Backend should fall back to str() when response has no 'parts'."""
        mock_response = MagicMock()
        del mock_response.parts
        mock_response.__str__ = MagicMock(
            return_value='{"language": "sv", "title": "Fallback Test"}'
        )

        expected = PublicationMetadata(language="sv", title="Fallback Test")
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = async_mock(mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = _sample_content()
            result = asyncio.run(backend.extract([TEST_PDF_PATH]))

        assert result.language == "sv"
        assert result.title == "Fallback Test"

    def test_extract_with_empty_parts_list(self):
        """Backend should return empty metadata when parts list is empty."""
        mock_response = MockModelResponse(parts=[])
        mock_run_result = MockRunResult(
            response=mock_response, output=PublicationMetadata()
        )

        mock_agent = MagicMock()
        mock_agent.run = async_mock(mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = _sample_content()
            result = asyncio.run(backend.extract([TEST_PDF_PATH]))

        assert isinstance(result, PublicationMetadata)
        assert result.language is None

    def test_extract_preserves_optional_fields(self):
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

        mock_response = MockModelResponse(
            parts=[MockTextPart(content=json_string)],
        )
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)

        mock_agent = MagicMock()
        mock_agent.run = async_mock(mock_run_result)

        backend = create_backend_with_mock_agent(mock_agent)

        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = _sample_content()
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

    def test_extract_successfully_processes_pdf_file(self):
        """Backend should successfully process a real PDF file."""
        # Mock the extract_content function to return sample content
        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = _sample_content()

            # Mock the agent response
            metadata = {"language": "en", "title": "Test PDF Title"}
            json_string = json.dumps(metadata)
            mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
            expected = PublicationMetadata.model_validate(metadata)
            mock_run_result = MockRunResult(response=mock_response, output=expected)

            mock_agent = MagicMock()
            mock_agent.run = async_mock(mock_run_result)

            backend = create_backend_with_mock_agent(mock_agent)

            result = asyncio.run(backend.extract([TEST_PDF_PATH]))

            assert result.language == "en"
            assert result.title == "Test PDF Title"
            mock_extract.assert_called_once()

    def test_extract_defaults_to_configured_pages(self):
        """Without explicit pages, the configured pages should be used."""
        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = _sample_content()
            metadata = {"language": "en", "title": "T"}
            mock_response = MockModelResponse(
                parts=[MockTextPart(content=json.dumps(metadata))]
            )
            expected = PublicationMetadata.model_validate(metadata)
            mock_agent = MagicMock()
            mock_agent.run = async_mock(
                MockRunResult(response=mock_response, output=expected)
            )
            backend = create_backend_with_mock_agent(mock_agent)

            asyncio.run(backend.extract([TEST_PDF_PATH]))

            mock_extract.assert_called_once_with(TEST_PDF_PATH, pages=DEFAULT_PAGES)

    def test_extract_with_explicit_pages(self):
        """Explicit pages should override the configured pages."""
        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = _sample_content()
            metadata = {"language": "en", "title": "T"}
            mock_response = MockModelResponse(
                parts=[MockTextPart(content=json.dumps(metadata))]
            )
            expected = PublicationMetadata.model_validate(metadata)
            mock_agent = MagicMock()
            mock_agent.run = async_mock(
                MockRunResult(response=mock_response, output=expected)
            )
            backend = create_backend_with_mock_agent(mock_agent)

            asyncio.run(backend.extract([TEST_PDF_PATH], pages=[1, -1]))

            mock_extract.assert_called_once_with(TEST_PDF_PATH, pages=[1, -1])

    def test_extract_raises_on_empty_pages(self):
        """Explicitly empty pages selection should raise without calling the model."""
        mock_agent = MagicMock()
        backend = create_backend_with_mock_agent(mock_agent)

        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            with pytest.raises(ValueError):
                asyncio.run(backend.extract([TEST_PDF_PATH], pages=[]))

            mock_extract.assert_not_called()
            mock_agent.run.assert_not_called()

    def test_extract_skips_model_when_no_pages_extracted(self):
        """When all requested pages are out of range, no LLM call is made."""
        mock_agent = MagicMock()
        backend = create_backend_with_mock_agent(mock_agent)

        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = {
                "pdfinfo": {},
                "pages": [],
                "pages_requested": 0,
            }

            result = asyncio.run(backend.extract([TEST_PDF_PATH], pages=[99]))

        assert result == PublicationMetadata()
        mock_agent.run.assert_not_called()

    def test_extract_keeps_metadata_only_call_when_pages_have_no_text(self):
        """When pages exist but yield no text, the LLM is still called and
        receives the pdfinfo metadata in the prompt."""
        metadata = {"language": "fi", "title": "Scanned Document"}
        json_string = json.dumps(metadata)
        mock_response = MockModelResponse(parts=[MockTextPart(content=json_string)])
        expected = PublicationMetadata.model_validate(metadata)
        mock_run_result = MockRunResult(response=mock_response, output=expected)
        calls: list[str] = []

        async def fake_run(prompt_text, **kwargs):
            calls.append(prompt_text)
            return mock_run_result

        mock_agent = MagicMock()
        mock_agent.run = fake_run
        backend = create_backend_with_mock_agent(mock_agent)

        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = {
                "pdfinfo": {"title": "Scanned Document"},
                "pages": [],
                "pages_requested": 1,
            }

            result = asyncio.run(backend.extract([TEST_PDF_PATH]))

        assert result == expected
        assert len(calls) == 1
        assert '"pdfinfo"' in calls[0]
        assert "Scanned Document" in calls[0]

    def test_extract_raises_on_pdf_extraction_failure(self):
        """Backend should raise PDFExtractionError without calling the model."""
        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.side_effect = PDFExtractionError(
                "Failed to process PDF file: x.pdf: corrupt"
            )

            mock_agent = MagicMock()
            backend = create_backend_with_mock_agent(mock_agent)

            with pytest.raises(PDFExtractionError):
                asyncio.run(backend.extract([TEST_PDF_PATH]))

            mock_agent.run.assert_not_called()

    def test_extract_raises_on_model_error(self):
        """Backend should raise ModelError when the model call fails."""
        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_extract.return_value = _sample_content()

            async def fail_run(*args, **kwargs):
                raise ModelAPIError("test-model", "upstream 500")

            mock_agent = MagicMock()
            mock_agent.run = fail_run
            backend = create_backend_with_mock_agent(mock_agent)

            with pytest.raises(ModelError, match="Model call failed"):
                asyncio.run(backend.extract([TEST_PDF_PATH]))

    def test_extract_uses_first_pdf_only(self):
        """Backend should only process the first PDF when multiple files given."""
        # Create temp files with different extensions
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as pdf1:
            pdf1.write(b"pdf content 1")
            pdf1_path = pdf1.name

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as pdf2:
            pdf2.write(b"pdf content 2")
            pdf2_path = pdf2.name

        try:
            with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
                mock_extract.return_value = _sample_content(text="First PDF content")

                metadata = {"language": "en", "title": "First PDF Title"}
                json_string = json.dumps(metadata)
                mock_response = MockModelResponse(
                    parts=[MockTextPart(content=json_string)]
                )
                expected = PublicationMetadata.model_validate(metadata)
                mock_run_result = MockRunResult(response=mock_response, output=expected)

                mock_agent = MagicMock()
                mock_agent.run = async_mock(mock_run_result)

                backend = create_backend_with_mock_agent(mock_agent)

                result = asyncio.run(backend.extract([pdf1_path, pdf2_path]))

                assert result.title == "First PDF Title"
                # Should only be called once for the first PDF
                mock_extract.assert_called_once()
        finally:
            os.unlink(pdf1_path)
            os.unlink(pdf2_path)

    def test_extract_returns_fallback_when_no_pdf(self):
        """Backend should return empty metadata when no PDF files are provided."""
        # Create a temp non-PDF file
        with tempfile.NamedTemporaryFile(suffix=".txt", delete=False) as txt:
            txt.write(b"text content")
            txt_path = txt.name

        try:
            # Mock extract_content to track if it's called
            with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
                mock_agent = MagicMock()
                backend = create_backend_with_mock_agent(mock_agent)

                result = asyncio.run(backend.extract([txt_path]))

                # Should return empty metadata without calling the model
                assert result == PublicationMetadata()
                # extract_content should NOT be called since no PDF found
                mock_extract.assert_not_called()
                mock_agent.run.assert_not_called()
        finally:
            os.unlink(txt_path)

    def test_extract_returns_empty_when_empty_list(self):
        """Backend should return empty metadata for an empty file list."""
        with patch("bibra.backend.greylitlm.extract_content") as mock_extract:
            mock_agent = MagicMock()
            backend = create_backend_with_mock_agent(mock_agent)

            result = asyncio.run(backend.extract([]))

            assert result == PublicationMetadata()
            mock_extract.assert_not_called()
            mock_agent.run.assert_not_called()


class TestGreyLitLMConfigEnvVars:
    """Tests for GreyLitLMConfig environment variable handling."""

    def test_system_prompt_default_when_env_not_set(self, monkeypatch):
        """GreyLitLMConfig should use built-in default when env var is not set."""
        monkeypatch.delenv("GREYLITLM_SYSTEM_PROMPT", raising=False)
        cfg = GreyLitLMConfig()
        assert (
            cfg.system_prompt
            == "You are a skilled librarian specialized in meticulous cataloguing of"
            " digital documents."
        )

    def test_instructions_default_when_env_not_set(self, monkeypatch):
        """GreyLitLMConfig should use built-in default when env var is not set."""
        monkeypatch.delenv("GREYLITLM_INSTRUCTIONS", raising=False)
        cfg = GreyLitLMConfig()
        assert (
            cfg.instructions == "Extract metadata from this document. Return as JSON."
        )


class TestGreyLitLMConfigPages:
    """Tests for GreyLitLMConfig pages handling."""

    def test_pages_default(self):
        """Config should default pages to first six + last two."""
        cfg = GreyLitLMConfig()
        assert cfg.pages == DEFAULT_PAGES

    def test_pages_list(self):
        """Config should accept an explicit list of pages."""
        cfg = GreyLitLMConfig(pages=[1, 2, 3, -1])
        assert cfg.pages == [1, 2, 3, -1]

    def test_pages_spec_string(self):
        """Config should accept a page specification string."""
        cfg = GreyLitLMConfig(pages="1-4,-2--1")
        assert cfg.pages == [1, 2, 3, 4, -2, -1]

    def test_pages_invalid_string(self):
        """Config should reject an invalid page specification string."""
        with pytest.raises(ValidationError):
            GreyLitLMConfig(pages="1,a")

    def test_pages_scalar_int(self):
        """Config should reject a scalar page value with ValidationError."""
        with pytest.raises(ValidationError):
            GreyLitLMConfig.model_validate({"pages": 1})

    def test_pages_fractional_item(self):
        """Config should reject fractional page numbers with ValidationError."""
        with pytest.raises(ValidationError):
            GreyLitLMConfig.model_validate({"pages": [2.9]})

    def test_pages_empty_list(self):
        """Config should reject an empty page list with ValidationError."""
        with pytest.raises(ValidationError):
            GreyLitLMConfig(pages=[])


class TestGreyLitLMConfigEmptyStrings:
    """Tests for empty-string override behavior with is None checks."""

    def test_system_prompt_empty_string_override(self, monkeypatch):
        """Config should accept empty string when explicitly provided."""
        monkeypatch.delenv("GREYLITLM_SYSTEM_PROMPT", raising=False)
        cfg = GreyLitLMConfig(system_prompt="")
        assert cfg.system_prompt == ""

    def test_instructions_empty_string_override(self, monkeypatch):
        """Config accepts empty string for instructions when provided."""
        monkeypatch.delenv("GREYLITLM_INSTRUCTIONS", raising=False)
        cfg = GreyLitLMConfig(instructions="")
        assert cfg.instructions == ""

    def test_model_empty_string_override(self, monkeypatch):
        """Config should accept empty string for model when explicitly provided."""
        cfg = GreyLitLMConfig(model="")
        assert cfg.model == ""


class TestGlobalLLMConfigEmptyStrings:
    """Tests for empty-string override behavior with GlobalLLMConfig."""

    def test_endpoint_url_empty_string(self, monkeypatch):
        """Config should accept empty string for endpoint_url."""
        monkeypatch.delenv("LLM_ENDPOINT_URL", raising=False)
        cfg = GlobalLLMConfig(endpoint_url="")
        assert cfg.endpoint_url == ""

    def test_api_key_empty_string(self, monkeypatch):
        """Config should accept empty string for api_key."""
        monkeypatch.delenv("LLM_API_KEY", raising=False)
        cfg = GlobalLLMConfig(api_key="")
        assert cfg.api_key == ""


class TestGreyLitLMBackendExtraHeaders:
    """Tests that GreyLitLMBackend wires extra_headers into the OpenAI client."""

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
        headers = {"HTTP-Referer": "https://example.com", "X-Title": "BIBRA"}
        GreyLitLMBackend(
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
        GreyLitLMBackend(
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

        kwargs = GreyLitLMBackend.build_config(project)
        assert kwargs["global_cfg"].extra_headers == {"X-Title": "BIBRA"}


class TestGlobalLLMConfigExtraHeaders:
    """Tests for extra_headers handling in GlobalLLMConfig."""

    def test_extra_headers_default_none_when_env_not_set(self, monkeypatch):
        """extra_headers should default to None when env var is not set."""
        monkeypatch.delenv("LLM_EXTRA_HEADERS", raising=False)
        cfg = GlobalLLMConfig()
        assert cfg.extra_headers is None

    def test_extra_headers_explicit_dict(self, monkeypatch):
        """Explicitly provided dict should be used as-is."""
        monkeypatch.delenv("LLM_EXTRA_HEADERS", raising=False)
        headers = {"HTTP-Referer": "https://example.com", "X-Title": "BIBRA"}
        cfg = GlobalLLMConfig(extra_headers=headers)
        assert cfg.extra_headers == headers

    def test_extra_headers_from_env_var(self, monkeypatch):
        """extra_headers should be parsed from LLM_EXTRA_HEADERS JSON env var."""
        monkeypatch.setenv(
            "LLM_EXTRA_HEADERS",
            '{"HTTP-Referer": "https://example.com", "X-Title": "BIBRA"}',
        )
        cfg = GlobalLLMConfig()
        assert cfg.extra_headers == {
            "HTTP-Referer": "https://example.com",
            "X-Title": "BIBRA",
        }

    def test_extra_headers_empty_env_var(self, monkeypatch):
        """Empty LLM_EXTRA_HEADERS env var should result in None."""
        monkeypatch.setenv("LLM_EXTRA_HEADERS", "  ")
        cfg = GlobalLLMConfig()
        assert cfg.extra_headers is None

    def test_extra_headers_invalid_json(self, monkeypatch):
        """Malformed JSON in env var should be ignored (None) without raising."""
        monkeypatch.setenv("LLM_EXTRA_HEADERS", "not-json")
        cfg = GlobalLLMConfig()
        assert cfg.extra_headers is None

    def test_extra_headers_non_object_json(self, monkeypatch):
        """JSON that is not an object (e.g. a list) should be ignored."""
        monkeypatch.setenv("LLM_EXTRA_HEADERS", '["X-Title", "BIBRA"]')
        cfg = GlobalLLMConfig()
        assert cfg.extra_headers is None

    def test_extra_headers_non_string_values(self, monkeypatch):
        """Object with non-string values should be ignored."""
        monkeypatch.setenv("LLM_EXTRA_HEADERS", '{"X-Retry": 3}')
        cfg = GlobalLLMConfig()
        assert cfg.extra_headers is None

    def test_extra_headers_explicit_wins_over_env(self, monkeypatch):
        """Explicitly provided dict should take precedence over env var."""
        monkeypatch.setenv("LLM_EXTRA_HEADERS", '{"X-Title": "from-env"}')
        cfg = GlobalLLMConfig(extra_headers={"X-Title": "explicit"})
        assert cfg.extra_headers == {"X-Title": "explicit"}


class TestGlobalLLMConfigUserAgent:
    """Tests for user_agent handling in GlobalLLMConfig."""

    def test_user_agent_default_is_bibra_version(self, monkeypatch):
        """user_agent should default to 'BIBRA/<version>' when env var unset."""
        monkeypatch.delenv("BIBRA_USER_AGENT", raising=False)
        cfg = GlobalLLMConfig()
        assert cfg.user_agent == f"BIBRA/{__version__}"

    def test_user_agent_from_env_var(self, monkeypatch):
        """user_agent should be read from BIBRA_USER_AGENT env var."""
        monkeypatch.setenv("BIBRA_USER_AGENT", "Custom/1.0")
        cfg = GlobalLLMConfig()
        assert cfg.user_agent == "Custom/1.0"

    def test_user_agent_explicit_wins_over_env(self, monkeypatch):
        """Explicitly provided user_agent should take precedence over env var."""
        monkeypatch.setenv("BIBRA_USER_AGENT", "from-env")
        cfg = GlobalLLMConfig(user_agent="explicit")
        assert cfg.user_agent == "explicit"


class TestGreyLitLMBackendUserAgent:
    """Tests that GreyLitLMBackend wires the User-Agent into model settings."""

    def test_backend_passes_user_agent_to_model_settings(self, monkeypatch):
        """user_agent should be set in the OpenAIChatModel default settings."""
        monkeypatch.delenv("BIBRA_USER_AGENT", raising=False)
        backend = GreyLitLMBackend(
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
        backend = GreyLitLMBackend(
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
