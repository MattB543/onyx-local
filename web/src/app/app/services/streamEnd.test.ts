import { getUnfinishedModelIndices } from "./streamEnd";
import { Packet, PacketType } from "./streamingModels";

function packet(type: PacketType, modelIndex?: number | null): Packet {
  return {
    placement: { turn_index: 0, model_index: modelIndex },
    obj: { type } as any,
  };
}

const answering = [
  packet(PacketType.MESSAGE_START),
  packet(PacketType.MESSAGE_DELTA),
];
const finished = [...answering, packet(PacketType.STOP)];

describe("getUnfinishedModelIndices", () => {
  it("returns models with no STOP and no error of their own", () => {
    expect(
      getUnfinishedModelIndices([finished, answering, []], new Set())
    ).toEqual([1, 2]);
  });

  it("skips models that already errored", () => {
    expect(
      getUnfinishedModelIndices([answering, answering], new Set([0]))
    ).toEqual([1]);
  });

  it("counts a global STOP (no model_index) as each model's end", () => {
    const withGlobalStop = [...answering, packet(PacketType.STOP, null)];
    expect(
      getUnfinishedModelIndices([withGlobalStop, withGlobalStop], new Set())
    ).toEqual([]);
  });

  it("reports nothing when every model finished", () => {
    expect(getUnfinishedModelIndices([finished, finished], new Set())).toEqual(
      []
    );
  });
});
