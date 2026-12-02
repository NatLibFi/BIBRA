import logging
from importlib.metadata import PackageNotFoundError, version

logger = logging.getLogger("bibra")
logging.basicConfig(level=logging.INFO)

try:
    __version__ = version("bibra")
except PackageNotFoundError:
    __version__ = "unknown"
