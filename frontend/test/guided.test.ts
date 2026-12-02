import assert from "node:assert/strict";
import { test } from "node:test";

import {
  guidedArm,
  guidedDone,
  guidedFinish,
  guidedMessage,
  guidedName,
  guidedNo,
  guidedRetrySave,
  guidedSaidOff,
  guidedSaving,
  guidedStart,
  guidedStopAt,
  guidedTick,
  guidedVerdict,
  guidedYes,
  type GuidedUse,
  MAX_RUN_S,
  OFF_WAIT_MAX_S,
  OFF_WAIT_MIN_S,
  OFF_WAIT_S,
  stopTimeFromInput,
  timeInputValue,
  WAIT_S,
  WEAK_AFTER_S,
} from "../src/guided.ts";
import type { CurvePoint, FeedEntry, LiveEvent } from "../src/live.ts";
import { event } from "./live-fixtures.ts";

// synthetic stream (no real data)
const T0 = 1_800_000_000;
const entries = (...evs: LiveEvent[]): FeedEntry[] => evs.map((ev) => ({ ev, stream: 2 }));
const flat: CurvePoint[] = Array.from({ length: 30 }, (_, i) => [T0 - 60 + i * 5, 400, 400]);
const APPLIANCES = [{ key: "signature:short-2000w", name: "Kettle" }];

function armed() {
  return guidedArm(guidedName(guidedStart(), "Toaster"), T0);
}

test("name, then switch it on: a name is needed", () => {
  assert.equal(guidedArm(guidedStart(), T0).step, "name");
  const g = armed();
  assert.equal(g.step, "wait");
  assert.equal(g.deadline, T0 + WAIT_S);
});

test("the next switch-on after the click is proposed; yes, then its stop saves it", () => {
  let g = armed();
  // an event from before the click is not it
  const old = event(1, { t_on: T0 - 30 });
  g = guidedTick(g, entries(old), flat, 300, T0 + 2);
  assert.equal(g.step, "wait");
  const toaster = event(2, { t_on: T0 + 3, delta_w: 850, power_w: 850 });
  g = guidedTick(g, entries(old, toaster), flat, 300, T0 + 8);
  assert.equal(g.step, "confirm");
  assert.equal(g.event, 2);
  g = guidedYes(g);
  assert.equal(g.step, "running");
  g = guidedTick(g, entries(toaster), flat, 300, T0 + 60);
  assert.equal(g.step, "running");
  const stopped = { ...toaster, running: false, t_off: T0 + 133, duration_s: 130 };
  g = guidedTick(g, entries(stopped), flat, 300, T0 + 140);
  assert.equal(g.step, "save");
  assert.equal(g.t_off, T0 + 133);
  const msg = guidedMessage(g, { ev: stopped, stream: 2 }, APPLIANCES);
  assert.deepEqual(msg, {
    type: "energy_mapper/live/label",
    event_id: 2,
    session: 2,
    source: "guided",
    t_on: T0 + 3,
    t_off: T0 + 133,
    power_w: 850,
    target: "new",
    name: "Toaster",
    track: "curve",
  });
  g = guidedSaving(g);
  assert.equal(g.step, "saving");
  const done = guidedDone(g, "created", stopped);
  assert.equal(done.step, "done");
  assert.equal(done.duration, 130);
  assert.equal(done.power, 850);
});

test("not it: keep waiting, that event is not proposed again", () => {
  let g = armed();
  const other = event(3, { t_on: T0 + 5 });
  g = guidedTick(g, entries(other), flat, 300, T0 + 10);
  assert.equal(g.step, "confirm");
  g = guidedNo(g, T0 + 100);
  assert.equal(g.step, "wait");
  // a "no" late in the wait leaves a minute at least
  assert.equal(g.deadline, T0 + 160);
  g = guidedTick(g, entries(other), flat, 300, T0 + 101);
  assert.equal(g.step, "wait");
  const late = guidedNo(guidedTick(g, entries(other, event(4, { t_on: T0 + 115 })), flat, 300, T0 + 118), T0 + 118);
  assert.equal(late.deadline, T0 + 178);
});

test("two switch-ons at once: the user picks one", () => {
  let g = armed();
  const a = event(5, { t_on: T0 + 4 });
  const b = event(6, { t_on: T0 + 9, delta_w: 1200, power_w: 1200 });
  g = guidedTick(g, entries(a), flat, 300, T0 + 6);
  assert.equal(g.step, "confirm");
  g = guidedTick(g, entries(a, b), flat, 300, T0 + 12);
  assert.equal(g.step, "pick");
  assert.deepEqual(g.choices, [5, 6]);
  assert.equal(guidedYes(g, 99).step, "pick");
  const picked = guidedYes(g, 6);
  assert.equal(picked.step, "running");
  assert.equal(picked.event, 6);
  // neither: both are rejected
  assert.deepEqual(guidedNo(g, T0 + 12).rejected, [5, 6]);
});

test("a proposed step that is cancelled goes back to waiting", () => {
  let g = armed();
  const a = event(7, { t_on: T0 + 4, state: "provisional" });
  g = guidedTick(g, entries(a), flat, 300, T0 + 6);
  assert.equal(g.step, "confirm");
  g = guidedTick(g, entries(), flat, 300, T0 + 30);
  assert.equal(g.step, "wait");
});

test("nothing in 2 minutes; a small rise of the curve is too weak", () => {
  let g = armed();
  g = guidedTick(g, entries(), flat, 300, T0 + WAIT_S);
  assert.equal(g.step, "none");
  // the curve rose by 180 W after the click, without a step
  const rising: CurvePoint[] = [...flat.filter((p) => p[0] < T0), ...Array.from({ length: 12 }, (_, i): CurvePoint => [T0 + 6 + i * 5, 580, 580])];
  g = guidedTick(armed(), entries(), rising, 300, T0 + WEAK_AFTER_S - 1);
  assert.equal(g.step, "wait");
  g = guidedTick(g, entries(), rising, 300, T0 + WEAK_AFTER_S);
  assert.equal(g.step, "weak");
  assert.equal(g.rise, 180);
  // try again: wait anew
  assert.equal(guidedArm(g, T0 + 60).step, "wait");
});

test("finish without the stop, the 30-minute limit, a failed save", () => {
  let g = guidedYes(guidedTick(armed(), entries(event(8, { t_on: T0 + 2 })), flat, 300, T0 + 5));
  assert.equal(g.step, "running");
  const f = guidedFinish(g);
  assert.equal(f.step, "save");
  assert.equal(f.t_off, null);
  const msg = guidedMessage(f, { ev: event(8, { t_on: T0 + 2 }), stream: 2 }, [{ key: "a", name: "toaster" }]);
  assert.equal(msg.target, "appliance");
  assert.equal(msg.appliance, "a");
  assert.equal("t_off" in msg, false);
  g = guidedTick(g, entries(event(8, { t_on: T0 + 2 })), flat, 300, T0 + 3 + MAX_RUN_S);
  assert.equal(g.step, "save");
  const failed = { ...guidedSaving(g), step: "error" as const, error: "boom" };
  assert.equal(guidedRetrySave(failed).step, "save");
});

// -- the stop (#129) -------------------------------------------------------------
const heater = event(20, { t_on: T0 + 2, delta_w: 930, power_w: 930 });
const followed = () => guidedYes(guidedTick(armed(), entries(heater), flat, 300, T0 + 5));
const use = (over: Partial<GuidedUse> = {}): GuidedUse => ({
  event_id: 20,
  baseline_w: 400,
  stopped: false,
  how: null,
  settled: false,
  best: null,
  wait_s: null,
  ...over,
});

test("it is off: the stop is looked for, for a bounded time", () => {
  let g = followed();
  assert.equal(guidedSaidOff(armed(), T0).step, "wait"); // only while it runs
  g = guidedSaidOff(g, T0 + 300);
  assert.equal(g.step, "off");
  assert.equal(g.saidOff, T0 + 300);
  assert.equal(g.offDeadline, T0 + 300 + OFF_WAIT_S);
  // the add-on says how long it needs (the meter's lag), within bounds
  assert.equal(guidedVerdict(g, use({ wait_s: 70 }), T0 + 301).offDeadline, T0 + 371);
  assert.equal(guidedVerdict(g, use({ wait_s: 0 }), T0 + 301).offDeadline, T0 + 301 + OFF_WAIT_MIN_S);
  assert.equal(guidedVerdict(g, use({ wait_s: 9999 }), T0 + 301).offDeadline, T0 + 301 + OFF_WAIT_MAX_S);
  // an older add-on (no answer), another event's answer, a stop already found: nothing changes
  assert.equal(guidedVerdict(g, null, T0 + 301), g);
  assert.equal(guidedVerdict(g, use({ event_id: 3, settled: true }), T0 + 301), g);
  assert.equal(guidedVerdict(g, use({ stopped: true, how: "baseline" }), T0 + 301), g);
  // still running in the stream: wait on
  g = guidedTick(g, entries(heater), flat, 300, T0 + 320);
  assert.equal(g.step, "off");
  // the add-on found the stop: the event closes in the stream, saved
  const stopped = { ...heater, running: false, t_off: T0 + 290, duration_s: 288, closed_by: "baseline" };
  const saved = guidedTick(g, entries(stopped), flat, 300, T0 + 322);
  assert.equal(saved.step, "save");
  assert.equal(saved.t_off, T0 + 290);
});

test("never waits for ever: no clear stop, the drop is proposed", () => {
  let g = guidedSaidOff(followed(), T0 + 300);
  g = guidedTick(g, entries(heater), flat, 300, T0 + 300 + OFF_WAIT_S - 1);
  assert.equal(g.step, "off");
  g = guidedTick(g, entries(heater), flat, 300, T0 + 300 + OFF_WAIT_S);
  assert.equal(g.step, "unclear");
  assert.equal(g.best, null);
  // the add-on's verdict brings the largest drop it saw
  const best = { ts: T0 + 280, drop_w: 240, before_w: 1330, after_w: 1090 };
  g = guidedVerdict(g, use({ settled: true, best }), T0 + 346);
  assert.equal(g.step, "unclear");
  assert.deepEqual(g.best, best);
  // the verdict can also come before the panel's own deadline
  const early = guidedVerdict(guidedSaidOff(followed(), T0 + 300), use({ settled: true, best }), T0 + 310);
  assert.equal(early.step, "unclear");
  // "yes, it stopped there"
  const taken = guidedStopAt(g, best.ts, heater, T0 + 350);
  assert.equal(taken?.step, "save");
  assert.equal(taken?.t_off, T0 + 280);
  const msg = guidedMessage(taken!, { ev: heater, stream: 2 }, APPLIANCES);
  assert.equal(msg.t_off, T0 + 280);
  assert.equal(msg.t_on, T0 + 2);
  const done = guidedDone(guidedSaving(taken!), "created", heater);
  assert.equal(done.duration, 278);
  // not before the switch-on, not in the future, not without the event
  assert.equal(guidedStopAt(g, T0 + 2, heater, T0 + 350), null);
  assert.equal(guidedStopAt(g, T0 + 400, heater, T0 + 350), null);
  assert.equal(guidedStopAt(g, T0 + 280, undefined, T0 + 350), null);
  assert.equal(guidedStopAt(followed(), T0 + 280, heater, T0 + 350), null); // only when asked
  // finish without the stop, from the search or from the question
  assert.equal(guidedFinish(g).t_off, null);
  assert.equal(guidedFinish(guidedSaidOff(followed(), T0 + 300)).step, "save");
  // the stop still comes (a slow meter): saved with it
  const stopped = { ...heater, running: false, t_off: T0 + 305, duration_s: 303 };
  assert.equal(guidedTick(g, entries(stopped), flat, 300, T0 + 400).t_off, T0 + 305);
  // the event was cancelled meanwhile: wait for another switch-on
  const back = guidedTick(g, entries(), flat, 300, T0 + 400);
  assert.equal(back.step, "wait");
  assert.equal(back.best, undefined);
  // no 30-minute limit once the user said it is off: the question stays
  assert.equal(guidedTick(g, entries(heater), flat, 300, T0 + MAX_RUN_S + 100).step, "unclear");
});

test("the stop typed by hand is a wall-clock time after the switch-on", () => {
  // T0 is 2027-01-15 08:00:00 UTC
  const on = T0 + 125; // 08:02:05
  const now = T0 + 900;
  assert.equal(timeInputValue(on, "UTC"), "08:02:05");
  assert.equal(timeInputValue(on, "Europe/Paris"), "09:02:05");
  assert.equal(stopTimeFromInput("08:10:30", on, now, "UTC"), T0 + 630);
  assert.equal(stopTimeFromInput("09:10", on, now, "Europe/Paris"), T0 + 600);
  assert.equal(stopTimeFromInput(" 8:10 ", on, now, "UTC"), T0 + 600);
  // before the switch-on, in the future, or not a time
  assert.equal(stopTimeFromInput("08:02:05", on, now, "UTC"), null);
  assert.equal(stopTimeFromInput("08:01:00", on, now, "UTC"), null);
  assert.equal(stopTimeFromInput("08:20:00", on, now, "UTC"), null);
  for (const bad of ["", "soon", "25:00", "08:61", "08:10:99"]) assert.equal(stopTimeFromInput(bad, on, now, "UTC"), null);
  // over midnight: the first such time after the switch-on
  const late = T0 + 15 * 3600 + 50 * 60; // 23:50:00
  assert.equal(stopTimeFromInput("00:05", late, late + 1200, "UTC"), late + 900);
});

