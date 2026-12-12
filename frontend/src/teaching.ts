// Learning an appliance from a measured device (#14): a power sensor (a
// temporary smart plug) teaches the appliance its signature, then the
// appliance is tracked from the whole-house curve. The integration and the
// add-on do the work (energy_mapper/teach, teaching, stop_teaching); this
// module tells what an appliance card shows. Pure logic, unit tested, no DOM.

import type { ApplianceInfo } from "./appliances.ts";
import { formatNumber, formatPercent, type LocaleInfo } from "./format.ts";
import type { Translate } from "./i18n.ts";
import { connectedLines, type ConnectedLearned } from "./connected.ts";
import { phasesSummary, provisionalName, roundedPower, type PhaseInfo } from "./names.ts";

export interface TeacherInfo {
  entity_id: string;
  /** unix time the learning started */
  since?: number | null;
  /** "state": a connected appliance's operation state (#79); else a power sensor */
  mode?: "power" | "state";
  on_states?: string[];
  phase_entity?: string | null;
  energy_entity?: string | null;
  program_entity?: string | null;
}

export interface TeachingEvaluation {
  uses: number;
  found: number;
  detections: number;
  correct: number;
  precision: number | null;
  recall: number | null;
  f1: number | null;
  energy_ratio: number | null;
}

export interface TeachingLearned {
  kind: string;
  band: string;
  power_w: number;
  duration_s: number;
  uses: number;
  runs: number;
  phases: PhaseInfo[];
  recognisable: boolean;
  /** the curve can show it, tracked or not: from its measured noise (#88) */
  visible?: boolean;
}

/** What the whole-house curve shows of a small appliance (#80). */
export interface TeachingTemplate {
  power_w: number;
  on_w: number;
  off_w: number;
  tol_w: number;
  min_s: number;
  max_s: number;
  /** absent: its reactive power was not measured */
  reactive_var?: number | null;
  /** the plug's runs of its usual power, those the curve showed, and both edges of */
  runs: number;
  seen: number;
  both: number;
}

/** The learning of a small appliance (#80, add-on 0.22.0+): one under the
 * smallest appliance tracked, searched for with what the curve shows of it. */
export interface TeachingSmall {
  /** learning: not enough yet; unseen: the curve does not show it; ready:
   * the searches pass the bar; unreliable: they do not */
  state: "learning" | "ready" | "unreliable" | "unseen";
  template: TeachingTemplate | null;
  observed: number;
  seen: number;
  evaluated_days: number;
  evaluation: (TeachingEvaluation & { inside_ratio?: number | null; outside_ratio?: number | null }) | null;
  bar: { min_uses: number; recall: number; precision: number };
}

/** What a connected appliance's learning adds (#79). */
export type TeachingLearnedFull = TeachingLearned & ConnectedLearned;

/** The learning status of one appliance (energy_mapper/teaching). */
export interface TeachingStatus {
  key: string;
  entity_id: string;
  since: number | null;
  days: number;
  uses: number;
  energy_kwh: number;
  learned: TeachingLearnedFull | null;
  /** "state": learning from a connected appliance (#79) */
  mode?: "power" | "state";
  program_entity?: string | null;
  /** false: its programme state is not recorded (null: no programme, or not known yet) */
  program_recorded?: boolean | null;
  /** a connected appliance (#142): Finish needs that many of its uses found from the curve (absent before add-on 0.39.0) */
  min_found?: number;
  signature: { id: string; in_registry: boolean; linked: boolean } | null;
  conflict: { id: string; appliance: string } | null;
  /** the registry signature of its power is not its own (add-on 0.59.0+, #207): mostly other
   * appliances' (shared), or none of its uses found with it yet (unproven) */
  blocked?: { reason: "shared" | "unproven"; id: string } | null;
  evaluation: TeachingEvaluation | null;
  /** a small appliance (#80): absent for the others, and before add-on 0.22.0 */
  small?: TeachingSmall | null;
}

export interface TeachingListing {
  /** false: an add-on before 0.11.0, nothing can be learned */
  supported: boolean;
  teachers: TeachingStatus[];
}

/** What a card shows about learning:
 * - none: nothing (no listing, or the add-on is too old);
 * - idle: no teacher (administrators may start one);
 * - learning: a sensor teaches it; ``status`` once the add-on has some, and
 *   what keeps it from being finished (``blocker``). */
export type TeachState =
  | { kind: "none" }
  | { kind: "idle" }
  | {
      kind: "learning";
      teacher: TeacherInfo;
      status: TeachingStatus | null;
      blocker:
        | "no_use"
        | "too_small"
        | "conflict"
        | "small_learning"
        | "small_unreliable"
        | "small_unseen"
        | "state_unfound"
        | "shared"
        | "unproven"
        | null;
      /** Finish is allowed but its held signature could never be confirmed
       * (#212): taught by a plug, no registry signature of its power, and
       * the curve found none of its uses */
      caution: "unbindable" | null;
    };

export function teachState(listing: TeachingListing | null, appliance: ApplianceInfo | undefined): TeachState {
  if (!listing || !appliance) return { kind: "none" };
  const teacher = appliance.teacher;
  if (!teacher) return listing.supported ? { kind: "idle" } : { kind: "none" };
  const status = listing.teachers.find((s) => s.key === appliance.key && s.entity_id === teacher.entity_id) ?? null;
  const learned = status?.learned ?? null;
  const small = status?.small ?? null;
  let blocker: Extract<TeachState, { kind: "learning" }>["blocker"] = null;
  if (!learned) blocker = "no_use";
  // a small appliance (#80): Finish only once its targeted detection passed the bar
  else if (small && small.state !== "ready") blocker = `small_${small.state}`;
  else if (!small && !learned.recognisable) blocker = "too_small";
  else if (status?.conflict) blocker = "conflict";
  // a connected appliance (#142): Finish once the curve found enough of its uses
  else if (status?.mode === "state" && status.min_found != null && (status.evaluation?.found ?? 0) < status.min_found)
    blocker = "state_unfound";
  // the signature of its power is other appliances', or not shown to be its own (#207)
  else if (status?.blocked) blocker = status.blocked.reason;
  return { kind: "learning", teacher, status, blocker, caution: blocker === null ? cautionOf(status) : null };
}

/** Finish with nothing that can ever confirm the signature (#212). With no
 * registry signature near its power, Finish creates an expected signature
 * that is held (#210): a cluster takes it only once its uses are shown to
 * be the appliance's, against the runs the stored days know. For a plug
 * those are the learning days only (once unplugged, or kept as a
 * sub-meter, nothing more is known): when the curve found none of its uses
 * on them, no cluster can ever pass, and the appliance would not be
 * tracked. Not a blocker: nothing is taken from anyone (unlike #207's
 * ``unproven``), and the user may prefer to name the cluster in the review;
 * a few more days of learning, or keeping the plug, avoid it. Not for an
 * operation state (its runs stay known, and Finish needs its uses found,
 * #142), a small appliance (its own template) or a multi-phase one (its
 * template is recognised, not held). */
function cautionOf(status: TeachingStatus | null): "unbindable" | null {
  const learned = status?.learned;
  if (!status || !learned || status.mode === "state" || status.small || learned.kind === "multiphase") return null;
  if (!status.signature || status.signature.in_registry) return null;
  return (status.evaluation?.found ?? 0) === 0 ? "unbindable" : null;
}

type States = Record<string, { entity_id?: string; state?: string; attributes?: Record<string, unknown> }> | undefined;

const POWER_UNITS = new Set(["W", "kW"]);

/** The power sensors that may teach an appliance: not a source or the
 * teacher of another appliance; its own sensors (sub-meter sources) first,
 * marked as suggested, then the others by name. A sensor the last analysis
 * found flat (#79, stuck while its device counts energy) is marked and
 * last: it cannot teach. */
export function sensorChoices(
  states: States,
  appliances: ApplianceInfo[],
  key: string,
  flat: Set<string> = new Set(),
): { id: string; name: string; suggested: boolean; flat: boolean }[] {
  const taken = new Set<string>();
  const own = new Set<string>();
  for (const a of appliances) {
    const ids = [...a.sources.map((s) => s.entity_id), a.teacher?.entity_id].filter((x): x is string => Boolean(x));
    for (const id of ids) (a.key === key ? own : taken).add(id);
  }
  const out: { id: string; name: string; suggested: boolean; flat: boolean }[] = [];
  for (const [id, st] of Object.entries(states ?? {})) {
    if (!id.startsWith("sensor.") || taken.has(id)) continue;
    const attrs = st.attributes ?? {};
    if (attrs.device_class !== "power" && !POWER_UNITS.has(String(attrs.unit_of_measurement ?? ""))) continue;
    const isFlat = flat.has(id);
    out.push({ id, name: String(attrs.friendly_name ?? id), suggested: own.has(id) && !isFlat, flat: isFlat });
  }
  return out.sort(
    (a, b) =>
      Number(a.flat) - Number(b.flat) ||
      Number(b.suggested) - Number(a.suggested) ||
      a.name.localeCompare(b.name) ||
      a.id.localeCompare(b.id),
  );
}

/** The learned signature in words: its provisional name, and the phases of
 * a multi-phase one. */
export function learnedText(learned: TeachingLearned, t: Translate, info: LocaleInfo): string {
  const name = provisionalName({ kind: learned.kind, power_w: learned.power_w, duration_s: learned.duration_s }, t, info);
  const phases = learned.kind === "multiphase" ? phasesSummary(learned.phases, t, info, 4) : "";
  return phases ? `${name} (${phases})` : name;
}

/** The lines of a small appliance (#80): that it is experimental, what the
 * curve shows of it, what the searches of the days after found, and what to
 * do next. */
export function smallLines(small: TeachingSmall, power_w: number, t: Translate, info: LocaleInfo): string[] {
  const lines = [t("teach_small_experimental", { power: roundedPower(power_w, info) })];
  const tpl = small.template;
  if (tpl) {
    const reactive =
      tpl.reactive_var == null ? t("teach_small_no_reactive") : t("teach_small_reactive", { var: formatNumber(Math.round(tpl.reactive_var), info) });
    lines.push(
      `${t("teach_small_template", {
        // to the watt: the two edges of an appliance differ by a few
        on: `${formatNumber(Math.round(tpl.on_w), info)} W`,
        off: `${formatNumber(Math.round(tpl.off_w), info)} W`,
        seen: formatNumber(tpl.seen, info),
        runs: formatNumber(tpl.runs, info),
      })} ${reactive}`,
    );
  } else if (small.state !== "unseen") {
    lines.push(t("teach_small_waiting", { seen: formatNumber(small.seen, info), observed: formatNumber(small.observed, info) }));
  }
  const ev = small.evaluation;
  if (ev && ev.uses) {
    lines.push(
      t("teach_small_accuracy", {
        found: formatNumber(ev.found, info),
        uses: formatNumber(ev.uses, info),
        correct: formatNumber(ev.correct, info),
        detections: formatNumber(ev.detections, info),
        inside: ev.inside_ratio == null ? "–" : formatPercent(ev.inside_ratio, info),
        outside: ev.outside_ratio == null ? "–" : formatPercent(ev.outside_ratio, info),
      }),
    );
  }
  if (small.state === "ready") lines.push(t("teach_small_ready"));
  else if (small.state === "unseen") lines.push(t("teach_small_unseen"));
  else if (small.state === "unreliable")
    lines.push(t("teach_small_unreliable", { recall: formatPercent(small.bar.recall, info), precision: formatPercent(small.bar.precision, info) }));
  else if (tpl) lines.push(t("teach_small_learning", { uses: formatNumber(ev?.uses ?? 0, info), needed: formatNumber(small.bar.min_uses, info) }));
  return lines;
}

/** The status lines of a card that is learning: what was seen, what was
 * learned, and how well the curve recognises it. */
export function teachingLines(
  state: Extract<TeachState, { kind: "learning" }>,
  t: Translate,
  info: LocaleInfo,
  applianceName: (key: string) => string,
  programName?: (entityId: string) => string,
): string[] {
  const st = state.status;
  if (!st || !st.days) return [t("teach_waiting")];
  const lines: string[] = [];
  const days = st.days === 1 ? t("teach_days_one") : t("teach_days", { count: formatNumber(st.days, info) });
  const uses = !st.uses ? t("teach_no_use") : st.uses === 1 ? t("teach_uses_one") : t("teach_uses", { count: formatNumber(st.uses, info) });
  lines.push(`${days} · ${uses}`);
  if (st.learned) lines.push(t("teach_learned", { name: learnedText(st.learned, t, info) }));
  if (st.small && st.learned) {
    lines.push(...smallLines(st.small, st.learned.power_w, t, info));
    if (state.blocker === "conflict" && st.conflict) lines.push(t("teach_conflict", { name: applianceName(st.conflict.appliance) }));
    return lines;
  }
  // a connected appliance the curve does not find (yet): it stays measured by its state (#142)
  const unfound = st.mode === "state" && st.min_found != null && (state.blocker === "too_small" || state.blocker === "state_unfound");
  if (unfound) {
    // said after the figures, below
  } else if (state.blocker === "too_small" && st.learned) {
    // too low for the curve's noise, or seen by it but under what is tracked
    const key = st.learned.visible ? "teach_small_untracked" : "teach_too_small";
    lines.push(t(key, { power: roundedPower(st.learned.power_w, info) }));
  } else if (state.blocker === "conflict" && st.conflict) {
    lines.push(t("teach_conflict", { name: applianceName(st.conflict.appliance) }));
  }
  // a connected appliance (#79): its energy, phases and programmes
  lines.push(...connectedLines(st.learned, st.program_recorded, programName?.(st.program_entity ?? "") ?? null, t, info));
  const ev = st.evaluation;
  if (st.learned && state.blocker !== "too_small" && ev && ev.uses) {
    lines.push(
      t("teach_accuracy", {
        found: formatNumber(ev.found, info),
        uses: formatNumber(ev.uses, info),
        recall: ev.recall == null ? "–" : formatPercent(ev.recall, info),
        precision: ev.precision == null ? "–" : formatPercent(ev.precision, info),
      }),
    );
  }
  if (unfound) lines.push(t("teach_state_unfound", { needed: formatNumber(st.min_found ?? 0, info) }));
  if (state.blocker === "shared" || state.blocker === "unproven") {
    const power = st.learned ? roundedPower(st.learned.power_w, info) : "";
    lines.push(t(state.blocker === "shared" ? (st.mode === "state" ? "teach_shared_state" : "teach_shared") : "teach_unproven", { power }));
  }
  if (state.caution === "unbindable" && st.learned) lines.push(t("teach_unbindable", { power: roundedPower(st.learned.power_w, info) }));
  return lines;
}
