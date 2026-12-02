import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import {
  assignColors,
  categorySeries,
  maxPowerTime,
  splitParts,
  dayEntries,
  dayPresets,
  type DayStats,
  DEVICE_ROWS,
  expandSubmeters,
  peakParts,
  hourProfile,
  neighbourDay,
  peakPartName,
  peakWindow,
  registryName,
  seriesValue,
  signatureNames,
  stackSeries,
  statsDays,
  summary,
  unexplainedShare,
  seriesPeriods,
  timeSpan,
  usageDetail,
  usageRows,
  type UsageRow,
} from "../src/data.ts";
import { localeInfo } from "../src/format.ts";
import { translator } from "../src/i18n.ts";
import type { Peak, Registry, Report, SubmeterDetail } from "../src/types.ts";

function report(): Report {
  return {
    day: "2027-03-09",
    start: 1000,
    end: 1000 + 86400,
    energy_kwh: {
      house: 10,
      grid_import: 8,
      grid_export: 1,
      pv: 3,
      submetered: 2,
      base: 4,
      other: 0.5,
      base_w: 170,
      known: { "Water heater": 2.4 },
      signatures: { "short-2000w": 0.6, "short-2050w": 0.2, "cyc-1500w": 0.3 },
    },
    max_house_w: 4200,
    peak_threshold_w: 3500,
    curve: [
      {
        t: 1000,
        house: 4000,
        grid: 4000,
        pv: 0,
        submetered: 500,
        base: 170,
        other: 30,
        known: { "Water heater": 2400 },
        signatures: { "short-2000w": 600, "short-2050w": 300 },
      },
    ],
    peaks: [],
    signatures: [
      { id: "short-2000w", kind: "steady", band: "short", power_w: 2000, count: 2, duration_s: 120, energy_kwh: 0.6, registry_id: "short-2000w" },
      // two daily clusters matched to the same registry signature
      { id: "short-2050w", kind: "steady", band: "short", power_w: 2050, count: 1, duration_s: 120, energy_kwh: 0.2, registry_id: "short-2000w" },
      { id: "cyc-1500w", kind: "cycling", band: "session", power_w: 1500, count: 1, duration_s: 900, energy_kwh: 0.3, registry_id: null },
    ],
    known_loads: [],
    config: { pv_entity: "sensor.solar_power" },
  };
}

const registry: Registry = {
  signatures: [
    {
      id: "short-2000w", kind: "steady", band: "short", label: "Kettle", power_w: 2000, duration_s: 120,
      on_s: null, period_s: null, duty: null, weight: 3, count: 3, days_seen: 3, per_week: 3,
      first_seen: "2027-03-01", last_seen: "2027-03-09", hours: [], energy_kwh: 1,
    },
  ],
  switched_loads: [],
  peak: null,
};

test("stack order: base, sub-meters, switched loads, signatures by energy, other", () => {
  const stack = stackSeries(report(), null);
  assert.deepEqual(
    stack.map((s) => s.id),
    ["base", "submetered", "known:Water heater", "sig:short-2000w", "sig:cyc-1500w", "other"],
  );
  const kettle = stack.find((s) => s.id === "sig:short-2000w")!;
  assert.deepEqual(kettle.keys, ["short-2000w", "short-2050w"]);
  assert.ok(Math.abs(kettle.energy_kwh - 0.8) < 1e-9);
});

test("series values sum the daily clusters of a registry signature", () => {
  const r = report();
  const stack = stackSeries(r, null);
  const values = Object.fromEntries(stack.map((s) => [s.id, seriesValue(r.curve[0], s)]));
  assert.deepEqual(values, {
    base: 170,
    submetered: 500,
    "known:Water heater": 2400,
    "sig:short-2000w": 900,
    "sig:cyc-1500w": 0,
    other: 30,
  });
});

test("no sub-meter series without sub-metered energy", () => {
  const r = report();
  r.energy_kwh.submetered = 0;
  r.curve[0].submetered = 0;
  assert.ok(!stackSeries(r, null).some((s) => s.id === "submetered"));
});

test("estimated devices are a series of their own, apart from the measured ones", () => {
  const r = report();
  r.energy_kwh.estimated = 0.5;
  r.curve[0].estimated = 200;
  const stack = stackSeries(r, null);
  const measured = stack.find((s) => s.id === "submetered");
  const estimated = stack.find((s) => s.id === "estimated");
  assert.ok(measured && estimated);
  assert.equal(measured.energy_kwh, r.energy_kwh.submetered - 0.5);
  assert.equal(estimated.energy_kwh, 0.5);
  assert.equal(seriesValue(r.curve[0], measured) + seriesValue(r.curve[0], estimated), r.curve[0].submetered);
  const s = summary(r);
  assert.equal(s.submetered + s.estimated, r.energy_kwh.submetered);
});

test("older reports without estimated energy: everything measured", () => {
  const stack = stackSeries(report(), null);
  assert.ok(!stack.some((s) => s.id === "estimated"));
  assert.equal(summary(report()).estimated, 0);
});

test("signature names: registry label, else registry id, else daily id", () => {
  const names = signatureNames(report(), registry);
  assert.equal(names.get("short-2050w"), "Kettle");
  assert.equal(names.get("cyc-1500w"), "cyc-1500w");
  assert.equal(signatureNames(report(), null).get("short-2050w"), "short-2000w");
  assert.equal(stackSeries(report(), registry).find((s) => s.id === "sig:short-2000w")!.name, "Kettle");
});

test("signature names with a namer: provisional name of the unnamed ones", () => {
  const namer = (s: { power_w?: number | null; kind?: string | null; hours?: number[] | null }) =>
    `${s.kind}:${s.power_w}:${s.hours ? "h" : "-"}`;
  const r = report();
  r.signatures.push({ id: "?", kind: "steady", band: "", power_w: 0, count: 1, duration_s: 0, energy_kwh: 0, registry_id: null });
  const reg: Registry = {
    ...registry,
    signatures: [...registry.signatures, { ...registry.signatures[0], id: "cyc-1500w", kind: "cycling", label: null, power_w: 1500, hours: [1] }],
  };
  const names = signatureNames(r, reg, namer);
  assert.equal(names.get("short-2050w"), "Kettle");
  assert.equal(names.get("?"), "?");
  // no registry match: built from the daily signature (no hours)
  assert.equal(signatureNames(r, registry, namer).get("cyc-1500w"), "cycling:1500:-");
  const r2 = report();
  r2.signatures[2].registry_id = "cyc-1500w";
  assert.equal(signatureNames(r2, reg, namer).get("cyc-1500w"), "cycling:1500:h");
  const stack = stackSeries(r2, reg, namer);
  assert.equal(stack.find((s) => s.id === "sig:cyc-1500w")!.ref, "cyc-1500w");
  assert.equal(stack.find((s) => s.id === "sig:short-2000w")!.ref, undefined);
  assert.equal(registryName(reg.signatures[1], namer), "cycling:1500:h");
  assert.equal(registryName(reg.signatures[1]), "cyc-1500w");
  assert.equal(registryName(reg.signatures[0], namer), "Kettle");
});

test("peak part names", () => {
  const namer = (s: { power_w?: number | null }) => `p${s.power_w}`;
  const r = report();
  const part = (name: string, registry_id: string | null) => ({ kind: "signature", name, power_w: 1, registry_id });
  assert.equal(peakPartName(part("short-2050w", "short-2000w"), r, registry, namer), "Kettle");
  assert.equal(peakPartName(part("cyc-1500w", null), r, registry, namer), "p1500");
  assert.equal(peakPartName(part("cyc-1500w", null), r, registry), "cyc-1500w");
  assert.equal(peakPartName(part("?", null), r, registry, namer), "?");
  assert.equal(peakPartName(part("gone", "gone-1"), r, null, namer), "gone-1");
});

test("summary totals", () => {
  const s = summary(report());
  assert.equal(s.known, 2.4);
  assert.ok(Math.abs(s.signatures - 1.1) < 1e-9);
  assert.equal(s.base_w, 170);
  assert.equal(s.has_pv, true);
  const r = report();
  r.config = {};
  r.energy_kwh.pv = 0;
  r.energy_kwh.grid_export = 0;
  assert.equal(summary(r).has_pv, false);
});

test("colours are stable per id and distinct within a chart", () => {
  const candidates = [1, 2, 3, 4, 5];
  const a = assignColors(["sig:a", "sig:b", "known:c"], candidates);
  const b = assignColors(["known:c", "sig:b", "sig:a"], candidates);
  assert.deepEqual([...a.entries()].sort(), [...b.entries()].sort());
  assert.equal(new Set(a.values()).size, 3);
  for (const v of a.values()) assert.ok(candidates.includes(v));
  // more series than colours: every id still gets one
  const many = assignColors(["a", "b", "c", "d", "e", "f", "g"], [7, 8]);
  assert.equal(many.size, 7);
  assert.equal(assignColors(["a"], []).size, 0);
});

test("peak window stays inside the day", () => {
  const peak: Peak = { start: 1100, end: 1200, max_ts: 1150, house_w: 4000, grid_w: 4000, pv_w: 0, parts: [], unexplained_w: 1000 };
  assert.deepEqual(peakWindow(peak, 1000, 90000, 600), [1000 * 1000, 1800 * 1000]);
  assert.equal(unexplainedShare(peak), 0.25);
  assert.equal(unexplainedShare({ ...peak, unexplained_w: -50 }), 0);
  assert.equal(unexplainedShare({ ...peak, house_w: 0 }), 0);
});

test("days: newest first, summaries flagged, neighbours", () => {
  const entries = dayEntries({ days: ["2027-03-08", "2027-03-09"], summary_days: ["2027-01-02"] });
  assert.deepEqual(entries, [
    { day: "2027-03-09", summary: false },
    { day: "2027-03-08", summary: false },
    { day: "2027-01-02", summary: true },
  ]);
  assert.equal(neighbourDay(entries, "2027-03-08", -1), "2027-01-02");
  assert.equal(neighbourDay(entries, "2027-03-08", 1), "2027-03-09");
  assert.equal(neighbourDay(entries, "2027-03-09", 1), null);
  assert.equal(neighbourDay(entries, "2027-01-02", -1), null);
  assert.deepEqual(dayEntries(null), []);
});

test("hour profile is scaled to the busiest hour", () => {
  const p = hourProfile([0, 2, 4]);
  assert.equal(p.length, 24);
  assert.deepEqual(p.slice(0, 4), [0, 0.5, 1, 0]);
  assert.deepEqual(hourProfile(undefined), Array(24).fill(0));
});

test("the synthetic sample report is consistent with the stack", () => {
  const url = new URL("../dev/sample/report-2027-03-09.json", import.meta.url);
  const r = expandSubmeters(JSON.parse(readFileSync(url, "utf8")) as Report);
  const stack = stackSeries(r, null);
  // the plugs and the estimate of the sample, one series each (#64)
  assert.deepEqual(
    stack.filter((x) => x.entity_id).map((x) => [x.name, x.kind]),
    [
      ["Heat pump", "submetered"],
      ["Desk", "submetered"],
      ["Living room lights", "estimated"],
      ["Television", "submetered"],
    ],
  );
  for (const p of r.curve) {
    const total = stack.reduce((a, s) => a + seriesValue(p, s), 0);
    // the stack explains the house load (sub-meters can exceed it by noise)
    assert.ok(Math.abs(total - Math.max(p.house, p.submetered)) <= stack.length, `${p.t}: ${total} vs ${p.house}`);
  }
});

test("stats days: the available days of the last 30, before today", () => {
  const entries = dayEntries({ days: ["2027-03-09", "2027-03-10"], summary_days: ["2027-01-02", "2027-02-10"] });
  assert.deepEqual(statsDays(entries, "2027-03-10"), ["2027-03-09", "2027-02-10"]);
});

test("day picker presets", () => {
  const s = (house_kwh: number, notable_peaks = 0): DayStats => ({
    house_kwh,
    max_house_w: null,
    notable_peaks,
    last_notable: null,
  });
  const stats = {
    "2027-01-01": s(99, 3), // older than 30 days
    "2027-03-01": s(30, 1),
    "2027-03-05": s(25, 2),
    "2027-03-08": s(12),
    "2027-03-10": s(80, 1), // today: not over
  };
  assert.deepEqual(dayPresets("2027-03-10", stats), [
    { key: "yesterday", day: "2027-03-09" },
    { key: "day_before_yesterday", day: "2027-03-08" },
    { key: "highest_consumption", day: "2027-03-01" },
    { key: "last_notable_peak", day: "2027-03-05" },
  ]);
  assert.deepEqual(
    dayPresets("2027-03-10", {}).map((p) => p.key),
    ["yesterday", "day_before_yesterday"],
  );
});

const near = (a: number, b: number) => assert.ok(Math.abs(a - b) < 1e-9, `${a} != ${b}`);

test("split bar: switched loads and labelled signatures are named, the others to name", () => {
  const parts = splitParts(report(), registry);
  assert.deepEqual(parts.map((p) => p.key), ["base", "measured", "named", "to_name", "other"]);
  const kwh = Object.fromEntries(parts.map((p) => [p.key, p.energy_kwh]));
  near(kwh.base, 4);
  near(kwh.measured, 2);
  near(kwh.named, 2.4 + 0.8); // water heater + kettle (two daily clusters)
  near(kwh.to_name, 0.3);
  near(kwh.other, 0.5);
  near(parts.reduce((a, p) => a + p.share, 0), 1);
  near(parts.find((p) => p.key === "base")!.share, 4 / 10);
});

test("split bar: without registry every signature is still to name", () => {
  const kwh = Object.fromEntries(splitParts(report(), null).map((p) => [p.key, p.energy_kwh]));
  near(kwh.named, 2.4);
  near(kwh.to_name, 1.1);
});

test("split bar: a signature merged into an appliance is named", () => {
  const reg: Registry = {
    ...registry,
    signatures: [{ ...registry.signatures[0], id: "cyc-1500w", label: null, appliance: "dishwasher" }],
  };
  const kwh = Object.fromEntries(splitParts(report(), reg).map((p) => [p.key, p.energy_kwh]));
  near(kwh.named, 2.4 + 0.3);
});

test("split bar: estimated apart, older reports all measured", () => {
  const r = report();
  r.energy_kwh.estimated = 0.5;
  const kwh = Object.fromEntries(splitParts(r, registry).map((p) => [p.key, p.energy_kwh]));
  near(kwh.measured, 1.5);
  near(kwh.estimated, 0.5);
  assert.ok(!splitParts(report(), registry).some((p) => p.key === "estimated"));
});

test("split bar: an empty day has no part", () => {
  const r = report();
  r.energy_kwh = { ...r.energy_kwh, base: 0, submetered: 0, other: 0, known: {}, signatures: {} };
  r.curve = [];
  r.signatures = [];
  assert.deepEqual(splitParts(r, null), []);
});

test("series of a category, to highlight them in the chart", () => {
  const stack = stackSeries(report(), registry);
  assert.deepEqual(categorySeries(stack, "named", registry), ["known:Water heater", "sig:short-2000w"]);
  assert.deepEqual(categorySeries(stack, "to_name", registry), ["sig:cyc-1500w"]);
  assert.deepEqual(categorySeries(stack, "measured", registry), ["submetered"]);
});

test("time of the highest power: curve maximum, else the highest peak", () => {
  const r = report();
  r.curve.push({ ...r.curve[0], t: 1060, house: 4200 });
  assert.equal(maxPowerTime(r), 1060);
  r.curve = [];
  r.peaks = [
    { start: 2000, end: 2100, max_ts: 2050, house_w: 3600, grid_w: 0, pv_w: 0, parts: [], unexplained_w: 0 },
    { start: 5000, end: 5200, max_ts: 5100, house_w: 4200, grid_w: 0, pv_w: 0, parts: [], unexplained_w: 0 },
  ];
  assert.equal(maxPowerTime(r), 5100);
  r.peaks = [];
  assert.equal(maxPowerTime(r), null);
});

// -- "What used energy" (#50) -------------------------------------------------

const en = localeInfo({ language: "en", number_format: "language", time_format: "24", time_zone: "server" }, "en", "UTC");
const fr = localeInfo({ language: "fr", number_format: "language", time_format: "24", time_zone: "server" }, "fr", "UTC");
const tEn = translator("en");
const tFr = translator("fr");

/** A day of 6 curve points one minute apart, from 08:00 UTC. */
function usageReport(): Report {
  const r = report();
  const t0 = Date.UTC(2027, 2, 9, 8, 0) / 1000;
  const heater = [2400, 2400, 0, 0, 2400, 0];
  const kettle = [0, 900, 900, 0, 0, 0];
  r.curve = heater.map((w, i) => ({
    t: t0 + i * 60,
    house: 3000,
    grid: 3000,
    pv: 0,
    submetered: i < 3 ? 500 : 0,
    base: 170,
    other: 30,
    known: { "Water heater": w },
    signatures: { "short-2000w": kettle[i] },
  }));
  r.known_loads = [
    { name: "Water heater", entity_id: "switch.heater", power_w: 2400, transitions: 4, matched: 4, inverted: false, on_s: 180 },
  ];
  r.activations = [
    { start: t0 + 60, end: t0 + 120, power_w: 2000, cycling: false, signature: "short-2000w", registry_id: "short-2000w" },
    { start: t0 + 150, end: t0 + 180, power_w: 2050, cycling: false, signature: "short-2050w", registry_id: "short-2000w" },
    { start: t0 + 3600, end: t0 + 7200, power_w: 1500, cycling: true, signature: "cyc-1500w", registry_id: null },
  ];
  return r;
}

test("usage rows: by energy, the unexplained rest last, with the chart series ids", () => {
  const rows = usageRows(usageReport(), registry);
  assert.deepEqual(
    rows.map((r) => r.id),
    ["base", "known:Water heater", "submetered", "sig:short-2000w", "sig:cyc-1500w", "other"],
  );
  assert.equal(rows[0].ratio, 1);
  assert.equal(rows[1].ratio, 2.4 / 4);
  const base = rows[0];
  assert.equal(base.power_w, 170);
  assert.equal(base.span, null);
});

test("usage rows: empty series are left out", () => {
  const r = usageReport();
  r.energy_kwh.other = 0;
  r.energy_kwh.known = { "Water heater": 0 };
  const ids = usageRows(r, registry).map((x) => x.id);
  assert.ok(!ids.includes("other"));
  assert.ok(!ids.includes("known:Water heater"));
});

test("usage rows: signatures count their activations and span them", () => {
  const r = usageReport();
  const rows = usageRows(r, registry);
  const t0 = r.curve[0].t;
  const kettle = rows.find((x) => x.id === "sig:short-2000w")!;
  // two daily clusters matched to the same registry signature
  assert.equal(kettle.runs, 2);
  assert.deepEqual(kettle.span, [t0 + 60, t0 + 180]);
  assert.equal(kettle.unnamed, false);
  assert.equal(kettle.registry_id, "short-2000w");
  const cyc = rows.find((x) => x.id === "sig:cyc-1500w")!;
  assert.equal(cyc.cycling, true);
  assert.equal(cyc.unnamed, true);
  // no registry match: nothing to review
  assert.equal(cyc.registry_id, null);
});

test("usage rows: without activations, the daily counts and the curve", () => {
  const r = usageReport();
  delete r.activations;
  const rows = usageRows(r, registry);
  const t0 = r.curve[0].t;
  const kettle = rows.find((x) => x.id === "sig:short-2000w")!;
  assert.equal(kettle.runs, 3);
  assert.deepEqual(kettle.span, [t0 + 60, t0 + 180]);
  assert.equal(rows.find((x) => x.id === "sig:cyc-1500w")!.cycling, true);
});

test("usage rows: a merged signature is named", () => {
  const r = usageReport();
  const merged: Registry = {
    ...registry,
    signatures: [...registry.signatures, { ...registry.signatures[0], id: "cyc-1500w", label: null, appliance: "heater" }],
  };
  r.signatures[2].registry_id = "cyc-1500w";
  assert.equal(usageRows(r, merged).find((x) => x.id === "sig:cyc-1500w")!.unnamed, false);
});

test("usage rows: switched loads count their on periods in the curve", () => {
  const r = usageReport();
  const heater = usageRows(r, registry).find((x) => x.id === "known:Water heater")!;
  assert.equal(heater.runs, 2);
  assert.equal(heater.on_s, 180);
  const t0 = r.curve[0].t;
  assert.deepEqual(heater.span, [t0, t0 + 300]);
});

test("series periods: a gap in the curve ends a period", () => {
  const r = usageReport();
  r.curve.splice(1, 1); // the minute 08:01 is missing
  r.curve.forEach((p) => (p.known["Water heater"] = 2400));
  const series = stackSeries(r, null).find((s) => s.id === "known:Water heater")!;
  const t0 = r.curve[0].t;
  assert.deepEqual(seriesPeriods(r.curve, series), [
    [t0, t0 + 60],
    [t0 + 120, t0 + 360],
  ]);
});

const row = (over: Partial<UsageRow>): UsageRow => ({
  id: "x",
  kind: "signature",
  name: "x",
  energy_kwh: 1,
  ratio: 1,
  unnamed: false,
  registry_id: null,
  runs: null,
  cycling: false,
  estimated: null,
  span: null,
  on_s: null,
  power_w: null,
  ...over,
});

test("usage detail texts", () => {
  const span: [number, number] = [Date.UTC(2027, 2, 9, 19, 2) / 1000, Date.UTC(2027, 2, 9, 19, 53) / 1000];
  assert.equal(usageDetail(row({ runs: 1, span }), tEn, en), "1 run · 19:02 – 19:53");
  assert.equal(usageDetail(row({ runs: 4, span }), tFr, fr), "4 fois · 19:02 – 19:53");
  assert.equal(
    usageDetail(row({ runs: 2, span, unnamed: true, cycling: true }), tEn, en),
    "to name · in cycles · 19:02 – 19:53",
  );
  assert.equal(usageDetail(row({ kind: "known", runs: 2, on_s: 8700, span }), tEn, en), "2 runs · on for 2 h 25");
  assert.equal(usageDetail(row({ kind: "known", runs: 1, span }), tFr, fr), "1 fois · 19:02 – 19:53");
  assert.equal(usageDetail(row({ kind: "submetered", span }), tFr, fr), "mesuré · 19:02 – 19:53");
  assert.equal(usageDetail(row({ kind: "estimated" }), tEn, en), "estimated");
  assert.equal(usageDetail(row({ kind: "base", power_w: 221 }), tFr, fr), "221 W en permanence");
  assert.equal(usageDetail(row({ kind: "base" }), tEn, en), "");
  assert.equal(usageDetail(row({ kind: "other" }), tEn, en), "");
  // a cold appliance (#89): the part of its energy that is an estimate is said
  assert.equal(
    usageDetail(row({ runs: 34, cycling: true, unnamed: true, estimated: 0.224 }), tEn, en),
    "to name · in cycles · 22 % estimated",
  );
  assert.equal(usageDetail(row({ runs: 34, cycling: true, estimated: 0.224 }), tFr, fr), "en cycles · 22 % estimé");
  assert.equal(usageDetail(row({ runs: 34, cycling: true, estimated: 0.001 }), tEn, en), "in cycles");
});

test("usage rows: a cold appliance runs in cycles, a part of its energy estimated", () => {
  const r = usageReport();
  for (const p of r.curve) p.signatures = { ...p.signatures, "cold-80w": 17 };
  r.energy_kwh.signatures = { ...r.energy_kwh.signatures, "cold-80w": 0.4 };
  r.signatures = [
    ...r.signatures,
    { id: "cold-80w", kind: "cold", band: "cold", power_w: 79, count: 34, duration_s: 540, energy_kwh: 0.4, estimated_kwh: 0.1, registry_id: "cold-80w" },
  ];
  const cold = usageRows(r, registry).find((x) => x.id === "sig:cold-80w")!;
  assert.equal(cold.cycling, true);
  assert.equal(cold.runs, 34);
  assert.equal(cold.estimated, 0.25);
  assert.equal(cold.unnamed, true);
  assert.equal(cold.registry_id, "cold-80w");
  // the other rows have no estimated part
  assert.deepEqual([...new Set(usageRows(r, registry).filter((x) => x.id !== "sig:cold-80w").map((x) => x.estimated))], [null]);
});

test("time span: one time for the same minute", () => {
  const t = Date.UTC(2027, 2, 9, 7, 10) / 1000;
  assert.equal(timeSpan([t, t + 20], en), "07:10");
  assert.equal(timeSpan([t, t + 600], en), "07:10 – 07:20");
});

// -- one row per measured or estimated device (#64) -------------------------

const H8 = Date.UTC(2027, 2, 9, 8, 0) / 1000;

/** Ten minutes from 08:00 with a television on a plug (1 W of standby, 100 W
 * from 08:02 to 08:06), a dryer on another (2 kW from 08:04 to 08:08) and
 * lights whose power is estimated (60 W all along). */
function devicesReport(): Report {
  const r = report();
  r.start = H8;
  r.end = H8 + 86400;
  r.curve_step_s = 60;
  const tv = (i: number) => (i >= 2 && i < 6 ? 100 : 1);
  const dryer = (i: number) => (i >= 4 && i < 8 ? 2000 : 0);
  r.curve = Array.from({ length: 10 }, (_, i) => ({
    t: H8 + i * 60,
    house: 3000,
    grid: 3000,
    pv: 0,
    submetered: tv(i) + dryer(i) + 60,
    estimated: 60,
    base: 170,
    other: 30,
    known: {},
    signatures: {},
  }));
  r.energy_kwh = { ...r.energy_kwh, submetered: 0.146, estimated: 0.01, known: {}, signatures: {} };
  r.signatures = [];
  r.submeters = [
    { entity_id: "sensor.tv_plug_power", name: "Television", estimated: false, energy_kwh: 0.007, power: [[0, 1], [2, 100], [6, 1]] },
    { entity_id: "sensor.dryer_plug_power", name: "Dryer", estimated: false, energy_kwh: 0.133, power: [[4, 2000], [8, 0]] },
    { entity_id: "sensor.lights_power", name: "Lights", estimated: true, energy_kwh: 0.01, power: [[0, 60]] },
  ];
  return r;
}

test("devices: the power of each device at each point, from its changes", () => {
  const r = expandSubmeters(devicesReport());
  assert.deepEqual(r.curve.map((p) => p.sub![0]), [1, 1, 100, 100, 100, 100, 1, 1, 1, 1]);
  assert.deepEqual(r.curve.map((p) => p.sub![1]), [0, 0, 0, 0, 2000, 2000, 2000, 2000, 0, 0]);
  assert.deepEqual(r.curve.map((p) => p.sub![2]), Array(10).fill(60));
  assert.equal(expandSubmeters(r), r); // already done
  // a report without the detail (older add-on), or without its curve: as it is
  const old = report();
  assert.equal(expandSubmeters(old), old);
  const pruned = { ...devicesReport(), curve: [] };
  assert.equal(expandSubmeters(pruned), pruned);
});

test("devices: the changes are kept with a tolerance, the stack still adds up", () => {
  const r = devicesReport();
  // the add-on kept 2000 W; the curve has 2040 W that minute for the plugs
  r.curve[5].submetered = 2040 + 100 + 60;
  // a minute missing in the curve, and no step given (60 s)
  r.curve.splice(3, 1);
  delete r.curve_step_s;
  const e = expandSubmeters(r);
  const at = e.curve.find((p) => p.t === H8 + 5 * 60)!;
  near(at.sub![0] + at.sub![1], 2140);
  near(at.sub![1] / at.sub![0], 20);
  assert.equal(at.sub![2], 60);
  assert.deepEqual(e.curve.map((p) => Math.round(p.sub![0])), [1, 1, 100, 100, 102, 1, 1, 1, 1]);
  const stack = stackSeries(e, null);
  for (const p of e.curve) {
    near(stack.filter((s) => s.devices).reduce((n, s) => n + seriesValue(p, s), 0), p.submetered);
  }
});

test("devices: one series and one row each, instead of the aggregated ones", () => {
  const r = expandSubmeters(devicesReport());
  const stack = stackSeries(r, null);
  assert.deepEqual(
    stack.map((s) => s.id),
    ["base", "sub:sensor.dryer_plug_power", "sub:sensor.lights_power", "sub:sensor.tv_plug_power", "other"],
  );
  assert.deepEqual(stack.slice(1, 4).map((s) => s.kind), ["submetered", "estimated", "submetered"]);
  const rows = usageRows(r, null).filter((x) => x.kind === "submetered" || x.kind === "estimated");
  assert.deepEqual(rows.map((x) => [x.name, x.energy_kwh, x.entity_id]), [
    ["Dryer", 0.133, "sensor.dryer_plug_power"],
    ["Lights", 0.01, "sensor.lights_power"],
    ["Television", 0.007, "sensor.tv_plug_power"],
  ]);
  const [dryer, lights, tv] = rows;
  assert.deepEqual(dryer.span, [H8 + 240, H8 + 480]);
  assert.equal(dryer.runs, 1);
  assert.equal(dryer.devices, null);
  // the standby of the television is not a run
  assert.deepEqual(tv.span, [H8 + 120, H8 + 360]);
  assert.deepEqual(lights.span, [H8, H8 + 600]);
  assert.equal(usageDetail(dryer, tEn, en), "measured · 1 run · 08:04 – 08:08");
  assert.equal(usageDetail(lights, tFr, en), "estimé · 1 fois · 08:00 – 08:10");
  // the split bar and its categories are those of the aggregated report
  const kwh = Object.fromEntries(splitParts(r, null).map((p) => [p.key, p.energy_kwh]));
  near(kwh.measured, 0.14);
  near(kwh.estimated, 0.01);
  assert.deepEqual(categorySeries(stack, "measured", null), ["sub:sensor.dryer_plug_power", "sub:sensor.tv_plug_power"]);
  assert.deepEqual(categorySeries(stack, "estimated", null), ["sub:sensor.lights_power"]);
});

test("devices: a summary (curve pruned) still has one row each", () => {
  const r = devicesReport();
  r.curve = [];
  r.curve_pruned = true;
  r.submeters = r.submeters!.map(({ power: _, ...m }) => m);
  const rows = usageRows(expandSubmeters(r), null).filter((x) => x.entity_id);
  assert.deepEqual(rows.map((x) => x.name), ["Dryer", "Lights", "Television"]);
  assert.equal(rows[0].span, null);
  assert.equal(usageDetail(rows[0], tEn, en), "measured");
});

test("devices: beyond the largest ones, folded per kind", () => {
  const r = devicesReport();
  const many: SubmeterDetail[] = Array.from({ length: DEVICE_ROWS + 4 }, (_, i) => ({
    entity_id: `sensor.plug_${i}_power`,
    name: `Plug ${i}`,
    // the three smallest: two measured, one estimated; and one that drew nothing
    estimated: i === DEVICE_ROWS + 2,
    energy_kwh: i === DEVICE_ROWS + 3 ? 0 : 2 - i * 0.1,
    power: i === DEVICE_ROWS + 3 ? [] : [[0, 100 - i]],
  }));
  r.submeters = many;
  r.curve.forEach((p) => {
    p.estimated = 100 - (DEVICE_ROWS + 2);
    p.submetered = many.slice(0, DEVICE_ROWS + 3).reduce((n, _, i) => n + 100 - i, 0);
  });
  const e = expandSubmeters(r);
  const stack = stackSeries(e, null).filter((s) => s.devices);
  assert.equal(stack.length, DEVICE_ROWS + 2);
  assert.deepEqual(stack.slice(0, DEVICE_ROWS).map((s) => s.name), many.slice(0, DEVICE_ROWS).map((m) => m.name));
  const fold = stack[DEVICE_ROWS];
  // the two small measured ones, under the id (and colour) of the aggregated series
  assert.equal(fold.id, "submetered");
  assert.equal(fold.entity_id, undefined);
  assert.deepEqual(fold.devices, [DEVICE_ROWS, DEVICE_ROWS + 1]);
  near(fold.energy_kwh, many[DEVICE_ROWS].energy_kwh + many[DEVICE_ROWS + 1].energy_kwh);
  near(seriesValue(e.curve[0], fold), 100 - DEVICE_ROWS + 100 - DEVICE_ROWS - 1);
  // a fold of one device is that device
  assert.equal(stack[DEVICE_ROWS + 1].id, `sub:sensor.plug_${DEVICE_ROWS + 2}_power`);
  assert.equal(stack[DEVICE_ROWS + 1].kind, "estimated");
  const row = usageRows(e, null).find((x) => x.id === "submetered")!;
  assert.equal(row.devices, 2);
  assert.equal(row.entity_id, null);
  assert.equal(usageDetail(row, tEn, en), "2 devices · measured · 08:00 – 08:10");
  assert.equal(usageDetail(row, tFr, en), "2 appareils · mesuré · 08:00 – 08:10");
});

test("devices: the parts of a peak, one per named device", () => {
  const peak: Peak = {
    start: H8, end: H8 + 60, max_ts: H8, house_w: 4000, grid_w: 4000, pv_w: 0, unexplained_w: 0,
    parts: [
      {
        kind: "submetered", name: "submetered", power_w: 2300,
        devices: [
          { entity_id: "sensor.dryer_plug_power", name: "Dryer", power_w: 2000 },
          { entity_id: "sensor.tv_plug_power", name: "Television", power_w: 100 },
        ],
      },
      { kind: "estimated", name: "estimated", power_w: 60, devices: [{ entity_id: "sensor.lights_power", name: "Lights", power_w: 60 }] },
      { kind: "known", name: "Water heater", power_w: 1800 },
    ],
  };
  assert.deepEqual(
    peakParts(peak).map((p) => [p.kind, p.name, p.power_w, p.entity_id ?? null]),
    [
      ["submetered", "Dryer", 2000, "sensor.dryer_plug_power"],
      ["submetered", "Television", 100, "sensor.tv_plug_power"],
      ["submetered", "submetered", 200, null], // the small ones, not named
      ["estimated", "Lights", 60, "sensor.lights_power"],
      ["known", "Water heater", 1800, null],
    ],
  );
  // a few watts of standby beside the named ones are not a part
  peak.parts[0].power_w = 2104;
  assert.deepEqual(peakParts(peak).map((p) => p.name), ["Dryer", "Television", "Lights", "Water heater"]);
  // a report of an older add-on: the parts as they are
  const old: Peak = { ...peak, parts: [{ kind: "submetered", name: "submetered", power_w: 2110 }] };
  assert.deepEqual(peakParts(old), old.parts);
});
