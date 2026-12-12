import assert from "node:assert/strict";
import { test } from "node:test";

import { type ApplianceInfo, trackingOf, trackingText } from "../src/appliances.ts";
import {
  actionHelp,
  actionLabel,
  canLearnFromState,
  canTeachWithPlug,
  cardActions,
  type CardAction,
  ownSensors,
  teachSensors,
} from "../src/card-actions.ts";
import { translator } from "../src/i18n.ts";
import type { EnergyState } from "../src/takeover.ts";
import type { TeachState } from "../src/teaching.ts";

// synthetic household (no real data): one appliance of each kind
function appliance(key: string, sources: ApplianceInfo["sources"], teacher: ApplianceInfo["teacher"] = null): ApplianceInfo {
  return { key, name: key, subentry_id: `s:${key}`, statistic_id: null, power_w: null, sources, teacher };
}
const HEATER = appliance("load:switch.water_heater", [{ type: "switched_load", entity_id: "switch.water_heater" }]);
const RADIATOR = appliance("load:climate.radiator", [{ type: "switched_load", entity_id: "climate.radiator" }]);
const DISHWASHER = appliance("load:sensor.dishwasher_state", [{ type: "switched_load", entity_id: "sensor.dishwasher_state" }]);
const FRIDGE = appliance("signature:cyc-120w", [{ type: "signature", id: "cyc-120w" }]);
const PUMP = appliance("submeter:sensor.pump_power", [{ type: "submeter", entity_id: "sensor.pump_power" }]);
const OVEN_TAUGHT = appliance(
  "submeter:sensor.oven_plug_power",
  [{ type: "submeter", entity_id: "sensor.oven_plug_power" }],
  { entity_id: "sensor.oven_plug_power", since: 1 },
);
const DRYER_TAUGHT = appliance("appliance:dryer", [], { entity_id: "sensor.dryer_state", mode: "state", on_states: ["run"] });
const MERGED = appliance("signature:short-2000w", [
  { type: "signature", id: "short-2000w" },
  { type: "submeter", entity_id: "sensor.kettle_power" },
]);

const IDLE: TeachState = { kind: "idle" };
const NONE: EnergyState = { kind: "none" };
const ids = (actions: CardAction[]) => actions.map((a) => a.id);

test("a plug teaches nothing to an appliance its relay measures (#140)", () => {
  assert.equal(canTeachWithPlug(HEATER), false);
  assert.equal(canTeachWithPlug(RADIATOR), false);
  assert.equal(canTeachWithPlug(FRIDGE), true);
  assert.equal(canTeachWithPlug(DISHWASHER), true);
  // measured by its own plug: that plug may teach it (then be unplugged)
  assert.equal(canTeachWithPlug(PUMP), true);
  assert.deepEqual(ownSensors(PUMP), ["sensor.pump_power"]);
  const choices = [
    { id: "sensor.spare_plug_power", suggested: false },
    { id: "sensor.pump_power", suggested: true },
  ];
  assert.deepEqual(teachSensors(PUMP, choices), [{ id: "sensor.pump_power", suggested: true }]);
  assert.deepEqual(teachSensors(FRIDGE, choices), choices);
  assert.equal(canLearnFromState(DISHWASHER), true);
  assert.equal(canLearnFromState(HEATER), false);
});

test("the actions of each kind of card", () => {
  assert.deepEqual(ids(cardActions(HEATER, NONE, IDLE)), ["settings"]);
  assert.deepEqual(ids(cardActions(DISHWASHER, NONE, IDLE)), ["learn_state", "teach_plug", "settings"]);
  assert.deepEqual(ids(cardActions(FRIDGE, { kind: "available" }, IDLE)), ["add", "teach_plug", "back", "settings"]);
  // an estimate nothing suggests may be picked (#164)
  assert.deepEqual(ids(cardActions(FRIDGE, { kind: "available", others: true }, IDLE)), [
    "add",
    "replace_other",
    "teach_plug",
    "back",
    "settings",
  ]);
  assert.deepEqual(ids(cardActions(PUMP, NONE, IDLE)), ["teach_plug", "settings"]);
  // while something teaches it: no learning action
  const learning: TeachState = { kind: "learning", teacher: { entity_id: "sensor.oven_plug_power" }, status: null, blocker: "no_use", caution: null };
  assert.deepEqual(ids(cardActions(OVEN_TAUGHT, NONE, learning)), ["settings"]);
  // the add-on cannot teach: none either
  assert.deepEqual(ids(cardActions(FRIDGE, NONE, { kind: "none" })), ["back", "settings"]);
  // the Energy dashboard's actions
  const device = { stat_consumption: "sensor.boiler_estimate_energy", name: "Boiler", included_in_stat: null, estimate: true };
  assert.deepEqual(cardActions(HEATER, { kind: "suggested", device }, IDLE)[0], { id: "replace", device: "Boiler" });
  assert.deepEqual(cardActions(HEATER, { kind: "taken_over", device: "Boiler" }, IDLE)[0], { id: "undo", device: "Boiler" });
  assert.deepEqual(ids(cardActions(FRIDGE, { kind: "added" }, IDLE)), ["remove", "teach_plug", "back", "settings"]);
  assert.deepEqual(ids(cardActions(FRIDGE, { kind: "tracked" }, IDLE)), ["teach_plug", "back", "settings"]);
  assert.deepEqual(ids(cardActions(undefined, NONE, IDLE)), ["settings"]);
});

test("labels say the result and every action has one line of help, in English and French", () => {
  const all: CardAction[] = [
    { id: "add" },
    { id: "replace", device: "Boiler" },
    { id: "undo", device: "Boiler" },
    { id: "remove" },
    { id: "learn_state" },
    { id: "teach_plug" },
    { id: "back" },
    { id: "settings" },
  ];
  for (const language of ["en", "fr"]) {
    const t = translator(language);
    for (const action of all) {
      const label = actionLabel(action, t);
      const help = actionHelp(action, t);
      assert.ok(label && !label.includes("{"), `${language} ${action.id}: ${label}`);
      assert.ok(help.length > 20 && !help.includes("{"), `${language} ${action.id}: ${help}`);
    }
  }
  const t = translator("en");
  assert.equal(actionLabel({ id: "replace", device: "Boiler" }, t), "Replace Boiler in the Energy dashboard");
  assert.equal(actionLabel({ id: "learn_state" }, t), "Learn to recognise it from its running state");
  assert.equal(actionLabel({ id: "teach_plug" }, t), "Teach it with a temporary plug");
  // Delete (in the settings) and Back to review: their difference is explicit
  assert.match(actionHelp({ id: "settings" }, t), /not interested/);
  assert.match(actionHelp({ id: "back" }, t), /history is kept/);
  assert.match(actionHelp({ id: "replace", device: "Boiler" }, t), /never replaced/);
  assert.match(translator("fr")("help_settings"), /pas intéressé/);
  assert.notEqual(translator("en")("help_toggle"), translator("fr")("help_toggle"));
});

test("the description says how each appliance is tracked (#140)", () => {
  const line = (a: ApplianceInfo, language = "en") => {
    const teacher = a.teacher ? (a.teacher.mode === "state" ? "state" : "power") : null;
    return trackingText(trackingOf(a), teacher, translator(language), language);
  };
  assert.deepEqual(trackingOf(DISHWASHER), ["state"]);
  assert.equal(line(DISHWASHER), "Running state · measured over each run");
  assert.equal(line(HEATER), "Switch · measured");
  assert.equal(line(PUMP), "Measured by its sensor");
  assert.equal(line(FRIDGE), "Recognised in the curve · estimated");
  // the plug that teaches it is not one of its ways of being tracked
  assert.deepEqual(trackingOf(OVEN_TAUGHT), []);
  assert.equal(line(OVEN_TAUGHT), "Being taught by a plug");
  assert.equal(line(DRYER_TAUGHT), "Being taught by its running state");
  assert.equal(line(MERGED), "Merged: recognised in the curve + power sensor · estimated");
  assert.equal(line(DISHWASHER, "fr"), "État de marche · mesuré à chaque fonctionnement");
  assert.equal(line(PUMP, "fr"), "Mesuré par son capteur");
});
