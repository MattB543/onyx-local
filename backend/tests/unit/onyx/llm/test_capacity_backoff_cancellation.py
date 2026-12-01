"""Fork: the provider-capacity backoff must not outlive a Stop.

The fork waits out 503s and throttling before the first chunk with an
exponential backoff (up to LLM_SERVICE_UNAVAILABLE_BACKOFF_MAX_S per step).
Upstream's cooperative cancellation checks the signal between provider calls,
so a plain sleep would keep a stopped chat busy for the rest of the step.
"""

import threading
import time
from unittest.mock import MagicMock, patch

import pytest
from litellm.exceptions import ServiceUnavailableError as LiteLLMServiceUnavailableError

from onyx.llm.cancellation import (
    AgentCancelled,
    CancellationSignal,
    cancellation_scope,
)
from onyx.llm.model_request import UserMessage
from onyx.llm.multi_llm import LitellmLLM, _sleep_unless_cancelled


def test_backoff_without_a_signal_is_a_plain_sleep() -> None:
    with patch("onyx.llm.multi_llm.time.sleep") as mock_sleep:
        _sleep_unless_cancelled(2.0)

    mock_sleep.assert_called_once_with(2.0)


def test_backoff_runs_its_full_length_when_nothing_cancels() -> None:
    signal = CancellationSignal()
    started = time.monotonic()

    with cancellation_scope(signal):
        _sleep_unless_cancelled(0.2)

    assert time.monotonic() - started >= 0.15


def test_backoff_wakes_as_soon_as_the_generation_is_cancelled() -> None:
    signal = CancellationSignal()
    timer = threading.Timer(0.05, signal.cancel)
    started = time.monotonic()

    with cancellation_scope(signal):
        timer.start()
        try:
            with pytest.raises(AgentCancelled):
                _sleep_unless_cancelled(30.0)
        finally:
            timer.cancel()

    assert time.monotonic() - started < 10.0


def test_backoff_raises_at_once_when_already_cancelled() -> None:
    signal = CancellationSignal()
    signal.cancel()
    started = time.monotonic()

    with cancellation_scope(signal), pytest.raises(AgentCancelled):
        _sleep_unless_cancelled(30.0)

    assert time.monotonic() - started < 10.0


def test_stream_stops_retrying_capacity_errors_once_cancelled() -> None:
    """A Stop during the backoff ends the stream instead of calling the
    provider again."""
    fake_llm = MagicMock()
    fake_llm.config.model_name = "claude-test"
    fake_llm.config.model_provider = "bedrock"
    signal = CancellationSignal()

    def completion_side_effect(**_kwargs: object) -> list[object]:
        # The user presses Stop while the provider is refusing the request.
        signal.cancel()
        raise LiteLLMServiceUnavailableError(
            message="Too many connections, please wait before trying again.",
            llm_provider="bedrock",
            model="claude-test",
        )

    fake_llm._completion = MagicMock(side_effect=completion_side_effect)

    with (
        patch("onyx.llm.multi_llm.LLM_SERVICE_UNAVAILABLE_MAX_RETRIES", 5),
        patch("onyx.llm.multi_llm.LLM_SERVICE_UNAVAILABLE_BACKOFF_BASE_S", 30.0),
        patch("onyx.llm.multi_llm.LLM_SERVICE_UNAVAILABLE_BACKOFF_MAX_S", 30.0),
        patch("onyx.llm.multi_llm.is_true_openai_model", return_value=False),
        patch("onyx.llm.multi_llm.logger"),
        cancellation_scope(signal),
        pytest.raises(AgentCancelled),
    ):
        list(LitellmLLM.stream_raw(fake_llm, prompt=[UserMessage(content="hello")]))

    assert fake_llm._completion.call_count == 1
