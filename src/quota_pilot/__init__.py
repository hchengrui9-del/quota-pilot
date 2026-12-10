"""quota-pilot：国产 LLM 免费额度管家。"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("quota-pilot-cli")
except PackageNotFoundError:  # source checkout without install
    __version__ = "0.3.2"

__all__ = ["__version__"]
