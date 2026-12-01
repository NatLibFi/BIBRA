import logging
from importlib.metadata import PackageNotFoundError, version

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger("bibra")

try:
    __version__ = version("bibra")
except PackageNotFoundError:
    __version__ = "unknown"
