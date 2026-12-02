import assert from "node:assert/strict";
import { test } from "node:test";

import { backEffect, backSignatures, undoMessage } from "../src/back-to-review.ts";

// synthetic appliances (no real data)
const toaster = { sources: [{ type: "signature", id: "short-1500w" }], teacher: null };
const heater = {
  sources: [
    { type: "switched_load", entity_id: "switch.water_heater" },
    { type: "signature", id: "long-2400w" },
    { type: "signature", id: "long-1200w" },
  ],
  teacher: null,
};
const plugged = { sources: [{ type: "signature", id: "short-900w" }], teacher: { entity_id: "sensor.plug_power" } };
const relay = { sources: [{ type: "switched_load", entity_id: "switch.pump" }] };

test("only signature sources can go back to review", () => {
  assert.deepEqual(backSignatures(toaster), ["short-1500w"]);
  assert.deepEqual(backSignatures(heater), ["long-2400w", "long-1200w"]);
  assert.deepEqual(backSignatures(relay), []);
  assert.deepEqual(backSignatures(null), []);
});

test("an appliance with nothing else is removed, another one keeps its other sources", () => {
  assert.equal(backEffect(toaster, "short-1500w"), "removed");
  assert.equal(backEffect(heater, "long-1200w"), "detached");
  // learning from a sensor: the appliance stays for its teacher
  assert.equal(backEffect(plugged, "short-900w"), "detached");
  assert.equal(backEffect(toaster, "nope"), null);
  assert.equal(backEffect(relay, "short-1500w"), null);
});

test("undo names the signature again, or merges it back", () => {
  assert.deepEqual(undoMessage({ signature_id: "short-1500w", key: "signature:short-1500w", name: "Toaster", removed: true }), {
    type: "energy_mapper/validate",
    signature_id: "short-1500w",
    name: "Toaster",
  });
  assert.deepEqual(
    undoMessage({ signature_id: "long-1200w", key: "load:switch.water_heater", name: "Water heater", removed: false }),
    { type: "energy_mapper/merge_signature", signature_id: "long-1200w", appliance: "load:switch.water_heater" },
  );
});
