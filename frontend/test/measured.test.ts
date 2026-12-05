import assert from "node:assert/strict";
import { test } from "node:test";

import type { ApplianceInfo } from "../src/appliances.ts";
import { actionHelp, actionLabel, cardActions } from "../src/card-actions.ts";
import { translator } from "../src/i18n.ts";
import { deleteEffect, type MeasuredBy, measuredText, mergeEffect } from "../src/measured.ts";
import type { EnergyState } from "../src/takeover.ts";

// synthetic household (no real data): a freezer found in the curve while
// its plug was unavailable, measured by the plug again
const BY: MeasuredBy = {
  signature_id: "cold-70w",
  entity_id: "sensor.freezer_plug_power",
  name: "Freezer plug",
  state: "measured",
  since: "2027-01-05",
  target: null,
};
function appliance(key: string, sources: ApplianceInfo["sources"], by: MeasuredBy | null = null): ApplianceInfo {
  return { key, name: key, subentry_id: `s:${key}`, statistic_id: null, power_w: null, sources, teacher: null, measured_by: by };
}
const FREEZER = appliance("signature:cold-70w", [{ type: "signature", id: "cold-70w" }], BY);
const PLUGGED = appliance("submeter:sensor.freezer_plug_power", [{ type: "submeter", entity_id: "sensor.freezer_plug_power" }]);
const day = (d: string) => `<${d}>`;

test("the card says which sensor measures it and since when", () => {
  const t = translator("en");
  assert.equal(measuredText(BY, t, day), "Now measured by Freezer plug (since <2027-01-05>): nothing left to estimate");
  assert.equal(measuredText({ ...BY, since: null }, t, day), "Now measured by Freezer plug: nothing left to estimate");
  const gone = { ...BY, state: "unavailable", since: "2027-01-09" };
  assert.match(measuredText(gone, t, day), /^Measured by Freezer plug, which has not reported since <2027-01-09>/);
  assert.match(measuredText({ ...gone, since: null }, t, day), /no longer reports/);
  assert.match(measuredText(BY, translator("fr"), day), /^Désormais mesuré par Freezer plug \(depuis le <2027-01-05>\)/);
});

test("a duplicate is offered Merge and Delete, never Add, Replace or a teaching plug", () => {
  const device = { stat_consumption: "sensor.x", name: "X", included_in_stat: null, estimate: true };
  const states: EnergyState[] = [{ kind: "none" }, { kind: "available" }, { kind: "available", others: true }, { kind: "suggested", device }];
  for (const energy of states) {
    const ids = cardActions(FREEZER, energy, { kind: "idle" }).map((a) => a.id);
    assert.deepEqual(ids, ["merge_measured", "delete_duplicate", "back", "settings"]);
  }
  // what is already in the dashboard can still be taken out
  const added = cardActions(FREEZER, { kind: "added" }, { kind: "idle" }).map((a) => a.id);
  assert.deepEqual(added, ["merge_measured", "delete_duplicate", "remove", "back", "settings"]);
  // without the mark: the ordinary actions
  const plain = cardActions({ ...FREEZER, measured_by: null }, { kind: "available" }, { kind: "idle" }).map((a) => a.id);
  assert.deepEqual(plain, ["add", "teach_plug", "back", "settings"]);
});

test("labels and help name the sensor, in both languages", () => {
  for (const lang of ["en", "fr"]) {
    const t = translator(lang);
    for (const action of cardActions(FREEZER, { kind: "none" }, { kind: "idle" })) {
      assert.ok(actionLabel(action, t).length > 3);
      assert.ok(actionHelp(action, t).length > 20);
    }
    assert.match(actionLabel({ id: "merge_measured", sensor: "Freezer plug" }, t), /Freezer plug/);
    assert.match(actionHelp({ id: "delete_duplicate", sensor: "Freezer plug" }, t), /Freezer plug/);
  }
});

test("merge attaches the sensor, or joins the appliance that has it", () => {
  assert.deepEqual(mergeEffect(BY, [FREEZER, PLUGGED]), { kind: "attach" });
  const owned = { ...BY, target: PLUGGED.key };
  assert.deepEqual(mergeEffect(owned, [FREEZER, PLUGGED]), { kind: "join", target: PLUGGED.name });
  assert.deepEqual(mergeEffect(owned, [FREEZER]), { kind: "attach" }); // gone meanwhile
});

test("delete removes the appliance, or only detaches the signature", () => {
  assert.equal(deleteEffect(FREEZER, BY), "removed");
  const more = appliance("x", [...FREEZER.sources, { type: "switched_load", entity_id: "switch.x" }], BY);
  assert.equal(deleteEffect(more, BY), "detached");
  assert.equal(deleteEffect({ ...FREEZER, teacher: { entity_id: "sensor.p" } }, BY), "detached");
});
