// "Back to review" on an appliance card (#128): a signature named by mistake
// loses its name and is proposed again in To review, instead of the "not
// interested" of a deletion. Pure logic, unit tested, no DOM.

import type { ApplianceInfo } from "./appliances.ts";

/** The signatures of an appliance that can go back to review (registry ids). */
export function backSignatures(appliance: Pick<ApplianceInfo, "sources"> | null | undefined): string[] {
  const ids = (appliance?.sources ?? []).filter((s) => s.type === "signature" && s.id).map((s) => s.id as string);
  return [...new Set(ids)];
}

/** What sending ``signatureId`` back to review does to the appliance:
 * ``removed`` when it has nothing else (no other source, not learning from a
 * sensor: its energy history is kept for the signature's next validation),
 * ``detached`` when it keeps other sources; null when it has no such signature. */
export function backEffect(
  appliance: Pick<ApplianceInfo, "sources" | "teacher"> | null | undefined,
  signatureId: string,
): "removed" | "detached" | null {
  if (!appliance || !backSignatures(appliance).includes(signatureId)) return null;
  return appliance.sources.length === 1 && !appliance.teacher ? "removed" : "detached";
}

/** The answer of ``energy_mapper/back_to_review``. */
export interface BackResult {
  signature_id: string;
  /** the key of the appliance that had it */
  key: string;
  /** the name of that appliance */
  name: string;
  /** the appliance had nothing else and was removed */
  removed: boolean;
}

/** The message that undoes it: the signature is named again as the
 * appliance it was (the integration gives it back its energy history, key
 * and examples), or merged again into the appliance that kept its other
 * sources. */
export function undoMessage(done: BackResult): Record<string, unknown> {
  return done.removed
    ? { type: "energy_mapper/validate", signature_id: done.signature_id, name: done.name }
    : { type: "energy_mapper/merge_signature", signature_id: done.signature_id, appliance: done.key };
}
