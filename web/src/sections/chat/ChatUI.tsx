"use client";

import React, {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
} from "react";
import { Message } from "@/app/app/types";
import type { ComposedMessage } from "@/lib/chat/types";
import { OnyxDocument, MinimalOnyxDocument } from "@/lib/search/types";
import HumanMessage from "@/app/app/message/HumanMessage";
import MessageSwitcher from "@/app/app/message/MessageSwitcher";
import AgentResultsDivider from "@/app/app/message/AgentResultsDivider";
import { ErrorBanner } from "@/app/app/message/Resubmit";
import { MinimalAgent } from "@/lib/agents/types";
import { LlmDescriptor, LlmManager } from "@/lib/hooks";
import AgentMessage from "@/app/app/message/messageComponents/AgentMessage";
import MultiModelResponseView from "@/app/app/message/MultiModelResponseView";
import { MultiModelResponse } from "@/app/app/message/types";
import { getMultiModelResponses } from "@/app/app/message/multiModel";
import { getChainEndError } from "@/sections/chat/chainEndError";
import { SelectedModel } from "@/sections/model-selector/MultiModelSelector";
import { buildModelProviderLookup } from "@/lib/languageModels/options";
import DynamicBottomSpacer from "@/components/chat/DynamicBottomSpacer";
import {
  useCurrentChatState,
  useCurrentMessageHistory,
  useCurrentMessageTree,
  useCurrentSessionForkedFrom,
  useCurrentSessionIncognito,
  useChatSessionStore,
  useHasOlderMessages,
  useLoadingError,
  useUncaughtError,
} from "@/app/app/stores/useChatSessionStore";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import WindowedRow from "@/sections/chat/WindowedRow";
import OlderMessagesLoader from "@/sections/chat/OlderMessagesLoader";
import { useOptionalScrollContainer } from "@/sections/chat/ScrollContainerContext";
import ToolApprovalsRegion from "@/sections/chat/ToolApprovalsRegion";
import { cn } from "@opal/utils";
import { Text } from "@opal/components";
import { SvgBranch } from "@opal/icons";
import { NavLink } from "@opal/navigation";
import type { Route } from "next";
import { useTranslations } from "next-intl";

/** Width constraint for normal (non-multi-model) messages. */
// The chat column's width comes from the page (`--app-chat-column-width`, set
// by AppPage for its compact and full-width modes). A page that does not set
// it gets the compact reading width. The cap only applies at md and up — below
// that the window is too narrow for it to matter, so chat is always full width
// (and the top-bar toggle is hidden).
const MSG_W =
  "md:max-w-[var(--app-chat-column-width,var(--width-chat-message-max))]";

/**
 * Rows at the end of the chat mount on the first render. Rows above them
 * mount once they near the viewport.
 */
const INITIALLY_MOUNTED_ROWS = 6;

/** Rows at the end of the chat that never unmount: the latest turn. */
const PINNED_ROWS = 2;

/** Animates the full-width toggle; every surface it widens uses this. */
export const FULL_WIDTH_TRANSITION =
  "transition-[max-width] duration-300 ease-in-out motion-reduce:transition-none";

export interface ChatUIProps {
  activeAgent: MinimalAgent;
  llmManager: LlmManager;
  setPresentingDocument: (doc: MinimalOnyxDocument | null) => void;
  onMessageSelection: (nodeId: number) => void;
  stopGenerating: () => void;

  // Submit handlers
  onSubmit: (
    args: ComposedMessage & {
      messageIdToResend?: number;
      currentMessageFiles: any[];
      deepResearch: boolean;
      modelOverride?: LlmDescriptor;
      regenerationRequest?: {
        messageId: number;
        parentMessage: Message;
      };
      selectedModels?: SelectedModel[];
    }
  ) => Promise<void>;
  deepResearchEnabled: boolean;
  currentMessageFiles: any[];

  onResubmit: () => void;

  /** Opens a new chat branched from a message. Absent in read-only or
   * incognito contexts; hidden while a response is in flight. */
  onBranch?: (messageId: number) => void;

  /**
   * Node ID of the message to use as scroll anchor.
   * Used by DynamicBottomSpacer to position the push-up effect.
   */
  anchorNodeId?: number;

  /** Currently selected models for multi-model comparison. */
  selectedModels?: SelectedModel[];

  /**
   * When on, the chat is in full-width mode: messages use its padding layout.
   * Their width comes from the page's `--app-chat-column-width`, not from
   * this prop.
   */
  fullWidthChat?: boolean;
}

const ChatUI = React.memo(
  ({
    activeAgent,
    llmManager,
    setPresentingDocument,
    onMessageSelection,
    stopGenerating,
    onSubmit,
    deepResearchEnabled,
    currentMessageFiles,
    onResubmit,
    onBranch,
    anchorNodeId,
    selectedModels,
    fullWidthChat,
  }: ChatUIProps) => {
    const t = useTranslations("chat.messages");
    // Get messages and error state from store
    const messages = useCurrentMessageHistory();
    const messageTree = useCurrentMessageTree();
    const error = useUncaughtError();
    const loadError = useLoadingError();
    const chatState = useCurrentChatState();
    const forkedFrom = useCurrentSessionForkedFrom();
    const sessionIncognito = useCurrentSessionIncognito();
    // Branching copies persisted rows, so it waits for the current answer.
    const branchHandler =
      onBranch && chatState === "input" && !sessionIncognito
        ? onBranch
        : undefined;
    // Stable fallbacks to avoid changing prop identities on each render
    const emptyDocs = useMemo<OnyxDocument[]>(() => [], []);
    const emptyChildrenIds = useMemo<number[]>(() => [], []);
    const rowHeightCache = useRef(new Map<string, number>()).current;
    const hasOlderMessages = useHasOlderMessages();
    const scrollContainerRef = useOptionalScrollContainer()?.scrollContainerRef;

    // A page of older messages goes in above the first row. Keep the view
    // still: scroll by the distance the former first row moved. Native scroll
    // anchoring cannot be relied on: Safari has none, and Chrome skips it at
    // the very top, where a page most often arrives.
    const lastScrollTopRef = useRef(0);
    useEffect(() => {
      const root = scrollContainerRef?.current;
      if (!root) return;
      const onScroll = () => {
        lastScrollTopRef.current = root.scrollTop;
      };
      onScroll();
      root.addEventListener("scroll", onScroll, { passive: true });
      return () => root.removeEventListener("scroll", onScroll);
    }, [scrollContainerRef]);

    const firstRowRef = useRef<{ nodeId: number; top: number } | null>(null);
    const firstNodeId = messages[0]?.nodeId;
    useLayoutEffect(() => {
      const root = scrollContainerRef?.current;
      if (!root || firstNodeId === undefined) return;

      const previous = firstRowRef.current;
      if (previous && previous.nodeId !== firstNodeId) {
        const previousRow = document.getElementById(
          `message-${previous.nodeId}`
        );
        if (previousRow) {
          // A no-op where the browser's anchoring already moved it.
          const target =
            lastScrollTopRef.current + previousRow.offsetTop - previous.top;
          if (Math.abs(root.scrollTop - target) > 1) root.scrollTop = target;
        }
      }

      const firstRow = document.getElementById(`message-${firstNodeId}`);
      firstRowRef.current = firstRow
        ? { nodeId: firstNodeId, top: firstRow.offsetTop }
        : null;
    }, [scrollContainerRef, firstNodeId]);

    // Reading-width cap on messages, from the page's chat column width.
    const msgWidth = cn(MSG_W, FULL_WIDTH_TRANSITION);

    // Lookup: model identifier → provider slug (for icon resolution).
    const modelProviderLookup = useMemo(
      () => buildModelProviderLookup(llmManager.llmProviders),
      [llmManager.llmProviders]
    );

    // Use refs to keep callbacks stable while always using latest values
    const onSubmitRef = useRef(onSubmit);
    const deepResearchEnabledRef = useRef(deepResearchEnabled);
    const currentMessageFilesRef = useRef(currentMessageFiles);
    const selectedModelsRef = useRef(selectedModels);

    useEffect(() => {
      onSubmitRef.current = onSubmit;
      deepResearchEnabledRef.current = deepResearchEnabled;
      currentMessageFilesRef.current = currentMessageFiles;
      selectedModelsRef.current = selectedModels;
    }, [onSubmit, deepResearchEnabled, currentMessageFiles, selectedModels]);

    const createRegenerator = useCallback(
      (regenerationRequest: { messageId: number; parentMessage: Message }) => {
        return async function (modelOverride: LlmDescriptor) {
          return await onSubmitRef.current({
            message: regenerationRequest.parentMessage.message,
            mentions: regenerationRequest.parentMessage.mentions ?? [],
            currentMessageFiles: currentMessageFilesRef.current,
            deepResearch: deepResearchEnabledRef.current,
            modelOverride,
            messageIdToResend: regenerationRequest.parentMessage.messageId,
            regenerationRequest,
          });
        };
      },
      []
    );

    const handleEditWithMessageId = useCallback(
      (edited: ComposedMessage, msgId: number) => {
        const models = selectedModelsRef.current;
        onSubmitRef.current({
          ...edited,
          messageIdToResend: msgId,
          currentMessageFiles: [],
          deepResearch: deepResearchEnabledRef.current,
          selectedModels: models && models.length >= 2 ? models : undefined,
        });
      },
      []
    );

    // Group a user message's sibling assistant responses into multi-model
    // panels. Memoized on the tree + provider lookup so identity is stable
    // across renders. The grouping itself lives in the shared util so the
    // read-only shared view can reuse it.
    const getMultiModelResponsesForMessage = useCallback(
      (userMessage: Message): MultiModelResponse[] | null =>
        messageTree
          ? getMultiModelResponses(
              userMessage,
              messageTree,
              modelProviderLookup
            )
          : null,
      [messageTree, modelProviderLookup]
    );

    // The error message that ends the chain, when no multi-model panel
    // shows it.
    const chainEndError = getChainEndError(messages, messageTree);
    // A failed retry's error pages to the turn's earlier replies.
    const errorSiblings =
      (chainEndError?.parentNodeId != null
        ? messageTree?.get(chainEndError.parentNodeId)?.childrenNodeIds
        : undefined) ?? emptyChildrenIds;

    // The last send's error belongs to the branch it ended. Switching
    // branches clears it, or the chosen reply would render as that error.
    const setUncaughtError = useChatSessionStore(
      (state) => state.setUncaughtError
    );
    const selectMessage = useCallback(
      (nodeId: number) => {
        const sessionId = useChatSessionStore.getState().currentSessionId;
        if (sessionId) setUncaughtError(sessionId, null);
        onMessageSelection(nodeId);
      },
      [onMessageSelection, setUncaughtError]
    );

    return (
      <>
        {/* No max-width on container — individual messages control their own width.
            Multi-model responses use full width while normal messages stay centered. */}
        <div
          className={cn(
            "flex flex-col w-full h-full pt-4 pb-8 gap-12",
            !fullWidthChat && "md:pe-1"
          )}
        >
          {hasOlderMessages && <OlderMessagesLoader className={msgWidth} />}

          {/* Fork: the branch-origin row heads the chat, so it shows only
              once the oldest messages are loaded. */}
          {forkedFrom && !hasOlderMessages && (
            <div
              data-testid="ChatUI/branch-origin"
              className={cn(
                "flex flex-row items-center gap-2 w-full self-center px-1",
                msgWidth
              )}
            >
              <SvgBranch className="size-3 text-text-03 shrink-0" />
              <Text font="secondary-body" color="text-03">
                {t("branch.origin.label", {
                  title: forkedFrom.description || t("branch.origin.untitled"),
                })}
              </Text>
              <NavLink
                // SAFETY: `/app` is a page of the app; the query string is
                // not part of the Route type.
                href={
                  `/app?${SEARCH_PARAM_NAMES.CHAT_ID}=${forkedFrom.chatSessionId}` as Route
                }
                // AppPage renders the query itself, as for any chat switch.
                shallow
                className="underline"
                data-testid="ChatUI/branch-origin-link"
              >
                <Text font="secondary-body" color="text-03">
                  {t("branch.origin.link")}
                </Text>
              </NavLink>
            </div>
          )}
          {messages.map((message, i) => {
            const messageReactComponentKey = `message-${message.nodeId}`;
            const rowsFromEnd = messages.length - i;
            const pinned =
              rowsFromEnd <= PINNED_ROWS ||
              message.is_generating ||
              message.nodeId === anchorNodeId;
            const initiallyMounted = rowsFromEnd <= INITIALLY_MOUNTED_ROWS;
            const parentMessage = message.parentNodeId
              ? messageTree?.get(message.parentNodeId)
              : null;
            if (message.type === "user") {
              const nextMessage =
                messages.length > i + 1 ? messages[i + 1] : null;
              const multiModelResponses =
                getMultiModelResponsesForMessage(message);

              return (
                <WindowedRow
                  id={messageReactComponentKey}
                  key={messageReactComponentKey}
                  className="flex flex-col gap-12 w-full"
                  pinned={pinned}
                  initiallyMounted={initiallyMounted}
                  heightCache={rowHeightCache}
                >
                  <div className={cn("w-full self-center", msgWidth)}>
                    <HumanMessage
                      disableSwitchingForStreaming={
                        (nextMessage && nextMessage.is_generating) || false
                      }
                      stopGenerating={stopGenerating}
                      content={message.message}
                      files={message.files}
                      mentions={message.mentions}
                      messageId={message.messageId}
                      nodeId={message.nodeId}
                      onEdit={handleEditWithMessageId}
                      onBranch={branchHandler}
                      otherMessagesCanSwitchTo={
                        parentMessage?.childrenNodeIds ?? emptyChildrenIds
                      }
                      onMessageSelection={selectMessage}
                    />
                  </div>

                  {/* Multi-model responses use full width */}
                  {multiModelResponses && (
                    <MultiModelResponseView
                      responses={multiModelResponses}
                      chatState={{
                        agent: activeAgent,
                        docs: emptyDocs,
                        citations: undefined,
                        setPresentingDocument,
                        overriddenModel: llmManager.currentLlm?.modelName,
                      }}
                      llmManager={llmManager}
                      onRegenerate={createRegenerator}
                      onBranch={branchHandler}
                      parentMessage={message}
                      otherMessagesCanSwitchTo={
                        parentMessage?.childrenNodeIds ?? emptyChildrenIds
                      }
                      onMessageSelection={selectMessage}
                      selectionDisabled={chatState !== "input"}
                    />
                  )}
                </WindowedRow>
              );
            } else if (message.type === "agent_results") {
              return (
                <WindowedRow
                  id={messageReactComponentKey}
                  key={messageReactComponentKey}
                  className={cn("w-full self-center", msgWidth)}
                  pinned={pinned}
                  initiallyMounted={initiallyMounted}
                  heightCache={rowHeightCache}
                >
                  <AgentResultsDivider />
                </WindowedRow>
              );
            } else if (
              message.type === "assistant" ||
              message.type === "error"
            ) {
              const previousMessage = i !== 0 ? messages[i - 1] : null;

              // Skip assistant messages already rendered in MultiModelResponseView
              if (
                previousMessage?.type === "user" &&
                getMultiModelResponsesForMessage(previousMessage)
              ) {
                return null;
              }

              const chatStateData = {
                agent: activeAgent,
                docs: message.documents ?? emptyDocs,
                citations: message.citations,
                setPresentingDocument,
                overriddenModel: llmManager.currentLlm?.modelName,
                researchType: message.researchType,
              };

              return (
                <WindowedRow
                  id={messageReactComponentKey}
                  key={messageReactComponentKey}
                  className={cn("w-full self-center", msgWidth)}
                  pinned={pinned}
                  initiallyMounted={initiallyMounted}
                  heightCache={rowHeightCache}
                >
                  {(message.type !== "error" || message.packets.length > 0) && (
                    <AgentMessage
                      fullWidthChat={fullWidthChat}
                      rawPackets={message.packets}
                      packetCount={message.packetCount}
                      restoredPacketCount={message.restoredPacketCount}
                      chatState={chatStateData}
                      nodeId={message.nodeId}
                      messageId={message.messageId}
                      currentFeedback={message.currentFeedback}
                      llmManager={llmManager}
                      otherMessagesCanSwitchTo={
                        parentMessage?.childrenNodeIds ?? emptyChildrenIds
                      }
                      onMessageSelection={selectMessage}
                      onRegenerate={createRegenerator}
                      onBranch={branchHandler}
                      parentMessage={previousMessage}
                      processingDurationSeconds={
                        message.processingDurationSeconds
                      }
                      hideFooter={message.type === "error"}
                      disableTTS={message.type === "error"}
                    />
                  )}
                  {message.type === "error" && (
                    <ErrorBanner
                      resubmit={
                        chatState === "input" &&
                        previousMessage?.type === "user" &&
                        i === messages.length - 1
                          ? onResubmit
                          : undefined
                      }
                      error={message.errorMessage ?? ""}
                      errorCode={message.errorCode ?? undefined}
                      isRetryable={message.isRetryable ?? true}
                      details={message.errorDetails ?? undefined}
                      stackTrace={message.stackTrace}
                    />
                  )}
                  {/* An error message has no toolbar, so a failed retry's
                      error gets its own pager back to the turn's earlier
                      replies. */}
                  {chainEndError?.nodeId === message.nodeId &&
                    errorSiblings.length > 1 && (
                      <div
                        className="flex pt-1"
                        data-testid="ChatUI/error-switcher"
                      >
                        <MessageSwitcher
                          disableForStreaming={chatState !== "input"}
                          currentPage={
                            errorSiblings.indexOf(chainEndError.nodeId) + 1
                          }
                          totalPages={errorSiblings.length}
                          handlePrevious={() => {
                            const i = errorSiblings.indexOf(
                              chainEndError.nodeId
                            );
                            const prev = errorSiblings[i - 1];
                            if (prev !== undefined) selectMessage(prev);
                          }}
                          handleNext={() => {
                            const i = errorSiblings.indexOf(
                              chainEndError.nodeId
                            );
                            const next = errorSiblings[i + 1];
                            if (next !== undefined) selectMessage(next);
                          }}
                        />
                      </div>
                    )}
                </WindowedRow>
              );
            }
            return null;
          })}

          {/* Approval cards that wait for a decision follow the last message. */}
          <ToolApprovalsRegion
            modelProviderLookup={modelProviderLookup}
            className={cn(
              "w-full self-center",
              msgWidth,
              !fullWidthChat && "px-3"
            )}
          />

          {error && (
            <div className={cn("p-4 w-full self-center", msgWidth)}>
              {/* A session error has no saved question to resend. */}
              <ErrorBanner {...error} />
            </div>
          )}
          {!error && loadError && (
            <div className={cn("p-4 w-full self-center", msgWidth)}>
              <ErrorBanner
                resubmit={chatState === "input" ? onResubmit : undefined}
                error={loadError}
              />
            </div>
          )}
        </div>
        {/* Dynamic spacer for "fresh chat" effect - pushes content up when new message is sent */}
        <DynamicBottomSpacer anchorNodeId={anchorNodeId} />
      </>
    );
  }
);
ChatUI.displayName = "ChatUI";

export default ChatUI;
