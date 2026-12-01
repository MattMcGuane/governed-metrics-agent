"""Shared provider errors."""


class MissingAPIKeyError(RuntimeError):
    """Raised when a required provider API key is not set."""
