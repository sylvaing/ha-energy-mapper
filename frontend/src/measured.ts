// An appliance a real measurement duplicates (#141): tracked by a signature
// found while a plug or sub-meter was missing, and measured by that sensor
// since. Its card says so and offers to merge the two or to delete the
// appliance (energy_mapper/merge_measured, delete_duplicate), instead of
// adding it to the Energy dashboard. When only one of its signatures is
// measured (``partial``, #195), that signature was merged into it by mistake:
// the card offers to send it back to review (energy_mapper/back_to_review)
// and the appliance stays offered to the Energy dashboard. Pure logic, unit
// tested, no DOM.

import type { ApplianceInfo } from "./appliances.ts";
import type { Translate } from "./i18n.ts";

/** The sensor that measures an appliance tracked by a signature
 * (energy_mapper/appliances, integration 0.32.0+). */
export interface MeasuredBy {
  /** the signature the sensor measures */
  signature_id: string;
  /** the power sensor */
  entity_id: string;
  name: string;
  /** measured: it measures the appliance now; unavailable: it stopped, the
   * signature counts the appliance again meanwhile */
  state: "measured" | "unavailable" | string;
  /** first day of that state ("YYYY-MM-DD") */
  since: string | null;
  /** the appliance that already has the sensor (Merge joins it), else null */
  target: string | null;
  /** the appliance has other sources the sensor does not measure: only this
   * signature is a duplicate (integration 0.40.0+, #195) */
  partial?: boolean;
}

/** Only one signature of the appliance is measured (#195): send it back to
 * review rather than merge or delete the appliance. */
export function isPartial(by: MeasuredBy | null | undefined): boolean {
  return !!by?.partial;
}

/** The same, on a signature of the registry or of the review (add-on 0.40.0+). */
export type SignatureMeasuredBy = Pick<MeasuredBy, "entity_id" | "name" | "state" | "since">;

/** The line of the card: which sensor measures it, since when. With
 * ``signature`` (the name of the measured signature of a ``partial``
 * duplicate, #195): which of its signatures that sensor measures. */
export function measuredText(by: SignatureMeasuredBy, t: Translate, day: (d: string) => string, signature?: string): string {
  const params = { sensor: by.name, day: by.since ? day(by.since) : "", signature: signature ?? "" };
  if (signature !== undefined) return t(by.since ? "measured_partial" : "measured_partial_plain", params);
  if (by.state === "unavailable") return t(by.since ? "measured_unavailable" : "measured_unavailable_plain", params);
  return t(by.since ? "measured_now" : "measured_now_plain", params);
}

/** What Merge does: ``join`` the appliance that already has the sensor
 * (this one is removed, its history added to that one), or ``attach`` the
 * sensor to this appliance. */
export function mergeEffect(
  by: MeasuredBy,
  appliances: Pick<ApplianceInfo, "key" | "name">[],
): { kind: "join"; target: string } | { kind: "attach" } {
  const target = by.target ? appliances.find((a) => a.key === by.target) : undefined;
  return target ? { kind: "join", target: target.name } : { kind: "attach" };
}

/** What Delete does to the appliance: ``removed`` when the signature is all
 * it has, ``detached`` when it keeps other sources. */
export function deleteEffect(appliance: Pick<ApplianceInfo, "sources" | "teacher">, by: MeasuredBy): "removed" | "detached" {
  const rest = appliance.sources.filter((s) => !(s.type === "signature" && s.id === by.signature_id));
  return rest.length === 0 && !appliance.teacher ? "removed" : "detached";
}

/** The answers of the two commands. */
export interface MergeMeasuredResult {
  key: string;
  name: string;
  entity_id: string;
  merged_into: string | null;
}

export interface DeleteDuplicateResult {
  key: string;
  name: string;
  signature_id: string;
  removed: boolean;
}
