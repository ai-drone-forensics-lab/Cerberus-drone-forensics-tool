"""Errors of the analysis engine."""


class AnalysisError(Exception):
    """An analysis run cannot start or continue. code is a common error code of the spec (10.2)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
