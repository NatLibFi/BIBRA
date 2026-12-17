"""Tests for API routes."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import HttpUrl

from bibra.api.v0.routes import (
    convert,
    extract,
    extract_url,
    get_registry,
    list_projects,
    router,
)
from bibra.backend.base import BaseBackend, ModelError, PDFExtractionError
from bibra.config import (
    ConfigError,
    ConfigFileNotFoundError,
    ProjectNotFoundError,
    ProjectRegistry,
)
from bibra.net_security import (
    DownloadSizeExceededError,
    ProxyRequiredError,
    UnsupportedContentTypeError,
    UrlPolicyError,
)
from bibra.types import MarcField, MarcRecord, PublicationMetadata

MOCK_PDF_BYTES = b"%PDF-1.4 mock content"
DUMMY_URL = HttpUrl("https://example.com/paper.pdf")


def assert_dummy_metadata(result):
    """Assert the result equals the dummy backend's fixed example metadata."""
    assert isinstance(result, PublicationMetadata)
    assert result.language == "en"
    assert result.title == "Machine Learning Approaches for Software Defect Prediction"
    assert result.alt_title == [
        "Koneoppimismenetelmät ohjelmistovirheiden ennustamiseen {fi}"
    ]
    assert result.creator == ["Smith, John", "Johnson, Emily"]
    assert result.year == "2023"
    assert result.publisher == ["Springer", "ACM"]
    assert result.doi == "10.1234/example.doi.12345"
    assert result.e_isbn == ["978-0-123456-78-9"]
    assert result.type_coar == "article"
    # Verify fields that don't have values are None or empty lists
    assert result.p_isbn == []
    assert result.e_issn is None


async def _call_extract_url(monkeypatch, proxy, url, side_effect=None):
    """Configure the proxy env and mock fetch_file, then call extract_url.

    Returns (result, mock_fetch); exceptions from extract_url propagate.
    """
    if proxy is None:
        monkeypatch.delenv("BIBRA_URL_PROXY", raising=False)
    else:
        monkeypatch.setenv("BIBRA_URL_PROXY", proxy)

    kwargs = {}
    if side_effect is not None:
        kwargs["side_effect"] = side_effect
    else:
        kwargs["return_value"] = MOCK_PDF_BYTES

    with patch("bibra.api.v0.routes.fetch_file", new=AsyncMock(**kwargs)) as mock_fetch:
        result = await extract_url(
            project_id="dummy", registry=ProjectRegistry(), url=url
        )
    return result, mock_fetch


def _mock_request(state):
    """Build a mock FastAPI Request carrying the given app.state."""
    mock_app = MagicMock()
    mock_app.state = state
    request = MagicMock(spec=Request)
    request.app = mock_app
    return request


class TestAPIRoutes:
    """Tests for API v0 routes."""

    @pytest.mark.parametrize(
        ("path", "methods"),
        [
            ("/", {"GET"}),
            ("/projects", {"GET"}),
            ("/projects/{project_id}/extract", {"POST"}),
            ("/projects/{project_id}/extract-url", {"POST"}),
            ("/convert", {"POST"}),
        ],
        ids=["root", "projects", "extract", "extract-url", "convert"],
    )
    def test_route_exists_with_method(self, path, methods):
        """Each documented route exists and accepts exactly the expected methods."""
        matching = [
            r for r in router.routes if isinstance(r, APIRoute) and r.path == path
        ]
        assert len(matching) == 1, f"route {path} not found"
        route = matching[0]
        assert isinstance(route, APIRoute)
        assert route.methods == methods

    async def test_list_projects_returns_projects(self):
        """The /projects endpoint should return configured projects."""
        registry = ProjectRegistry()
        result = await list_projects(registry=registry)
        assert "projects" in result
        # Should have the default project from tests/projects.toml
        project_ids = [p.id for p in result["projects"]]
        assert "dummy" in project_ids

    async def test_list_projects_returns_default_pages_when_unset(self, tmp_path: Path):
        """Projects without a pages setting report the default pages spec."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text('[proj_a]\nname = "Project A"\nbackend = "dummy"\n')

        result = await list_projects(registry=ProjectRegistry(str(config_file)))

        assert result["projects"][0].pages == "1-6,-2,-1"

    async def test_list_projects_formats_configured_pages_list(self, tmp_path: Path):
        """A configured pages list is formatted as a compact spec string."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[proj_a]\nname = "Project A"\nbackend = "dummy"\n'
            "pages = [1, 2, 3, 4, -1]\n"
        )

        result = await list_projects(registry=ProjectRegistry(str(config_file)))

        assert result["projects"][0].pages == "1-4,-1"

    async def test_list_projects_formats_pages_from_spec_string(self, tmp_path: Path):
        """A pages spec string setting is normalized and round-trips to the spec."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[proj_a]\nname = "Project A"\nbackend = "dummy"\npages = "2,-3,-2,-1"\n'
        )

        result = await list_projects(registry=ProjectRegistry(str(config_file)))

        assert result["projects"][0].pages == "2,-3--1"

    async def test_list_projects_falls_back_on_unparseable_pages(self, tmp_path: Path):
        """Pages values that do not parse fall back to the default pages spec."""
        config_file = tmp_path / "projects.toml"
        config_file.write_text(
            '[proj_a]\nname = "Project A"\nbackend = "dummy"\npages = "bogus"\n'
        )

        result = await list_projects(registry=ProjectRegistry(str(config_file)))

        assert result["projects"][0].pages == "1-6,-2,-1"

    def test_get_projects_returns_pages_over_http(self, client):
        """The /v0/projects HTTP response includes the pages spec string."""
        response = client.get("/v0/projects")

        assert response.status_code == 200
        projects = {p["id"]: p for p in response.json()["projects"]}
        assert projects["dummy"]["pages"] == "1-6,-2,-1"

    async def test_convert_returns_marc_record(self):
        """The /convert endpoint should return a MarcRecord for metadata."""
        registry = ProjectRegistry()
        metadata = await extract(project_id="dummy", files=[], registry=registry)
        result = await convert(metadata)
        assert isinstance(result, MarcRecord)
        tags = [next(iter(entry)) for entry in result.fields]
        assert "245" in tags
        assert "020" in tags
        assert "024" in tags
        title = next(entry for entry in result.fields if "245" in entry)["245"]
        assert isinstance(title, MarcField)
        assert title.subfields == [
            {"a": "Machine Learning Approaches for Software Defect Prediction"},
            {"c": "Smith, John ; Johnson, Emily"},
        ]

    async def test_convert_with_empty_metadata_returns_placeholder_record(self):
        """The /convert endpoint should return placeholder 245/264 fields for
        empty metadata."""
        result = await convert(PublicationMetadata())
        assert isinstance(result, MarcRecord)
        tags = [next(iter(entry)) for entry in result.fields]
        assert tags == ["245", "264"]
        title = result.fields[0]["245"]
        assert isinstance(title, MarcField)
        assert title.subfields == [{"a": "[Title not identified]"}]
        publisher = result.fields[1]["264"]
        assert isinstance(publisher, MarcField)
        assert publisher.subfields == [
            {"a": "[Place of publication not identified] :"},
            {"b": "[publisher not identified],"},
            {"c": "[date of publication not identified]"},
        ]

    async def test_extract_returns_example_metadata(self):
        """The /projects/{project_id}/extract endpoint should return example
        publication metadata."""
        registry = ProjectRegistry()
        # Use dummy backend for testing (no API calls needed)
        result = await extract(project_id="dummy", files=[], registry=registry)
        assert_dummy_metadata(result)

    async def test_extract_passes_pages_to_backend(self):
        """The pages form field should be parsed and passed to the backend."""
        registry = MagicMock(spec=ProjectRegistry)
        mock_backend = MagicMock()
        mock_backend.extract = AsyncMock(return_value=PublicationMetadata())
        registry.get_backend.return_value = mock_backend

        await extract(
            project_id="dummy", files=[], registry=registry, pages="1-4,-2--1"
        )

        mock_backend.extract.assert_awaited_once_with([], pages=[1, 2, 3, 4, -2, -1])

    async def test_extract_without_pages_passes_none(self):
        """Without the pages field, None should be passed to the backend."""
        registry = MagicMock(spec=ProjectRegistry)
        mock_backend = MagicMock()
        mock_backend.extract = AsyncMock(return_value=PublicationMetadata())
        registry.get_backend.return_value = mock_backend

        await extract(project_id="dummy", files=[], registry=registry)

        mock_backend.extract.assert_awaited_once_with([], pages=None)

    async def test_extract_invalid_pages_returns_400(self):
        """An invalid pages form field should raise HTTPException 400."""
        registry = MagicMock(spec=ProjectRegistry)
        registry.get_backend.return_value = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            await extract(project_id="dummy", files=[], registry=registry, pages="1,a")

        assert exc_info.value.status_code == 400
        assert "Invalid pages" in exc_info.value.detail

    def test_extract_invalid_pages_returns_422_over_http(self, client):
        """Pages values that violate the schema pattern are rejected with a 422."""
        response = client.post(
            "/v0/projects/dummy/extract",
            files={"files": ("empty.pdf", b"", "application/pdf")},
            data={"pages": "1,a"},
        )

        assert response.status_code == 422

    @pytest.mark.parametrize("value", ["None", "null", "none"])
    def test_extract_none_like_pages_returns_422_over_http(self, client, value):
        """Sentinel-like strings are not blank and do not match the pattern."""
        response = client.post(
            "/v0/projects/dummy/extract",
            files={"files": ("empty.pdf", b"", "application/pdf")},
            data={"pages": value},
        )

        assert response.status_code == 422

    @pytest.mark.parametrize(
        "value", ["\u001c", "\u001d", "\u001e", "\u001f"], ids=["FS", "GS", "RS", "US"]
    )
    def test_extract_c0_control_pages_returns_422_over_http(self, client, value):
        """C0 control characters are not whitespace per the published pattern,
        so Pydantic's Rust regex engine must reject them with a 422 rather
        than treating them as blank input."""
        response = client.post(
            "/v0/projects/dummy/extract",
            files={"files": ("empty.pdf", b"", "application/pdf")},
            data={"pages": value},
        )

        assert response.status_code == 422

    @pytest.mark.parametrize(
        "value",
        ["\u0661", "\u0967", "\uff11"],
        ids=["arabic", "devanagari", "fullwidth"],
    )
    def test_extract_unicode_digit_pages_returns_422_over_http(self, client, value):
        """Unicode digits are not ASCII digits, so the published pattern
        rejects them with a 422 even though Python's int() would parse them."""
        response = client.post(
            "/v0/projects/dummy/extract",
            files={"files": ("empty.pdf", b"", "application/pdf")},
            data={"pages": value},
        )

        assert response.status_code == 422

    def test_extract_page_zero_returns_400_over_http(self, client):
        """Page 0 matches the pattern, so it reaches the parser's 400."""
        response = client.post(
            "/v0/projects/dummy/extract",
            files={"files": ("empty.pdf", b"", "application/pdf")},
            data={"pages": "0"},
        )

        assert response.status_code == 400
        assert "Invalid pages" in response.json()["detail"]
        assert "Page 0" in response.json()["detail"]

    async def test_extract_page_zero_returns_400(self):
        """Page 0 is rejected with a 400, not an empty successful result."""
        registry = MagicMock(spec=ProjectRegistry)
        registry.get_backend.return_value = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            await extract(project_id="dummy", files=[], registry=registry, pages="0")

        assert exc_info.value.status_code == 400
        assert "Invalid pages" in exc_info.value.detail
        assert "Page 0" in exc_info.value.detail

    async def test_extract_none_string_returns_400(self):
        """The literal string 'None' is not a pages sentinel and is rejected."""
        registry = MagicMock(spec=ProjectRegistry)
        registry.get_backend.return_value = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            await extract(project_id="dummy", files=[], registry=registry, pages="None")

        assert exc_info.value.status_code == 400
        assert "Invalid pages" in exc_info.value.detail

    async def test_extract_null_string_returns_400(self):
        """The literal string 'null' is not a pages sentinel and is rejected."""
        registry = MagicMock(spec=ProjectRegistry)
        registry.get_backend.return_value = MagicMock()

        with pytest.raises(HTTPException) as exc_info:
            await extract(project_id="dummy", files=[], registry=registry, pages="null")

        assert exc_info.value.status_code == 400
        assert "Invalid pages" in exc_info.value.detail

    async def test_extract_blank_pages_passes_none(self):
        """A blank pages field selects the project-configured pages (None)."""
        registry = MagicMock(spec=ProjectRegistry)
        mock_backend = MagicMock()
        mock_backend.extract = AsyncMock(return_value=PublicationMetadata())
        registry.get_backend.return_value = mock_backend

        await extract(project_id="dummy", files=[], registry=registry, pages="   ")

        mock_backend.extract.assert_awaited_once_with([], pages=None)

    async def test_extract_url_returns_example_metadata(self, monkeypatch):
        """The /projects/{project_id}/extract-url endpoint should return example
        publication metadata."""
        result, mock_fetch = await _call_extract_url(monkeypatch, "direct", DUMMY_URL)

        mock_fetch.assert_awaited_once()
        args, _ = mock_fetch.call_args
        assert args[0] == "https://example.com/paper.pdf"
        assert args[1].proxy == "direct"

        assert_dummy_metadata(result)

    async def test_extract_url_passes_pages_to_backend(self, monkeypatch):
        """The pages form field should be passed to extract_from_bytes."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "direct")
        registry = MagicMock(spec=ProjectRegistry)
        mock_backend = MagicMock()
        mock_backend.extract_from_bytes = AsyncMock(return_value=PublicationMetadata())
        registry.get_backend.return_value = mock_backend

        with patch(
            "bibra.api.v0.routes.fetch_file", new=AsyncMock(return_value=MOCK_PDF_BYTES)
        ):
            await extract_url(
                project_id="dummy", registry=registry, url=DUMMY_URL, pages="1,2,-1"
            )

        mock_backend.extract_from_bytes.assert_awaited_once_with(
            MOCK_PDF_BYTES, pages=[1, 2, -1]
        )

    async def test_extract_url_invalid_pages_returns_400(self):
        """An invalid pages form field should raise HTTPException 400."""
        with pytest.raises(HTTPException) as exc_info:
            await extract_url(
                project_id="dummy", registry=MagicMock(), url=DUMMY_URL, pages="bogus"
            )

        assert exc_info.value.status_code == 400
        assert "Invalid pages" in exc_info.value.detail

    async def test_extract_url_page_zero_returns_400(self):
        """Page 0 is rejected with a 400 on the URL endpoint too."""
        with pytest.raises(HTTPException) as exc_info:
            await extract_url(
                project_id="dummy", registry=MagicMock(), url=DUMMY_URL, pages="0"
            )

        assert exc_info.value.status_code == 400
        assert "Invalid pages" in exc_info.value.detail
        assert "Page 0" in exc_info.value.detail

    async def test_extract_url_none_string_returns_400(self):
        """The literal string 'None' is not a pages sentinel on the URL endpoint."""
        with pytest.raises(HTTPException) as exc_info:
            await extract_url(
                project_id="dummy", registry=MagicMock(), url=DUMMY_URL, pages="None"
            )

        assert exc_info.value.status_code == 400
        assert "Invalid pages" in exc_info.value.detail

    async def test_extract_url_null_string_returns_400(self):
        """The literal string 'null' is not a pages sentinel on the URL endpoint."""
        with pytest.raises(HTTPException) as exc_info:
            await extract_url(
                project_id="dummy", registry=MagicMock(), url=DUMMY_URL, pages="null"
            )

        assert exc_info.value.status_code == 400
        assert "Invalid pages" in exc_info.value.detail

    async def test_extract_url_blank_pages_passes_none(self):
        """A blank pages field selects the project-configured pages (None)."""
        registry = MagicMock(spec=ProjectRegistry)
        mock_backend = MagicMock()
        mock_backend.extract_from_bytes = AsyncMock(return_value=PublicationMetadata())
        registry.get_backend.return_value = mock_backend

        with patch(
            "bibra.api.v0.routes.fetch_file", new=AsyncMock(return_value=MOCK_PDF_BYTES)
        ):
            await extract_url(
                project_id="dummy", registry=registry, url=DUMMY_URL, pages="  "
            )

        mock_backend.extract_from_bytes.assert_awaited_once_with(
            MOCK_PDF_BYTES, pages=None
        )

    def test_get_registry_returns_existing_registry(self):
        """get_registry should return the registry already on app.state."""
        expected = ProjectRegistry("tests/projects.toml")
        request = _mock_request(MagicMock(project_registry=expected))

        assert get_registry(request) is expected

    def test_get_registry_lazy_initializes_when_missing(self):
        """Lazily create and load a registry when not on app.state."""
        request = _mock_request(MagicMock(spec=[]))  # empty spec: no attrs

        result = get_registry(request)
        assert isinstance(result, ProjectRegistry)
        # Verify it was attached back to app.state
        assert request.app.state.project_registry is result
        # Verify .load() was called (projects populated from tests/projects.toml)
        assert len(result._projects) > 0

    def test_get_registry_lazy_load_fails_on_bad_config(self, monkeypatch):
        """get_registry should raise ConfigFileNotFoundError for missing config."""
        monkeypatch.setenv("BIBRA_CONFIG", "nonexistent-path/projects.toml")
        request = _mock_request(MagicMock(spec=[]))

        with pytest.raises(ConfigFileNotFoundError):
            get_registry(request)

    async def test_list_projects_handles_config_error(self):
        """list_projects raises HTTPException 500 with generic detail on ConfigError."""
        registry = MagicMock(spec=ProjectRegistry)
        registry.list_projects.side_effect = ConfigError("Database unavailable")

        with pytest.raises(HTTPException) as exc_info:
            await list_projects(registry=registry)

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Configuration error"
        assert "Database unavailable" not in exc_info.value.detail

    async def test_extract_handles_config_error_from_get_backend(self):
        """extract raises HTTPException 500 with a generic detail on ConfigError."""
        registry = MagicMock(spec=ProjectRegistry)
        registry.get_backend.side_effect = ConfigError("Invalid backend config")

        with pytest.raises(HTTPException) as exc_info:
            await extract(project_id="bad_project", files=[], registry=registry)

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Configuration error"
        assert "Invalid backend config" not in exc_info.value.detail

    async def test_extract_handles_project_not_found_error(self):
        """extract should raise HTTPException 404 on ProjectNotFoundError."""
        registry = MagicMock(spec=ProjectRegistry)
        registry.get_backend.side_effect = ProjectNotFoundError(
            "Project 'unknown' not found"
        )

        with pytest.raises(HTTPException) as exc_info:
            await extract(project_id="unknown", files=[], registry=registry)

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "Project 'unknown' not found"

    async def test_extract_pdf_error_returns_400(self):
        """PDFExtractionError from the backend returns 400 without leaking detail."""
        registry = MagicMock(spec=ProjectRegistry)
        mock_backend = MagicMock()
        mock_backend.extract = AsyncMock(
            side_effect=PDFExtractionError("Failed to process PDF file: x.pdf: corrupt")
        )
        registry.get_backend.return_value = mock_backend

        with pytest.raises(HTTPException) as exc_info:
            await extract(project_id="dummy", files=[], registry=registry)

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "Input document could not be processed"
        assert "corrupt" not in exc_info.value.detail
        assert "x.pdf" not in exc_info.value.detail

    async def test_extract_model_error_returns_502(self):
        """ModelError from the backend returns 502 without leaking detail."""
        registry = MagicMock(spec=ProjectRegistry)
        mock_backend = MagicMock()
        mock_backend.extract = AsyncMock(
            side_effect=ModelError("Model call failed: upstream 500")
        )
        registry.get_backend.return_value = mock_backend

        with pytest.raises(HTTPException) as exc_info:
            await extract(project_id="dummy", files=[], registry=registry)

        assert exc_info.value.status_code == 502
        assert exc_info.value.detail == "Metadata model endpoint failed"
        assert "upstream 500" not in exc_info.value.detail

    async def test_extract_generic_backend_error_returns_500(self):
        """An unexpected backend exception returns 500 without leaking detail."""
        registry = MagicMock(spec=ProjectRegistry)
        mock_backend = MagicMock()
        mock_backend.extract = AsyncMock(
            side_effect=RuntimeError("secret internal detail")
        )
        registry.get_backend.return_value = mock_backend

        with pytest.raises(HTTPException) as exc_info:
            await extract(project_id="dummy", files=[], registry=registry)

        assert exc_info.value.status_code == 500
        assert exc_info.value.detail == "Extraction failed"
        assert "secret internal detail" not in exc_info.value.detail

    async def test_extract_url_uses_configured_proxy(self, monkeypatch):
        """The fetch policy passed to fetch_file carries the configured proxy."""
        _, mock_fetch = await _call_extract_url(
            monkeypatch, "http://proxy.example.com:8080", DUMMY_URL
        )

        args, _ = mock_fetch.call_args
        assert args[1].proxy == "http://proxy.example.com:8080"

    async def test_extract_url_refused_when_proxy_not_set(self, monkeypatch):
        """With no proxy/direct configured the endpoint returns 503."""
        with pytest.raises(HTTPException) as exc_info:
            await _call_extract_url(
                monkeypatch,
                None,
                DUMMY_URL,
                side_effect=ProxyRequiredError(ProxyRequiredError.MESSAGE),
            )

        assert exc_info.value.status_code == 503
        assert "BIBRA_URL_PROXY" in exc_info.value.detail

    async def test_extract_url_policy_error_returns_400(self, monkeypatch):
        """A URL rejected by the fetch policy returns 400 with a generic detail."""
        with pytest.raises(HTTPException) as exc_info:
            await _call_extract_url(
                monkeypatch,
                "direct",
                HttpUrl("http://169.254.169.254/latest/meta-data/"),
                side_effect=UrlPolicyError("URL rejected by fetch policy"),
            )

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "URL rejected by fetch policy"
        assert "169.254.169.254" not in exc_info.value.detail

    async def test_extract_url_download_size_exceeded_returns_400(self, monkeypatch):
        """An oversized download returns 400 with a specific size detail."""
        with pytest.raises(HTTPException) as exc_info:
            await _call_extract_url(
                monkeypatch,
                "direct",
                DUMMY_URL,
                side_effect=DownloadSizeExceededError(
                    DownloadSizeExceededError.MESSAGE
                ),
            )

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == DownloadSizeExceededError.MESSAGE
        assert exc_info.value.detail != "URL rejected by fetch policy"

    async def test_extract_url_unsupported_type_returns_400(self, monkeypatch):
        """A non-PDF download returns 400 with a specific file-type detail."""
        with pytest.raises(HTTPException) as exc_info:
            await _call_extract_url(
                monkeypatch,
                "direct",
                DUMMY_URL,
                side_effect=UnsupportedContentTypeError(
                    UnsupportedContentTypeError.MESSAGE
                ),
            )

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == UnsupportedContentTypeError.MESSAGE
        assert exc_info.value.detail != "URL rejected by fetch policy"

    @pytest.mark.parametrize(
        ("side_effect", "leaked_detail"),
        [
            (
                httpx2.ConnectError("Could not resolve host"),
                "nonexistent-host",
            ),  # DNS failure
            (
                httpx2.HTTPError("connection refused to internal host"),
                "internal",
            ),  # failed download
        ],
        ids=["dns-failure-502", "http-error-502"],
    )
    async def test_extract_url_download_failure_returns_502(
        self, monkeypatch, side_effect, leaked_detail
    ):
        """A failed download returns 502 without leaking internal details."""
        with pytest.raises(HTTPException) as exc_info:
            await _call_extract_url(
                monkeypatch, "direct", DUMMY_URL, side_effect=side_effect
            )

        assert exc_info.value.status_code == 502
        assert exc_info.value.detail == "Failed to download URL"
        assert leaked_detail not in exc_info.value.detail

    @pytest.mark.parametrize(
        ("side_effect",),
        [
            (ProxyRequiredError(ProxyRequiredError.MESSAGE),),
            (UrlPolicyError("URL rejected by fetch policy"),),
            (DownloadSizeExceededError(DownloadSizeExceededError.MESSAGE),),
            (UnsupportedContentTypeError(UnsupportedContentTypeError.MESSAGE),),
            (httpx2.HTTPError("connection refused"),),
        ],
        ids=[
            "proxy-required-503",
            "policy-error-400",
            "size-exceeded-400",
            "unsupported-type-400",
            "http-error-502",
        ],
    )
    async def test_extract_url_error_logs_redacted_url(
        self, monkeypatch, caplog, side_effect
    ):
        """Error handlers never log userinfo/query of the submitted URL.

        A caller can plant credentials or tokens in the URL; every log
        record from the endpoint's failure paths must be free of them.
        """
        monkeypatch.setenv("BIBRA_URL_PROXY", "direct")
        url = HttpUrl(
            "https://user:supersecrettoken@api.example.com/doc.pdf?key=abc123"
        )

        with (
            patch(
                "bibra.api.v0.routes.fetch_file", new=AsyncMock(side_effect=side_effect)
            ),
            caplog.at_level("INFO"),
            pytest.raises(HTTPException),
        ):
            await extract_url(project_id="dummy", registry=ProjectRegistry(), url=url)

        assert "supersecrettoken" not in caplog.text
        assert "key=abc123" not in caplog.text
        assert "api.example.com/doc.pdf" in caplog.text

    async def test_extract_url_cleanup_temp_file_on_backend_error(self, monkeypatch):
        """The temporary file is removed even if the backend raises."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "direct")

        registry = ProjectRegistry()
        mock_backend = MagicMock()
        mock_backend.extract = AsyncMock(side_effect=RuntimeError("boom"))
        # Bind the real helper so the temp-file write/cleanup runs.
        mock_backend.extract_from_bytes = BaseBackend.extract_from_bytes.__get__(
            mock_backend, type(mock_backend)
        )
        registry.get_backend = MagicMock(return_value=mock_backend)

        with (
            patch(
                "bibra.api.v0.routes.fetch_file",
                new=AsyncMock(return_value=MOCK_PDF_BYTES),
            ),
            patch("bibra.backend.base.os.unlink") as mock_unlink,
            pytest.raises(HTTPException) as exc_info,
        ):
            await extract_url(
                project_id="dummy",
                registry=registry,
                url=DUMMY_URL,
            )

        assert exc_info.value.status_code == 500
        mock_unlink.assert_called_once()

    async def test_extract_url_pdf_error_returns_400(self, monkeypatch):
        """PDFExtractionError returns 400 without leaking detail on the URL endpoint."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "direct")

        registry = ProjectRegistry()
        mock_backend = MagicMock()
        mock_backend.extract_from_bytes = AsyncMock(
            side_effect=PDFExtractionError("Failed to process PDF file: x.pdf: corrupt")
        )
        registry.get_backend = MagicMock(return_value=mock_backend)

        with (
            patch(
                "bibra.api.v0.routes.fetch_file",
                new=AsyncMock(return_value=MOCK_PDF_BYTES),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await extract_url(
                project_id="dummy",
                registry=registry,
                url=DUMMY_URL,
            )

        assert exc_info.value.status_code == 400
        assert exc_info.value.detail == "Input document could not be processed"
        assert "corrupt" not in exc_info.value.detail
        assert "x.pdf" not in exc_info.value.detail

    async def test_extract_url_model_error_returns_502(self, monkeypatch):
        """ModelError returns 502 without leaking detail on the URL endpoint."""
        monkeypatch.setenv("BIBRA_URL_PROXY", "direct")

        registry = ProjectRegistry()
        mock_backend = MagicMock()
        mock_backend.extract_from_bytes = AsyncMock(
            side_effect=ModelError("Model call failed: upstream 500")
        )
        registry.get_backend = MagicMock(return_value=mock_backend)

        with (
            patch(
                "bibra.api.v0.routes.fetch_file",
                new=AsyncMock(return_value=MOCK_PDF_BYTES),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await extract_url(
                project_id="dummy",
                registry=registry,
                url=DUMMY_URL,
            )

        assert exc_info.value.status_code == 502
        assert exc_info.value.detail == "Metadata model endpoint failed"
        assert "upstream 500" not in exc_info.value.detail
