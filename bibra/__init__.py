import logging
from importlib.metadata import PackageNotFoundError, version

logger = logging.getLogger("bibra")

try:
    __version__ = version("bibra")
except PackageNotFoundError:
    __version__ = "unknown"
