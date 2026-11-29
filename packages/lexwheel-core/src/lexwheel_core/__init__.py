"""Core term catalog for lexwheel: manual curation, time-based retirement, SQLite store."""

from .catalog import AsyncCatalog, Catalog
from .config import Config, ConfigEntry, DefaultThresholdsWarning
from .errors import (
    ConfigError,
    ConfigLockedError,
    DuplicateTermError,
    ImportFormatError,
    LexwheelError,
)
from .models import Change, ImportReport, Issue, SkippedDuplicate, Term, Transition

__version__ = "0.1.0"

__all__ = [
    "AsyncCatalog",
    "Catalog",
    "Change",
    "Config",
    "ConfigEntry",
    "ConfigError",
    "ConfigLockedError",
    "DefaultThresholdsWarning",
    "DuplicateTermError",
    "ImportFormatError",
    "ImportReport",
    "Issue",
    "LexwheelError",
    "SkippedDuplicate",
    "Term",
    "Transition",
    "__version__",
]
