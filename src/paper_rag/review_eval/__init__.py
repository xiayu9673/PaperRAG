"""Independent, source-aligned interview evaluation. Importing this module opens no library."""

from .metrics import evaluate
from .report import replay
from .snapshot import snapshot

__all__ = ["evaluate", "replay", "snapshot"]
