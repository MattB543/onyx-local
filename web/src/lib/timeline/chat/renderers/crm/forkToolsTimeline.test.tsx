/**
 * Fork: the CRM tools and Calendar Search in the shared chat/Craft timeline
 * (upstream #17538, `@/lib/timeline`).
 *
 * These tests render a whole response with `AgentMessage`, the chat's entry
 * point: packets -> packet processor -> response sections -> `AgentTimeline`
 * -> `RunCard` -> `ChatStep` -> `findRenderer` -> `CrmToolRenderer` ->
 * `RunStep`. A test of the renderer alone would pass with the step missing
 * from the card, with the wrong header, or with a failed call shown as done.
 */
import { act, render, screen, within } from "@tests/setup/test-utils";
import AgentMessage from "@/app/app/message/messageComponents/AgentMessage";
import type { FullChatState } from "@/app/app/message/messageComponents/types";
import { upsertMessages } from "@/app/app/services/messageTree";
import {
  PacketType,
  StopReason,
  type Packet,
} from "@/app/app/services/streamingModels";
import { useChatSessionStore } from "@/app/app/stores/useChatSessionStore";
import type { Message } from "@/app/app/types";
import type { MinimalAgent } from "@/lib/agents/types";
import type { JsonObject } from "@/lib/json";
import { chatPacketsToEvents } from "@/lib/timeline/chat/events";

jest.mock("@/providers/VoiceModeProvider", () => ({
  useVoiceMode: () => ({
    resetTTS: jest.fn(),
    streamTTS: jest.fn(),
    stopTTS: jest.fn(),
    revealedCharCount: 0,
    autoPlayback: false,
    isAudioSyncActive: false,
    activeMessageNodeId: null,
    isAwaitingAutoPlaybackStart: false,
  }),
}));

const SESSION_ID = "session-1";
const USER_NODE_ID = 1;
const ANSWER_NODE_ID = 2;

const agent: MinimalAgent = {
  id: 0,
  name: "Default Chat",
  description: "",
  tools: [],
  starter_messages: null,
  document_sets: [],
  is_public: true,
  is_listed: true,
  display_priority: null,
  is_featured: false,
  builtin_persona: true,
  owner: null,
  owner_group: null,
  user_permission: "VIEWER",
};

const chatState: FullChatState = { agent };

function message(
  nodeId: number,
  parentNodeId: number | null,
  type: Message["type"]
): Message {
  return {
    nodeId,
    parentNodeId,
    type,
    message: "",
    files: [],
    toolCall: null,
    packets: [],
  };
}

type PayloadTool =
  | "crm_search"
  | "crm_create"
  | "crm_update"
  | "crm_log_interaction"
  | "crm_list"
  | "crm_get"
  | "calendar_search";

/** A call's start packet, as the backend's renderer sends it. */
function toolStart(tool: PayloadTool, tab: number, turn = 0): Packet {
  // SAFETY: each tool's start type is `<tool>_tool_start`.
  return {
    placement: { turn_index: turn, tab_index: tab },
    obj: { type: `${tool}_tool_start` },
  } as Packet;
}

/** The rest of a finished call: its one result packet and its section end.
 * A failed call has the same shape, with `{ error }` as the payload. */
function toolResult(
  tool: PayloadTool,
  payload: JsonObject,
  tab: number,
  turn = 0
): Packet[] {
  const placement = { turn_index: turn, tab_index: tab };
  return [
    // SAFETY: each tool's result type is `<tool>_tool_delta`.
    { placement, obj: { type: `${tool}_tool_delta`, payload } } as Packet,
    { placement, obj: { type: PacketType.SECTION_END } },
  ];
}

function answer(text: string, turn: number): Packet[] {
  const placement = { turn_index: turn, tab_index: 0 };
  return [
    {
      placement,
      obj: {
        type: PacketType.MESSAGE_START,
        id: "answer",
        content: text,
        final_documents: null,
      },
    },
    {
      placement,
      obj: { type: PacketType.STOP, stop_reason: StopReason.FINISHED },
    },
  ];
}

/** A response as a reload restores it (`saved`) or as it streams. */
function renderResponse(packets: Packet[], saved: boolean) {
  return render(
    <AgentMessage
      rawPackets={packets}
      packetCount={packets.length}
      restoredPacketCount={saved ? packets.length : undefined}
      chatState={chatState}
      nodeId={ANSWER_NODE_ID}
      llmManager={null}
      hideFooter
      disableTTS
    />
  );
}

/** The run card's fold button, named by its step count. */
function runFold(): HTMLElement | null {
  return screen.queryByRole("button", { name: /^\d+ steps?$/ });
}

/** Opens the run card when it is folded. Its steps stay closed. */
async function openRun() {
  await act(async () => {});
  const fold = runFold();
  if (fold?.getAttribute("aria-expanded") === "false") {
    await act(async () => fold.click());
  }
}

/** The step line with this header: the header and, when open, the body. */
function step(header: string): HTMLElement {
  const line = screen
    .getByText(header)
    .closest<HTMLElement>("[data-opal-line-status]");
  if (line === null) throw new Error(`No step is titled ${header}`);
  return line;
}

async function openStep(header: string) {
  const toggle = within(step(header)).getByRole("button", { expanded: false });
  await act(async () => toggle.click());
}

beforeEach(() => {
  const messageTree = upsertMessages(
    new Map(),
    [
      message(USER_NODE_ID, null, "user"),
      message(ANSWER_NODE_ID, USER_NODE_ID, "assistant"),
    ],
    true
  );
  const store = useChatSessionStore.getState();
  store.createSession(SESSION_ID, { messageTree, chatState: "input" });
  store.setCurrentSession(SESSION_ID);
});

afterEach(() => {
  useChatSessionStore.setState({ currentSessionId: null, sessions: new Map() });
});

describe("a saved response with a CRM call", () => {
  const packets: Packet[] = [
    toolStart("crm_search", 0),
    ...toolResult(
      "crm_search",
      { status: "ok", total: 2, results: [{ name: "Ada Lovelace" }] },
      0
    ),
    ...answer("Two contacts match.", 1),
  ];

  it("is one folded step with the tool's header, and opens to its payload", async () => {
    const view = renderResponse(packets, true);
    try {
      await openRun();
      expect(runFold()).toHaveAccessibleName("1 step");

      // Collapsed: the header shows, the payload does not.
      const line = step("CRM Search");
      expect(line).toHaveAttribute("data-opal-line-status", "default");
      expect(screen.queryByText("Total")).not.toBeInTheDocument();

      await openStep("CRM Search");
      expect(within(step("CRM Search")).getByText("Total")).toBeInTheDocument();
      expect(within(step("CRM Search")).getByText("2")).toBeInTheDocument();
      expect(
        within(step("CRM Search")).getByText("Ada Lovelace")
      ).toBeInTheDocument();
      expect(screen.getByText("Two contacts match.")).toBeInTheDocument();
    } finally {
      view.unmount();
    }
  });
});

describe("a saved response with a Calendar Search call", () => {
  const packets: Packet[] = [
    toolStart("calendar_search", 0),
    ...toolResult(
      "calendar_search",
      { status: "ok", events: [{ title: "Board meeting" }] },
      0
    ),
    ...answer("One event.", 1),
  ];

  it("is one step titled Calendar Search that opens to its payload", async () => {
    const view = renderResponse(packets, true);
    try {
      await openRun();
      expect(screen.queryByText("Events")).not.toBeInTheDocument();

      await openStep("Calendar Search");
      const line = step("Calendar Search");
      expect(within(line).getByText("Events")).toBeInTheDocument();
      expect(within(line).getByText("Board meeting")).toBeInTheDocument();
    } finally {
      view.unmount();
    }
  });
});

describe("a failed call", () => {
  it.each([
    ["crm_get", "CRM Get", "No contact has that id."],
    [
      "calendar_search",
      "Calendar Search",
      "Please provide at least one filter.",
    ],
  ] as const)(
    "%s shows as a failed step, and its error is in the body",
    async (tool, header, error) => {
      const packets: Packet[] = [
        toolStart(tool, 0),
        ...toolResult(tool, { error }, 0),
        ...answer("I could not do that.", 1),
      ];
      const view = renderResponse(packets, true);
      try {
        await openRun();

        // Steps start closed, so the line itself has to say that the call
        // failed: the timeline's error line, not a finished step.
        expect(step(header)).toHaveAttribute("data-opal-line-status", "error");
        expect(screen.queryByText(error)).not.toBeInTheDocument();

        await openStep(header);
        expect(within(step(header)).getByText("Error")).toBeInTheDocument();
        expect(within(step(header)).getByText(error)).toBeInTheDocument();
      } finally {
        view.unmount();
      }
    }
  );
});

describe("parallel tool calls of one turn", () => {
  const packets: Packet[] = [
    toolStart("crm_list", 0),
    toolStart("calendar_search", 1),
    {
      placement: { turn_index: 0, tab_index: 2 },
      obj: { type: PacketType.SEARCH_TOOL_START, is_internet_search: true },
    },
    ...toolResult("calendar_search", { error: "Calendar is not connected." }, 1),
    ...toolResult("crm_list", { status: "ok", total: 7 }, 0),
    {
      placement: { turn_index: 0, tab_index: 2 },
      obj: { type: PacketType.SECTION_END },
    },
    ...answer("Done.", 1),
  ];

  it("are separate steps in call order, each with its own state", async () => {
    const view = renderResponse(packets, true);
    try {
      await openRun();
      expect(runFold()).toHaveAccessibleName("3 steps");
      expect(screen.queryByRole("tab")).not.toBeInTheDocument();

      const crm = step("CRM List");
      const calendar = step("Calendar Search");
      const web = step("Searched the web");
      expect(
        crm.compareDocumentPosition(calendar) & Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy();
      expect(
        calendar.compareDocumentPosition(web) & Node.DOCUMENT_POSITION_FOLLOWING
      ).toBeTruthy();

      // One call failed; its neighbours did not.
      expect(crm).toHaveAttribute("data-opal-line-status", "default");
      expect(calendar).toHaveAttribute("data-opal-line-status", "error");
      expect(web).toHaveAttribute("data-opal-line-status", "default");

      // Opening one step leaves the others closed.
      await openStep("CRM List");
      expect(within(step("CRM List")).getByText("7")).toBeInTheDocument();
      expect(
        screen.queryByText("Calendar is not connected.")
      ).not.toBeInTheDocument();
    } finally {
      view.unmount();
    }
  });
});

describe("a call that streams", () => {
  it("names the work in the run header, then becomes a finished step", async () => {
    const running: Packet[] = [toolStart("crm_create", 0)];
    const view = renderResponse(running, false);
    try {
      await act(async () => {});
      // The run works, so its card is open and its header names the call.
      expect(screen.getByText("Creating CRM record")).toBeInTheDocument();
      expect(step("CRM Create")).toBeInTheDocument();

      const finished: Packet[] = [
        ...running,
        ...toolResult(
          "crm_create",
          { status: "created", name: "Grace Hopper" },
          0
        ),
        ...answer("Created Grace Hopper.", 1),
      ];
      view.rerender(
        <AgentMessage
          rawPackets={finished}
          packetCount={finished.length}
          chatState={chatState}
          nodeId={ANSWER_NODE_ID}
          llmManager={null}
          hideFooter
          disableTTS
        />
      );
      await openRun();
      expect(
        screen.queryByText("Creating CRM record")
      ).not.toBeInTheDocument();
      expect(step("CRM Create")).toHaveAttribute(
        "data-opal-line-status",
        "default"
      );
      await openStep("CRM Create");
      expect(
        within(step("CRM Create")).getByText("Grace Hopper")
      ).toBeInTheDocument();
    } finally {
      view.unmount();
    }
  });
});

describe("every fork tool", () => {
  it.each([
    ["crm_search", "CRM Search"],
    ["crm_create", "CRM Create"],
    ["crm_update", "CRM Update"],
    ["crm_log_interaction", "CRM Log Interaction"],
    ["crm_list", "CRM List"],
    ["crm_get", "CRM Get"],
    ["calendar_search", "Calendar Search"],
  ] as const)("%s is a step titled %s", async (tool, header) => {
    const packets: Packet[] = [
      toolStart(tool, 0),
      ...toolResult(tool, { status: "ok" }, 0),
      ...answer("Done.", 1),
    ];
    const view = renderResponse(packets, true);
    try {
      await openRun();
      await openStep(header);
      expect(within(step(header)).getByText("Status")).toBeInTheDocument();
    } finally {
      view.unmount();
    }
  });
});

describe("the chat adapter for timeline events", () => {
  // Upstream's reducer path (`chatPacketsToEvents`) is not what the chat
  // renders from yet. The fork tools are in it so that they keep their steps
  // when it is.
  it("opens one tool call per fork call and closes it by its result", () => {
    const events = chatPacketsToEvents([
      toolStart("crm_update", 0),
      toolStart("calendar_search", 1),
      ...toolResult("crm_update", { status: "updated" }, 0),
      ...toolResult("calendar_search", { error: "No calendar." }, 1),
    ]);

    const updates = events.flatMap((event) =>
      event.type === "update" ? [event.update] : []
    );
    expect(updates).toEqual([
      expect.objectContaining({
        sessionUpdate: "tool_call",
        toolCallId: "tc:0-0",
        kind: "edit",
        _meta: { onyx: { toolType: "crm" } },
      }),
      expect.objectContaining({
        sessionUpdate: "tool_call",
        toolCallId: "tc:0-1",
        kind: "search",
        _meta: { onyx: { toolType: "calendar_search" } },
      }),
      expect.objectContaining({
        sessionUpdate: "tool_call_update",
        toolCallId: "tc:0-0",
        status: "completed",
      }),
      expect.objectContaining({
        sessionUpdate: "tool_call_update",
        toolCallId: "tc:0-1",
        status: "failed",
      }),
    ]);
  });
});
