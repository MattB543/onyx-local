/**
 * Controller-level tests for how a fresh send ends: a transport failure after
 * some models finished, a user stop whose STOP is lost, and a failed send
 * followed by Resubmit.
 *
 * When a stream fails, the chat waits for the server and shows what it saved
 * (upstream's settle step). The server keeps running a turn whose stream was
 * lost, so its record is the answer. A stream that closes early without an
 * error is upstream's to reattach (see settleChatSession.test.ts).
 */
import React, { PropsWithChildren } from "react";
import { act, renderHook, waitFor } from "@testing-library/react";
import { NextIntlClientProvider } from "next-intl";
import type { ReadonlyURLSearchParams } from "next/navigation";
import englishMessages from "@/i18n/messages/en.json";
import useChatController from "@/hooks/useChatController";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import { BackendMessage, ChatFileType, Message } from "@/app/app/types";
import type { PacketType, SendMessageParams } from "@/app/app/services/lib";
import { SYSTEM_NODE_ID } from "@/app/app/services/messageTree";
import { getMultiModelChildren } from "@/lib/timeline/chat/message/multiModel";
import { UserFileStatus, type ProjectFile } from "@/lib/projects/types";
import { resendFiles } from "@/lib/projects/utils";
import type { LlmManager } from "@/lib/hooks";
import type { ToolConfigurationHandle } from "@/lib/tools/hooks";
import type { SelectedModel } from "@/sections/model-selector/MultiModelSelector";

type SendMessageImpl = (
  params: SendMessageParams
) => AsyncGenerator<PacketType, void, unknown>;

const mockSendMessage = jest.fn<
  AsyncGenerator<PacketType, void, unknown>,
  [SendMessageParams]
>();

jest.mock("@/app/app/services/lib", () => ({
  ...jest.requireActual("@/app/app/services/lib"),
  sendMessage: (params: SendMessageParams) => mockSendMessage(params),
  createChatSession: jest.fn(),
  updateLlmOverrideForChatSession: jest.fn(),
  nameChatSession: jest.fn().mockResolvedValue({ ok: true }),
  getAvailableContextTokens: jest.fn().mockResolvedValue(null),
}));

jest.mock("next/navigation", () => ({
  usePathname: () => "/app",
  useRouter: () => ({ push: jest.fn(), replace: jest.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

jest.mock("@/hooks/useChatSessions", () => ({
  __esModule: true,
  default: () => ({
    refreshChatSessions: jest.fn(),
    addPendingChatSession: jest.fn(),
  }),
}));

jest.mock("@/lib/agents/hooks", () => ({
  ...jest.requireActual("@/lib/agents/hooks"),
  usePinnedAgents: () => ({ pinnedAgents: [], togglePinnedAgent: jest.fn() }),
}));

const mockRefreshRecentFiles = jest.fn().mockResolvedValue(undefined);
jest.mock("@/lib/projects/providers", () => ({
  ...jest.requireActual("@/lib/projects/providers"),
  useProjectsContext: () => ({
    fetchProjects: jest.fn().mockResolvedValue([]),
    refreshRecentFiles: mockRefreshRecentFiles,
    beginChatUpload: jest.fn(),
    beginUpload: jest.fn(),
    setCurrentMessageFiles: jest.fn(),
  }),
}));

jest.mock("@/lib/projects/hooks", () => ({
  ...jest.requireActual("@/lib/projects/hooks"),
  useActiveProject: () => null,
}));

jest.mock("@/providers/IncognitoProvider", () => ({
  ...jest.requireActual("@/providers/IncognitoProvider"),
  useIncognito: () => ({
    incognitoEnabledRef: { current: false },
    incognitoSessionId: null,
  }),
}));

jest.mock("@/lib/connectors/hooks", () => ({
  ...jest.requireActual("@/lib/connectors/hooks"),
  useAvailableSources: () => ({ availableSources: [], settled: true }),
}));

// What the server has saved when the chat settles after an abnormal end.
let savedMessages: BackendMessage[] = [];

jest.mock("@/lib/chat/sessionReadiness", () => ({
  CHAT_STATUS_POLL_MS: 0,
  readChatSessionStatus: jest.fn(async () => ({
    is_processing: false,
    current_stream: null,
    has_startable_input: false,
    approvals_version: "0",
    has_active_subagents: false,
    latest_response_id: null,
  })),
  waitForChatResponseEnd: jest.fn(async () => null),
  fetchSettledChatSession: jest.fn(async () => ({
    messages: savedMessages,
    packets: savedMessages.map(() => []),
    is_processing: false,
    current_stream: null,
    incognito: false,
  })),
}));

const SESSION_ID = "session-1";

function saved(
  id: number,
  type: string,
  parent: number | null,
  latest: number | null,
  extra: Partial<BackendMessage> = {}
): BackendMessage {
  // SAFETY: tests fill only the fields processRawChatHistory reads.
  return {
    message_id: id,
    message_type: type,
    parent_message: parent,
    latest_child_message: latest,
    message: `msg ${id}`,
    time_sent: "2026-09-24T14:00:00Z",
    files: [],
    error: null,
    ...extra,
  } as unknown as BackendMessage;
}

function chatState(): string | undefined {
  return useChatSessionStore.getState().sessions.get(SESSION_ID)?.chatState;
}

const llmManager = {
  currentLlm: {
    name: "default",
    provider: "anthropic",
    modelName: "opus",
    modelConfigurationId: null,
  },
  temperature: 0,
  hasTemperatureOverride: false,
  persistOverrides: jest.fn().mockResolvedValue(undefined),
  llmProviders: [],
  hasAnyProvider: false,
  updateImageFilesPresent: jest.fn(),
} as unknown as LlmManager;

const toolConfiguration = {
  filters: {
    selectedSources: null,
    documentSets: [],
    tags: [],
    timeRange: null,
  },
  preferredToolId: null,
  disabledToolIds: [],
  handOffTo: jest.fn(),
} as unknown as ToolConfigurationHandle;

const models: SelectedModel[] = [
  {
    name: "a",
    provider: "anthropic",
    modelName: "model-a",
    modelConfigurationId: 1,
    displayName: "Model A",
  },
  {
    name: "b",
    provider: "openai",
    modelName: "model-b",
    modelConfigurationId: 2,
    displayName: "Model B",
  },
];

function deferred(): { promise: Promise<void>; resolve: () => void } {
  let resolve = () => {};
  const promise = new Promise<void>((r) => {
    resolve = r;
  });
  return { promise, resolve };
}

function packet(modelIndex: number, obj: Record<string, unknown>): PacketType {
  // SAFETY: test packets carry only the fields the controller reads.
  return {
    placement: { turn_index: 0, model_index: modelIndex },
    obj,
  } as unknown as PacketType;
}

function sessionTree(): Map<number, Message> {
  return (
    useChatSessionStore.getState().sessions.get(SESSION_ID)?.messageTree ??
    new Map()
  );
}

function userNode(): Message | undefined {
  return Array.from(sessionTree().values()).find((m) => m.type === "user");
}

function replies(): Message[] {
  const user = userNode();
  return Array.from(sessionTree().values()).filter(
    (m) => user && m.parentNodeId === user.nodeId
  );
}

function reply(displayName: string): Message | undefined {
  return replies().find((m) => m.modelDisplayName === displayName);
}

function renderController() {
  const wrapper = ({ children }: PropsWithChildren) => (
    <NextIntlClientProvider locale="en" messages={englishMessages}>
      {children}
    </NextIntlClientProvider>
  );
  return renderHook(
    () =>
      useChatController({
        llmManager,
        toolConfiguration,
        activeAgent: undefined,
        availableAgents: [],
        existingChatSessionId: SESSION_ID,
        selectedDocuments: [],
        // SAFETY: the controller only calls get() and toString().
        searchParams:
          new URLSearchParams() as unknown as ReadonlyURLSearchParams,
        resetInputBar: jest.fn(),
        restoreInputBar: jest.fn(),
      }),
    { wrapper }
  );
}

// Model A answers and stops. Model B starts, then the transport fails once
// `failTransport` resolves.
function multiModelStreamThatFails(failTransport: Promise<void>) {
  const impl: SendMessageImpl = async function* () {
    yield {
      type: "multi_model_message_id_info",
      user_message_id: 10,
      responses: [
        { message_id: 11, model_name: "Model A" },
        { message_id: 12, model_name: "Model B" },
      ],
    };
    yield packet(0, { type: "message_start", content: "Answer A" });
    yield packet(0, { type: "stop" });
    yield packet(1, { type: "message_start", content: "Partial B" });
    await failTransport;
    throw new Error("network error");
  };
  mockSendMessage.mockImplementationOnce(impl);
}

beforeEach(() => {
  mockSendMessage.mockReset();
  mockRefreshRecentFiles.mockClear();
  savedMessages = [];
  global.fetch = jest.fn().mockResolvedValue({ ok: true });
  useChatSessionStore.setState({
    currentSessionId: null,
    sessions: new Map(),
  });
  useChatSessionStore.getState().setCurrentSession(SESSION_ID);
});

describe("useChatController stream end", () => {
  it("keeps the finished panel and shows the server's outcome for the other when the transport fails", async () => {
    // The server finished Model A and saved Model B's failure.
    savedMessages = [
      saved(9, "system", null, 10),
      saved(10, "user", 9, 12, { message: "question" }),
      saved(11, "assistant", 10, null, {
        message: "Answer A",
        model_display_name: "Model A",
        response_status: "complete",
      }),
      saved(12, "assistant", 10, null, {
        message: "",
        model_display_name: "Model B",
        response_status: "error",
        error: "provider failed",
      }),
    ];
    const failTransport = deferred();
    multiModelStreamThatFails(failTransport.promise);
    const { result } = renderController();

    let send: Promise<void> = Promise.resolve();
    act(() => {
      send = result.current.onSubmit({
        message: "question",
        mentions: [],
        currentMessageFiles: [],
        deepResearch: false,
        selectedModels: models,
      });
    });
    await waitFor(() =>
      expect(reply("Model B")?.packets.length ?? 0).toBeGreaterThan(0)
    );
    failTransport.resolve();
    await act(async () => {
      await send;
    });

    const a = reply("Model A");
    const b = reply("Model B");
    expect(a?.type).toBe("assistant");
    expect(a?.message).toBe("Answer A");
    expect(b?.type).toBe("error");
    expect(b?.errorMessage).toBe("provider failed");
    expect(chatState()).toBe("input");
  });

  it("gives the replies of a live multi-model send one time, so they stay one turn", async () => {
    // Upstream stamps every client-made message with its own `new Date()`
    // (#18639). The fork tells a multi-model turn from a retry by its
    // replies sharing one time, so two placeholders made in different
    // milliseconds must not split the turn into single answers.
    let tick = 0;
    const toISOString = jest
      .spyOn(Date.prototype, "toISOString")
      .mockImplementation(() => `2026-12-01T00:00:00.${String(tick++).padStart(3, "0")}Z`);
    const failTransport = deferred();
    multiModelStreamThatFails(failTransport.promise);
    const { result } = renderController();

    let send: Promise<void> = Promise.resolve();
    act(() => {
      send = result.current.onSubmit({
        message: "question",
        mentions: [],
        currentMessageFiles: [],
        deepResearch: false,
        selectedModels: models,
      });
    });
    await waitFor(() =>
      expect(reply("Model B")?.packets.length ?? 0).toBeGreaterThan(0)
    );
    toISOString.mockRestore();

    const user = userNode();
    expect(user).toBeDefined();
    expect(new Set(replies().map((m) => m.timeSent)).size).toBe(1);
    expect(
      getMultiModelChildren(user!, sessionTree())?.map(
        (m) => m.modelDisplayName
      )
    ).toEqual(["Model A", "Model B"]);

    failTransport.resolve();
    await act(async () => {
      await send;
    });
  });

  it("keeps a failed panel's own error when the server has no outcome for it", async () => {
    // Nothing was saved for this turn, so the local turn stays for a retry.
    const failTransport = deferred();
    multiModelStreamThatFails(failTransport.promise);
    const { result } = renderController();

    let send: Promise<void> = Promise.resolve();
    act(() => {
      send = result.current.onSubmit({
        message: "question",
        mentions: [],
        currentMessageFiles: [],
        deepResearch: false,
        selectedModels: models,
      });
    });
    await waitFor(() =>
      expect(reply("Model B")?.packets.length ?? 0).toBeGreaterThan(0)
    );
    failTransport.resolve();
    await act(async () => {
      await send;
    });

    const b = reply("Model B");
    expect(b?.type).toBe("error");
    expect(b?.errorMessage).toBe("network error");
    // The panel keeps what it received before the failure.
    expect(b?.packets.length ?? 0).toBeGreaterThan(0);
    expect(chatState()).toBe("input");
  });

  it("settles from the server after a user stop whose STOP is lost", async () => {
    savedMessages = [
      saved(9, "system", null, 10),
      saved(10, "user", 9, 12, { message: "question" }),
      saved(11, "assistant", 10, null, {
        message: "Answer A",
        model_display_name: "Model A",
        response_status: "complete",
      }),
      saved(12, "assistant", 10, null, {
        message: "Partial B ... \n\nGeneration was stopped by the user.",
        model_display_name: "Model B",
        response_status: "cancelled",
      }),
    ];
    const failTransport = deferred();
    multiModelStreamThatFails(failTransport.promise);
    const { result } = renderController();

    let send: Promise<void> = Promise.resolve();
    act(() => {
      send = result.current.onSubmit({
        message: "question",
        mentions: [],
        currentMessageFiles: [],
        deepResearch: false,
        selectedModels: models,
      });
    });
    await waitFor(() =>
      expect(reply("Model B")?.packets.length ?? 0).toBeGreaterThan(0)
    );
    // Stop waits for the reader to finish, so it is not awaited before the
    // stream ends.
    let stop: Promise<void> = Promise.resolve();
    act(() => {
      stop = result.current.stopGenerating();
    });
    failTransport.resolve();
    await act(async () => {
      await send;
      await stop;
    });

    // Stopped panels are answers, not errors, and the input is released.
    expect(reply("Model A")?.type).toBe("assistant");
    const b = reply("Model B");
    expect(b?.type).toBe("assistant");
    expect(b?.responseStatus).toBe("cancelled");
    expect(chatState()).toBe("input");
    expect(
      (global.fetch as jest.Mock).mock.calls.some(
        ([url]) => String(url) === `/api/chat/stop-chat-session/${SESSION_ID}`
      )
    ).toBe(true);
  });

  it("keeps the user id and files after a failed send, so Resubmit keeps them", async () => {
    const attachment: ProjectFile = {
      id: "user-file-1",
      name: "report.pdf",
      project_id: null,
      user_id: "user-1",
      file_id: "file-1",
      created_at: "2026-09-23T00:00:00Z",
      status: UserFileStatus.COMPLETED,
      file_type: "application/pdf",
      last_accessed_at: "2026-09-23T00:00:00Z",
      chat_file_type: ChatFileType.DOCUMENT,
      token_count: null,
      chunk_count: null,
      attachment_source: "recent",
    };
    const failing: SendMessageImpl = async function* () {
      yield {
        type: "message_id_info",
        user_message_id: 20,
        reserved_assistant_message_id: 21,
      };
      yield packet(0, { type: "message_start", content: "Partial" });
      throw new Error("network error");
    };
    mockSendMessage.mockImplementationOnce(failing);
    const { result } = renderController();

    await act(async () => {
      await result.current.onSubmit({
        message: "summarize this",
        mentions: [],
        currentMessageFiles: [attachment],
        deepResearch: false,
      });
    });

    const user = userNode();
    expect(user?.messageId).toBe(20);
    expect(user?.files.map((f) => f.id)).toEqual(["file-1"]);
    expect(replies().map((m) => m.type)).toEqual(["error"]);
    expect(chatState()).toBe("input");

    // Resubmit as AppPage does it: the composer is already empty, and the
    // sent message's own files go with it (upstream #18511).
    let resubmitParams: SendMessageParams | undefined;
    const finished: SendMessageImpl = async function* (params) {
      resubmitParams = params;
      yield packet(0, { type: "stop" });
    };
    mockSendMessage.mockImplementationOnce(finished);
    await act(async () => {
      await result.current.onSubmit({
        message: user?.message ?? "",
        mentions: [],
        currentMessageFiles: resendFiles(user ?? {}, []),
        deepResearch: false,
        messageIdToResend: user?.messageId,
      });
    });

    expect(resubmitParams?.fileDescriptors?.map((f) => f.id)).toEqual([
      "file-1",
    ]);
    // The original message was the first one, so it resends from the root.
    expect(resubmitParams?.parentMessageId).toBeNull();
    expect(sessionTree().get(SYSTEM_NODE_ID)).toBeDefined();
  });
});
