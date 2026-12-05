import assert from "node:assert/strict";
import { test } from "node:test";

import { translator } from "../src/i18n.ts";
import {
  computedList,
  energyState,
  isSuggested,
  parentList,
  pickList,
  preselected,
  replaceList,
  type TrackingListing,
} from "../src/takeover.ts";

// synthetic household (no real data)
function listing(): TrackingListing {
  return {
    devices: [
      { stat_consumption: "sensor.fridge_energy", name: "Fridge", included_in_stat: null, estimate: false },
      { stat_consumption: "sensor.boiler_estimate_energy", name: "Boiler", included_in_stat: null, estimate: true },
      { stat_consumption: "sensor.attic_energy", name: "Attic", included_in_stat: null, estimate: false },
    ],
    appliances: [
      {
        key: "load:switch.water_heater",
        statistic_id: "energy_mapper:load_switch_water_heater_energy",
        in_dashboard: false,
        taken_over: null,
        suggested: [{ stat_consumption: "sensor.boiler_estimate_energy", reason: "estimate" }],
      },
      {
        key: "signature:short-2000w",
        statistic_id: "energy_mapper:signature_short_2000w_energy",
        in_dashboard: false,
        taken_over: null,
        suggested: [],
      },
      {
        key: "load:switch.radiator",
        statistic_id: "energy_mapper:load_switch_radiator_energy",
        in_dashboard: true,
        taken_over: { stat_consumption: "sensor.radiator_estimate_energy", name: "Radiator estimate" },
        suggested: [],
      },
      {
        key: "load:switch.pump",
        statistic_id: "energy_mapper:load_switch_pump_energy",
        in_dashboard: true,
        taken_over: null,
        suggested: [],
      },
    ],
  };
}

test("the state of each card", () => {
  const l = listing();
  assert.deepEqual(energyState(l, "load:switch.water_heater"), { kind: "suggested", device: l.devices[1] });
  // nothing suggested, not addable (statistic not imported yet): nothing to offer;
  // the other devices of the dashboard are never offered for replacement (#140)
  assert.deepEqual(energyState(l, "signature:short-2000w"), { kind: "none" });
  assert.deepEqual(energyState(l, "load:switch.radiator"), { kind: "taken_over", device: "Radiator estimate" });
  // added to the dashboard by hand: nothing to offer, nothing to undo
  assert.deepEqual(energyState(l, "load:switch.pump"), { kind: "tracked" });
  // a sensor-only appliance (not listed), no listing (not an admin, older integration)
  assert.deepEqual(energyState(l, "submeter:sensor.plug_power"), { kind: "none" });
  assert.deepEqual(energyState(null, "load:switch.water_heater"), { kind: "none" });
  // a suggestion whose device is gone: nothing to replace
  const stale = { ...l, devices: l.devices.filter((d) => d.name !== "Boiler") };
  assert.deepEqual(energyState(stale, "load:switch.water_heater"), { kind: "none" });
});

test("a real measurement is never offered for replacement (#140)", () => {
  const l = listing();
  // the integration suggested the fridge's plug (an older integration, or by
  // mistake): it is a real measurement, not offered
  l.appliances[0].suggested = [
    { stat_consumption: "sensor.fridge_energy", reason: "device" },
    { stat_consumption: "sensor.boiler_estimate_energy", reason: "estimate" },
  ];
  assert.deepEqual(energyState(l, "load:switch.water_heater"), { kind: "suggested", device: l.devices[1] });
  assert.deepEqual(
    pickList(l, "load:switch.water_heater").map((d) => d.name),
    ["Boiler"],
  );
  // an integration without the estimate flag: nothing is offered
  const old = { ...l, devices: l.devices.map(({ estimate: _e, ...d }) => d) };
  assert.deepEqual(energyState(old, "load:switch.water_heater"), { kind: "none" });
});

test("an appliance measured by its own sensor offers neither Add nor Replace (#140)", () => {
  const l = listing();
  Object.assign(l.appliances[0], { blocked: "measured", addable: true });
  assert.deepEqual(energyState(l, "load:switch.water_heater"), { kind: "none" });
  assert.deepEqual(pickList(l, "load:switch.water_heater"), []);
  assert.equal(preselected(l, "load:switch.water_heater"), "");
  // what it did before stays undoable
  Object.assign(l.appliances[2], { blocked: "measured" });
  assert.deepEqual(energyState(l, "load:switch.radiator"), { kind: "taken_over", device: "Radiator estimate" });
});

test("an appliance nothing tracks can be added (#108), and removed once added", () => {
  const l = listing();
  const kettle = l.appliances[1];
  kettle.addable = true;
  // the boiler estimate (suggested for the heater) may be picked instead (#164)
  assert.deepEqual(energyState(l, "signature:short-2000w"), { kind: "available", others: true });
  assert.deepEqual(energyState({ ...l, devices: [] }, "signature:short-2000w"), { kind: "available" });
  // added by the panel: Remove; added by hand: nothing to do
  Object.assign(kettle, { in_dashboard: true, addable: false, added: true });
  assert.deepEqual(energyState(l, "signature:short-2000w"), { kind: "added" });
  kettle.added = false;
  assert.deepEqual(energyState(l, "signature:short-2000w"), { kind: "tracked" });
  // the parents it may be nested in, by name (real sub-meters included)
  assert.deepEqual(
    parentList(l).map((d) => d.name),
    ["Attic", "Boiler", "Fridge"],
  );
  assert.deepEqual(parentList(null), []);
});

test("the Add confirmation warns about double counting, in English and French", () => {
  const en = translator("en");
  const fr = translator("fr");
  assert.match(en("add_confirm", { name: "Fridge" }), /twice/);
  assert.match(fr("add_confirm", { name: "Fridge" }), /deux fois/);
  assert.notEqual(en("add_action"), fr("add_action"));
  assert.notEqual(en("add_remove_confirm", { name: "Fridge" }), fr("add_remove_confirm", { name: "Fridge" }));
});

test("Replace offers the suggested estimates only, the first preselected", () => {
  const l = listing();
  assert.deepEqual(
    pickList(l, "load:switch.water_heater").map((d) => d.name),
    ["Boiler"],
  );
  assert.equal(preselected(l, "load:switch.water_heater"), "sensor.boiler_estimate_energy");
  assert.equal(preselected(l, "signature:short-2000w"), "");
  assert.deepEqual(pickList(null, "x"), []);
});

test("the confirmation names both sides, in English and French", () => {
  const en = translator("en");
  const fr = translator("fr");
  const params = { device: "Boiler", name: "Water heater" };
  assert.match(en("takeover_confirm", params), /Replace Boiler with Water heater/);
  assert.match(fr("takeover_confirm", params), /Remplacer Boiler par Water heater/);
  assert.notEqual(en("takeover_action"), fr("takeover_action"));
  // the label says the result, with the device's name (#140)
  assert.equal(en("takeover_action", { device: "Boiler" }), "Replace Boiler in the Energy dashboard");
  assert.equal(fr("takeover_action", { device: "Boiler" }), "Remplacer Boiler dans le tableau de bord Énergie");
});

test("a template marked as an estimate can be picked for Replace, never a measurement (#164)", () => {
  const l = listing();
  l.devices.push(
    { stat_consumption: "sensor.dishwasher_template_energy", name: "Dishwasher", included_in_stat: null, estimate: false, computed: true, marked: false },
    { stat_consumption: "sensor.house_sum_energy", name: "All plugs", included_in_stat: null, estimate: false, computed: true, marked: false },
  );
  const kettle = l.appliances[1];
  kettle.addable = true;
  // the computed devices, by name, whatever their mark
  assert.deepEqual(
    computedList(l).map((d) => d.name),
    ["All plugs", "Dishwasher"],
  );
  assert.deepEqual(computedList(null), []);
  // not marked: a measurement, only the boiler estimate may be picked
  assert.deepEqual(
    replaceList(l, "signature:short-2000w").map((d) => d.name),
    ["Boiler"],
  );
  // marked: an estimate (the integration says so); never suggested, offered after the suggestions
  Object.assign(l.devices[3], { marked: true, estimate: true });
  assert.deepEqual(energyState(l, "signature:short-2000w"), { kind: "available", others: true });
  assert.deepEqual(
    replaceList(l, "signature:short-2000w").map((d) => d.name),
    ["Boiler", "Dishwasher"],
  );
  assert.deepEqual(
    replaceList(l, "load:switch.water_heater").map((d) => d.name),
    ["Boiler", "Dishwasher"],
  );
  assert.equal(isSuggested(l, "load:switch.water_heater", "sensor.boiler_estimate_energy"), true);
  assert.equal(isSuggested(l, "load:switch.water_heater", "sensor.dishwasher_template_energy"), false);
  // the suggestion stays the card's state and the preselection
  assert.deepEqual(energyState(l, "load:switch.water_heater"), { kind: "suggested", device: l.devices[1] });
  assert.equal(preselected(l, "load:switch.water_heater"), "sensor.boiler_estimate_energy");
  // a blocked appliance: nothing
  kettle.blocked = "duplicate";
  assert.deepEqual(replaceList(l, "signature:short-2000w"), []);
  assert.deepEqual(energyState(l, "signature:short-2000w"), { kind: "none" });
});

test("the computed devices are explained in English and French (#164)", () => {
  const en = translator("en");
  const fr = translator("fr");
  assert.match(en("computed_hint"), /template/);
  assert.match(fr("computed_hint"), /template/);
  assert.notEqual(en("computed_mark"), fr("computed_mark"));
  assert.notEqual(en("computed_unmark"), fr("computed_unmark"));
  assert.match(en("takeover_other_hint", { device: "Dishwasher" }), /Dishwasher/);
  assert.match(fr("takeover_other_hint", { device: "Lave-vaisselle" }), /Lave-vaisselle/);
});
