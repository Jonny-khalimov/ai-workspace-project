"""Errors raised by the LLM layer.

Providers translate SDK-specific exceptions into these, so the gateway can make
retry / fallback decisions without knowing which SDK was used.
"""


class LLMError(Exception):
    """Base class for every LLM-layer error."""


class LLMConfigError(LLMError):
    """Bad configuration found at startup (empty chain, unknown provider, ...)."""


class NotSupported(LLMError):
    """The provider or model does not have this feature (e.g. Groq embeddings)."""


class ProviderError(LLMError):
    """A call to a provider failed."""

    retryable: bool = False

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        model: str,
        status_code: int | None = None,
        retry_after_s: float | None = None,
    ) -> None:
        super().__init__(f"[{provider}:{model}] {message}")
        self.provider = provider
        self.model = model
        self.status_code = status_code
        self.retry_after_s = retry_after_s


class RateLimitedError(ProviderError):
    """HTTP 429: too many requests or quota used up."""

    retryable = True


class TransientError(ProviderError):
    """HTTP 5xx, timeout or network problem. Trying again may work."""

    retryable = True


class ProviderTimeoutError(TransientError):
    """The model did not answer in time. NOT retried on the same model: a model that
    is slow right now will most likely be slow again, so we move to the next one."""

    retryable = False


class PermanentError(ProviderError):
    """HTTP 400/404 etc. The same request will fail again, so never retry."""


class AuthError(PermanentError):
    """HTTP 401/403: bad or missing API key / no permission. Retrying cannot fix it."""


class AllModelsFailedError(LLMError):
    """Every model in a task chain failed or was skipped.

    `retry_after_s` is set (speech-to-text) when the only problem is a free-tier limit: the same
    call will work after that many seconds, so a background job can pause instead of failing."""

    retry_after_s: float | None = None

    def __init__(self, task: str, reasons: list[str]) -> None:
        detail = "; ".join(reasons) or "chain is empty"
        super().__init__(f"No model could handle task '{task}': {detail}")
        self.task = task
        self.reasons = reasons


class AllProvidersBusyError(AllModelsFailedError):
    """The request's total deadline ran out before any model answered."""

    def __init__(self, task: str, deadline_s: float, reasons: list[str]) -> None:
        LLMError.__init__(
            self,
            f"All providers are busy right now (no answer within {deadline_s:.0f}s for task '{task}'). "
            "Please try again in a moment.",
        )
        self.task = task
        self.reasons = reasons


class EmbeddingError(LLMError):
    """Embedding failed. There is no fallback: vectors from different models are not comparable.

    `quota=True` when the cause is a rate limit or a used-up (daily) quota: trying again
    later will work, so callers can show "paused, try later" instead of "failed".
    """

    def __init__(self, message: str, *, quota: bool = False) -> None:
        super().__init__(message)
        self.quota = quota


class ClassifierOutputError(LLMError):
    """A classifier answered with something that is not a score."""


class JSONOutputError(LLMError):
    """The model did not return valid JSON for the schema, even after one repair attempt."""


def error_from_status(
    status_code: int | None,
    message: str,
    *,
    provider: str,
    model: str,
    retry_after_s: float | None = None,
) -> ProviderError:
    """Map an HTTP status code to the right error class."""
    cls: type[ProviderError]
    if status_code == 429:
        cls = RateLimitedError
    elif status_code in (401, 403):
        cls = AuthError
    elif status_code is None or status_code >= 500 or status_code == 408:
        cls = TransientError
    else:
        cls = PermanentError
    return cls(message, provider=provider, model=model, status_code=status_code, retry_after_s=retry_after_s)
