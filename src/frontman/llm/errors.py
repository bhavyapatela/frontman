class LLMProviderError(Exception):
    def __init__(self, message: str, *, provider: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable


class LLMAuthError(LLMProviderError):
    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=False)


class LLMRateLimitError(LLMProviderError):
    def __init__(self, message: str, *, provider: str, retry_after: float | None = None) -> None:
        super().__init__(message, provider=provider, retryable=True)
        self.retry_after = retry_after


class LLMTimeoutError(LLMProviderError):
    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class LLMConnectionError(LLMProviderError):
    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class LLMInvalidRequestError(LLMProviderError):
    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=False)


class LLMServerError(LLMProviderError):
    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message, provider=provider, retryable=True)


class LLMInvalidResponseError(LLMProviderError):
    def __init__(
        self,
        message: str,
        *,
        provider: str,
        raw_content: str | None = None,
    ) -> None:
        super().__init__(message, provider=provider, retryable=False)
        self.raw_content = raw_content
