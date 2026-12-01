import { isStreamingComplete } from "@/app/app/services/packetUtils";
import { Packet } from "@/app/app/services/streamingModels";

/** Models that have neither a STOP packet nor an error of their own.
 *
 *  Used when a send's stream closes: a model in this list was cut off, so the
 *  chat waits for the server and loads the saved result (see
 *  `useChatController`). Also used to end the open panels of a multi-model
 *  turn on an error that names no model. */
export function getUnfinishedModelIndices(
  packetsPerModel: Packet[][],
  erroredModelIndices: ReadonlySet<number>
): number[] {
  const unfinished: number[] = [];
  packetsPerModel.forEach((packets, idx) => {
    if (!erroredModelIndices.has(idx) && !isStreamingComplete(packets)) {
      unfinished.push(idx);
    }
  });
  return unfinished;
}
