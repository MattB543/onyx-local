"""Provider request messages in the OpenAI Chat Completions shape."""

from __future__ import annotations

import copy
import json
from collections.abc import Sequence
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, JsonValue

from onyx.llm import models as app
from onyx.llm.constants import LlmProviderNames
from onyx.llm.model_capabilities import model_needs_formatting_reenabled
from onyx.llm.models import AnyThinkingBlock, ContentPart, ReasoningItemBlock
from onyx.tools.tool_name import sanitize_tool_name

if TYPE_CHECKING:
    from onyx.llm.interfaces import LLMConfig

# Specifically for OpenAI models, this prefix needs to be in place for the model to output markdown and correct styling
CODE_BLOCK_MARKDOWN = "Formatting re-enabled. "


# Tool call structures
class RequestFunctionCall(BaseModel):
    """Complete function call sent in conversation history."""

    name: str
    arguments: str


class ToolCall(BaseModel):
    type: Literal["function"] = "function"
    id: str
    function: RequestFunctionCall


# Message types


# Base class for all cacheable messages
class CacheableMessage(BaseModel):
    # Some providers support prompt caching controls at the message level (passed through via LiteLLM).
    cache_control: dict[str, JsonValue] | None = None
    # Where a provider that places its own markers (OpenAI's
    # prompt_cache_breakpoint) ends a cached prefix. Excluded from model_dump;
    # the LiteLLM wrapper carries it on the serialized message.
    cache_breakpoint: bool = Field(default=False, exclude=True)


class SystemMessage(CacheableMessage):
    role: Literal["system"] = "system"
    content: str


class UserMessage(CacheableMessage):
    role: Literal["user"] = "user"
    content: str | list[ContentPart]


class ReasoningSummaryText(BaseModel):
    type: Literal["summary_text"] = "summary_text"
    text: str


class ReasoningItem(BaseModel):
    """An OpenAI reasoning item as LiteLLM's responses bridge replays it."""

    type: Literal["reasoning"] = "reasoning"
    id: str
    summary: list[ReasoningSummaryText]
    encrypted_content: str


class AssistantMessage(CacheableMessage):
    role: Literal["assistant"] = "assistant"
    content: str | None = None
    tool_calls: list[ToolCall] | None = None
    # Anthropic signed thinking; replayed through `thinking_blocks`.
    thinking_blocks: list[AnyThinkingBlock] | None = None
    # OpenAI reasoning items; replayed through the responses bridge.
    reasoning_items: list[ReasoningItem] | None = None


class ToolMessage(CacheableMessage):
    role: Literal["tool"] = "tool"
    content: str
    tool_call_id: str


# Union type for all OpenAI Chat Completions messages
ChatCompletionMessage = SystemMessage | UserMessage | AssistantMessage | ToolMessage


def serialize_request(
    request: app.GenerationRequest, config: LLMConfig
) -> tuple[list[ChatCompletionMessage], int]:
    """Serialize provider messages and return the cacheable prefix length."""
    history = (
        [app.SystemMessage(content=request.system_prompt, cacheable=True)]
        if request.system_prompt
        else []
    ) + request.messages
    messages: list[ChatCompletionMessage] = []
    # The last message for which cacheable is true
    # AND is true for all previous messages
    # (counting from the start of the history)
    # represents the end of the cacheable prefix
    # used for prompt caching
    cacheable_prefix = 0
    ollama = config.model_provider == LlmProviderNames.OLLAMA_CHAT
    signed_thinking_start = _signed_thinking_start(history)
    for index, message in enumerate(history):
        if message.cacheable and cacheable_prefix == index:
            cacheable_prefix += 1
        if isinstance(message, app.AssistantMessage):
            content = [
                block.model_copy(update={"name": sanitize_tool_name(block.name)})
                if isinstance(block, app.ToolCall)
                else block
                for block in message.content
            ]
            message = message.model_copy(update={"content": content})
            if ollama and message.tool_calls:
                calls = [
                    f"[Tool Call] name={call.name} id={call.id} args={json.dumps(call.arguments)}"
                    for call in message.tool_calls
                ]
                messages.append(
                    AssistantMessage(
                        content="\n".join(
                            ([message.text] if message.text else []) + calls
                        )
                    )
                )
                continue
        if isinstance(message, app.ToolResultMessage) and not message.tool_call_id:
            raise ValueError("Provider tool messages require tool_call_id")
        if ollama and isinstance(message, app.ToolResultMessage):
            messages.append(
                UserMessage(
                    content=f"[Tool Result] id={message.tool_call_id}\n{message.text}"
                )
            )
        else:
            messages.append(
                format_provider_message(
                    message, signed_thinking=index >= signed_thinking_start
                )
            )
    if model_needs_formatting_reenabled(config.model_name, config.deployment_name):
        for index, message in enumerate(messages):
            if isinstance(message, SystemMessage):
                messages[index] = SystemMessage(
                    content=CODE_BLOCK_MARKDOWN + message.content
                )
                break
    return messages, cacheable_prefix


def merge_leading_system_messages(
    messages: list[ChatCompletionMessage], cacheable_prefix: int
) -> tuple[list[ChatCompletionMessage], int]:
    """Join the leading system messages into one and return the new cacheable
    prefix length. The prefix is empty when it ended inside the merged block."""
    contents: list[str] = []
    for message in messages:
        if not isinstance(message, SystemMessage):
            break
        contents.append(message.content)
    leading = len(contents)
    if leading < 2:
        return messages, cacheable_prefix
    prefix = cacheable_prefix - (leading - 1) if cacheable_prefix >= leading else 0
    return [SystemMessage(content="\n\n".join(contents)), *messages[leading:]], prefix


def _thinks_after_output(message: app.AssistantMessage) -> bool:
    """True when signed thinking follows text or a tool call in the message.

    Claude can think again between two tool calls. The request shape holds a
    message's thinking apart from its text and tool calls, and LiteLLM sends the
    thinking first, so the later block moves. Claude rejects a thinking block
    that moved."""
    output_seen = False
    for part in message.content:
        if isinstance(part, app.ThinkingContent):
            if output_seen and any(
                not isinstance(block, ReasoningItemBlock) for block in part.blocks or []
            ):
                return True
        elif not isinstance(part, app.TextContent) or part.text:
            output_seen = True
    return False


def _signed_thinking_start(history: Sequence[app.Message]) -> int:
    """Index of the first message that is sent with its signed thinking.

    Claude checks each thinking block against the block before it, so thinking
    can be left out from the oldest message on, but not from the middle. The
    messages up to the last one that cannot carry its thinking go without it."""
    return 1 + max(
        (
            index
            for index, message in enumerate(history)
            if isinstance(message, app.AssistantMessage)
            and _thinks_after_output(message)
        ),
        default=-1,
    )


def format_provider_message(
    message: app.Message, *, signed_thinking: bool = True
) -> ChatCompletionMessage:
    """Serialize message content, replaying thinking only when provider signatures exist.

    `signed_thinking` is false for a message that goes without its Claude
    thinking blocks; OpenAI reasoning items are not affected."""
    if isinstance(message, app.SystemMessage):
        return SystemMessage(content=message.content)
    if isinstance(message, app.UserMessage):
        return UserMessage(content=message.content)
    if isinstance(message, app.AssistantMessage):
        blocks = [
            block
            for block in message.thinking_blocks or []
            if signed_thinking or isinstance(block, ReasoningItemBlock)
        ]
        reasoning_items = [
            ReasoningItem(
                id=block.id,
                summary=[ReasoningSummaryText(text=text) for text in block.summary],
                encrypted_content=block.encrypted_content,
            )
            for block in blocks
            if isinstance(block, ReasoningItemBlock)
        ]
        thinking_blocks = [
            block for block in blocks if not isinstance(block, ReasoningItemBlock)
        ]
        return AssistantMessage(
            content=message.text or None,
            thinking_blocks=thinking_blocks or None,
            reasoning_items=reasoning_items or None,
            tool_calls=[
                ToolCall(
                    id=call.id,
                    function=RequestFunctionCall(
                        name=call.name, arguments=json.dumps(call.arguments)
                    ),
                )
                for call in message.tool_calls
            ]
            or None,
        )
    if isinstance(message, app.ToolResultMessage):
        if not message.tool_call_id:
            raise ValueError("Provider tool messages require tool_call_id")
        return ToolMessage(content=message.content, tool_call_id=message.tool_call_id)
    raise TypeError(f"Unsupported message type: {type(message).__name__}")


def serialize_tools(tools: Sequence[app.ToolDefinition]) -> list[dict[str, JsonValue]]:
    """Provider tool declarations that own their schemas: LiteLLM's Vertex AI
    route changes a schema in place."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": copy.deepcopy(tool.parameters),
                "strict": tool.strict,
            },
        }
        for tool in tools
    ]


def estimate_text_tokens(text: str) -> int:
    """Estimate text size for prompt cache telemetry."""
    return (len(text) + 3) // 4


def cache_split_stats(
    request: app.GenerationRequest, prefix_length: int
) -> dict[str, str]:
    """Describe the serialized prefix using already resolved image/token estimates."""
    stats = {
        "cacheable_prefix_msgs": str(prefix_length),
        # Counts prepared messages, including notices added during image selection.
        "history_msgs": str(len(request.messages) + bool(request.system_prompt)),
    }
    prefix_tokens = 0
    remaining = prefix_length
    if request.system_prompt and remaining:
        prefix_tokens += estimate_text_tokens(request.system_prompt)
        remaining -= 1
    for message in request.messages[:remaining]:
        if message.estimated_tokens is None and (
            isinstance(message, app.UserMessage)
            and not isinstance(message.content, str)
            and any(isinstance(part, app.ImageContentPart) for part in message.content)
            or isinstance(message, app.AssistantMessage)
            and any(not isinstance(part, app.TextContent) for part in message.content)
        ):
            # A text-only estimate would hide image, reasoning, or tool-call costs.
            return stats
        prefix_tokens += (
            message.estimated_tokens
            if message.estimated_tokens is not None
            else estimate_text_tokens(message.text)
        )
    stats["cacheable_prefix_tokens"] = str(prefix_tokens)
    return stats
