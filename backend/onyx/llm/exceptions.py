import ast
import json
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

import httpx

from onyx.configs.app_configs import LITELLM_CUSTOM_ERROR_MESSAGE_MAPPINGS
from onyx.llm.model_capabilities import get_max_input_tokens
from onyx.llm.models import LLMErrorInfo, ToolChoiceOptions
from onyx.utils.logger import setup_logger
from onyx.utils.redaction import scrub_sensitive_values

if TYPE_CHECKING:
    from onyx.llm.interfaces import LLM

logger = setup_logger()


class ClassifiedLLMError(RuntimeError):
    def __init__(
        self,
        *,
        client_error_msg: str,
        error_code: str,
        is_retryable: bool,
        tool_choice: ToolChoiceOptions | None = None,
        finish_reason: str | None = None,
    ) -> None:
        super().__init__(client_error_msg)
        self.client_error_msg = client_error_msg
        self.error_code = error_code
        self.is_retryable = is_retryable
        self.tool_choice = tool_choice
        self.finish_reason = finish_reason


class LLMTimeoutError(TimeoutError):
    """A model generation exceeded a transport or total request timeout."""


class LLMRateLimitError(Exception):
    """The provider rejected a request because its rate limit was reached."""


class LLMContextLimitError(Exception):
    """The generation input exceeds the selected model context limit."""


def _unwrap_path(error: Exception) -> list[Exception]:
    """
    The error, then each common exception wrapper step down to the underlying
    LiteLLM error (the last item).
    """
    path = [error]
    visited: set[int] = set()
    current = error
    for _ in range(100):
        # An explicit classification owns the client-facing failure policy.
        if isinstance(current, ClassifiedLLMError):
            break
        visited.add(id(current))
        candidate: Exception | None = None
        cause = getattr(current, "__cause__", None)  # ods: ignore[getattr]
        if isinstance(cause, Exception):
            candidate = cause
        elif (
            hasattr(current, "args")
            and len(current.args) == 1
            and isinstance(current.args[0], Exception)
        ):
            candidate = current.args[0]
        if candidate is None or id(candidate) in visited:
            break
        path.append(candidate)
        current = candidate
    return path


def _unwrap_nested_exception(error: Exception) -> Exception:
    """
    Traverse common exception wrappers to surface the underlying LiteLLM error.
    """
    return _unwrap_path(error)[-1]


# 401 means bad credentials, 403 means the credentials lack access. Neither is
# a network fault, and a retry fails the same way.
_ACCESS_DENIED_STATUS_CODES = frozenset({401, 403})
# Lowercase phrases of provider access denials that carry no status code.
_ACCESS_DENIED_MARKERS = (
    "accessdenied",
    "access denied",
    "access is denied",
    "aws-marketplace:",
    "not authorized to perform",
)
_LITELLM_PREFIX_RE = re.compile(r"^(?:litellm\.\w+:\s*)+")
# e.g. "BedrockException - " or "BedrockException PermissionDeniedError - "
_PROVIDER_PREFIX_RE = re.compile(r"^\w+Exception(?:\s+\w+Error)?\s*-\s*")
_BYTES_REPR_RE = re.compile(r"^b(['\"]).*\1$", re.DOTALL)
_MAX_PROVIDER_DETAIL_SOURCE_CHARS = 20_000
_MAX_PROVIDER_DETAIL_CHARS = 600


def _exception_chain(error: BaseException) -> list[BaseException]:
    """The error, then what it was raised from or while handling. litellm
    raises its mapped error while handling the provider's, so the provider
    error (with the real status code) is usually the ``__context__``."""
    chain: list[BaseException] = []
    current: BaseException | None = error
    while current is not None and len(chain) < 20:
        if any(current is seen for seen in chain):
            break
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def _http_status_code(error: BaseException) -> int | None:
    # Provider and litellm error types vary; not all carry a status code.
    status = getattr(error, "status_code", None)  # ods: ignore[getattr]
    if status is None and isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
    if isinstance(status, int):
        return status
    if isinstance(status, str) and status.isdigit():
        return int(status)
    return None


def _error_text(error: BaseException) -> str:
    """The error's message without litellm's ``litellm.<Type>:`` prefixes."""
    # Only some error types carry .message.
    message = getattr(error, "message", None)  # ods: ignore[getattr]
    text = message if isinstance(message, str) and message.strip() else str(error)
    text = text.strip()[:_MAX_PROVIDER_DETAIL_SOURCE_CHARS]
    return _LITELLM_PREFIX_RE.sub("", text)


def _is_provider_response(error: BaseException) -> bool:
    """True for an HTTP error or a litellm error quoting the provider
    ("BedrockException - ..."). A local failure (e.g. an OSError saying
    "Access is denied") that litellm wraps is neither."""
    from litellm.exceptions import APIConnectionError

    # litellm's catch-all always claims status 500, even for local failures.
    if not isinstance(error, APIConnectionError) and _http_status_code(error):
        return True
    return _PROVIDER_PREFIX_RE.match(_error_text(error)) is not None


def provider_error_detail(error: BaseException) -> str:
    """The provider's own error message, without litellm's type prefixes, the
    ``b'...'`` wrapper of a raw response body, or a JSON envelope."""
    text = _PROVIDER_PREFIX_RE.sub("", _error_text(error)).strip()
    if _BYTES_REPR_RE.match(text):
        try:
            body = ast.literal_eval(text)
        except (ValueError, SyntaxError):
            body = None
        text = (
            body.decode("utf-8", errors="replace")
            if isinstance(body, bytes)
            else text[2:-1]
        )
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            nested = parsed.get("error")
            for candidate in (
                parsed.get("message"),
                parsed.get("Message"),
                nested.get("message") if isinstance(nested, dict) else nested,
                parsed.get("detail"),
            ):
                if isinstance(candidate, str) and candidate.strip():
                    text = candidate
                    break
    text = " ".join(text.split())
    if len(text) > _MAX_PROVIDER_DETAIL_CHARS:
        text = text[: _MAX_PROVIDER_DETAIL_CHARS - 1].rstrip() + "…"
    return text


def find_access_denial(error: BaseException) -> tuple[str, str] | None:
    """``(error_code, provider detail)`` when the error, or one it was raised
    from, is an HTTP 401/403 or a provider access denial, else None.

    litellm maps unmapped provider errors to ``APIConnectionError``. A Bedrock
    403 raised while streaming (e.g. no AWS Marketplace subscription for the
    model) arrives that way, so the error type alone cannot tell it apart from
    a network failure."""
    chain = _exception_chain(error)
    for link in chain:
        status = _http_status_code(link)
        if status in _ACCESS_DENIED_STATUS_CODES:
            code = "AUTH_ERROR" if status == 401 else "PERMISSION_DENIED"
            return code, provider_error_detail(link)
    for link in chain:
        if not _is_provider_response(link):
            continue
        detail = provider_error_detail(link)
        if any(marker in detail.lower() for marker in _ACCESS_DENIED_MARKERS):
            return "PERMISSION_DENIED", detail
    return None


def _permission_denied_msg(detail: str) -> str:
    if detail:
        return f"Permission denied: {detail}"
    return "Permission denied: Ensure you have access to this model."


def _access_denial_error(code: str, detail: str) -> tuple[str, str, bool]:
    """(error_message, error_code, is_retryable) for a find_access_denial hit."""
    if code == "AUTH_ERROR":
        error_msg = (
            "Authentication failed: Please check your API key and credentials."
            + (f" Provider error: {detail}" if detail else "")
        )
    else:
        error_msg = _permission_denied_msg(detail)
    return error_msg, code, False


def litellm_exception_to_error_msg(  # noqa: C901 - Provider errors have distinct failure policies.
    e: Exception,
    llm: "LLM | None",
    fallback_to_error_msg: bool = False,
    custom_error_msg_mappings: (
        dict[str, str] | None
    ) = LITELLM_CUSTOM_ERROR_MESSAGE_MAPPINGS,
) -> tuple[str, str, bool]:
    """Convert a LiteLLM exception to a user-friendly error message with classification.

    Returns:
        tuple: (error_message, error_code, is_retryable)
            - error_message: User-friendly error description
            - error_code: Categorized error code for frontend display
            - is_retryable: Whether the user should try again

    A reloaded chat has only the saved message text, so the web app infers the
    error heading from these message prefixes (``inferSavedErrorCode`` in
    web/src/sections/chat/chainEndError.ts). Keep the two in sync.
    """
    from litellm.exceptions import (
        APIConnectionError,
        APIError,
        AuthenticationError,
        BadRequestError,
        BudgetExceededError,
        ContentPolicyViolationError,
        ContextWindowExceededError,
        NotFoundError,
        PermissionDeniedError,
        RateLimitError,
        ServiceUnavailableError,
        Timeout,
        UnprocessableEntityError,
    )

    unwrap_path = _unwrap_path(e)
    core_exception = unwrap_path[-1]
    error_msg = str(core_exception)
    error_code = "UNKNOWN_ERROR"
    is_retryable = True

    # This is raised by us in cases where we already have computed the stuff we
    # normally pull out of litellm errors. Just send it through.
    if isinstance(core_exception, ClassifiedLLMError):
        return (
            core_exception.client_error_msg,
            core_exception.error_code,
            core_exception.is_retryable,
        )

    if custom_error_msg_mappings:
        for error_msg_pattern, custom_error_msg in custom_error_msg_mappings.items():
            if error_msg_pattern in error_msg:
                return custom_error_msg, "CUSTOM_ERROR", True

    # litellm's catch-all APIConnectionError can carry a provider 401/403 as
    # its __context__, or as its __cause__, which the unwrap steps past to the
    # bare provider error. So check each APIConnectionError on the way down.
    for link in unwrap_path:
        if isinstance(link, APIConnectionError):
            denial = find_access_denial(link)
            if denial is not None:
                return _access_denial_error(*denial)

    # Both subclass BadRequestError, so they must precede the BadRequestError
    # branch or they'd be misclassified as BAD_REQUEST.
    if isinstance(core_exception, (ContextWindowExceededError, LLMContextLimitError)):
        error_msg = (
            "Context window exceeded: Your input is too long for the model to process."
        )
        if llm is not None:
            try:
                max_context = get_max_input_tokens(
                    model_name=llm.config.model_name,
                    model_provider=llm.config.model_provider,
                )
                error_msg += f" Your invoked model ({llm.config.model_name}) has a maximum context size of {max_context}."
            except Exception:
                logger.warning(
                    "Unable to get maximum input token for LiteLLM exception handling"
                )
        error_code = "CONTEXT_TOO_LONG"
        is_retryable = False
    elif isinstance(core_exception, ContentPolicyViolationError):
        error_msg = "Content policy violation: Your request violates the content policy. Please revise your input."
        error_code = "CONTENT_POLICY"
        is_retryable = False
    elif isinstance(core_exception, BadRequestError):
        error_msg = f"Bad request: {str(core_exception)}"
        error_code = "BAD_REQUEST"
        is_retryable = True
    elif isinstance(core_exception, AuthenticationError):
        error_msg = "Authentication failed: Please check your API key and credentials."
        error_code = "AUTH_ERROR"
        is_retryable = False
    elif isinstance(core_exception, PermissionDeniedError):
        error_msg = _permission_denied_msg(provider_error_detail(core_exception))
        error_code = "PERMISSION_DENIED"
        is_retryable = False
    elif isinstance(core_exception, NotFoundError):
        error_msg = f"Resource not found: {str(core_exception)}"
        error_code = "NOT_FOUND"
        is_retryable = False
    elif isinstance(core_exception, UnprocessableEntityError):
        error_msg = "Unprocessable entity: The server couldn't process your request due to semantic errors."
        error_code = "UNPROCESSABLE_ENTITY"
        is_retryable = True
    elif isinstance(core_exception, (RateLimitError, LLMRateLimitError)):
        provider_name = (
            llm.config.model_provider
            if llm is not None and llm.config.model_provider
            else "The LLM provider"
        )
        upstream_detail: str | None = None
        message_attr = getattr(core_exception, "message", None)  # ods: ignore[getattr]
        if message_attr:
            upstream_detail = str(message_attr)
        elif hasattr(core_exception, "api_error"):
            api_error = core_exception.api_error
            if isinstance(api_error, dict):
                detail_value = (
                    api_error.get("message")
                    or api_error.get("detail")
                    or api_error.get("error")
                )
                if detail_value:
                    upstream_detail = str(detail_value)
        if not upstream_detail:
            upstream_detail = str(core_exception)
        upstream_detail = str(upstream_detail).strip()
        if ":" in upstream_detail and upstream_detail.lower().startswith(
            "ratelimiterror"
        ):
            upstream_detail = upstream_detail.split(":", 1)[1].strip()
        upstream_detail_lower = upstream_detail.lower()
        if (
            "insufficient_quota" in upstream_detail_lower
            or "exceeded your current quota" in upstream_detail_lower
        ):
            error_msg = (
                f"{provider_name} quota exceeded: {upstream_detail}"
                if upstream_detail
                else f"{provider_name} quota exceeded: Verify billing and quota for this API key."
            )
            error_code = "BUDGET_EXCEEDED"
            is_retryable = False
        else:
            error_msg = (
                f"{provider_name} rate limit: {upstream_detail}"
                if upstream_detail
                else f"{provider_name} rate limit exceeded: Please slow down your requests and try again later."
            )
            error_code = "RATE_LIMIT"
            is_retryable = True
    elif isinstance(core_exception, ServiceUnavailableError):
        provider_name = (
            llm.config.model_provider
            if llm is not None and llm.config.model_provider
            else "The LLM provider"
        )
        # Check if this is specifically the Bedrock "Too many connections" error
        if "Too many connections" in error_msg or "BedrockException" in error_msg:
            error_msg = (
                f"{provider_name} rejected the request with 503 Service Unavailable — "
                "the model is temporarily over capacity on the provider's side (this can "
                "happen even with light usage). Please try again in a minute. "
                f"Provider error: {str(core_exception)}"
            )
        else:
            # Generic 503 Service Unavailable
            error_msg = (
                f"{provider_name} service error (HTTP 503): {str(core_exception)}"
            )
        error_code = "SERVICE_UNAVAILABLE"
        is_retryable = True
    elif isinstance(core_exception, APIConnectionError):
        error_msg = "API connection error: Failed to connect to the API. Please check your internet connection."
        error_code = "CONNECTION_ERROR"
        is_retryable = True
    elif isinstance(core_exception, BudgetExceededError):
        error_msg = (
            "Budget exceeded: You've exceeded your allocated budget for API usage."
        )
        error_code = "BUDGET_EXCEEDED"
        is_retryable = False
    elif isinstance(core_exception, LLMTimeoutError):
        # Raised by Onyx itself (total deadline, stalled stream). Its text is
        # not a provider message, so it is not echoed: the message is saved
        # with the response and shown to the user.
        error_msg = (
            "Request timed out: the model did not finish within the configured "
            "timeout. Please try again."
        )
        error_code = "CONNECTION_ERROR"
        is_retryable = True
    elif isinstance(core_exception, Timeout):
        error_msg = (
            "Request timed out: the provider did not respond (or stopped sending "
            "data) within the configured timeout. Please try again. "
            f"Provider error: {str(core_exception)}"
        )
        error_code = "CONNECTION_ERROR"
        is_retryable = True
    elif str(
        getattr(core_exception, "status_code", "")  # ods: ignore[getattr]
    ) == "413" or (
        "413" in error_msg and "request entity too large" in error_msg.lower()
    ):
        # Upstream proxy/gateway (e.g. nginx) rejected the request body as too large.
        error_msg = (
            "Request too large: The LLM endpoint rejected the request because it "
            "exceeded the maximum allowed size (HTTP 413). This commonly happens "
            "when sending images to a model behind a proxy/gateway. Increase the "
            "maximum request body size on the gateway in front of your LLM "
            "endpoint (e.g. nginx `client_max_body_size`)."
        )
        error_code = "REQUEST_TOO_LARGE"
        is_retryable = False
    elif isinstance(core_exception, APIError):
        error_msg = (
            "The model provider could not complete this request. Please try again."
        )
        error_code = "API_ERROR"
        is_retryable = True
    elif not fallback_to_error_msg:
        error_msg = "An unexpected error occurred while processing your request. Please try again later."
        error_code = "UNKNOWN_ERROR"
        is_retryable = True

    return error_msg, error_code, is_retryable


def litellm_exception_to_safe_error(
    e: Exception,
    llm: "LLM | None" = None,
    *,
    fallback_to_error_msg: bool = False,
    custom_error_msg_mappings: (
        dict[str, str] | None
    ) = LITELLM_CUSTOM_ERROR_MESSAGE_MAPPINGS,
    secrets: Iterable[str | None] = (),
) -> LLMErrorInfo:
    """Classify a LiteLLM exception and redact secrets from its message."""
    message, error_code, is_retryable = litellm_exception_to_error_msg(
        e,
        llm,
        fallback_to_error_msg=fallback_to_error_msg,
        custom_error_msg_mappings=custom_error_msg_mappings,
    )
    secret_values = tuple(secrets)
    safe_message = scrub_sensitive_values(message, secret_values)
    classified = _unwrap_nested_exception(e)
    tool_choice = None
    finish_reason = None
    if isinstance(classified, ClassifiedLLMError):
        tool_choice = classified.tool_choice
        if classified.finish_reason is not None:
            finish_reason = scrub_sensitive_values(
                classified.finish_reason, secret_values
            )
    if llm is not None:
        safe_message = llm.redact_error(safe_message)
        if finish_reason is not None:
            finish_reason = llm.redact_error(finish_reason)
    return LLMErrorInfo(
        message=safe_message,
        error_code=error_code,
        is_retryable=is_retryable,
        tool_choice=tool_choice,
        finish_reason=finish_reason,
    )
