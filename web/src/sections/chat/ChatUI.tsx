"use client";

import React, { useCallback, useEffect, useMemo, useRef } from "react";
import { Message } from "@/app/app/interfaces";
import { OnyxDocument, MinimalOnyxDocument } from "@/lib/search/types";
import HumanMessage from "@/app/app/message/HumanMessage";
import MessageSwitcher from "@/app/app/message/MessageSwitcher";
import { ErrorBanner } from "@/app/app/message/Resubmit";
import { MinimalAgent } from "@/lib/agents/types";
import { LlmDescriptor, LlmManager } from "@/lib/hooks";
import AgentMessage from "@/app/app/message/messageComponents/AgentMessage";
import MultiModelResponseView from "@/app/app/message/MultiModelResponseView";
import { MultiModelResponse } from "@/app/app/message/interfaces";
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
  useLoadingError,
  useUncaughtError,
} from "@/app/app/stores/useChatSessionStore";
import { SEARCH_PARAM_NAMES } from "@/app/app/services/searchParams";
import { cn } from "@opal/utils";
import { Text } from "@opal/components";
import { SvgBranch } from "@opal/icons";
import Link from "next/link";
import { useTranslations } from "next-intl";

/** Width constraint for normal (non-multi-model) messages. */
// Reading-width cap only applies at md and up — below that the window is too
// narrow for it to matter, so chat is always full width (and the top-bar
// toggle is hidden).
const MSG_MAX_W = "md:max-w-chat-message";
// Full width keeps a max-width (100%), so the switch animates instead of jumping.
const MSG_FULL_W = "md:max-w-full";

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
  onSubmit: (args: {
    message: string;
    messageIdToResend?: number;
    currentMessageFiles: any[];
    deepResearch: boolean;
    modelOverride?: LlmDescriptor;
    regenerationRequest?: {
      messageId: number;
      parentMessage: Message;
      forceSearch?: boolean;
    };
    forceSearch?: boolean;
    selectedModels?: SelectedModel[];
  }) => Promise<void>;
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

  /** When on, messages drop the reading-width cap and fill the window. */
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

    // Reading-width cap on messages; full-width mode widens it to 100%.
    const msgWidth = cn(
      fullWidthChat ? MSG_FULL_W : MSG_MAX_W,
      FULL_WIDTH_TRANSITION
    );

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
      (regenerationRequest: {
        messageId: number;
        parentMessage: Message;
        forceSearch?: boolean;
      }) => {
        return async function (modelOverride: LlmDescriptor) {
          return await onSubmitRef.current({
            message: regenerationRequest.parentMessage.message,
            currentMessageFiles: currentMessageFilesRef.current,
            deepResearch: deepResearchEnabledRef.current,
            modelOverride,
            messageIdToResend: regenerationRequest.parentMessage.messageId,
            regenerationRequest,
            forceSearch: regenerationRequest.forceSearch,
          });
        };
      },
      []
    );

    const handleEditWithMessageId = useCallback(
      (editedContent: string, msgId: number) => {
        const models = selectedModelsRef.current;
        onSubmitRef.current({
          message: editedContent,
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

    const lastMessage = messages[messages.length - 1];
    // After a reload the error text is on the message, not in the store.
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
          {forkedFrom && (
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
              <Link
                href={`/app?${SEARCH_PARAM_NAMES.CHAT_ID}=${forkedFrom.chatSessionId}`}
                className="underline"
                data-testid="ChatUI/branch-origin-link"
              >
                <Text font="secondary-body" color="text-03">
                  {t("branch.origin.link")}
                </Text>
              </Link>
            </div>
          )}
          {messages.map((message, i) => {
            const messageReactComponentKey = `message-${message.nodeId}`;
            const parentMessage = message.parentNodeId
              ? messageTree?.get(message.parentNodeId)
              : null;
            if (message.type === "user") {
              const nextMessage =
                messages.length > i + 1 ? messages[i + 1] : null;
              const multiModelResponses =
                getMultiModelResponsesForMessage(message);

              return (
                <div
                  id={messageReactComponentKey}
                  key={messageReactComponentKey}
                  className="flex flex-col gap-12 w-full"
                >
                  <div className={cn("w-full self-center", msgWidth)}>
                    <HumanMessage
                      disableSwitchingForStreaming={
                        (nextMessage && nextMessage.is_generating) || false
                      }
                      stopGenerating={stopGenerating}
                      content={message.message}
                      files={message.files}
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
                </div>
              );
            } else if (message.type === "assistant") {
              if ((error || loadError) && i === messages.length - 1) {
                return (
                  <div
                    key={`error-${message.nodeId}`}
                    className={cn("p-4 w-full self-center", msgWidth)}
                  >
                    <ErrorBanner
                      resubmit={onResubmit}
                      error={error || loadError || ""}
                      errorCode={message.errorCode || undefined}
                      isRetryable={message.isRetryable ?? true}
                      details={message.errorDetails || undefined}
                      stackTrace={message.stackTrace || undefined}
                    />
                  </div>
                );
              }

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
                <div
                  id={`message-${message.nodeId}`}
                  key={messageReactComponentKey}
                  className={cn("w-full self-center", msgWidth)}
                >
                  <AgentMessage
                    fullWidthChat={fullWidthChat}
                    rawPackets={message.packets}
                    packetCount={message.packetCount}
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
                  />
                </div>
              );
            }
            return null;
          })}

          {/* Error banner when last message is user message or error type.
              Skip for multi-model per-panel errors — those are shown in
              their own panel, not as a global banner. */}
          {(((error !== null || loadError !== null) &&
            lastMessage?.type === "user") ||
            chainEndError) && (
            <div className={cn("p-4 w-full self-center", msgWidth)}>
              <ErrorBanner
                resubmit={onResubmit}
                error={chainEndError?.message || error || loadError || ""}
                errorCode={lastMessage?.errorCode || undefined}
                isRetryable={lastMessage?.isRetryable ?? true}
                details={lastMessage?.errorDetails || undefined}
                stackTrace={lastMessage?.stackTrace || undefined}
              />
              {chainEndError && errorSiblings.length > 1 && (
                <div className="flex pt-1" data-testid="ChatUI/error-switcher">
                  <MessageSwitcher
                    disableForStreaming={chatState !== "input"}
                    currentPage={
                      errorSiblings.indexOf(chainEndError.nodeId) + 1
                    }
                    totalPages={errorSiblings.length}
                    handlePrevious={() => {
                      const i = errorSiblings.indexOf(chainEndError.nodeId);
                      const prev = errorSiblings[i - 1];
                      if (prev !== undefined) selectMessage(prev);
                    }}
                    handleNext={() => {
                      const i = errorSiblings.indexOf(chainEndError.nodeId);
                      const next = errorSiblings[i + 1];
                      if (next !== undefined) selectMessage(next);
                    }}
                  />
                </div>
              )}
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
