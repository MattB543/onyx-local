"""Claude thinking blocks keep their place through Onyx's message model, and a
turn whose thinking cannot keep its place is replayed without it."""

import json
from typing import Any
from unittest.mock import patch

import pytest
from litellm.exceptions import BadRequestError
from litellm.litellm_core_utils.prompt_templates.factory import (
    _bedrock_converse_messages_pt,
)
from litellm.llms.bedrock.chat.invoke_handler import AWSEventStreamDecoder

from onyx.llm.constants import LlmProviderNames
from onyx.llm.interfaces import LLMConfig
from onyx.llm.model_request import AssistantMessage as ProviderAssistantMessage
from onyx.llm.model_request import (
    ChatCompletionMessage,
    ReasoningItem,
    serialize_request,
)
from onyx.llm.model_request import UserMessage as ProviderUserMessage
from onyx.llm.model_response import (
    MessageAccumulator,
    from_litellm_model_response_stream,
)
from onyx.llm.models import (
    AssistantMessage,
    GenerationRequest,
    Message,
    ReasoningEffort,
    ReasoningItemBlock,
    ThinkingBlock,
    ThinkingContent,
    ToolCall,
    ToolDefinition,
    ToolResultMessage,
    UserMessage,
)
from onyx.llm.multi_llm import LitellmLLM, _prompt_to_dicts

_MODEL = "us.anthropic.claude-opus-5-5"
_TOOL = ToolDefinition(name="research", description="Research", parameters={})
_CONFIG = LLMConfig(
    model_provider=LlmProviderNames.BEDROCK,
    model_name=_MODEL,
    temperature=0,
    max_input_tokens=100000,
)


def _thinking_events(index: int, signature: str) -> list[dict[str, Any]]:
    """One thinking block as Bedrock streams it when Claude hides the text."""
    return [
        {
            "contentBlockIndex": index,
            "delta": {"reasoningContent": {"signature": signature}},
        },
        {"contentBlockIndex": index},
    ]


def _tool_events(index: int, call_id: str) -> list[dict[str, Any]]:
    return [
        {
            "contentBlockIndex": index,
            "start": {"toolUse": {"toolUseId": call_id, "name": "research"}},
        },
        {
            "contentBlockIndex": index,
            "delta": {"toolUse": {"input": json.dumps({"task": call_id})}},
        },
        {"contentBlockIndex": index},
    ]


def _stream(events: list[dict[str, Any]]) -> AssistantMessage:
    """Run Bedrock Converse stream events through LiteLLM's parser and the
    accumulator, as `LitellmLLM.stream` does."""
    decoder = AWSEventStreamDecoder(model=_MODEL)
    accumulator = MessageAccumulator([_TOOL])
    for event in events:
        accumulator.add(
            from_litellm_model_response_stream(decoder.converse_chunk_parser(event))
        )
    accumulator.end()
    return accumulator.message


def _layout(message: AssistantMessage) -> list[str | list[str | None]]:
    """Tool-call ids and, for each thinking part, the signatures of its blocks."""
    return [
        [
            block.signature
            for block in part.blocks or []
            if isinstance(block, ThinkingBlock)
        ]
        if isinstance(part, ThinkingContent)
        else part.id
        for part in message.content
        if isinstance(part, (ThinkingContent, ToolCall))
    ]


def _bedrock_layouts(history: list[Message]) -> list[list[str]]:
    """Each assistant message of the Bedrock request, as its thinking
    signatures and tool-call ids in the order Bedrock receives them."""
    wire, _ = serialize_request(
        GenerationRequest(messages=history, tools=[_TOOL]), _CONFIG
    )
    request = _bedrock_converse_messages_pt(
        _prompt_to_dicts(wire),
        model=_MODEL,
        llm_provider="bedrock_converse",
    )
    return [
        [
            block["reasoningContent"]["reasoningText"]["signature"]
            if "reasoningContent" in block
            else block["toolUse"]["toolUseId"]
            for block in message["content"]
            if "reasoningContent" in block or "toolUse" in block
        ]
        for message in request
        if message["role"] == "assistant"
    ]


def _turn(*parts: str) -> list[Message]:
    """An assistant message and its tool results. A part that starts with
    `sig` is a signed thinking block; any other part is a tool-call id."""
    content: list[ThinkingContent | ToolCall] = [
        ThinkingContent(text="", blocks=[ThinkingBlock(signature=part)])
        if part.startswith("sig")
        else ToolCall(id=part, name="research", arguments={"task": part})
        for part in parts
    ]
    return [
        AssistantMessage(content=list(content)),
        *(
            ToolResultMessage(content="done", tool_call_id=part.id, tool_name=part.name)
            for part in content
            if isinstance(part, ToolCall)
        ),
    ]


@pytest.mark.parametrize(
    ("events", "layout"),
    [
        pytest.param(
            _thinking_events(0, "sig-a")
            + _tool_events(1, "call-1")
            + _thinking_events(2, "sig-b")
            + _tool_events(3, "call-2"),
            [["sig-a"], "call-1", ["sig-b"], "call-2"],
            id="thinking-between-tool-calls",
        ),
        pytest.param(
            _thinking_events(0, "sig-a")
            + _thinking_events(1, "sig-b")
            + _tool_events(2, "call-1")
            + _tool_events(3, "call-2"),
            [["sig-a", "sig-b"], "call-1", "call-2"],
            id="thinking-before-tool-calls",
        ),
    ],
)
def test_streamed_thinking_keeps_its_place(
    events: list[dict[str, Any]], layout: list[str | list[str | None]]
) -> None:
    """Claude can think again between two tool calls. With the thinking text
    hidden, each block streams as a signature only."""
    assert _layout(_stream(events)) == layout


def test_thinking_that_cannot_keep_its_place_is_not_replayed() -> None:
    """LiteLLM sends a message's thinking before its tool calls. A message that
    thought between tool calls goes without its thinking, and so does every
    earlier message; later messages keep theirs."""
    history: list[Message] = [
        UserMessage(content="go"),
        *_turn("sig-a", "call-1"),
        *_turn("sig-b", "call-2", "sig-c", "call-3"),
        *_turn("sig-d", "call-4"),
    ]

    assert _bedrock_layouts(history) == [
        ["call-1"],
        ["call-2", "call-3"],
        ["sig-d", "call-4"],
    ]


def test_thinking_before_tool_calls_is_replayed() -> None:
    history: list[Message] = [
        UserMessage(content="go"),
        *_turn("sig-a", "call-1"),
        *_turn("sig-b", "sig-c", "call-2", "call-3"),
    ]

    assert _bedrock_layouts(history) == [
        ["sig-a", "call-1"],
        ["sig-b", "sig-c", "call-2", "call-3"],
    ]


def test_reasoning_items_stay_when_thinking_is_left_out() -> None:
    """Only Claude thinking is bound to its place in the message."""
    item = ReasoningItemBlock(id="rs_1", encrypted_content="encrypted-state")
    message = AssistantMessage(
        content=[
            ToolCall(id="call-1", name="research", arguments={}),
            ThinkingContent(text="", blocks=[ThinkingBlock(signature="sig-a"), item]),
        ]
    )

    wire, _ = serialize_request(GenerationRequest(messages=[message]), _CONFIG)

    (assistant,) = wire
    assert isinstance(assistant, ProviderAssistantMessage)
    assert assistant.thinking_blocks is None
    assert assistant.reasoning_items == [
        ReasoningItem(id="rs_1", summary=[], encrypted_content="encrypted-state")
    ]


_PROMPT: list[ChatCompletionMessage] = [
    ProviderUserMessage(content="hi"),
    ProviderAssistantMessage(
        content="answer",
        thinking_blocks=[ThinkingBlock(signature="sig-a")],
    ),
    ProviderUserMessage(content="more"),
]


@pytest.mark.parametrize(
    "rejection",
    [
        pytest.param(
            "messages.3.content.1: `thinking` or `redacted_thinking` blocks in the "
            "latest assistant message cannot be modified. These blocks must remain "
            "as they were in the original response.",
            id="moved-block",
        ),
        pytest.param(
            "messages.5.content.0: Invalid `signature` in `thinking` block. The "
            "block is bound to a different conversation.",
            id="other-conversation",
        ),
    ],
)
def test_rejected_thinking_is_retried_without_it(rejection: str) -> None:
    """A stored message can hold thinking that Claude no longer accepts. The
    turn costs one retry and keeps its reasoning setting."""
    llm = LitellmLLM(
        api_key="test-key",
        model_provider=LlmProviderNames.BEDROCK,
        model_name=_MODEL,
        max_input_tokens=100000,
    )
    calls: list[dict[str, Any]] = []

    def completion(**kwargs: Any) -> None:
        calls.append(kwargs)
        if len(calls) == 1:
            raise BadRequestError(message=rejection, model="m", llm_provider="bedrock")

    with patch("onyx.llm.litellm_singleton.litellm.completion", side_effect=completion):
        llm._completion(
            prompt=_PROMPT,
            tools=None,
            tool_choice=None,
            stream=False,
            parallel_tool_calls=False,
            reasoning_effort=ReasoningEffort.HIGH,
            env_injection_enabled=False,
        )

    first, second = calls
    assert first["messages"][1]["thinking_blocks"][0]["signature"] == "sig-a"
    assert all("thinking_blocks" not in message for message in second["messages"])
    assert second["messages"][1]["content"] == "answer"
    assert first["thinking"] == {"type": "adaptive"}
    assert second["thinking"] == first["thinking"]
