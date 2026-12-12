import assert from "node:assert/strict";
import { test } from "node:test";

import type { ApplianceInfo } from "../src/appliances.ts";
import { localeInfo } from "../src/format.ts";
import { translator } from "../src/i18n.ts";
import { learnedText, sensorChoices, teachingLines, teachState, type TeachingListing, type TeachingStatus } from "../src/teaching.ts";

// synthetic household (no real data)
const OVEN: ApplianceInfo = {
  key: "submeter:sensor.oven_plug_power",
  name: "Oven",
  subentry_id: "s1",
  statistic_id: null,
  power_w: null,
  sources: [{ type: "submeter", entity_id: "sensor.oven_plug_power" }],
  teacher: { entity_id: "sensor.oven_plug_power", since: 1_800_000_000 },
};
const HEATER: ApplianceInfo = {
  key: "load:switch.water_heater",
  name: "Water heater",
  subentry_id: "s2",
  statistic_id: "energy_mapper:load_switch_water_heater_energy",
  power_w: 2000,
  sources: [{ type: "switched_load", entity_id: "switch.water_heater" }],
};

function status(extra: Partial<TeachingStatus> = {}): TeachingStatus {
  return {
    key: OVEN.key,
    entity_id: "sensor.oven_plug_power",
    since: 1_800_000_000,
    days: 6,
    uses: 5,
    energy_kwh: 6.1,
    learned: { kind: "steady", band: "medium", power_w: 2400, duration_s: 2700, uses: 5, runs: 5, phases: [], recognisable: true },
    signature: { id: "medium-2400w", in_registry: true, linked: false },
    conflict: null,
    evaluation: { uses: 5, found: 4, detections: 5, correct: 4, precision: 0.8, recall: 0.8, f1: 0.8, energy_ratio: 0.95 },
    ...extra,
  };
}

const listing = (teachers: TeachingStatus[] = [status()], supported = true): TeachingListing => ({ supported, teachers });
const info = localeInfo(undefined, "en", "UTC");
const t = translator("en");

test("teachState", () => {
  assert.deepEqual(teachState(null, OVEN), { kind: "none" });
  assert.deepEqual(teachState(listing(), undefined), { kind: "none" });
  assert.deepEqual(teachState(listing(), HEATER), { kind: "idle" });
  // an add-on too old: nothing to offer
  assert.deepEqual(teachState(listing([], false), HEATER), { kind: "none" });
  const s = teachState(listing(), OVEN);
  assert.equal(s.kind, "learning");
  assert.equal(s.kind === "learning" && s.blocker, null);
  // a status of another sensor is not this one
  const other = teachState(listing([status({ entity_id: "sensor.other" })]), OVEN);
  assert.equal(other.kind === "learning" && other.status, null);
  assert.equal(other.kind === "learning" && other.blocker, "no_use");
  const small = status({ learned: { ...status().learned!, power_w: 120, recognisable: false } });
  assert.equal((teachState(listing([small]), OVEN) as { blocker: string }).blocker, "too_small");
  const owned = status({ conflict: { id: "medium-2400w", appliance: "load:switch.water_heater" } });
  assert.equal((teachState(listing([owned]), OVEN) as { blocker: string }).blocker, "conflict");
});

test("teachingLines", () => {
  const lines = teachingLines(teachState(listing(), OVEN) as never, t, info, (k) => (k === HEATER.key ? HEATER.name : k));
  assert.deepEqual(lines, [
    "6 days · 5 uses seen",
    "Learned: 2.4 kW appliance, ~45 min",
    "Found from the curve: 4 of 5 uses (recall 80 %), precision 80 %",
  ]);
  const small = status({ learned: { ...status().learned!, power_w: 120, recognisable: false, visible: false }, evaluation: null });
  assert.equal(teachingLines(teachState(listing([small]), OVEN) as never, t, info, (k) => k)[2], t("teach_too_small", { power: "120 W" }));
  const seen = status({ learned: { ...small.learned!, visible: true } , evaluation: null });
  assert.equal(teachingLines(teachState(listing([seen]), OVEN) as never, t, info, (k) => k)[2], t("teach_small_untracked", { power: "120 W" }));
  const waiting = teachingLines(teachState(listing([]), OVEN) as never, t, info, (k) => k);
  assert.deepEqual(waiting, [t("teach_waiting")]);
  const owned = status({ conflict: { id: "medium-2400w", appliance: HEATER.key } });
  assert.ok(
    teachingLines(teachState(listing([owned]), OVEN) as never, t, info, () => HEATER.name).includes(
      "This signature already belongs to Water heater.",
    ),
  );
  const fr = teachingLines(teachState(listing([status({ days: 1, uses: 0, learned: null, evaluation: null })]), OVEN) as never, translator("fr"), localeInfo(undefined, "fr", "UTC"), (k) => k);
  assert.deepEqual(fr, ["1 jour · aucune utilisation vue pour l'instant"]);
});

test("learnedText of a multi-phase appliance", () => {
  const text = learnedText(
    {
      kind: "multiphase",
      band: "cycle",
      power_w: 2050,
      duration_s: 5400,
      uses: 4,
      runs: 4,
      recognisable: true,
      phases: [
        { kind: "motor", power_w: 90, duration_s: 480 },
        { kind: "heat", power_w: 2050, duration_s: 1200 },
      ],
    },
    t,
    info,
  );
  assert.match(text, /^Cycle with 2.1 kW heating, ~1 h 30 \(motor 90 W 8 min → heating 2.1 kW 20 min\)$/);
});

test("sensorChoices", () => {
  const states = {
    "sensor.oven_plug_power": { attributes: { device_class: "power", unit_of_measurement: "W", friendly_name: "Oven plug" } },
    "sensor.kettle_plug": { attributes: { unit_of_measurement: "kW", friendly_name: "Kettle plug" } },
    "sensor.dryer_plug": { attributes: { device_class: "power", friendly_name: "Dryer plug" } },
    "sensor.oven_energy": { attributes: { device_class: "energy", unit_of_measurement: "kWh" } },
    "switch.oven_plug": { attributes: { friendly_name: "Oven plug switch" } },
  };
  const heaterPlug: ApplianceInfo = { ...HEATER, teacher: { entity_id: "sensor.dryer_plug" } };
  const free = { ...OVEN, teacher: null };
  assert.deepEqual(sensorChoices(states, [free, heaterPlug], OVEN.key), [
    { id: "sensor.oven_plug_power", name: "Oven plug", suggested: true, flat: false },
    { id: "sensor.kettle_plug", name: "Kettle plug", suggested: false, flat: false },
  ]);
  // a power sensor stuck at 0 W (#79) comes last and cannot teach
  assert.deepEqual(sensorChoices(states, [free, heaterPlug], OVEN.key, new Set(["sensor.oven_plug_power"])), [
    { id: "sensor.kettle_plug", name: "Kettle plug", suggested: false, flat: false },
    { id: "sensor.oven_plug_power", name: "Oven plug", suggested: false, flat: true },
  ]);
  // a sensor of another appliance is not offered
  assert.deepEqual(
    sensorChoices(states, [free, heaterPlug], HEATER.key).map((x) => x.id),
    ["sensor.dryer_plug", "sensor.kettle_plug"],
  );
  assert.deepEqual(sensorChoices(undefined, [], OVEN.key), []);
});

test("teachingLines of a connected appliance (#79)", () => {
  const learned = {
    ...status().learned!,
    kind: "steady",
    power_w: 330,
    duration_s: 6000,
    source: "state",
    measured_kwh: 0.55,
    energy_kwh: 0.52,
    counter_ratio: 0.95,
    counter_kwh: 1.6,
    named_phases: [
      { state: "drying", power_w: 340, duration_s: 5400 },
      { state: "cooling", power_w: 110, duration_s: 480 },
    ],
    programs: [
      { program: "cotton", uses: 2, kind: "steady", power_w: 330, duration_s: 6000, energy_kwh: 0.5 },
      { program: "synthetic", uses: 1, kind: "steady", power_w: 300, duration_s: 4000, energy_kwh: 0.3 },
    ],
  };
  const dryer: ApplianceInfo = {
    ...HEATER,
    key: "load:sensor.dryer_state",
    teacher: { entity_id: "sensor.dryer_state", mode: "state", on_states: ["run"], program_entity: "select.dryer_program" },
  };
  const st = status({
    key: dryer.key,
    entity_id: "sensor.dryer_state",
    mode: "state",
    learned,
    program_entity: "select.dryer_program",
    program_recorded: false,
  });
  const lines = teachingLines(teachState(listing([st]), dryer) as never, t, info, (k) => k, () => "Dryer programme");
  assert.deepEqual(lines.slice(2, 6), [
    "Energy of a use: 0.52 kWh, by its counter (1.60 kWh counted, 95 % of the curve's measure)",
    "Phases: drying 340 W · cooling 110 W",
    "Programmes: cotton (2), synthetic (1)",
    "The programme (Dryer programme) is not kept by the recorder of Home Assistant: one signature is learned for all programmes. Record it to learn one per programme.",
  ]);
});

// a small appliance (#80): under the smallest appliance tracked, searched with what the curve shows of it
const TV_LEARNED = { ...status().learned!, band: "long", power_w: 93, duration_s: 7200, recognisable: false, visible: true };
const TEMPLATE = { power_w: 100, on_w: 101.4, off_w: 98.6, tol_w: 12, min_s: 2700, max_s: 16200, reactive_var: -38.6, runs: 6, seen: 5, both: 4 };
const BAR = { min_uses: 5, recall: 0.7, precision: 0.8 };
const smallEvaluation = (found: number, correct: number, detections: number) => ({
  uses: 6,
  found,
  detections,
  correct,
  precision: detections ? correct / detections : null,
  recall: found / 6,
  f1: null,
  energy_ratio: 1,
  inside_ratio: 0.92,
  outside_ratio: detections ? (detections - correct) / detections : 0,
});
const tv = (small: TeachingStatus["small"]): TeachingStatus =>
  status({ learned: TV_LEARNED, signature: null, evaluation: small?.evaluation ?? null, small });
const smallState = (s: TeachingStatus) => teachState(listing([s]), OVEN) as Extract<ReturnType<typeof teachState>, { kind: "learning" }>;

test("a small appliance: Finish only once its searches pass the bar", () => {
  const waiting = tv({ state: "learning", template: null, observed: 2, seen: 1, evaluated_days: 0, evaluation: null, bar: BAR });
  assert.equal(smallState(waiting).blocker, "small_learning");
  assert.deepEqual(teachingLines(smallState(waiting), t, info, (k) => k), [
    "6 days · 5 uses seen",
    "Learned: 93 W appliance, ~2 h",
    t("teach_small_experimental", { power: "93 W" }),
    "The curve showed 1 of 2 uses so far; it is searched for once it showed three.",
  ]);
  const learning = tv({ state: "learning", template: TEMPLATE, observed: 6, seen: 5, evaluated_days: 1, evaluation: { ...smallEvaluation(2, 2, 2), uses: 2 }, bar: BAR });
  const lines = teachingLines(smallState(learning), t, info, (k) => k);
  assert.equal(lines[3], "On the curve: about +101 W at its start and −99 W at its end (5 of 6 uses seen). Reactive power: -39 var.");
  assert.equal(lines[4], "Searched on the days after: 2 of 2 uses found, 2 of 2 detections right; 92 % of its energy found, 0 % that is not its own.");
  assert.equal(lines[5], "Finish is offered once 5 uses have been searched for (2 so far) and enough of them are found.");
  const ready = tv({ state: "ready", template: TEMPLATE, observed: 9, seen: 8, evaluated_days: 4, evaluation: smallEvaluation(6, 6, 6), bar: BAR });
  assert.equal(smallState(ready).blocker, null);
  assert.equal(teachingLines(smallState(ready), t, info, (k) => k).at(-1), t("teach_small_ready"));
  // ready, but its signature belongs to another appliance
  const owned = { ...ready, conflict: { id: "taught-100w", appliance: HEATER.key } };
  assert.equal(smallState(owned).blocker, "conflict");
  assert.equal(teachingLines(smallState(owned), t, info, () => HEATER.name).at(-1), "This signature already belongs to Water heater.");
});

test("a small appliance the curve cannot tell: keep the plug", () => {
  const noReactive = { ...TEMPLATE, reactive_var: null };
  const unreliable = tv({ state: "unreliable", template: noReactive, observed: 9, seen: 9, evaluated_days: 4, evaluation: smallEvaluation(6, 6, 12), bar: BAR });
  assert.equal(smallState(unreliable).blocker, "small_unreliable");
  const lines = teachingLines(smallState(unreliable), t, info, (k) => k);
  assert.match(lines[3], /Its reactive power is not read: nothing tells it from another appliance of the same power\.$/);
  assert.match(lines[4], /6 of 12 detections right; 92 % of its energy found, 50 % that is not its own\.$/);
  assert.equal(lines[5], t("teach_small_unreliable", { recall: "70 %", precision: "80 %" }));
  assert.match(lines[5], /Keep the plug as a sub-meter/);
  const unseen = tv({ state: "unseen", template: null, observed: 8, seen: 1, evaluated_days: 0, evaluation: null, bar: BAR });
  assert.equal(smallState(unseen).blocker, "small_unseen");
  assert.deepEqual(teachingLines(smallState(unseen), t, info, (k) => k).slice(2), [
    t("teach_small_experimental", { power: "93 W" }),
    t("teach_small_unseen"),
  ]);
  const fr = teachingLines(smallState(unreliable), translator("fr"), localeInfo(undefined, "fr", "UTC"), (k) => k);
  assert.match(fr[5], /Gardez la prise comme sous-compteur/);
  // before add-on 0.22.0 (no `small`): as before
  const old = status({ learned: TV_LEARNED, evaluation: null });
  assert.equal(smallState(old).blocker, "too_small");
});

test("a connected appliance learns by itself: Finish once the curve found enough of its uses (#142)", () => {
  const DRYER: ApplianceInfo = {
    key: "load:sensor.dryer_state",
    name: "Dryer",
    subentry_id: "s3",
    statistic_id: "energy_mapper:load_sensor_dryer_state_energy",
    power_w: 500,
    sources: [{ type: "switched_load", entity_id: "sensor.dryer_state" }],
    // started by the integration: no date
    teacher: { entity_id: "sensor.dryer_state", mode: "state", on_states: ["run"] },
  };
  const state = (extra: Partial<TeachingStatus> = {}) =>
    teachState(listing([status({ key: DRYER.key, entity_id: "sensor.dryer_state", mode: "state", min_found: 2, ...extra })]), DRYER) as Extract<
      ReturnType<typeof teachState>,
      { kind: "learning" }
    >;
  // found often enough: it can be finished, and nothing more is said
  assert.equal(state().blocker, null);
  assert.equal(teachingLines(state(), t, info, (k) => k).length, 3);
  // found once (a neighbour's use, maybe), or never: not yet, and the card says what happens meanwhile
  const once = state({ evaluation: { ...status().evaluation!, found: 1, recall: 0.2 } });
  assert.equal(once.blocker, "state_unfound");
  assert.deepEqual(teachingLines(once, t, info, (k) => k).slice(2), [
    "Found from the curve: 1 of 5 uses (recall 20 %), precision 80 %",
    t("teach_state_unfound", { needed: "2" }),
  ]);
  assert.equal(state({ evaluation: null }).blocker, "state_unfound");
  // a signature the curve cannot show (a load that ramps up): the same words, not "too low for the curve"
  const ramp = state({ learned: { ...status().learned!, recognisable: false, visible: false }, evaluation: null });
  assert.equal(ramp.blocker, "too_small");
  assert.deepEqual(teachingLines(ramp, t, info, (k) => k).slice(2), [t("teach_state_unfound", { needed: "2" })]);
  // owned by another appliance: said first
  assert.equal(state({ conflict: { id: "x", appliance: HEATER.key }, evaluation: null }).blocker, "conflict");
  // an add-on before 0.39.0 has no bar: as before
  assert.equal(state({ min_found: undefined, evaluation: null }).blocker, null);
  // a plug is not concerned
  const plug = teachState(listing([status({ min_found: 2, evaluation: null })]), OVEN);
  assert.equal(plug.kind === "learning" && plug.blocker, null);
  const fr = translator("fr");
  assert.match(fr("teach_state_unfound", { needed: "2" }), /reste mesuré par son état/);
  assert.match(fr("teach_state_not_recorded", { sensor: "État" }), /enregistreur/);
});

test("a signature that is other appliances' is not offered (#207)", () => {
  const shared = status({
    blocked: { reason: "shared", id: "short-700w" },
    learned: { ...status().learned!, band: "short", power_w: 676 },
    evaluation: { uses: 5, found: 4, detections: 23, correct: 4, precision: 0.174, recall: 0.8, f1: 0.29, energy_ratio: 4.2 },
  });
  const state = teachState(listing([shared]), OVEN) as Extract<ReturnType<typeof teachState>, { kind: "learning" }>;
  assert.equal(state.blocker, "shared");
  const lines = teachingLines(state, t, info, (k) => k);
  assert.equal(lines.at(-1), t("teach_shared", { power: "680 W" }));
  assert.ok(lines.at(-1)!.includes("Keep the plug as a sub-meter"));
  // the figures stay: they say why
  assert.ok(lines.some((l) => l.includes("4 of 5 uses")));
  const byState = teachingLines(teachState(listing([{ ...shared, mode: "state", min_found: 2 }]), OVEN) as never, t, info, (k) => k);
  assert.equal(byState.at(-1), t("teach_shared_state", { power: "680 W" }));
  const unproven = status({ blocked: { reason: "unproven", id: "medium-2400w" }, evaluation: { ...status().evaluation!, found: 0, correct: 0 } });
  const waiting = teachState(listing([unproven]), OVEN) as Extract<ReturnType<typeof teachState>, { kind: "learning" }>;
  assert.equal(waiting.blocker, "unproven");
  assert.equal(teachingLines(waiting, t, info, (k) => k).at(-1), t("teach_unproven", { power: "2.4 kW" }));
  // a conflict is said first; an older add-on has no such field
  const owned = status({ conflict: { id: "x", appliance: HEATER.key }, blocked: { reason: "shared", id: "x" } });
  assert.equal((teachState(listing([owned]), OVEN) as { blocker: string }).blocker, "conflict");
  assert.equal((teachState(listing([status({ blocked: null })]), OVEN) as { blocker: string | null }).blocker, null);
  const fr = translator("fr");
  assert.ok(fr("teach_shared", { power: "680 W" }).includes("sous-compteur"));
  assert.ok(fr("teach_unproven", { power: "680 W" }).includes("Terminer"));
});

test("Finish with a signature nothing can confirm is cautioned (#212)", () => {
  // a plug, no registry signature of its power, none of its uses found
  const lone = status({
    signature: { id: "medium-2400w", in_registry: false, linked: false },
    evaluation: { uses: 5, found: 0, detections: 0, correct: 0, precision: null, recall: 0, f1: null, energy_ratio: null },
  });
  const state = teachState(listing([lone]), OVEN) as Extract<ReturnType<typeof teachState>, { kind: "learning" }>;
  // a caution, not a blocker: Finish stays offered
  assert.equal(state.blocker, null);
  assert.equal(state.caution, "unbindable");
  const lines = teachingLines(state, t, info, (k) => k);
  assert.equal(lines.at(-1), t("teach_unbindable", { power: "2.4 kW" }));
  assert.ok(lines.at(-1)!.includes("sub-meter"));
  // one of its uses found: a cluster holding it can be shown to be the appliance's
  const found = status({ signature: lone.signature, evaluation: { ...lone.evaluation!, found: 1, correct: 1, detections: 1 } });
  assert.equal((teachState(listing([found]), OVEN) as { caution: string | null }).caution, null);
  // a registry signature of its power: #207's blockers decide, no caution
  const known = status({ evaluation: lone.evaluation });
  assert.equal((teachState(listing([known]), OVEN) as { caution: string | null }).caution, null);
  // an operation state keeps giving its runs; a multi-phase one is recognised by its template
  const state2 = teachState(listing([{ ...lone, mode: "state" }]), OVEN) as { blocker: string | null; caution: string | null };
  assert.equal(state2.caution, null);
  const cycle = status({ ...lone, learned: { ...lone.learned!, kind: "multiphase" } });
  assert.equal((teachState(listing([cycle]), OVEN) as { caution: string | null }).caution, null);
  // nothing learned: the blocker, no caution
  assert.equal((teachState(listing([status({ ...lone, learned: null })]), OVEN) as { caution: string | null }).caution, null);
  const fr = translator("fr");
  assert.ok(fr("teach_unbindable", { power: "2,4 kW" }).includes("sous-compteur"));
  assert.ok(fr("teach_finish_unbindable", { name: "Four", sensor: "Prise" }).includes("sous-compteur"));
  assert.ok(t("teach_finish_unbindable", { name: "Oven", sensor: "Plug" }).includes("sub-meter"));
});
