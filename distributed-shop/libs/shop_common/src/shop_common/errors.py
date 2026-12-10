from __future__ import annotations


class DomainError(Exception):
    status_code = 400
    code = "domain_error"

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(detail)


class NotFoundError(DomainError):
    status_code, code = 404, "not_found"


class ConflictError(DomainError):
    status_code, code = 409, "conflict"


class UnauthorizedError(DomainError):
    status_code, code = 401, "unauthorized"


class ForbiddenError(DomainError):
    status_code, code = 403, "forbidden"


class TooManyRequestsError(DomainError):
    status_code, code = 429, "rate_limited"


class UpstreamError(DomainError):
    status_code, code = 502, "upstream_error"


class UpstreamUnavailableError(UpstreamError):
    status_code, code = 503, "upstream_unavailable"


class TransientError(Exception):
    """Raised by event handlers for retryable failures (the bus redelivers)."""
