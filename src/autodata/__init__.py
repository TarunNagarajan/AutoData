"""AutoData Meta Agent: deterministic-first agentic data and evaluation engine."""

__version__ = "0.2.0"

from .config import RunConfig
from .pipeline import AutoDataEngine

__all__ = ["AutoDataEngine", "RunConfig", "__version__"]
