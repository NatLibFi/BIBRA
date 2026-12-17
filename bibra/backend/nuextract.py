"""Backend for metadata extraction using nuextract3 vision model."""

import json
import logging
from pathlib import Path
from typing import Annotated, Any

import pymupdf
from openai import APIError, AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field
from pydantic.functional_validators import BeforeValidator
from pydantic_ai import Agent, BinaryContent, UnexpectedModelBehavior
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from bibra.backend.base import BaseBackend, ModelError, PDFExtractionError
from bibra.backend.config import GlobalLLMConfig, parse_bool_or_str, parse_int_or_str
from bibra.pages import (
    DEFAULT_PAGES,
    MAX_PAGES,
    PagesList,
    resolve_page_indices,
)
from bibra.types import PublicationMetadata

logger = logging.getLogger(__name__)


BoolStr = Annotated[bool, BeforeValidator(parse_bool_or_str)]
IntStr = Annotated[int, BeforeValidator(parse_int_or_str)]


class NuExtractConfig(BaseModel):
    """Configuration for NuExtract backend."""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(default="nuextract3", description="Model name")
    thinking: BoolStr = Field(default=False, description="Enable thinking mode")
    instructions: str = Field(default="", description="Custom instructions")
    dpi: IntStr = Field(default=170, ge=1, description="DPI for PDF rendering")
    pages: PagesList = Field(
        default=DEFAULT_PAGES,
        description=(
            "1-based page numbers to extract (negative from the end); "
            f"at most {MAX_PAGES} pages"
        ),
    )


COAR_TYPES = [
    "master thesis",
    "bachelor thesis",
    "thesis",
    "doctoral thesis",
    "research report",
    "report",
    "book",
    "book part",
    "journal article",
    "research article",
    "newspaper article",
    "conference paper",
    "blog post",
    "book review",
    "editorial",
    "review article",
    "policy report",
    "learning object",
    "other",
    "artistic work",
    "technical documentation",
    "conference paper not in proceedings",
    "conference output",
    "text",
    "memorandum",
    "collection",
    "working paper",
    "project deliverable",
]

# Default extraction template matching nuextract3 expectations
NUEXTRACT_TEMPLATE = {
    "language": "language-tag",
    "title": "string",
    "alt_title": ["string"],
    "creator": ["string"],
    "year": "date",
    "publisher": ["string"],
    "doi": "string",
    "e-isbn": ["string"],
    "p-isbn": ["string"],
    "e-issn": "string",
    "p-issn": "string",
    "type_coar": COAR_TYPES,
}


def _pdf_pages_to_binary_content(
    pdf_path: str, pages: list[int], dpi: int = 170
) -> list[BinaryContent]:
    """Render selected pages from a PDF as BinaryContent for pydantic_ai.

    Args:
        pdf_path: Path to the PDF file.
        pages: 1-based page numbers to render (negative counts
            from the last page).
        dpi: Resolution for page rendering.

    Returns:
        List of BinaryContent objects with PNG data.

    Raises:
        PDFExtractionError: If the file cannot be read or rendered.
    """
    contents: list[BinaryContent] = []

    try:
        with pymupdf.open(pdf_path) as doc:
            valid_indices = resolve_page_indices(pages, len(doc))

            for page_idx in valid_indices:
                pix = doc[page_idx].get_pixmap(dpi=dpi, alpha=False)
                contents.append(
                    BinaryContent(data=pix.tobytes("png"), media_type="image/png")
                )
    except Exception as e:
        logger.exception("Failed to render PDF pages: %s", pdf_path)
        raise PDFExtractionError(f"Failed to render PDF file: {pdf_path}: {e}") from e

    return contents


class NuExtractBackend(BaseBackend[NuExtractConfig]):
    """Backend for metadata extraction using nuextract3 vision model."""

    cfg: NuExtractConfig

    def __init__(
        self,
        global_cfg: GlobalLLMConfig | None = None,
        cfg: NuExtractConfig | None = None,
    ):
        """Initialize the NuExtract backend.

        Args:
            global_cfg: Global LLM configuration. If None, uses defaults.
            cfg: NuExtract-specific configuration. If None, uses defaults.
        """
        self.global_cfg = global_cfg or GlobalLLMConfig()
        self.cfg = cfg or NuExtractConfig()

        api_key = self.global_cfg.api_key or "dummy-api-key"

        openai_client = AsyncOpenAI(
            base_url=self.global_cfg.endpoint_url,
            api_key=api_key,
            default_headers=self.global_cfg.extra_headers,
        )

        provider = OpenAIProvider(openai_client=openai_client)

        model = OpenAIChatModel(
            model_name=self.cfg.model,
            provider=provider,
            settings={"extra_headers": {"User-Agent": self.global_cfg.user_agent}},
        )

        self.agent = Agent(
            model,
            output_type=PublicationMetadata,
        )

    @classmethod
    def build_config(cls, project: Any) -> dict[str, Any]:
        """Build constructor kwargs from a ProjectConfig."""
        global_cfg = GlobalLLMConfig(
            endpoint_url=project.endpoint,
            api_key=project.api_key,
            extra_headers=project.extra_headers,
        )
        cfg = NuExtractConfig(**project.extra)
        return {"global_cfg": global_cfg, "cfg": cfg}

    async def extract(
        self, file_paths: list[str], pages: list[int] | None = None
    ) -> PublicationMetadata:
        """Extract publication metadata from a PDF file using vision.

        Args:
            file_paths: List of file paths. Only the first PDF is used.
            pages: Optional 1-based page numbers to render; overrides the
                configured pages.

        Returns:
            PublicationMetadata: Extracted metadata.

        Raises:
            ValueError: If the effective page selection is empty.
            PDFExtractionError: If the PDF could not be read or rendered.
            ModelError: If the model call failed, including unexpected
                model behavior such as malformed output.
        """
        effective_pages = self._effective_pages(pages)

        # Find first PDF file
        pdf_path = None
        for path in file_paths:
            if Path(path).suffix.lower() == ".pdf":
                pdf_path = path
                break

        if pdf_path is None:
            logger.warning("No PDF file found in uploaded files")
            return PublicationMetadata()

        image_contents = _pdf_pages_to_binary_content(
            pdf_path,
            dpi=self.cfg.dpi,
            pages=effective_pages,
        )

        if not image_contents:
            logger.warning("No pages extracted from PDF: %s", pdf_path)
            return PublicationMetadata()

        chat_template_kwargs: dict = {
            "template": json.dumps(NUEXTRACT_TEMPLATE, indent=4),
            "enable_thinking": self.cfg.thinking,
        }
        if self.cfg.instructions:
            chat_template_kwargs["instructions"] = self.cfg.instructions

        user_message = [
            "Extract metadata from this document. Return as JSON.",
            *image_contents,
        ]

        try:
            result = await self.agent.run(
                user_message,
                model_settings={
                    "extra_body": {
                        "chat_template_kwargs": chat_template_kwargs,
                    }
                },
            )
        except (ModelAPIError, APIError, UnexpectedModelBehavior) as e:
            logger.exception("Model call failed for %s", pdf_path)
            raise ModelError(f"Model call failed: {e}") from e
        return result.output
