// Shapes of the websocket answers (see energy_mapper/DOCS.md) and the part of
// the Home Assistant frontend objects the panel uses.

export interface HassLocale {
  language: string;
  number_format?: string; // language | system | comma_decimal | decimal_comma | space_comma | none
  time_format?: string; // language | system | 12 | 24
  time_zone?: string; // local | server
}

export interface HomeAssistant {
  language: string;
  locale: HassLocale;
  config: { time_zone: string };
  user?: { is_admin: boolean; name?: string };
  themes?: { darkMode?: boolean; theme?: string };
  states?: Record<string, { entity_id: string; state?: string; attributes?: Record<string, unknown> }>;
  callWS<T>(msg: Record<string, unknown>): Promise<T>;
  /** the websocket connection: subscriptions (the live view, #17) */
  connection?: {
    subscribeMessage<T>(callback: (msg: T) => void, msg: Record<string, unknown>): Promise<() => unknown>;
  };
}

export interface Status {
  configured: boolean;
  state: string | null;
  url: string | null;
  available: boolean;
  health: {
    status: string;
    version: string;
    last_run: number | null;
    days: number;
    signatures: number;
    storage_bytes: number;
  } | null;
  error: string | null;
}

export interface Days {
  days: string[];
  summary_days: string[];
}

export interface EnergyKwh {
  house: number;
  grid_import: number;
  grid_export: number;
  pv: number;
  submetered: number;
  /** part of `submetered` that is estimated (absent in older reports) */
  estimated?: number;
  base: number;
  other: number;
  base_w?: number;
  known: Record<string, number>;
  signatures: Record<string, number>;
}

export interface CurvePoint {
  t: number;
  house: number;
  grid: number;
  pv: number;
  submetered: number;
  estimated?: number;
  base: number;
  other: number;
  known: Record<string, number>;
  signatures: Record<string, number>;
  /** power of each device of `Report.submeters` (W, same order), filled by
   * the panel from their changes (`expandSubmeters`, #64) */
  sub?: number[];
}

/** One measured or estimated device of the day (add-on 0.28.0+, #64). */
export interface SubmeterDetail {
  entity_id: string;
  name: string;
  /** an estimate, not a measurement */
  estimated?: boolean;
  energy_kwh: number;
  /** the changes of its power, `[bucket of the curve, W]`: it holds until
   * the next one and is 0 before the first; absent once the curve is pruned */
  power?: [number, number][];
}

/** A device of the measured (or estimated) part of a peak (#64). */
export interface PeakDevice {
  entity_id: string;
  name: string;
  power_w: number;
}

export interface PeakPart {
  kind: "submetered" | "estimated" | "known" | "signature" | string;
  name: string;
  power_w: number;
  /** submetered, estimated: its largest devices (add-on 0.28.0+) */
  devices?: PeakDevice[];
  /** a device of such a part, shown on its own (`peakParts`) */
  entity_id?: string;
  since?: number;
  registry_id?: string | null;
}

export interface Peak {
  start: number;
  end: number;
  max_ts: number;
  house_w: number;
  grid_w: number;
  pv_w: number;
  parts: PeakPart[];
  unexplained_w: number;
  notable?: boolean;
}

export interface DailySignature {
  id: string;
  kind: string;
  band: string;
  power_w: number;
  count: number;
  duration_s: number;
  energy_kwh: number;
  registry_id?: string | null;
  /** cold appliances (#89): the part of energy_kwh estimated from the rhythm
   * learned in the quiet hours, where the appliance could not be followed */
  estimated_kwh?: number;
  period_s?: number | null;
}

/** One run of an appliance found in the curve (a daily signature). */
export interface Activation {
  start: number;
  end: number;
  power_w: number;
  cycling: boolean;
  duty?: number | null;
  on_s?: number | null;
  period_s?: number | null;
  /** the daily signature id */
  signature: string;
  registry_id?: string | null;
  /** a recognised multi-phase cycle (#26): power_w is its mean power */
  multiphase?: boolean;
  phases?: CyclePhase[];
}

/** One phase of a multi-phase cycle (#26). */
export interface CyclePhase {
  kind: "heat" | "motor" | string;
  offset_s: number;
  duration_s: number;
  power_w: number;
}

export interface KnownLoad {
  name: string;
  entity_id: string;
  power_w: number;
  transitions: number;
  matched: number;
  inverted: boolean;
  on_s: number;
}

export interface Finding {
  kind: string;
  entity_id: string;
  /** English sentence, the fallback when the panel cannot build its own */
  detail: string;
  /** What the sentence is made of (add-on 0.11.0+, #34): name, source,
   * declared_kwh, measured_kwh... depending on the kind */
  params?: Record<string, unknown>;
}

export interface Report {
  day: string;
  start: number;
  end: number;
  time_zone?: string;
  energy_kwh: EnergyKwh;
  max_house_w: number | null;
  peak_threshold_w: number | null;
  curve: CurvePoint[];
  curve_pruned?: boolean;
  /** width of a bucket of the curve (s; add-on 0.28.0+, 60 before) */
  curve_step_s?: number;
  /** the measured and estimated devices one by one (add-on 0.28.0+, #64) */
  submeters?: SubmeterDetail[];
  peaks: Peak[];
  signatures: DailySignature[];
  activations?: Activation[];
  known_loads: KnownLoad[];
  findings?: Finding[];
  config?: { pv_entity?: string | null; grid_entity?: string | null };
  quality?: { samples: number; max_gap_s: number | null; pv_unknown_s?: number; compute_s?: number };
}

export interface RegistrySignature {
  id: string;
  /** `small` (add-on 0.19.0+, #110): a small appliance on for hours, found by the level of the curve */
  kind: "steady" | "cycling" | "multiphase" | "cold" | "small" | "variable" | string;
  /** cold (#89): of energy_kwh, the part estimated where it was not followed */
  estimated_kwh?: number | null;
  /** multiphase (#26): the template, its phases in order */
  phases?: CyclePhase[];
  /** multiphase: typical energy of one cycle (kWh) */
  cycle_kwh?: number | null;
  band: string;
  label: string | null;
  power_w: number;
  duration_s: number;
  on_s: number | null;
  period_s: number | null;
  duty: number | null;
  weight: number;
  count: number;
  days_seen: number;
  per_week: number;
  first_seen: string;
  last_seen: string;
  hours: number[];
  energy_kwh: number;
  weighted_energy_kwh?: number;
  examples?: SignatureExample[];
  /** the uses of the last 60 days, [start (unix s), duration_s, power_w],
   * sorted by start (add-on 0.9.0+; absent before) */
  occurrences?: Occurrence[];
  appliance?: string | null;
  /** the measured sub-meter that measures its appliance (#141, add-on
   * 0.40.0+): found while that sensor was missing, gone since it measures */
  measured_by?: { entity_id: string; name: string; state: string; since: string | null } | null;
}

/** One use of a signature: [start (unix s), duration (s), power (W)]. */
export type Occurrence = [number, number, number];

export interface SignatureExample {
  day: string;
  start: number;
  end: number;
  power_w: number;
}

export type ReviewState = "proposed" | "waiting" | "ignored" | "validated" | "immature";

/** An entity whose state changes coincide with a signature's steps (#41),
 * or whose state contains its uses (#43). */
export interface EntitySuggestion {
  entity_id: string;
  /** an attribute read as the state (climate: hvac_action), add-on 0.8.0+ */
  attribute?: string;
  /** "edge": changes at the steps (a ground truth); "containment": the
   * signature only runs in those states (add-on 0.8.0+; absent: edge) */
  match?: "edge" | "containment";
  /** edge: share of the signature's steps matched; containment: share of
   * its on-time inside the on states (0..1) */
  score: number;
  on_share?: number | null;
  off_share?: number | null;
  /** edge: share of the entity's changes near a step */
  explained?: number;
  /** edge: steps matched; containment: sessions inside */
  matches: number;
  steps?: number;
  /** containment: the signature's sessions, the entity's time in the on
   * states, the share of its on periods with a use, the chance level */
  sessions?: number;
  time_share?: number;
  used?: number;
  chance?: number;
  days: number;
  /** the states in which the appliance runs */
  on_states: string[];
  inverted: boolean;
  /** the appliance the entity already belongs to: merge into it (#43) */
  appliance?: { key: string; name: string; via: "entity" | "device" };
}

/** An appliance a signature can be merged into (energy_mapper/review). */
export interface ApplianceRef {
  key: string;
  name: string;
}

/** The variable appliance, already named, a ``var-`` signature to review is
 * probably another power level of (#181, add-on 0.52.0+), or a long steady
 * signature a whole run of (``run``, #190, add-on 0.54.0+). */
export interface PartOf extends ApplianceRef {
  via: "variable" | "run";
  /** the range the appliance's named signatures cover (W); for a run, the
   * powers the appliance was seen at */
  range_w?: [number, number];
}

/** The held expected signature of a taught appliance a signature to review
 * is the candidate of (#212, add-on 0.61.0+): the cluster of the power the
 * appliance learned, not shown to be its own (#210), and why: ``unproven``
 * (none of the appliance's runs found among its ``uses`` while the
 * appliance's runs were known), ``shared`` (``false`` of them outside its
 * runs, ``correct`` inside). */
export interface HeldBy extends ApplianceRef {
  reason: "unproven" | "shared";
  uses: number;
  correct: number;
  false: number;
  found: number;
}

export interface ReviewSignature extends RegistrySignature {
  review_state: ReviewState;
  /** offered to this appliance instead of as a new one (#181) */
  part_of?: PartOf;
  /** the candidate of a held expected signature, not given to it (#212) */
  held_by?: HeldBy;
  /** the best entities first (add-on 0.7.0+) */
  suggestions?: EntitySuggestion[];
  /** the decision recorded by the add-on */
  review?: {
    state: "waiting" | "ignored" | "validated";
    at: number;
    count?: number;
    until_count?: number;
    until?: number;
    appliance?: string;
  };
}

/** energy_mapper/review */
export interface ReviewListing {
  criteria: { min_uses: number; min_days: number; wait_days: number; wait_factor: number };
  now: number;
  counts: Record<string, number>;
  signatures: ReviewSignature[];
  repair?: boolean;
  /** the appliances (integration 0.6.0+) */
  appliances?: ApplianceRef[];
  /** the entity suggestions of the nightly run (add-on 0.7.0+) */
  suggest?: {
    computed_at: number | null;
    days: number;
    candidates: number;
    attribute_candidates?: number;
    min_score: number | null;
    /** candidate domains none of whose entities is recorded */
    unrecorded_domains: string[];
    unrecorded_entities: number;
  };
}

export interface RegistrySwitchedLoad {
  entity_id: string;
  name: string;
  power_w: number;
  inverted: boolean;
  days_seen: number;
  first_seen?: string;
  last_seen?: string;
}

export interface Registry {
  signatures: RegistrySignature[];
  switched_loads: RegistrySwitchedLoad[];
  peak: { threshold_w: number; reference_w: number; window_days: number } | null;
}
