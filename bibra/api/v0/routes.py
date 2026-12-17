"""API routes for BIBRA."""

import logging
import os
import tempfile
from collections.abc import Awaitable
from typing import Annotated

import httpx2
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import HttpUrl

from bibra import __version__
from bibra.backend import BaseBackend, ModelError, PDFExtractionError
from bibra.config import ConfigError, ProjectNotFoundError, ProjectRegistry
from bibra.marc import to_marc
from bibra.net_security import (
    DownloadSizeExceededError,
    ProxyRequiredError,
    UnsupportedContentTypeError,
    UrlPolicyError,
    fetch_file,
    load_url_fetch_policy,
    redact_url,
)
from bibra.pages import (
    PAGES_FORM_PATTERN,
    PAGES_SPEC_DESCRIPTION,
    format_page_spec,
    parse_page_spec,
)
from bibra.types import (
    MarcRecord,
    ProjectInfo,
    Projects,
    PublicationMetadata,
    Version,
)

# The pattern and description are published in the OpenAPI schema and
# enforced by form validation: values that do not match the pattern
# (e.g. "None", "null", "1,a") are rejected with a 422 before the
# endpoint runs. The page-count cap and the no-zero rule are not
# expressible in a pattern and remain enforced in _parse_pages, which
# maps them to a 400 response.
PagesForm = Annotated[
    str | None,
    Form(
        pattern=PAGES_FORM_PATTERN,
        description=(
            f"Optional {PAGES_SPEC_DESCRIPTION} "
            "Leave empty to use the project-configured pages."
        ),
    ),
]


def _parse_pages(pages: str | None) -> list[int] | None:
    """Parse an optional pages form field, raising 400 on bad input.

    Only a missing field or a blank value selects the project-configured
    pages. Form validation already rejects values that violate the schema
    pattern with a 422; this parser enforces the rules the pattern cannot
    express (page-count cap, page 0) and maps them to a 400.
    """
    if pages is None or not pages.strip():
        return None
    try:
        return parse_page_spec(pages)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=f"Invalid pages: {e}") from e


logger = logging.getLogger(__name__)

router = APIRouter()


def get_registry(request: Request) -> ProjectRegistry:
    """FastAPI dependency that returns the project registry from app state.

    Lazily initializes the registry if startup hooks were skipped
    (e.g. in unit tests or scripts that bypass ASGI lifespan).
    """
    registry = getattr(request.app.state, "project_registry", None)
    if registry is None:
        registry = ProjectRegistry(os.environ.get("BIBRA_CONFIG"))
        registry.load()
        request.app.state.project_registry = registry
    return registry


def _resolve_backend(registry: ProjectRegistry, project_id: str) -> "BaseBackend":
    """Return the backend for a project, mapping config errors to HTTP status."""
    try:
        return registry.get_backend(project_id)
    except ProjectNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ConfigError:
        logger.exception("Configuration error")
        raise HTTPException(status_code=500, detail="Configuration error")


async def _run_backend(
    coro: Awaitable[PublicationMetadata],
) -> PublicationMetadata:
    """Await a backend extraction, mapping backend errors to HTTP status.

    Args:
        coro: The extraction coroutine to run (e.g. ``backend.extract``).

    Raises:
        HTTPException: 400 if the input document could not be processed,
            502 if the model endpoint failed, 500 for any other error.
    """
    try:
        return await coro
    except PDFExtractionError as e:
        logger.exception("PDF extraction failed")
        raise HTTPException(
            status_code=400, detail="Input document could not be processed"
        ) from e
    except ModelError as e:
        logger.exception("Model call failed")
        raise HTTPException(
            status_code=502, detail="Metadata model endpoint failed"
        ) from e
    except Exception:
        logger.exception("Extraction failed")
        raise HTTPException(status_code=500, detail="Extraction failed")


@router.post(
    "/convert",
    response_model=MarcRecord,
    summary="Convert previously extracted metadata to a MARC21 record",
    tags=["Extraction"],
    responses={400: {"description": "Bad Request - malformed JSON body"}},
)
async def convert(metadata: PublicationMetadata) -> MarcRecord:
    """Convert previously extracted publication metadata to a MARC21 record.

    Args:
        metadata: Publication metadata as returned by an extraction endpoint.

    Returns:
        MarcRecord: The metadata as a MARC21 record.

    Example:
        ```
        curl -X POST "http://localhost:8000/v0/convert" \
             -H "Content-Type: application/json" \
             -d '{"title": "Example"}'
        ```
    """
    return to_marc(metadata)


@router.get(
    "/", response_model=Version, summary="Get version information", tags=["General"]
)
async def root():
    """Return version information of BIBRA and the API."""
    return {"version": __version__, "message": "Welcome to BIBRA API v0"}


@router.get(
    "/projects", response_model=Projects, summary="List projects", tags=["Projects"]
)
async def list_projects(registry: Annotated[ProjectRegistry, Depends(get_registry)]):
    """Return a list of configured projects."""
    try:
        raw_projects = registry.list_projects()
    except ConfigError:
        logger.exception("Configuration error")
        raise HTTPException(status_code=500, detail="Configuration error")
    projects = [
        ProjectInfo(
            id=p["id"],
            name=p["name"],
            description=p["description"],
            pages=format_page_spec(p["pages"]),
        )
        for p in raw_projects
    ]
    return {"projects": projects}


@router.post(
    "/projects/{project_id}/extract",
    response_model=PublicationMetadata,
    summary="Extract metadata from a file upload",
    tags=["Extraction"],
    responses={
        400: {
            "description": (
                "Bad Request - malformed multipart data, or the input "
                "document could not be processed"
            )
        },
        502: {"description": "Bad Gateway - the metadata model endpoint failed"},
    },
)
async def extract(
    project_id: str,
    files: Annotated[list[UploadFile], File(...)],
    registry: Annotated[ProjectRegistry, Depends(get_registry)],
    pages: PagesForm = None,
) -> PublicationMetadata:
    """
    Extract publication metadata from PDF or image files for a specific project.

    Args:
        project_id: The ID of the project to extract metadata for
        files: List of PDF or image files to process
        pages: Optional pages to extract, 1-based and comma-separated;
            negative counts from the last page; ranges allowed
            (e.g. ``1-4,-2--1``). Overrides the project-configured pages.

    Returns:
        PublicationMetadata: Extracted metadata as JSON

    Raises:
        HTTPException: 400 if the input document could not be processed,
            502 if the model endpoint failed, 500 for any other failure.

    Example:
        ```
        curl -X POST "http://localhost:8000/v0/projects/my_project/extract" \
             -F "files=@/path/to/document.pdf" -F "pages=1-4,-2,-1"
        ```
    """
    selected_pages = _parse_pages(pages)
    temp_files: list[str] = []
    try:
        for upload_file in files:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp:
                temp_files.append(tmp.name)
                while chunk := await upload_file.read(1024 * 1024):
                    tmp.write(chunk)

        # Get backend for the project
        backend = _resolve_backend(registry, project_id)
        # Extract metadata using the backend
        return await _run_backend(backend.extract(temp_files, pages=selected_pages))
    finally:
        # Clean up all temporary files
        for tmp_path in temp_files:
            try:
                os.unlink(tmp_path)
            except OSError:
                logger.debug(
                    "Failed to remove temporary file: %s", tmp_path, exc_info=True
                )


@router.post(
    "/projects/{project_id}/extract-url",
    summary="Extract metadata from a given URL",
    tags=["Extraction"],
    responses={
        400: {
            "description": (
                "Bad Request - URL or content violates the fetch policy, or "
                "the pages parameter is syntactically valid but lists page "
                "0 or more than 8 pages, or the downloaded document could "
                "not be processed. The detail message is specific to the "
                "rejection (oversized download, unsupported file type, "
                "URL rejected by policy, or invalid pages); PDF "
                "extraction failures return a generic message. Pages "
                "values that do not match the schema pattern are "
                "rejected with a 422."
            )
        },
        502: {
            "description": (
                "Bad Gateway - download failed, or the metadata model endpoint failed"
            )
        },
        503: {"description": "Service Unavailable - URL fetching is not configured"},
    },
)
async def extract_url(
    project_id: str,
    registry: Annotated[ProjectRegistry, Depends(get_registry)],
    url: HttpUrl = Form(...),  # noqa: B008
    pages: PagesForm = None,
) -> PublicationMetadata:
    """
    Extract publication metadata from a PDF file at a given URL for a
    specific project.

    The download is performed with the SSRF-hardened fetch layer
    (``bibra.net_security``): egress is only allowed through a configured
    proxy or in explicit direct mode, the URL and every redirect hop are
    validated against the fetch policy, and the downloaded bytes are
    verified before being handed to the backend.

    Args:
        project_id: The ID of the project to extract metadata for
        url: URL pointing to a file to process
        pages: Optional pages to extract, 1-based and comma-separated;
            negative counts from the last page; ranges allowed
            (e.g. ``1-4,-2--1``). Overrides the project-configured pages.

    Returns:
        PublicationMetadata: Extracted metadata as JSON

    Raises:
        HTTPException: 400 if the URL or content violates the fetch policy
            (detail is specific to the rejection: oversized download,
            unsupported file type, or generic URL rejection), if the pages
            parameter is invalid, or if the downloaded document could not
            be processed (generic detail), 404 if the project is unknown,
            502 if the download fails or the model endpoint failed, 503
            if URL fetching is disabled (no proxy/direct configured).
    """
    selected_pages = _parse_pages(pages)
    backend = _resolve_backend(registry, project_id)

    url_str = str(url)
    policy = load_url_fetch_policy()

    safe_url = redact_url(url_str)
    try:
        data = await fetch_file(url_str, policy)
    except ProxyRequiredError as e:
        logger.info("URL fetch refused (no proxy configured): %s", safe_url)
        raise HTTPException(status_code=503, detail=e.MESSAGE)
    except DownloadSizeExceededError as e:
        logger.info("Download rejected (size exceeded): %s", safe_url)
        raise HTTPException(status_code=400, detail=e.MESSAGE)
    except UnsupportedContentTypeError as e:
        logger.info("Download rejected (unsupported type): %s", safe_url)
        raise HTTPException(status_code=400, detail=e.MESSAGE)
    except UrlPolicyError as e:
        # Client-facing message stays generic; details were logged by
        # the fetch layer.
        logger.info("URL rejected by fetch policy: %s", safe_url)
        raise HTTPException(status_code=400, detail=str(e))
    except httpx2.HTTPError:
        logger.exception("HTTP Error downloading %s", safe_url)
        raise HTTPException(status_code=502, detail="Failed to download URL")

    return await _run_backend(backend.extract_from_bytes(data, pages=selected_pages))
