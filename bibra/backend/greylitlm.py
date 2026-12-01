"""Backend for metadata extraction from grey literature using fine-tuned LLMs."""

import json
import logging
from pathlib import Path
from typing import Any

from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from bibra.backend.base import BaseBackend
from bibra.backend.config import GlobalLLMConfig
from bibra.backend.pdf_extractor import extract_content
from bibra.pages import DEFAULT_PAGES, MAX_PAGES, PagesList
from bibra.types import PublicationMetadata

logger = logging.getLogger(__name__)


class GreyLitLMConfig(BaseModel):
    """Configuration for GreyLitLM backend."""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(default="greylitlm", description="Model name")
    system_prompt: str = Field(
        default=(
            "You are a skilled librarian specialized in meticulous cataloguing of"
            " digital documents."
        ),
        description="System prompt for the LLM",
    )
    instructions: str = Field(
        default="Extract metadata from this document. Return as JSON.",
        description="User instructions for extraction",
    )
    pages: PagesList = Field(
        default=DEFAULT_PAGES,
        description=(
            "1-based page numbers to extract (negative from the end); "
            f"at most {MAX_PAGES} pages"
        ),
    )


class GreyLitLMBackend(BaseBackend[GreyLitLMConfig]):
    """Backend for metadata extraction using GreyLitLM (fine-tuned LLM)."""

    cfg: GreyLitLMConfig

    def __init__(
        self,
        global_cfg: GlobalLLMConfig | None = None,
        cfg: GreyLitLMConfig | None = None,
    ):
        """Initialize the GreyLitLM backend.

        Args:
            global_cfg: Global LLM configuration. If None, uses defaults.
            cfg: GreyLitLM-specific configuration. If None, uses defaults.
        """
        self.global_cfg = global_cfg or GlobalLLMConfig()
        self.cfg = cfg or GreyLitLMConfig()
        self._instructions = self.cfg.instructions

        # The OpenAI client requires an api_key even for custom endpoints
        # Use a dummy value if no API key is configured
        api_key = self.global_cfg.api_key or "dummy-api-key"

        # Create a custom OpenAI client with the configured base URL
        openai_client = AsyncOpenAI(
            base_url=self.global_cfg.endpoint_url,
            api_key=api_key,
            default_headers=self.global_cfg.extra_headers,
        )

        # Create the OpenAI provider with the custom client
        provider = OpenAIProvider(openai_client=openai_client)

        # Create the model with the custom provider
        model = OpenAIChatModel(
            model_name=self.cfg.model,
            provider=provider,
        )

        # Create the agent with the model and structured output.
        # Using PublicationMetadata directly lets pydantic_ai parse the JSON
        # response into the model, handling aliases via populate_by_name=True.
        self.agent = Agent(
            model,
            instructions=self.cfg.system_prompt,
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
        cfg = GreyLitLMConfig(**project.extra)
        return {"global_cfg": global_cfg, "cfg": cfg}

    async def extract(
        self, file_paths: list[str], pages: list[int] | None = None
    ) -> PublicationMetadata:
        """Extract publication metadata from files.

        Args:
            file_paths: List of file paths to process. Only the first PDF is used.
            pages: Optional 1-based page numbers to extract; overrides the
                configured pages.

        Returns:
            PublicationMetadata: Extracted metadata as JSON.
        """
        effective_pages = self._effective_pages(pages)

        # Process only the first PDF file
        pdf_path = None
        for path in file_paths:
            if Path(path).suffix.lower() == ".pdf":
                pdf_path = path
                break

        if pdf_path is None:
            logger.warning("No PDF file found in uploaded files")
            prompt_text = f"{self._instructions}\n\nNo PDF content available."

        else:
            try:
                content = extract_content(pdf_path, pages=effective_pages)
            except Exception as e:
                # Recoverable: fall back to an empty-content prompt. Log a
                # concise one-line warning (full traceback at DEBUG only),
                # since an unreadable PDF is an expected user error.
                logger.warning("Failed to extract PDF content: %s: %s", pdf_path, e)
                logger.debug("PDF content extraction failed", exc_info=True)
                prompt_text = f"{self._instructions}\n\nFailed to extract PDF content."
            else:
                if content.get("pages_requested", 0) == 0:
                    # All requested pages were out of range, so there is no
                    # document content at all for the model to work with.
                    logger.warning("No pages could be extracted from PDF: %s", pdf_path)
                    return PublicationMetadata()
                content_json = json.dumps(content, ensure_ascii=False, indent=2)
                prompt_text = f"{self._instructions}\n\n{content_json}"

        result = await self.agent.run(prompt_text)
        logger.debug("Agent returned: %s", result.response)
        return result.output
