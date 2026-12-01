"""Page selection helpers for PDF extraction.

User-facing page numbers are 1-based (as in print dialogs): positive
values count from the first page, negative values count from the last
page. Page 0 is not a valid page number and is rejected. Specifications
may be written as a comma-separated list (e.g. ``1,2,3,-1``) or with
``-`` ranges (e.g. ``1-4,-2--1``).
"""

import re
from typing import Annotated, Any

from pydantic import Field, TypeAdapter, ValidationError
from pydantic.functional_validators import AfterValidator, BeforeValidator

# Default pages: first six + last two, matching the previous hardcoded
# backend behavior.
DEFAULT_PAGES: list[int] = [1, 2, 3, 4, 5, 6, -2, -1]

# Maximum number of pages accepted in a single specification.
MAX_PAGES: int = 8

# A number with an optional range. The range group is anchored on the
# literal dash, so the digit runs can never be split in more than one
# way; this keeps matching linear even on inputs of many digits, e.g.
# -2--1 or a bare 1000000000.
# ASCII digits only, matching the published pattern: Python's \d and
# int() accept Unicode digits (e.g. U+0661), which the grammar rejects.
_ITEM_RE = re.compile(r"(-?[0-9]+)(?:\s*-\s*(-?[0-9]+))?")

# Explicit ASCII whitespace class, byte-identical in Python's re and in the
# Rust regex engine Pydantic uses for pattern validation. Python's \s
# additionally matches C0 controls such as U+001C-U+001F, so \s must not be
# used in patterns that are published in the OpenAPI schema.
_WS: str = r"[ \t\r\n]"

# A single number with an optional range; ASCII digits only.
_ITEM_CORE: str = rf"-?[0-9]+(?:{_WS}*-{_WS}*-?[0-9]+)?"

# The accepted specification grammar: a comma-separated list of the items
# above, with optional whitespace around items.
_SPEC_CORE: str = rf"{_ITEM_CORE}(?:{_WS}*,{_WS}*{_ITEM_CORE})*"

# Regex published in the OpenAPI schema (Form pattern) for the pages form
# field, so contract-test tools generate only values the API accepts: a
# valid specification or a blank value (which selects the
# project-configured pages). The page-count cap and the no-zero rule are
# not expressible in a pattern and remain enforced at parse time.
PAGES_FORM_PATTERN: str = rf"^(?:{_WS}*{_SPEC_CORE}{_WS}*|{_WS}*)$"

# Canonical grammar sentence for page specifications, shared by the
# OpenAPI descriptions that document the pages setting.
PAGES_SPEC_DESCRIPTION: str = (
    "Comma-separated 1-based page numbers; negative counts from the last "
    f"page; ranges allowed (e.g. 1-4,-2--1); page 0 not allowed; at most "
    f"{MAX_PAGES} pages."
)


def _parse_item(item: str) -> list[int]:
    """Expand one comma-separated item into 1-based page numbers."""
    m = _ITEM_RE.fullmatch(item)
    if not m:
        raise ValueError(f"Invalid page specification item: {item!r}")
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) is not None else start
    if min(start, end) <= 0 <= max(start, end):
        raise ValueError(
            f"Page 0 is not a valid page number in {item.strip()!r}; "
            "pages are 1-based (positive from the start, negative "
            "from the end)"
        )
    if abs(start - end) + 1 > MAX_PAGES:
        raise ValueError(
            f"Page range {item.strip()!r} spans "
            f"{abs(start - end) + 1} pages; at most {MAX_PAGES} allowed"
        )
    if start == end:
        return [start]
    if start < end:
        return list(range(start, end + 1))
    return list(range(start, end - 1, -1))


def parse_page_spec(spec: str) -> list[int]:
    """Parse a page specification string into a list of 1-based page numbers.

    Accepts comma-separated items (``1,2,3,-1``) and ranges (``1-4``,
    ``-2--1``). Whitespace around items is ignored.

    Args:
        spec: Page specification string.

    Returns:
        List of 1-based page numbers in the order given.

    Raises:
        ValueError: If the specification is empty, contains invalid
            items, includes page 0, or expands to more than MAX_PAGES
            pages.
    """
    text = spec.strip()
    if not text:
        raise ValueError("Empty page specification")
    pages: list[int] = []
    for raw in text.split(","):
        item = raw.strip()
        pages.extend(_parse_item(item))
        if len(pages) > MAX_PAGES:
            raise ValueError(
                f"Page specification lists {len(pages)} pages; "
                f"at most {MAX_PAGES} allowed"
            )
    return pages


def parse_pages(v: Any) -> Any:
    """Coerce a pages setting (list or spec string) to 1-based page numbers.

    Use as a ``BeforeValidator`` for a ``list[int]`` field. Specification
    strings are parsed here; all other values are passed through unchanged
    so that Pydantic's ``list[int]`` validation reports proper
    ``ValidationError`` for invalid types or non-integer items.

    Args:
        v: Raw pages value from configuration.

    Returns:
        Parsed page list for string input, or the original value otherwise.

    Raises:
        ValueError: If the string specification is invalid.
    """
    if isinstance(v, str):
        return parse_page_spec(v)
    return v


def _no_zero_pages(v: Any) -> Any:
    """Reject page 0 in explicit list input, mirroring parse_page_spec."""
    if isinstance(v, list) and 0 in v:
        raise ValueError("Page 0 is not a valid page number in the list")
    return v


PagesList = Annotated[
    list[int],
    BeforeValidator(parse_pages),
    AfterValidator(_no_zero_pages),
    Field(min_length=1, max_length=MAX_PAGES),
]

# Shared adapter for validating pages settings against the PagesList schema
# outside of models.
_PAGES_LIST_ADAPTER: TypeAdapter[list[int]] = TypeAdapter(PagesList)


def normalize_pages(raw: Any) -> list[int] | None:
    """Validate a raw pages setting against the PagesList schema.

    Accepts a list of 1-based page numbers or a page specification
    string and applies the same page-0 rule, non-empty rule, and
    MAX_PAGES cap as the backends.

    Args:
        raw: Raw pages value, typically from a project's extra config.

    Returns:
        The validated page list, or None for unset values, other
        types, or values that fail validation.
    """
    if raw is None or not isinstance(raw, (str, list)):
        return None
    try:
        return _PAGES_LIST_ADAPTER.validate_python(raw)
    except (ValueError, ValidationError):
        return None


def resolve_page_indices(pages: list[int], n_pages: int) -> list[int]:
    """Convert 1-based page numbers to 0-based indices of a document.

    Out-of-range pages (positive or negative) are skipped, and the result
    is deduplicated so no page is processed twice.

    Args:
        pages: 1-based page numbers (negative = counting from the end).
        n_pages: Total number of pages in the document.

    Returns:
        Sorted, unique 0-based page indices within the document.
    """
    indices: set[int] = set()
    for p in pages:
        idx = p - 1 if p > 0 else n_pages + p
        if 0 <= idx < n_pages:
            indices.add(idx)
    return sorted(indices)


def _format_run(run: list[int]) -> str:
    """Format one consecutive run of 1-based page numbers as a spec item."""
    if len(run) < 3:
        return ",".join(str(p) for p in run)
    return f"{run[0]}-{run[-1]}"


def format_page_spec(pages: list[int]) -> str:
    """Format 1-based page numbers as a compact, human-friendly spec string.

    Runs of at least three consecutive numbers are compressed into a range;
    shorter runs are listed individually, e.g. ``[1, 2, 3, 4, 5, 6, -2,
    -1]`` -> ``"1-6,-2,-1"``. Positive pages come first in ascending order,
    then negative pages in ascending order. Input order and duplicates are
    normalized away, so the output always parses back to the same set of
    pages via :func:`parse_page_spec`.

    Args:
        pages: 1-based page numbers (negative counts from the last page).

    Returns:
        Comma-separated page specification string.

    Raises:
        ValueError: If the page list is empty or includes page 0.
    """
    if not pages:
        raise ValueError("Empty page specification")
    if 0 in pages:
        raise ValueError("Page 0 is not a valid page number in the list")
    ordered = sorted(p for p in set(pages) if p > 0)
    ordered += sorted(p for p in set(pages) if p < 0)
    runs: list[list[int]] = []
    for p in ordered:
        if runs and p == runs[-1][-1] + 1:
            runs[-1].append(p)
        else:
            runs.append([p])
    return ",".join(_format_run(run) for run in runs)
