// The actions of an appliance card (#140), for administrators: which ones
// make sense for the appliance, and one line of help each (what it does,
// when to use it). Labels say the result; an action that would make no sense
// (teach a relay with a plug, add an appliance a sensor already measures,
// replace a real measurement) is not offered. Pure logic, unit tested, no DOM.

import { isStateSource, type ApplianceInfo } from "./appliances.ts";
import { backSignatures } from "./back-to-review.ts";
import type { StringKey, Translate } from "./i18n.ts";
import type { EnergyState } from "./takeover.ts";
import type { TeachState } from "./teaching.ts";

/** One action of a card. The duplicates of a real measurement (#141) add
 * their own (merge into the plug, delete) here. */
export type CardAction =
  | { id: "add" }
  | { id: "replace"; device: string }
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
 * change its sources, delete). */
export function cardActions(appliance: ApplianceInfo | undefined, energy: EnergyState, teach: TeachState): CardAction[] {
  const out: CardAction[] = [];
  if (energy.kind === "suggested") out.push({ id: "replace", device: energy.device.name });
  else if (energy.kind === "available") out.push({ id: "add" });
  else if (energy.kind === "taken_over") out.push({ id: "undo", device: energy.device });
  else if (energy.kind === "added") out.push({ id: "remove" });
  if (appliance && teach.kind === "idle") {
    if (canLearnFromState(appliance)) out.push({ id: "learn_state" });
    if (canTeachWithPlug(appliance)) out.push({ id: "teach_plug" });
  }
  if (backSignatures(appliance).length) out.push({ id: "back" });
  out.push({ id: "settings" });
  return out;
}

const LABEL: Record<CardActionId, StringKey> = {
  add: "add_action",
  replace: "takeover_action",
  undo: "takeover_undo",
  remove: "add_remove",
  learn_state: "connected_action_card",
  teach_plug: "teach_action",
  back: "back_action",
  settings: "appliance_settings",
};

const HELP: Record<CardActionId, StringKey> = {
  add: "help_add",
  replace: "help_replace",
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
  return t(LABEL[action.id]);
}

/** One line of help: what it does, when to use it. */
export function actionHelp(action: CardAction, t: Translate): string {
  if (action.id === "replace" || action.id === "undo") return t(HELP[action.id], { device: action.device });
  return t(HELP[action.id]);
}
