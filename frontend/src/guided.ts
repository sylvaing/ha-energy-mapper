// The guided mode of the live view (#17), "I switch an appliance on": name it,
// switch it on, confirm the step Energy Mapper saw, switch it off, saved.
// A pure state machine, unit tested; the panel feeds it the live store and
// the clock of the stream, and saves when it reaches "save".
//
// The stop (#129): the add-on looks for it in the level of the house as
// soon as the event is the appliance (the panel tells it), and harder once
// the user says "It is off". The mode never waits for ever: after a bounded
// wait it shows what was seen, the largest drop if any, and the user takes
// it, types the time of the stop, or finishes without it.

import { curveRise, type CurvePoint, type FeedEntry, type LiveEvent } from "./live.ts";
import { type LabelPlan, labelMessage } from "./live-feed.ts";

/** Seconds to wait for a step after "I'm switching it on". */
export const WAIT_S = 120;
/** Without a step after this long, a small rise of the curve means "too weak". */
export const WEAK_AFTER_S = 30;
/** Two switch-ons this close are "two at once": the user picks. */
export const TOGETHER_S = 10;
/** A step may be dated slightly before the click (clocks, sampling). */
export const LEAD_S = 3;
/** Still running after this long: saved with its switch-on only. */
export const MAX_RUN_S = 1800;
/** A rise of at least this share of the threshold, below it: too weak. */
export const WEAK_SHARE = 0.3;
/** After "It is off", wait this long for the stop when the add-on did not
 * say how long (an older one): then ask the user. */
export const OFF_WAIT_S = 45;
/** Whatever the add-on says, between these bounds. */
export const OFF_WAIT_MIN_S = 10;
export const OFF_WAIT_MAX_S = 300;

export type GuidedStep =
  | "idle" // the card's intro, "Start"
  | "name" // which appliance?
  | "wait" // "switch it on now"
  | "confirm" // "Detected: +850 W at 14:32:05, is it?"
  | "pick" // two switch-ons at once: which one?
  | "weak" // a rise under the threshold: too weak for the curve
  | "none" // nothing seen in time
  | "running" // "switch it off whenever you like"
  | "off" // the user said it is off: looking for the stop
  | "unclear" // no clear stop seen: take the drop proposed, type the time, or finish without
  | "save" // to save (the panel sends the label)
  | "saving"
  | "done"
  | "error";

export interface Guided {
  step: GuidedStep;
  name: string;
  /** the click on "I'm switching it on" (stream clock, s) */
  since?: number;
  deadline?: number;
  /** events the user said are not it */
  rejected?: number[];
  /** the event proposed, then followed */
  event?: number;
  /** two at once: the events to pick from */
  choices?: number[];
  /** too weak: the rise of the curve (W) */
  rise?: number;
  /** the click on "It is off" (stream clock, s), and until when the stop is waited for */
  saidOff?: number;
  offDeadline?: number;
  /** no clear stop: the largest drop seen, to propose (null: none) */
  best?: GuidedDrop | null;
  /** to save: the stop, null without it */
  t_off?: number | null;
  /** done: what the label did, and the use */
  effect?: string;
  power?: number;
  duration?: number | null;
  error?: string;
}

/** A fall of the house level the add-on saw (``guided.best`` / ``guided.stop``). */
export interface GuidedDrop {
  ts: number;
  drop_w: number;
  before_w?: number;
  after_w?: number;
}

/** The add-on's answer to a guided request (``energy_mapper/live/guided``). */
export interface GuidedUse {
  event_id: number;
  baseline_w: number | null;
  stopped: boolean;
  how: string | null;
  settled: boolean;
  best: GuidedDrop | null;
  wait_s: number | null;
}

export const guidedIdle = (): Guided => ({ step: "idle", name: "" });

export const guidedStart = (name = ""): Guided => ({ step: "name", name });

export function guidedName(g: Guided, name: string): Guided {
  return g.step === "name" ? { ...g, name } : g;
}

/** "I'm switching it on": wait for a step from now on. */
export function guidedArm(g: Guided, now: number): Guided {
  if ((g.step !== "name" && g.step !== "weak" && g.step !== "none") || !g.name.trim()) return g;
  return { step: "wait", name: g.name.trim(), since: now, deadline: now + WAIT_S, rejected: [] };
}

const events = (entries: Iterable<FeedEntry>) => {
  const out = new Map<number, LiveEvent>();
  for (const { ev } of entries) out.set(ev.id, ev);
  return out;
};

/** The switch-ons since the click, oldest first, but those rejected. */
function freshOns(all: Map<number, LiveEvent>, g: Guided): LiveEvent[] {
  const since = (g.since ?? 0) - LEAD_S;
  const rejected = new Set(g.rejected ?? []);
  return [...all.values()]
    .filter((ev) => ev.delta_w > 0 && ev.state !== "cancelled" && ev.t_on >= since && !rejected.has(ev.id))
    .sort((a, b) => a.t_on - b.t_on || a.id - b.id);
}

/** The first switch-on and those within ``TOGETHER_S`` of it. */
function together(fresh: LiveEvent[]): LiveEvent[] {
  if (!fresh.length) return [];
  return fresh.filter((ev) => ev.t_on - fresh[0].t_on <= TOGETHER_S);
}

/** One step of the machine: what the stream shows now. */
export function guidedTick(
  g: Guided,
  entries: Iterable<FeedEntry>,
  curve: CurvePoint[],
  threshold: number,
  now: number,
): Guided {
  const all = events(entries);
  switch (g.step) {
    case "wait":
    case "confirm":
    case "pick": {
      const group = together(freshOns(all, g));
      if (group.length >= 2) {
        const choices = group.map((ev) => ev.id);
        if (g.step === "pick" && same(choices, g.choices)) return g;
        return { ...g, step: "pick", choices, event: undefined };
      }
      if (group.length === 1) {
        if (g.step === "confirm" && g.event === group[0].id) return g;
        return { ...g, step: "confirm", event: group[0].id, choices: undefined };
      }
      // nothing (or the proposed step was cancelled): wait on
      const back: Guided = g.step === "wait" ? g : { ...g, step: "wait", event: undefined, choices: undefined };
      const since = back.since ?? now;
      const rise = curveRise(curve, since);
      const weak = rise !== null && rise >= WEAK_SHARE * threshold && rise < threshold;
      if (weak && now - since >= WEAK_AFTER_S) return { step: "weak", name: g.name, rise: Math.round(rise) };
      if (now >= (back.deadline ?? Infinity)) return { step: "none", name: g.name };
      return back;
    }
    case "running":
    case "off":
    case "unclear": {
      const ev = g.event !== undefined ? all.get(g.event) : undefined;
      if (!ev || ev.state === "cancelled") {
        return {
          step: "wait",
          name: g.name,
          since: g.since,
          rejected: g.rejected,
          deadline: Math.max(g.deadline ?? 0, now + 60),
        };
      }
      // the stop came (the feed's pairing, or the add-on's search): saved
      if (!ev.running && ev.t_off !== null) return { ...g, step: "save", t_off: ev.t_off };
      if (g.step === "running" && now - ev.t_on > MAX_RUN_S) return { ...g, step: "save", t_off: null };
      // never wait for ever: what was seen, and the user decides
      if (g.step === "off" && now >= (g.offDeadline ?? 0)) return { ...g, step: "unclear", best: g.best ?? null };
      return g;
    }
    default:
      return g;
  }
}

const same = (a: number[], b: number[] | undefined) => !!b && a.length === b.length && a.every((x, i) => x === b[i]);

/** "Yes, it is" (with the event picked when two came at once). */
export function guidedYes(g: Guided, id?: number): Guided {
  if (g.step === "confirm" && g.event !== undefined) return { ...g, step: "running", choices: undefined };
  if (g.step === "pick" && id !== undefined && g.choices?.includes(id)) return { ...g, step: "running", event: id, choices: undefined };
  return g;
}

/** "Not it, keep waiting". */
export function guidedNo(g: Guided, now: number): Guided {
  if (g.step !== "confirm" && g.step !== "pick") return g;
  const ids = g.step === "confirm" ? [g.event!] : (g.choices ?? []);
  return {
    ...g,
    step: "wait",
    rejected: [...(g.rejected ?? []), ...ids],
    event: undefined,
    choices: undefined,
    deadline: Math.max(g.deadline ?? 0, now + 60),
  };
}

/** "Finish without the stop". */
export function guidedFinish(g: Guided): Guided {
  return g.step === "running" || g.step === "off" || g.step === "unclear" ? { ...g, step: "save", t_off: null } : g;
}

/** "It is off": look for the stop, for a bounded time. */
export function guidedSaidOff(g: Guided, now: number): Guided {
  if (g.step !== "running") return g;
  return { ...g, step: "off", saidOff: now, offDeadline: now + OFF_WAIT_S, best: undefined };
}

/** What the add-on answers while the stop is looked for: how long it needs
 * (``wait_s``, counted from this answer), or its verdict (``settled``: no
 * clear stop, and the drop to propose). A stop it found comes with the
 * stream (the event is closed), not here. */
export function guidedVerdict(g: Guided, use: GuidedUse | null | undefined, now: number): Guided {
  if ((g.step !== "off" && g.step !== "unclear") || !use || use.event_id !== g.event || use.stopped) return g;
  const best = use.best ?? null;
  if (use.settled) return { ...g, step: "unclear", best };
  if (g.step === "unclear") return { ...g, best: best ?? g.best ?? null };
  const wait = Math.min(OFF_WAIT_MAX_S, Math.max(OFF_WAIT_MIN_S, use.wait_s ?? OFF_WAIT_S));
  return { ...g, best, offDeadline: now + wait };
}

/** The user gives the stop: the drop proposed, or a time typed. Null when
 * it is not after the switch-on or is in the future. */
export function guidedStopAt(g: Guided, tOff: number, ev: LiveEvent | undefined, now: number): Guided | null {
  if (g.step !== "unclear" || !ev || !(tOff > ev.t_on) || tOff > now + 5) return null;
  return { ...g, step: "save", t_off: tOff };
}

/** Seconds of the day (0..86399) of ``ts`` on the wall clock of ``timeZone``. */
function secondOfDay(ts: number, timeZone: string): number {
  const parts = new Intl.DateTimeFormat("en-GB", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
    timeZone,
  }).formatToParts(new Date(ts * 1000));
  const n = (type: string) => Number(parts.find((p) => p.type === type)?.value ?? 0);
  return (n("hour") % 24) * 3600 + n("minute") * 60 + n("second");
}

/** "14:32" or "14:32:05" for ``ts`` on the wall clock of ``timeZone``: the
 * value of a time input. */
export function timeInputValue(ts: number, timeZone: string): string {
  const s = secondOfDay(ts, timeZone);
  const two = (x: number) => String(x).padStart(2, "0");
  return `${two(Math.floor(s / 3600))}:${two(Math.floor((s % 3600) / 60))}:${two(s % 60)}`;
}

/** The instant of a stop typed as a wall-clock time ("14:32" or
 * "14:32:05"): the first such time after the switch-on (the next day when
 * the use ran over midnight). Null when it is not a time, or not between
 * the switch-on and now. */
export function stopTimeFromInput(value: string, tOn: number, now: number, timeZone: string): number | null {
  const m = /^(\d{1,2}):(\d{2})(?::(\d{2}))?$/.exec(value.trim());
  if (!m) return null;
  const [h, min, sec] = [Number(m[1]), Number(m[2]), Number(m[3] ?? 0)];
  if (h > 23 || min > 59 || sec > 59) return null;
  let delta = h * 3600 + min * 60 + sec - secondOfDay(tOn, timeZone);
  if (delta <= 0) delta += 86400;
  const t = Math.floor(tOn) + delta;
  return t > tOn && t <= now + 5 ? t : null;
}

export const guidedSaving = (g: Guided): Guided => (g.step === "save" ? { ...g, step: "saving" } : g);

export function guidedDone(g: Guided, effect: string, ev: LiveEvent | undefined): Guided {
  const t_off = g.t_off ?? null;
  return {
    step: "done",
    name: g.name,
    since: g.since,
    event: g.event,
    effect,
    power: ev ? Math.round(ev.power_w) : undefined,
    duration: ev && t_off !== null ? Math.max(0, t_off - ev.t_on) : null,
  };
}

/** The save failed: the error, and "try again" goes back to saving. */
export const guidedFailed = (g: Guided, error: string): Guided => ({ ...g, step: "error", error });

export const guidedRetrySave = (g: Guided): Guided => (g.step === "error" ? { ...g, step: "save", error: undefined } : g);

/** The plan of the guided label: an existing appliance of that name gets
 * the example, else a new appliance recognised in the curve. */
export function guidedPlan(
  name: string,
  appliances: ReadonlyArray<{ key: string; name: string }>,
): Exclude<LabelPlan, { kind: "none" }> {
  const n = name.trim();
  const a = appliances.find((x) => x.name.trim().toLowerCase() === n.toLowerCase());
  return a ? { kind: "appliance", key: a.key, name: a.name } : { kind: "new", name: n, track: "curve", entity: "" };
}

/** The websocket message that saves the guided use. */
export function guidedMessage(
  g: Guided,
  entry: FeedEntry,
  appliances: ReadonlyArray<{ key: string; name: string }>,
): Record<string, unknown> {
  return labelMessage(guidedPlan(g.name, appliances), entry, "guided", g.t_off ?? null);
}
