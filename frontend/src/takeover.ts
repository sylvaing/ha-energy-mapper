// "Replace <device> in the Energy dashboard" (#13, #140): an appliance's
// statistic in place of an estimated device of the Energy dashboard, and "Add
// to the Energy dashboard" (#108), from the Appliances tab (administrators
// only). The integration does the change (energy_mapper/take_over,
// add_to_dashboard) and refuses to replace a real measurement; this module
// tells what a card offers. A device computed by a template, which may be an
// estimate or a sum of real meters, is an estimate only once the user marks
// it so (#164, energy_mapper/mark_estimate). Pure logic, unit tested, no DOM.

/** An individual device of the Energy dashboard (not one of ours). */
export interface TrackingDevice {
  stat_consumption: string;
  name: string;
  included_in_stat: string | null;
  /** an estimate (powercalc-style, #140): the only devices an appliance may
   * replace, never a real measurement (absent: an older integration, false) */
  estimate?: boolean;
  /** computed by Home Assistant from a formula (a template, or a Riemann sum
   * of one, #164): the user may mark it as an estimate (integration 0.36.0+;
   * absent: false) */
  computed?: boolean;
  /** the user marked it as an estimate (#164) */
  marked?: boolean;
}

export interface TrackingSuggestion {
  stat_consumption: string;
  /** estimate: estimated from a relay of the appliance; device: on the relay's Home Assistant device */
  reason: "estimate" | "device" | string;
}

/** One appliance with a statistic of its own (energy_mapper/tracking). */
export interface TrackingAppliance {
  key: string;
  statistic_id: string;
  /** its statistic is an individual device of the Energy dashboard */
  in_dashboard: boolean;
  /** the device it replaced (what Undo puts back), null when none */
  taken_over: { stat_consumption: string; name: string } | null;
  suggested: TrackingSuggestion[];
  /** it can be added as a new device (#108): imported, not in the dashboard,
   * and no device is probably it (integration 0.20.0+; absent: false) */
  addable?: boolean;
  /** it is in the dashboard because the panel added it (Remove) */
  added?: boolean;
  /** why it may neither be added nor replace a device: "measured" (a real
   * sensor of its own measures it, #140); null or absent: nothing */
  blocked?: string | null;
}

export interface TrackingListing {
  devices: TrackingDevice[];
  appliances: TrackingAppliance[];
}

/** What the card of an appliance shows about the Energy dashboard:
 * - taken_over: it replaced ``device`` (Undo);
 * - added: the panel added its statistic as a new device (#108, Remove);
 * - tracked: its statistic is in the dashboard, added by hand (nothing to do);
 * - suggested: ``device``, an estimate, is probably it (Replace <device>);
 * - available: nothing in the dashboard is probably it: it can be added as
 *   a new device (Add); ``others`` when the dashboard has estimates the
 *   user may pick to replace instead (#164: a template marked as an
 *   estimate is never suggested);
 * - none: nothing to offer (no statistic, measured by a sensor of its own,
 *   not imported yet, or not known).
 * A real measurement of the dashboard is never offered for replacement
 * (#140), and Undo / Remove stay offered whatever happened since. */
export type EnergyState =
  | { kind: "taken_over"; device: string }
  | { kind: "added" }
  | { kind: "tracked" }
  | { kind: "suggested"; device: TrackingDevice }
  | { kind: "available"; others?: true }
  | { kind: "none" };

export function energyState(listing: TrackingListing | null, key: string): EnergyState {
  const a = listing?.appliances.find((x) => x.key === key);
  if (!listing || !a) return { kind: "none" };
  if (a.in_dashboard && a.taken_over) return { kind: "taken_over", device: a.taken_over.name };
  if (a.in_dashboard && a.added) return { kind: "added" };
  if (a.in_dashboard) return { kind: "tracked" };
  if (a.blocked) return { kind: "none" };
  const first = pickList(listing, key)[0];
  if (first) return { kind: "suggested", device: first };
  if (a.addable !== true) return { kind: "none" };
  return replaceList(listing, key).length ? { kind: "available", others: true } : { kind: "available" };
}

/** The devices an appliance may replace, in the order of its suggestions:
 * the estimates of the dashboard that are probably it, never a real
 * measurement, nothing for a blocked appliance. */
export function pickList(listing: TrackingListing | null, key: string): TrackingDevice[] {
  const a = listing?.appliances.find((x) => x.key === key);
  if (!listing || !a || a.blocked) return [];
  return a.suggested
    .map((s) => listing.devices.find((d) => d.stat_consumption === s.stat_consumption))
    .filter((d): d is TrackingDevice => d !== undefined && d.estimate === true);
}

/** The devices offered in the Replace form (#164): the suggested estimates
 * first, then the other estimates of the dashboard by name (a template the
 * user marked as an estimate is never suggested: nothing ties it to a
 * relay); never a real measurement, nothing for a blocked appliance. */
export function replaceList(listing: TrackingListing | null, key: string): TrackingDevice[] {
  const a = listing?.appliances.find((x) => x.key === key);
  if (!listing || !a || a.blocked) return [];
  const first = pickList(listing, key);
  const rest = listing.devices
    .filter((d) => d.estimate === true && !first.includes(d))
    .sort((x, y) => x.name.localeCompare(y.name) || x.stat_consumption.localeCompare(y.stat_consumption));
  return [...first, ...rest];
}

/** Whether replacing ``stat`` is the user's own pick rather than a
 * suggestion: the form then asks to check it is this appliance. */
export function isSuggested(listing: TrackingListing | null, key: string, stat: string): boolean {
  return pickList(listing, key).some((d) => d.stat_consumption === stat);
}

/** The devices of the dashboard computed by Home Assistant (#164), by name:
 * those the user may mark as an estimate, or that are marked. */
export function computedList(listing: TrackingListing | null): TrackingDevice[] {
  return (listing?.devices ?? [])
    .filter((d) => d.computed === true)
    .sort((x, y) => x.name.localeCompare(y.name) || x.stat_consumption.localeCompare(y.stat_consumption));
}

/** The device preselected for Replace: the first suggestion, else none. */
export function preselected(listing: TrackingListing | null, key: string): string {
  return pickList(listing, key)[0]?.stat_consumption ?? "";
}

/** The devices of the dashboard the added appliance may be nested in (a
 * sub-meter whose circuit feeds it, #108), by name; none by default. */
export function parentList(listing: TrackingListing | null): TrackingDevice[] {
  return [...(listing?.devices ?? [])].sort(
    (x, y) => x.name.localeCompare(y.name) || x.stat_consumption.localeCompare(y.stat_consumption),
  );
}
