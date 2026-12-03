"""Shared provider errors."""


class MissingAPIKeyError(RuntimeError):
    """Raised when a required provider API key is not set."""


class ModelBusyError(RuntimeError):
    """The provider returned 429 (rate limited or overloaded). Do not retry in a loop."""

    def __init__(self, message: str = "model is busy, try again in a minute") -> None:
        super().__init__(message)
