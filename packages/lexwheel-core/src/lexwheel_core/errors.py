"""Exceptions raised by lexwheel-core."""

from __future__ import annotations


class LexwheelError(Exception):
    """Base class for all lexwheel errors."""


class DuplicateTermError(LexwheelError):
    """Raised when a term with the same (text, label, lang) identity already exists."""

    def __init__(self, existing_id: str, message: str | None = None) -> None:
        self.existing_id = existing_id
        super().__init__(message or f"term already exists as {existing_id}")


class ConfigError(LexwheelError, ValueError):
    """Raised for an unknown, mistyped or out-of-range configuration key."""


class ConfigLockedError(ConfigError):
    """Raised when a later config layer sets a key an earlier layer locked."""


class ImportFormatError(LexwheelError, ValueError):
    """Raised when a YAML file does not match the expected import format."""
