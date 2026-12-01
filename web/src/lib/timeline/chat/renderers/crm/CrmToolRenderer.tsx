"use client";

import { JSX } from "react";

import {
  MessageRenderer,
  RenderType,
} from "@/lib/timeline/chat/message/messageComponents/types";
import {
  CalendarToolPacket,
  CrmToolPacket,
  PacketType,
} from "@/app/app/services/streamingModels";
import {
  isJsonArray,
  isJsonObject,
  readString,
  type JsonObject,
  type JsonValue,
} from "@/lib/json";
import Text from "@/refresh-components/texts/Text";

import { Text as OpalText } from "@opal/components";
import { SvgCalendar, SvgUser } from "@opal/icons";

function getCrmToolLabel(packetType: PacketType): string {
  switch (packetType) {
    case PacketType.CRM_SEARCH_TOOL_START:
      return "CRM Search";
    case PacketType.CRM_CREATE_TOOL_START:
      return "CRM Create";
    case PacketType.CRM_UPDATE_TOOL_START:
      return "CRM Update";
    case PacketType.CRM_LOG_INTERACTION_TOOL_START:
      return "CRM Log Interaction";
    case PacketType.CRM_LIST_TOOL_START:
      return "CRM List";
    case PacketType.CRM_GET_TOOL_START:
      return "CRM Get";
    case PacketType.CALENDAR_SEARCH_TOOL_START:
      return "Calendar Search";
    default:
      return "CRM";
  }
}

function getDeltaType(startType: PacketType): PacketType | null {
  switch (startType) {
    case PacketType.CRM_SEARCH_TOOL_START:
      return PacketType.CRM_SEARCH_TOOL_DELTA;
    case PacketType.CRM_CREATE_TOOL_START:
      return PacketType.CRM_CREATE_TOOL_DELTA;
    case PacketType.CRM_UPDATE_TOOL_START:
      return PacketType.CRM_UPDATE_TOOL_DELTA;
    case PacketType.CRM_LOG_INTERACTION_TOOL_START:
      return PacketType.CRM_LOG_INTERACTION_TOOL_DELTA;
    case PacketType.CRM_LIST_TOOL_START:
      return PacketType.CRM_LIST_TOOL_DELTA;
    case PacketType.CRM_GET_TOOL_START:
      return PacketType.CRM_GET_TOOL_DELTA;
    case PacketType.CALENDAR_SEARCH_TOOL_START:
      return PacketType.CALENDAR_SEARCH_TOOL_DELTA;
    default:
      return null;
  }
}

function formatPayloadKey(key: string): string {
  return key
    .split("_")
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

/** An object's `title` or `name`, whichever is a string first. */
function objectLabel(value: JsonObject): string | null {
  const title = value["title"];
  if (typeof title === "string") {
    return title;
  }
  const name = value["name"];
  if (typeof name === "string") {
    return name;
  }
  return null;
}

function summarizePayloadValue(value: JsonValue): string {
  if (value === null) {
    return "None";
  }
  if (typeof value === "string") {
    return value.length > 160 ? `${value.slice(0, 160)}...` : value;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  if (isJsonArray(value)) {
    if (value.length === 0) {
      return "No items";
    }
    const preview = value
      .slice(0, 2)
      .map((item) => {
        if (item === null) {
          return "None";
        }
        if (typeof item === "string" || typeof item === "number") {
          return String(item);
        }
        if (isJsonObject(item)) {
          return objectLabel(item) ?? "Item";
        }
        return "Item";
      })
      .join(", ");
    const remainder = value.length > 2 ? ` (+${value.length - 2} more)` : "";
    return `${preview}${remainder}`;
  }

  return objectLabel(value) ?? `${Object.keys(value).length} fields`;
}

/** A failed call: the backend streams `{"error": ...}` live and on replay. */
function renderError(message: string): JSX.Element {
  return (
    <div className="flex items-start gap-4 rounded-08 border border-status-error-02 bg-status-error-01 px-2 py-1">
      <div className="shrink-0">
        <OpalText as="p" font="secondary-action" color="status-error-05">
          Error
        </OpalText>
      </div>
      <OpalText
        as="p"
        font="secondary-body"
        color="status-error-05"
        wordWrap="wrap-break-word"
      >
        {message}
      </OpalText>
    </div>
  );
}

function renderPayload(payload: JsonObject): JSX.Element {
  const error = readString(payload, "error");
  if (error !== null) {
    return renderError(error);
  }

  const entries = Object.entries(payload);

  if (entries.length === 0) {
    return (
      <Text as="p" text03 className="text-sm">
        No tool payload returned.
      </Text>
    );
  }

  return (
    <div className="flex flex-col gap-1 rounded-08 border border-border-subtle p-2">
      {entries.map(([key, value]) => (
        <div
          key={key}
          className="flex items-start justify-between gap-4 rounded-06 bg-background-tint-01 px-2 py-1"
        >
          <Text as="p" secondaryBody text03 className="shrink-0">
            {formatPayloadKey(key)}
          </Text>
          <Text as="p" secondaryBody text02 className="text-right">
            {summarizePayloadValue(value)}
          </Text>
        </div>
      ))}
    </div>
  );
}

/**
 * CrmToolRenderer - Renders the CRM tools and Calendar Search.
 *
 * In the shared timeline (`@/lib/timeline`, upstream #17538) each call is one
 * step of the run card: `status` is the step's header, `icon` its rail icon
 * and `content` the body that the step folds away. A running or failed step
 * shows the timeline's own status icon instead (`RunStep`); the step is
 * marked failed by `isPayloadToolErrorPacket`, and its header then reads
 * "<tool> failed". A running step without a result has no content, so its
 * body is the timeline's loading line.
 */
export const CrmToolRenderer: MessageRenderer<
  CrmToolPacket | CalendarToolPacket,
  Record<string, never>
> = ({ packets, stopPacketSeen, renderType, children }) => {
  const firstPacket = packets[0];
  const startType = firstPacket?.obj.type as PacketType | undefined;

  if (!startType) {
    return children([
      {
        icon: SvgUser,
        status: null,
        content: <div />,
        supportsCollapsible: false,
        timelineLayout: "timeline",
      },
    ]);
  }

  const deltaType = getDeltaType(startType);
  const label = getCrmToolLabel(startType);
  const icon =
    startType === PacketType.CALENDAR_SEARCH_TOOL_START ? SvgCalendar : SvgUser;
  const deltaPacket =
    deltaType !== null
      ? packets.find((packet) => packet.obj.type === deltaType)
      : undefined;
  const payload =
    deltaPacket &&
    "payload" in deltaPacket.obj &&
    isJsonObject(deltaPacket.obj.payload)
      ? deltaPacket.obj.payload
      : null;

  // No content until the result arrives (upstream #18401): a running step
  // then opens onto the timeline's loading line, and a call that ended
  // without a result while the response goes on is a plain row, not a body
  // that waits forever. Once the response has ended, the body says so.
  const content = payload ? (
    renderPayload(payload)
  ) : !stopPacketSeen ? null : (
    <Text as="p" text03 className="text-sm">
      No tool payload returned.
    </Text>
  );

  if (renderType === RenderType.HIGHLIGHT) {
    return children([
      {
        icon: null,
        status: null,
        supportsCollapsible: true,
        timelineLayout: "content",
        content: (
          <div className="flex flex-col">
            <Text as="p" text02 className="text-sm mb-1">
              {label}
            </Text>
            {content}
          </div>
        ),
      },
    ]);
  }

  // A failed step keeps its running title, and since upstream #18393 a step
  // has no red tint: the alert icon and the title are what say that the call
  // failed, as upstream's own steps do ("Command failed").
  const failed = payload !== null && !!readString(payload, "error");

  return children([
    {
      icon,
      status: failed ? `${label} failed` : label,
      supportsCollapsible: true,
      timelineLayout: "timeline",
      content,
    },
  ]);
};
