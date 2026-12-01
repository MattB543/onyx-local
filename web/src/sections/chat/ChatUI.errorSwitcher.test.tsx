/**
 * The error a failed "Retry with" leaves in the chat pages back to the turn's
 * earlier answers.
 */
import React from "react";
import { fireEvent, render, screen, within } from "@tests/setup/test-utils";
import ChatUI from "@/sections/chat/ChatUI";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { Message } from "@/app/app/types";
import type { MinimalAgent } from "@/lib/agents/types";
import type { LlmManager } from "@/lib/hooks";

// The chat's messages render elsewhere; this covers only the chain-end error.
jest.mock("@/app/app/message/HumanMessage", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/app/app/message/messageComponents/AgentMessage", () => ({
  __esModule: true,
  default: ({ nodeId }: { nodeId: number }) => (
    <div data-testid="agent-message">{nodeId}</div>
  ),
}));
jest.mock("@/app/app/message/MultiModelResponseView", () => ({
  __esModule: true,
  default: () => null,
}));
const SESSION_ID = "session-1";

function message(overrides: Partial<Message> & { nodeId: number }): Message {
  return {
    messageId: overrides.nodeId,
    message: "",
    type: "assistant",
    files: [],
    toolCall: null,
    parentNodeId: null,
    packets: [],
    ...overrides,
  };
}

// "Name one color." answered "Blue" (255), then a failed retry (256). With
// `followUp`, the chat went on after the failed retry (257, answered by 258).
function loadFailedRetry(childrenNodeIds: number[], followUp = false) {
  const followUpMessages: [number, Message][] = followUp
    ? [
        [
          257,
          message({
            nodeId: 257,
            type: "user",
            parentNodeId: 256,
            childrenNodeIds: [258],
            latestChildNodeId: 258,
          }),
        ],
        [258, message({ nodeId: 258, parentNodeId: 257, message: "Red" })],
      ]
    : [];
  const tree = new Map<number, Message>([
    [
      253,
      message({
        nodeId: 253,
        type: "system",
        childrenNodeIds: [254],
        latestChildNodeId: 254,
      }),
    ],
    [
      254,
      message({
        nodeId: 254,
        type: "user",
        parentNodeId: 253,
        childrenNodeIds,
        latestChildNodeId: 256,
      }),
    ],
    [255, message({ nodeId: 255, parentNodeId: 254, message: "Blue" })],
    [
      256,
      message({
        nodeId: 256,
        type: "error",
        parentNodeId: 254,
        message: "API connection error",
        ...(followUp ? { childrenNodeIds: [257], latestChildNodeId: 257 } : {}),
      }),
    ],
    ...followUpMessages,
  ]);
  const store = useChatSessionStore.getState();
  store.updateSessionMessageTree(SESSION_ID, tree);
  if (!followUp) {
    store.setUncaughtError(SESSION_ID, { error: "API connection error" });
  }
}

function renderChat(onMessageSelection: (nodeId: number) => void) {
  return render(
    <ChatUI
      activeAgent={{ id: 0 } as MinimalAgent}
      llmManager={{ llmProviders: [], currentLlm: {} } as unknown as LlmManager}
      setPresentingDocument={jest.fn()}
      onMessageSelection={onMessageSelection}
      stopGenerating={jest.fn()}
      onSubmit={jest.fn()}
      deepResearchEnabled={false}
      currentMessageFiles={[]}
      onResubmit={jest.fn()}
    />
  );
}

beforeEach(() => {
  useChatSessionStore.setState({ currentSessionId: null, sessions: new Map() });
  useChatSessionStore.getState().setCurrentSession(SESSION_ID);
});

describe("fork rows in the turn layout", () => {
  // Upstream #18205 groups each turn (a user message and its replies) in one
  // `[data-chat-turn]` element and gives the latest turn the viewport's
  // height; the scroll container anchors on those groups.
  it("keeps the error pager inside the failed reply's turn", () => {
    loadFailedRetry([255, 256], true);
    renderChat(jest.fn());

    const switcher = screen.getByTestId("ChatUI/error-switcher");
    const turn = switcher.closest("[data-chat-turn]");
    expect(turn).not.toBeNull();
    // The failed reply's turn, not the latest one that followed it.
    const turns = Array.from(document.querySelectorAll("[data-chat-turn]"));
    expect(turns).toHaveLength(2);
    expect(turns[0]).toBe(turn);
    // Inside the error's own row, so the turn's last child is still a row.
    expect(switcher.closest("#message-256")).not.toBeNull();
  });

  it("puts the branch-origin row before the first turn, outside every turn", () => {
    loadFailedRetry([255, 256], true);
    useChatSessionStore.getState().updateSessionData(SESSION_ID, {
      forkedFrom: { chatSessionId: "origin-1", description: "Colors" },
    });
    renderChat(jest.fn());

    const origin = screen.getByTestId("ChatUI/branch-origin");
    expect(origin.closest("[data-chat-turn]")).toBeNull();
    const firstTurn = document.querySelector("[data-chat-turn]");
    expect(firstTurn).not.toBeNull();
    expect(
      origin.compareDocumentPosition(firstTurn!) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(screen.getByTestId("ChatUI/branch-origin-link")).toHaveAttribute(
      "href",
      expect.stringContaining("origin-1")
    );
  });

  it("hides the branch-origin row until the oldest messages are loaded", () => {
    loadFailedRetry([255, 256], true);
    useChatSessionStore.getState().updateSessionData(SESSION_ID, {
      forkedFrom: { chatSessionId: "origin-1", description: "Colors" },
      hasOlderMessages: true,
    });
    renderChat(jest.fn());

    expect(screen.queryByTestId("ChatUI/branch-origin")).toBeNull();
  });

  it("shows the branch-origin row in a branch that has no messages yet", () => {
    useChatSessionStore.getState().updateSessionData(SESSION_ID, {
      forkedFrom: { chatSessionId: "origin-1", description: null },
    });
    renderChat(jest.fn());

    expect(screen.getByTestId("ChatUI/branch-origin")).toBeInTheDocument();
    expect(document.querySelector("[data-chat-turn]")).toBeNull();
  });
});

describe("chain-end error switcher", () => {
  it("pages from a failed retry back to the earlier answer", () => {
    loadFailedRetry([255, 256]);
    const onMessageSelection = jest.fn((nodeId: number) => {
      const store = useChatSessionStore.getState();
      const tree = new Map(store.sessions.get(SESSION_ID)!.messageTree);
      tree.set(254, { ...tree.get(254)!, latestChildNodeId: nodeId });
      store.updateSessionMessageTree(SESSION_ID, tree);
    });
    renderChat(onMessageSelection);

    const switcher = screen.getByTestId("ChatUI/error-switcher");
    expect(switcher).toHaveTextContent("2/2");
    const [previous] = within(switcher).getAllByRole("button");
    fireEvent.click(previous!);

    expect(onMessageSelection).toHaveBeenCalledWith(255);
    // The earlier answer renders, not the retry's error.
    expect(
      useChatSessionStore.getState().sessions.get(SESSION_ID)?.uncaughtError
    ).toBeNull();
    expect(screen.getByTestId("agent-message")).toHaveTextContent("255");
    expect(screen.queryByTestId("ChatUI/error-switcher")).toBeNull();
  });

  it("keeps the pager once the chat continues after the failed retry", () => {
    loadFailedRetry([255, 256], true);
    const onMessageSelection = jest.fn();
    renderChat(onMessageSelection);

    const switcher = screen.getByTestId("ChatUI/error-switcher");
    expect(switcher).toHaveTextContent("2/2");
    const [previous] = within(switcher).getAllByRole("button");
    fireEvent.click(previous!);

    expect(onMessageSelection).toHaveBeenCalledWith(255);
  });

  it("has no switcher after a failed send", () => {
    loadFailedRetry([256]);
    renderChat(jest.fn());

    expect(screen.getByText("API connection error")).toBeInTheDocument();
    expect(screen.queryByTestId("ChatUI/error-switcher")).toBeNull();
  });
});
