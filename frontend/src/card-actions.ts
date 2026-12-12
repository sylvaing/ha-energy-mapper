// The actions of an appliance card (#140), for administrators: which ones
// make sense for the appliance, and one line of help each (what it does,
// when to use it). Labels say the result; an action that would make no sense
// (teach a relay with a plug, add an appliance a sensor already measures,
// replace a real measurement) is not offered. Pure logic, unit tested, no DOM.

import { isStateSource, type ApplianceInfo } from "./appliances.ts";
import { backSignatures } from "./back-to-review.ts";
import { isPartial } from "./measured.ts";
import type { StringKey, Translate } from "./i18n.ts";
import type { EnergyState } from "./takeover.ts";
import type { TeachState } from "./teaching.ts";

/** One action of a card. An appliance a real sensor measures while a
 * signature tracks it (#141) gets its own: merge with the sensor, delete;
 * or, when only one of its signatures is measured (#195), send that one
 * back to review. */
export type CardAction =
  | { id: "merge_measured"; sensor: string }
  | { id: "detach_measured"; sensor: string; signature: string }
  | { id: "delete_duplicate"; sensor: string }
  | { id: "add" }
  | { id: "replace"; device: string }
  | { id: "replace_other" }
  | { id: "undo"; device: string }
  | { id: "remove" }
  | { id: "learn_state" }
  | { id: "teach_plug" }
  | { id: "back" }
  | { id: "settings" };

export type CardActionId = CardAction["id"];

type Sources = Pick<ApplianceInfo, "sources">;

/** Its relays: switched loads that are not an operation state. */
export function hasRelay(appliance: Sources): boolean {
  return appliance.sources.some((s) => s.type === "switched_load" && !isStateSource(s));
}

/** The sensors of its own that measure it (sub-meters). */
export function ownSensors(appliance: Sources): string[] {
  return appliance.sources.filter((s) => s.type === "submeter" && s.entity_id).map((s) => s.entity_id as string);
}

/** Its running state can teach it (#79): it is tracked by an operation state. */
export function canLearnFromState(appliance: Sources): boolean {
  return appliance.sources.some(isStateSource);
}

/** A plug can teach it (#14): not when its relay measures it already. When
 * a sensor of its own measures it, only that sensor (a temporary plug,
 * unplugged once the signature is learned) may teach it, see
 * {@link teachSensors}. */
export function canTeachWithPlug(appliance: Sources): boolean {
  return !hasRelay(appliance);
}

/** The sensors offered to teach it: its own when it has some (another one
 * would teach it nothing, the integration refuses it), else every choice. */
export function teachSensors<T extends { id: string }>(appliance: Sources, choices: T[]): T[] {
  const own = new Set(ownSensors(appliance));
  return own.size ? choices.filter((c) => own.has(c.id)) : choices;
}

/** The actions a card offers, in display order: the Energy dashboard's
 * (from {@link EnergyState}), the learning ones while nothing teaches it,
 * Back to review for a recognised signature (#128), Settings (rename,
 * change its sources, delete). An appliance a real sensor measures (#141)
 * is offered Merge and Delete first, and nothing that would estimate it
 * again: neither Add nor Replace (counted twice), nor a plug to teach it.
 * When only one of its signatures is measured (#195) it is offered to send
 * that signature back to review first, and its ordinary actions. */
export function cardActions(
  appliance: ApplianceInfo | undefined,
  energy: EnergyState,
  teach: TeachState,
  signatureName: (id: string) => string = (id) => id,
): CardAction[] {
  const out: CardAction[] = [];
  const measured = appliance?.measured_by ?? null;
  // only one of its signatures is measured (#195): that one goes back to
  // review, the appliance keeps everything else (the Energy dashboard too)
  if (measured && isPartial(measured)) {
    out.push({ id: "detach_measured", sensor: measured.name, signature: signatureName(measured.signature_id) });
  }
  const by = isPartial(measured) ? null : measured;
  if (by) out.push({ id: "merge_measured", sensor: by.name }, { id: "delete_duplicate", sensor: by.name });
  if (by && (energy.kind === "suggested" || energy.kind === "available")) {
    // never offered for a duplicate, whatever the tracking listing says
  } else if (energy.kind === "suggested") out.push({ id: "replace", device: energy.device.name });
  else if (energy.kind === "available") {
    out.push({ id: "add" });
    // an estimate nothing suggests (a template marked as one, #164)
    if (energy.others) out.push({ id: "replace_other" });
  }
  else if (energy.kind === "taken_over") out.push({ id: "undo", device: energy.device });
  else if (energy.kind === "added") out.push({ id: "remove" });
  if (appliance && teach.kind === "idle") {
    if (canLearnFromState(appliance)) out.push({ id: "learn_state" });
    if (canTeachWithPlug(appliance) && !by) out.push({ id: "teach_plug" });
  }
  if (backSignatures(appliance).length) out.push({ id: "back" });
  out.push({ id: "settings" });
  return out;
}

const LABEL: Record<CardActionId, StringKey> = {
  merge_measured: "measured_merge",
  detach_measured: "measured_detach",
  delete_duplicate: "measured_delete",
  add: "add_action",
  replace: "takeover_action",
  replace_other: "takeover_other_action",
  undo: "takeover_undo",
  remove: "add_remove",
  learn_state: "connected_action_card",
  teach_plug: "teach_action",
  back: "back_action",
  settings: "appliance_settings",
};

const HELP: Record<CardActionId, StringKey> = {
  merge_measured: "help_merge_measured",
  detach_measured: "help_detach_measured",
  delete_duplicate: "help_delete_duplicate",
  add: "help_add",
  replace: "help_replace",
  replace_other: "help_replace_other",
  undo: "help_undo",
  remove: "help_remove",
  learn_state: "help_learn_state",
  teach_plug: "help_teach_plug",
  back: "help_back",
  settings: "help_settings",
};

/** The label of an action: what the user gets. */
export function actionLabel(action: CardAction, t: Translate): string {
  if (action.id === "replace" || action.id === "undo") return t(LABEL[action.id], { device: action.device });
  if (action.id === "merge_measured" || action.id === "delete_duplicate") return t(LABEL[action.id], { sensor: action.sensor });
  if (action.id === "detach_measured") return t(LABEL[action.id], { sensor: action.sensor, signature: action.signature });
  return t(LABEL[action.id]);
}

/** One line of help: what it does, when to use it. */
export function actionHelp(action: CardAction, t: Translate): string {
  if (action.id === "replace" || action.id === "undo") return t(HELP[action.id], { device: action.device });
  if (action.id === "merge_measured" || action.id === "delete_duplicate") return t(HELP[action.id], { sensor: action.sensor });
  if (action.id === "detach_measured") return t(HELP[action.id], { sensor: action.sensor, signature: action.signature });
  return t(HELP[action.id]);
}
