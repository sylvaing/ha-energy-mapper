// An appliance a real measurement duplicates (#141): tracked by a signature
// found while a plug or sub-meter was missing, and measured by that sensor
// since. Its card says so and offers to merge the two or to delete the
// appliance (energy_mapper/merge_measured, delete_duplicate), instead of
// adding it to the Energy dashboard. Pure logic, unit tested, no DOM.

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
}

/** The same, on a signature of the registry or of the review (add-on 0.40.0+). */
export type SignatureMeasuredBy = Pick<MeasuredBy, "entity_id" | "name" | "state" | "since">;

/** The line of the card: which sensor measures it, since when. */
export function measuredText(by: SignatureMeasuredBy, t: Translate, day: (d: string) => string): string {
  const params = { sensor: by.name, day: by.since ? day(by.since) : "" };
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
