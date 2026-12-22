# Energy Mapper

Energy Mapper finds the appliances of the home in the curve of the
whole-house power meter (non-intrusive load monitoring). Every night it
analyses the previous day from the recorder history and stores a report:
house consumption, base load, appliances driven by a switch, recurring
signatures (appliances not identified yet) and the biggest peaks with what
was running.

The add-on only **reads** Home Assistant: states, entity registry, Energy
dashboard settings and recorder history. It never calls a service and never
changes your configuration. Everything stays local: no cloud service, no
telemetry.

The reports are shown by the **Energy Mapper integration** (installed with
HACS), which finds this add-on automatically and adds the Energy Mapper panel
to the sidebar. The integration also turns the switched loads and the named
signatures into devices with sensors and **hourly energy statistics** that
can be added to the Energy dashboard. Installation, configuration and how to read the panel: see
the [README](https://github.com/sylvaing/ha-energy-mapper#readme). How the
analysis works: see the
[design document](https://github.com/sylvaing/ha-energy-mapper/blob/main/docs/design.md).

Results are **estimates** from one meter, not measurements: only the
sub-meters are measured.

## How it works

1. On start, the add-on analyses the past days that have no report yet, up to
   `backfill_days`, as long as the recorder still holds the whole day.
2. Every day at `analysis_time` it analyses the previous day (and catches up
   any day missed while it was stopped).
3. Each report is stored, gzip-compressed, in `/data/reports`. The folder is
   part of the add-on backups.
4. After each analysis the **signature registry** is updated: the
   activations of all the stored days are clustered together to learn the
   appliances of the home across days (see below), and old data is pruned.
5. Then the signatures to review are compared with the state changes of the
   Home Assistant entities that may tell when an appliance runs (see
   [Entity suggestions](#entity-suggestions)).
6. The newest day analysed by a pass is also used for the **self-test**: a
   measured device is hidden in a copy of the analysis, to check that the
   curve finds it again (see [Self-test](#self-test)).

Days run from midnight to midnight in the time zone of Home Assistant. The
analysis of a day reads the 3 hours before it (the appliances already on)
and, since add-on 0.32.0, the 4 h 20 after it for the multi-phase cycles
(a dishwasher started late in the evening), since add-on 0.46.0 for
the blocks of variable power (a heat pump running at midnight) and, since
add-on 0.67.0, for a small appliance still on at midnight (a television),
and for nothing else: this is why the default
`analysis_time` is 04:30. A day analysed earlier (the add-on restarted just
after midnight, an earlier `analysis_time`) is analysed with what is
recorded, and again at a later pass.

## Configuration

Nothing to configure if the **Energy dashboard** is set up: the add-on reads
the grid meter, the solar production, the battery and the individual devices
from it. It uses the power sensor declared in the dashboard with each source
and device (Home Assistant 2025.11 and later), in Home Assistant's sign
convention for the sources (grid positive when importing, battery positive
when discharging); a grid connection can be declared by its power sensor
alone. Otherwise it finds the power sensor (W) that goes with each energy
sensor (kWh) of the dashboard. A device whose guessed sensor you excluded or
use to teach an appliance keeps that sensor.

An appliance whose estimate you replaced, in the Energy dashboard, by its
Energy Mapper statistic (`energy_mapper:load_…_energy`) stays measured: the
add-on maps the statistic back to its relay, with the polarity it learned.
The integration does that replacement for you (*Replace <device> in the Energy
dashboard* on the appliance's card, after a confirmation; only for a device that
is an estimate, never a real measurement such as a smart plug, integration
0.30.0+; a template counts as a measurement until you mark it as an estimate in
the panel, integration 0.36.0+); the replaced sensor is then no longer read, so it is no longer
subtracted from the house curve.

A template you marked as an estimate in the panel (add-on 0.48.0+ with
integration 0.37.0+, #175) is not subtracted either, even before an appliance
replaces it: a fixed power computed while a relay is on is no measurement, so
its load stays in the house curve, to be found as a signature or measured
from its appliance's relay. The integration sends the marks with the
appliances; *Count as a measurement* makes it a sub-meter again. Both apply
from the next analysis (a past day keeps its report until analysed again).

All other options are manual overrides, for installations without an Energy
dashboard or when the automatic choice is wrong. With the **Energy Mapper
integration**, set them in its options instead (Settings → Devices & services
→ Energy Mapper → Configure): the integration keeps them in Home Assistant and
sends them to the add-on, where they take precedence over the add-on options
below (see `PUT /api/settings`).

| Option | Default | Description |
|---|---|---|
| `analysis_time` | `04:30` | Local time of the nightly analysis. |
| `backfill_days` | `30` | Past days analysed when they have no report yet. |
| `half_life_days` | `30` | Age at which a past use counts half in the signature registry. |
| `report_retention_days` | `90` | How long the full daily reports (with the curve) are kept. |
| `peak_window_days` | `30` | A peak is notable above 80 % of the highest power of this many past days. |
| `self_test_devices` | `1` | Measured devices (sub-meters) hidden per night by the [self-test](#self-test); `0` disables it. |
| `grid_entity` | Energy dashboard | Grid power sensor (W or kW), positive when importing. |
| `grid_export_entity` | Energy dashboard | Export power sensor, for meters that report import and export separately. |
| `grid_invert` | `false` | The grid sensor is positive when exporting. Not applied to a sensor declared in the Energy dashboard, which has Home Assistant's sign. |
| `pv_entity` | Energy dashboard | Solar power sensor. |
| `battery_entity` | Energy dashboard | Battery power sensor, positive when discharging. |
| `battery_invert` | `false` | The battery sensor is positive when charging. Not applied to a sensor declared in the Energy dashboard, which has Home Assistant's sign. |
| `house_entity` | empty (off) | A meter of the house itself, downstream of the battery and the solar inverter: see [House meter](#house-meter). |
| `submeters` | Energy dashboard | Power sensors of measured appliances, subtracted before the analysis. |
| `switched_loads` | Energy dashboard | Appliances driven by a switch. |
| `step_threshold_w` | `300` | Smallest power change considered as an appliance switching. |
| `night_step_threshold_w` | empty (off) | Smaller steps, down to this value, are also kept while the solar panels produce nothing: see [Night threshold](#night-threshold). Only with a PV sensor. |
| `adaptive_threshold` | `false` | Experimental: smaller power changes are also kept where they stand out of the measured noise of the curve, and listed apart: see [Threshold adapted to the noise](#threshold-adapted-to-the-noise). |
| `cold_appliances` | `false` | Experimental, needs `adaptive_threshold`: the small uses that come back regularly (fridge, freezer) are learned, followed and proposed for review: see [Cold appliances](#cold-appliances). |
| `reactive_power` | `false` | Experimental, needs `adaptive_threshold`: the power factor (or the reactive power) of the grid meter tells apart small appliances of the same power: see [Reactive power](#reactive-power). |
| `variable_blocks` | `false` | Experimental: a block that ramps up, modulates and comes back down (an inverter heat pump, an EV charge that follows the sun) is one use: see [Blocks of variable power](#blocks-of-variable-power). |
| `pulse_trains` | `false` | Experimental: an appliance that holds its temperature with short full-power pulses at irregular intervals (an oven) is one use: see [Pulse trains](#pulse-trains). |
| `reactive_entity` | grid meter's device | The reactive power (var) or power factor sensor of the grid meter, when it is not found on the device of the grid power sensor. |
| `peak_threshold_w` | 80 % of the recent maximum | Fixed threshold of the notable peaks (for example the subscribed power). |
| `live_view` | `true` | The [live view](#live-view) of the panel's *Live* tab. It runs only while the tab is open; `false` turns it off entirely (kill switch). Add-on option only. |
| `log_level` | `info` | `debug`, `info`, `warning` or `error`. |

Example of manual settings:

```yaml
grid_entity: sensor.grid_power
pv_entity: sensor.solar_power
submeters:
  - sensor.heat_pump_power
switched_loads:
  - entity_id: switch.water_heater
    name: Water heater
  - entity_id: switch.radiator_pilot_wire
    name: Radiator
    on_states:
      - "off"
```

`on_states` lists the states in which the appliance runs (default `on`). A
switch that cuts the pilot wire of a radiator lets it heat when it is `off`.

A relay (`switch`, `input_boolean`, any entity but a `sensor`) is measured
from the power step at its transitions. An **operation state** (a `sensor`,
typically of the `enum` device class with `run` / `stop`, add-on 0.14.0+) is
measured over each run instead: what the house draws above its usual level
around the run (the mean of the 20 minutes before and after, without their
highest 20 %), minute by minute. A connected appliance that starts slowly
(a heat-pump dryer), or whose power changes during its cycle (a dishwasher),
gets its energy; a run that draws less than 50 W on average (a delayed start)
does not count; a pause shorter than 10 minutes stays inside the run. Such a
load does not hide the appliance's own steps from the analysis, so its
signature can still be learned. Give its `on_states` (for example `run`).

What the curve shows during such a run is counted once (add-on 0.41.0+,
#130). A use found inside the run that agrees with what the appliance is
known to draw (the signatures linked to it; while its state teaches, the
heatings of its cycle or its level once two of its runs agree) is **its
own**: it is not in `activations` nor in `signatures`, but in the report's
`own_uses` (an activation with `load`, the entity of its appliance), and its
energy is in the load. Before anything is known (the first runs, or an
appliance whose runs never agree), the run itself tells (add-on 0.45.0+,
#166): a use is its own when the uses of its power hold at least a quarter
of what the run drew (the heatings of a dishwasher), or when it draws no
more than the level the run holds besides the uses found in it (the steps
of a dryer); an appliance on a plug, a kettle or a hob used meanwhile stays
a use. Every other use (another power, or one that starts before the run
or ends after it) is another appliance's: it stays a use, and the run is
measured without it, its usual level around the run too. Two such appliances
running together do not hold each other's power. Limits: a use of the power
of one of its heatings during the run (a kettle of 2 kW) is counted in it,
and so is what the curve did not find as a use.

A device of the Energy dashboard whose power sensor stays constant (often at
0 W) all day while its own energy counter increases is not a sub-meter: it is
not subtracted that day (role `energy_only`) and the finding
`flat_power_sensor` suggests learning it from its state.

A sub-meter does not report at the same instant as the grid meter: a smart
plug announces a change tens of seconds before or after, or only every 40 s.
Its energy is subtracted as measured, but in between the subtraction is wrong
by the appliance's whole power and would leave false steps (a phantom use of
the appliance's power lasting the lag, or a hole when a start-up peak is
held for 40 s by the plug). Since add-on 0.16.0 those steps are recognised
(the sub-meter's own reading changes while the house does not follow) and
left out of the pairing and of the signatures, also for an appliance on a
plug that modulates faster than the meters report (a hob). An installation
whose sub-meters report with the grid meter is analysed as before, and
estimated sub-meters explain nothing. The report gives, per sub-meter, the
steps explained and the measured lag (`quality.submeters`).

### Night threshold

Lowering `step_threshold_w` reveals small appliances (a TV, lighting, small
kitchen appliances). On a solar installation it also creates false steps in
the daytime: the PV and grid meters drift slightly apart while the sun is up.
`night_step_threshold_w` (add-on 0.13.0+, empty by default) lowers the
threshold only where that cannot happen:

- a step of at least `step_threshold_w` is always kept, as before;
- a smaller step, of at least `night_step_threshold_w`, is kept only when the
  solar production is known and stays below 20 W (median) in the minute
  before and in the minute after it.

It takes a value between 50 W and `step_threshold_w` (150 W is a good start)
and applies to the nightly analysis and to the live view alike. **It only
applies with a PV sensor** (Energy dashboard or `pv_entity`): without one it
has no effect, so lower `step_threshold_w` instead.

### Threshold adapted to the noise

The thresholds above are fixed: they were chosen for the noisiest hour of the
curve and apply in the middle of the night too, when the curve moves by a few
watts and a 70 W compressor stands out clearly. `adaptive_threshold` (add-on
0.17.0+, `false` by default, experimental) adds a threshold that follows the
measured noise:

- the noise is measured all along the curve, over the last 30 minutes (the
  robust spread of the changes the step detector looks at);
- a power change smaller than the thresholds above is also kept when it is at
  least 40 W and 4 times that noise: about 40 W in a quiet night, 100 to
  200 W under a changing sky, nothing more where the curve is noisier than
  that;
- a small change made by a load the add-on already knows is not a use to
  find: the ones a late sub-meter report leaves and (add-on 0.18.1+) the
  ones at the transitions of a switched load (a relay driving a 100 W pump)
  are set aside;
- these **small uses** are listed apart in the daily report (`small_uses`).
  They are not signatures: they are not proposed for review, not tracked as
  appliances and not counted in the breakdown of the curve. A real curve has
  tens of them a day; those that come back regularly (a fridge, a freezer)
  are grouped and proposed by the [cold appliances](#cold-appliances) option.
  Since add-on 0.66.0 the two steps of a small pair the curve refuses are
  paired again (a switch-off given to an older switch-on of the same size
  finds its own, a minute or two before): a short small use is no longer
  lost that way;
- a **small appliance on for hours** (add-on 0.19.0+: a television, a
  set-top box, a computer at about 100 W for half an hour to eight hours) is
  looked for as one use. Two steps of the same size are not enough at that
  power, so the add-on checks the level of the curve, once what it already
  explains is taken out: it must go up at the start, stay up, and come down
  at the end. An appliance that stops in two steps a few seconds apart is
  seen as stopping once. When a big load or the solar production hides one of the two
  steps, the other end is where the raised level stops, if that is known
  within a quarter of an hour and the house is then back where it was. A use
  that fails these tests is not reported: missing one is preferred to
  inventing one. While an appliance followed by its state (a dishwasher,
  a dryer) draws, the curve cannot be read for this (add-on 0.20.1+: only
  while it draws, no longer during its whole state). Since add-on 0.63.0 a
  small appliance is still found **around** such a cycle, on what the curve
  shows of it outside: as one use when the cycle is in its middle (its two
  steps alike, the level raised before the cycle and after it, at the same
  height), and from the end of the cycle when it started during it (or up
  to its start when it stopped during it): that end is then `unknown` in
  the report, and the use is no longer than what was seen. A small
  appliance on only while such a cycle draws is not found that time. Where more was taken
  out of the curve than the house drew (add-on 0.64.0+: the level is more
  than 50 W under zero, mostly under a use made of two steps that were not
  one appliance's), the level is unknown too: nothing is compared with
  those minutes, and no use is read across more than a quarter of an hour
  of them, nor around them as it is around such a cycle. A use **still on
  at midnight** (add-on 0.67.0+) is one use, of the day it started: that
  day reads it whole in the hours after it (up to 4 h 20), from its
  switch-on; the next day finds it again and gives it the energy of its own
  hours without counting a second use (`carried: true` in the report). One
  that started before 21:00 is not seen again by the next day. Such a use is first only listed (`small_uses`, `long`).
  When it comes back, 4 uses on 3 different days at the same power, it
  becomes a **signature of kind `small`** (`small-90w`), proposed for review
  like any other: name it, validate it, make it an appliance. From the next
  analysis on its uses are counted in the breakdown and the statistics. The
  earlier days keep their report: analyse them again to count them too.

Everything else is analysed exactly as without the option: the same steps,
activations, signatures and energies, in the nightly analysis and in the live
view (whose feed does not show the small uses). The night threshold keeps its
meaning: what it keeps is a normal use, proposed for review as before.

The report also gives, whatever the option, how well the meters let the curve
be read (`quality.meters`): the noise of the curve apart from and during the
solar hours, and the smallest step it can show (`visible_w`). An appliance
measured by a plug is said *too low for the whole-house curve* from that
figure, no longer from the thresholds: under the thresholds but above the
noise, the panel says that the curve shows it and that appliances this small
are not tracked yet.

### Cold appliances

A fridge or a freezer runs a few minutes, pauses and starts again, day and
night. `cold_appliances` (add-on 0.18.0+, `false` by default, experimental)
finds such appliances among the low steps of the adaptive threshold: it does
nothing without `adaptive_threshold`.

- **Learned in the quiet hours.** Where the solar panels produce nothing and
  no larger appliance switches, the on-steps and off-steps that come back
  with the same sizes, the same run length and a regular pause are one
  appliance (at least 5 runs). Two appliances are told apart by their steps,
  which differ (a compressor starts higher than it stops).
- **Followed all day.** The appliance is then followed through the low steps
  of the whole day: a run with one step missing is completed (the other edge
  is looked for in the curve, where the usual run length says it is due), one
  or two runs missing between two others are filled.
- **Estimated where it cannot be followed.** In the busy hours its energy is
  estimated from the rhythm learned in the quiet hours. This part is an
  estimate, not a detection: the report gives it apart (`estimated_kwh`) and
  the panel shows its share.
- **A signature of its own kind** (`cold`, id `cold-80w`): "runs in cycles
  all day, about 80 W, every 43 min". It is proposed for review and named like
  the others; its energy leaves the unexplained share of the day. The model
  is kept by the registry: on a day whose night taught nothing, the appliance
  is still followed; when it is gone, it is no longer reported.

Everything else is analysed as without the option; the small uses stay
listed as before, and the live view is unchanged.

### Reactive power

A television and a fridge both make a step of about 100 W: on the power
alone they cannot be told apart. Many whole-house meters also report their
**power factor**, or their reactive power, and that differs with the nature
of the appliance: a motor draws reactive power, a heating element none, an
electronic power supply gives some back. `reactive_power` (add-on 0.20.0+,
`false` by default, experimental) reads it: it does nothing without
`adaptive_threshold`, and nothing without such a sensor.

- **The sensor is found on the grid meter.** The reactive power sensor (var)
  of the device that reports the grid power, else its power factor sensor.
  When that device has several and nothing tells which goes with the grid
  power, none is taken: name it with `reactive_entity`. Only with a single
  grid meter, and not with a [house meter](#house-meter).
- **Nothing to configure about it.** Percent or fraction, its rounding, and
  which sign means inductive are read from its values. A power factor whose
  sign does not tell inductive from capacitive (always positive, or the sign
  of the direction of the power) is not used; nor is the apparent power. A
  house that never exports and stays capacitive (or inductive) a whole day
  gives nothing to tell either: it is not read on that day.
- **What it changes.** Two small power changes are no longer put together
  when their reactive power differs: the small uses are paired better, a
  cold appliance no longer takes the steps of another appliance of its
  power, two fridges with the same steps become two appliances, and a long
  small use that comes back becomes one signature per kind of appliance
  (`small-90w` and `small-90w-2`) instead of one for all those of that power.
- **Its limits.** A power factor rounded to one percent says something while
  the house draws under about 1 kW: next to a big appliance nothing is
  read, and the analysis does as before. Two appliances whose reactive
  powers are less than 20 var apart stay mixed up. With solar panels it is
  read only while they produce nothing: the inverter's own reactive power
  moves with the production.

The report says what the sensor gave (`quality.reactive`), and each small
use, cold appliance and signature that was measured carries its reactive
power (`reactive_var`, in var).

### Blocks of variable power

An inverter heat pump runs in blocks of an hour or two: it starts with a
ramp of 30 s to a few minutes, its power modulates while it runs, and it
stops with a step, in stages or with a ramp down. The analysis looks for
steps and pairs an on-step with an off-step of the same size, so such a
block is hardly ever a use and its energy stays *unexplained*.
`variable_blocks` (add-on 0.25.0+, `false` by default, experimental) ends
the analysis with a look at what is left unexplained, minute by minute:

- **A block** starts where what is left rises by at least the step
  threshold above its level of the 10 minutes before, within 5 minutes (one
  step or a ramp), and lasts while it stays at least half the threshold
  above that level. A dip of up to 2 minutes does not end it, nor (add-on
  0.38.0+) a stop of up to 5 minutes followed by at least 5 minutes above
  it again: a heat pump that defrosts, or goes from heating to hot water.
  It is kept when it lasts 15 minutes to 12 hours with a mean of at least
  the threshold above the level.
- **A block running at midnight** (add-on 0.46.0+) is one use, of the day
  it started: that day reads it whole in the hours after it (up to 4 h 20,
  as far as it runs within them). The next day finds it again and gives it
  the energy of its own hours, without counting a second use (`carried:
  true` in the report). Before, it was a stub on the first day and a second
  block on the next. A block that started more than 3 hours before midnight
  is still only counted up to midnight.
- **One use**, measured by its energy above the level before it, minute by
  minute; its power is its high level (`power_w`, the 90th percentile) and
  `duty` its mean over it. Blocks of similar power (50 % apart; 30 % before
  add-on 0.38.0, which gave a heat pump a signature per weather) make a
  signature of kind `variable` (`var-1300w`, "up to 1.3 kW, varying"),
  proposed for review like the others.
- **Nothing else changes**: the uses found from the steps are taken out
  first and stay as they are, so only the unexplained energy shrinks.

**Named, a variable appliance takes back its fragments** (add-on 0.26.0+):
once an appliance names a `var-…` signature (or the review validates it),
its blocks are looked for even with the option off, and a block of its power
absorbs the uses found inside it that are not above 1.25 times its power
(the steps of its modulation, paired): they leave the uses and the review,
and the block is measured again with them. Before you name it, nothing
moves. Since add-on 0.49.0:

- it **claims its runs before the pairing**: a run the pairing took first (a
  hot-water run on top of the heating, paired into dozens of uses) left only
  pieces of a block. The run is looked for with those uses left in the
  curve, and where one of its blocks lies in it, a use of the run is taken
  back when the run is there without that use (a load that starts the run or
  carries it on stays itself) and the block does not then go beyond what the
  uses and the blocks it replaces covered;
- it **leaves the appliances of their own alone**: a signature of simple or
  cycling uses that an appliance names, that the review validated, or that
  was seen three times not inside one of its blocks (a kettle, a hob, a water
  heater) keeps its uses, also when they fall during a block. So name or
  validate what is not the heat pump, and it stays out of it from the next
  analysis.

**One appliance, one range of power** (add-on 0.52.0+). A heat pump's high
level follows the weather and the hot water (0.4 to 3 kW on one
installation), so its blocks make several `var-…` signatures. Once they are
named for one appliance:

- they cover **one range**, from the lowest of them less the tolerance
  (50 %) to the highest plus the tolerance, and what their uses covered
  since they are named (`seen_w` in the registry). A block anywhere in that
  range is a use of the appliance, of the nearest of its signatures, and
  makes no new signature to review; a signature that was not named and lies
  in the range joins it. A signature you **ignored** keeps the blocks that
  are nearer to it;
- a new `var-…` signature **next to that range** (its own range touches it:
  a hot-water run at 2.9 kW for a heat pump named up to 2 kW) is offered to
  the appliance in the review: `GET /api/review` gives it `"part_of":
  {"key", "name", "via": "variable", "range_w": [low, high]}`, and the
  panel (integration 0.38.0+) opens its card on *Merge into an appliance*
  with that appliance chosen. Merged, it widens the range; you can also
  name it as another appliance, wait or ignore it. One far from the range
  (an EV charge at 7 kW) is proposed as any other.

**Declared with an entity** (add-on 0.26.0+): a switched load can carry
`variable: true` (in `switched_loads`, or *Power varies while it runs* on an
appliance driven by a switch): an EV charger, a heat pump whose entity (a
relay, a charging state, a compressor sensor) tells when it runs. It is
measured over each run like a connected appliance's operation state (runs up
to 12 hours), and every power change inside a run (within a minute) is its
own: nothing of its modulation is paired nor proposed for review. Another
appliance used during one of its runs is counted in it.

Limits: until it is named, the steps a heat pump's modulation makes can
still be paired into short uses next to its block (not counted twice), and a
run the pairing took first (a hot-water run with its backup heater) stays
in pieces; a low stage close to the house's own load (a heat pump idling at
280 W while the fridge stops) ends the block, and only an entity telling
when the appliance runs follows it (*Declared with an entity*, above: on a
contributor's heat pump, with a state taken from its sub-meter, 95 % of
the energy it measures instead of 84 % once
named and 76 % before); two variable appliances
at once are one block; an unpaired steady load of a quarter of an hour or
more is a block too (on a house without a variable appliance, the blocks
are cooking sessions and the like: ignore their signatures in the review);
nightly only, not in the live view.

### Pulse trains

An oven that keeps its temperature switches its element on at full power for
some tens of seconds, then off for a minute or so, at intervals that depend
on the door, the dish and the setting. Each pulse is a pair of steps, but a
pulse of one or two meter readings is read at a different power each time
(the meter averages, so a pulse is often caught halfway), and the steps of
other appliances fall between them: a bake of an hour becomes a dozen
signatures of one or two uses, none of them the oven, and its heatings look
like a multi-phase cycle. `pulse_trains` (add-on 0.33.0+, `false` by
default, experimental) starts the nightly analysis with a look at the curve
itself:

- **A pulse** is an excursion of the house power above the level under it,
  shorter than 5 minutes. That level is what stays of the curve once
  everything shorter than 5 minutes is removed, so a load that starts or
  stops during the bake moves the level, not the pulses.
- **A train** is at least 6 pulses, no more than 2 minutes apart, all of one
  power: the one their flat tops show (three readings within 10 %), 600 W at
  least. A pulse too short to show a flat top belongs to the train when its
  highest reading is between 40 % and 120 % of that power. Trains are looked
  for from the highest power down, so a small appliance pulsing under an
  oven is its own train.
- **One use** of kind `cycling`, with `pulses: true`: its power is that of
  the flat tops, its energy the area of its pulses (a pulse read above the
  power is counted at the power), `duty` the share of the time it was on.
  When the level comes down by about that power just before the first pulse
  (the heating-up, up to 30 minutes), that stretch is part of the use.
  Trains of similar power are one signature (`cyc-3300w`), proposed for
  review like the others.
- **Left alone** when the analysis already understands it: half of its
  pulses or more are uses of that power (a heater's regular bursts, a hob
  session whose pulses pair), or it lies in a recognised multi-phase cycle.
- **The rest** is analysed as before on the curve without the trains: an
  appliance that runs during a bake is found under it, and nothing changes
  away from the trains. The trains are looked for in the readings the
  analysis trusts (not those set aside while the solar value moves).

Limits: nightly only (nothing in the live view); a pause of more than 2
minutes between pulses ends the train, so a long bake can be two or three
uses of the same signature; fewer than 6 pulses (a dish kept warm for a few
minutes) are left to the steps; what the appliance draws all along (fan,
lamp, about 150 W) is not in the pulses and stays in the base or
unexplained; a short load (a kettle, a microwave under 5 minutes) that
shows no flat top and falls between the pulses is counted with them, and a
pulse stacked on such a load is read too high and counted at the train's
power; two appliances pulsing at the same power at once are one train; an
hob at a low setting pulses too and becomes a train of its
element's power, which is right, but a hob with several zones gives one
signature per power.

### Solar readings that come late

The house load is the grid power plus the solar production, read from two
meters that do not report at the same moment. When a cloud passes, the grid
power moves at once and the solar value comes a few seconds later: the house
load shows a step that is no appliance, then the opposite step. Since add-on
0.16.0, with a PV sensor, the readings whose solar value is about to move by
half of `step_threshold_w` or more within the next minute are set aside
before the steps are looked for; the level before them is kept meanwhile. A
cloud then shows no step, and an appliance switched on during a cloud is
found with its real power, up to a minute late. There is nothing to set. In
the live view, while the panels produce, a step shows once the solar value
has changed (a minute later at most); at night nothing changes.

This needs a solar power sensor that reports a change of the production
within a minute. Otherwise the finding `slow_solar_meter` says how long it
takes: prefer a local reading of the inverter (a few seconds) to a cloud
service that updates every few minutes. With a [house meter](#house-meter),
none of this applies: the production is not in the house load.

### House meter

With a battery or solar panels, the house load is rebuilt as grid + solar +
battery. When those sensors are not read at the same instants (a cloud
integration polled every few seconds, typically), the load jumps for a few
seconds each time the battery starts or stops or a cloud passes: steps that
are no appliance, and energy left unexplained.

If a meter measures the house itself, downstream of the battery and the
solar inverter (a channel of an energy meter at the input of the
distribution board, or the inverter's own "house consumption" sensor), set
it as `house_entity` (add-on 0.21.0+; also in the integration's options,
*Sensors*). Then:

- the house curve, its steps and its peaks come from that meter alone, and
  the residual is that meter minus the sub-meters;
- grid, solar and battery are still read, at that meter's readings, for the
  day totals (import, export, production, battery), and the solar
  production for the [night threshold](#night-threshold);
- the [late solar readings](#solar-readings-that-come-late) are not set
  aside, and `slow_solar_meter` is not reported: they do not move the house
  meter;
- the [reactive power](#reactive-power) is not read: its sensor is the grid
  meter's, and with a battery or an inverter in between a power change of
  the house is not one of the grid. The report says so (`quality.reactive`:
  `usable` false, `reason: "house_meter"`);
- the live view follows the same meter, and no longer marks a power change
  as doubtful because the production moved with it.

**Where the meter must be.** Downstream of the battery and of the solar
inverter, and upstream of everything the house draws, every sub-meter that
is subtracted included. A meter that misses a part of the house, or a
sub-meter wired outside of it, gives a wrong residual without any error:
nothing can check it.

The meter must be signed like a consumption (positive, in W or kW) and
report at least every few seconds: it drives the timeline. The grid power
sensor is still needed (the day's import and export come from it). A sensor
missing from Home Assistant is reported (`unavailable`) and the analysis
goes back to grid + solar + battery.

## Reports

Each report is a JSON document with:

- `day`, `start`, `end`, `time_zone`: the analysed period;
- `energy_kwh`: house, grid import and export, solar, sub-metered, base load,
  known loads, signatures and the unexplained rest;
- `max_house_w`, `peak_threshold_w`: the highest house power of the day and
  the threshold of the notable peaks;
- `curve`: the stacked breakdown of the house load, one point per minute;
- `known_loads`: switch-driven appliances with their measured power;
  an operation-state load adds `mode: "run"` and its `runs`, a variable load
  (add-on 0.26.0+) `mode: "variable"` and its `runs`; both give when they
  ran (`intervals`, add-on 0.60.0+);
- `signatures`, `activations`: the appliances found in the curve that day.
  Their `signature` is a daily cluster id; the API adds `registry_id`, the
  long-lived id of the signature registry. A heater regulating on its own
  thermostat (regular bursts of the same power, at least 4, up to 15 minutes
  apart; add-on 0.16.0+) is one `cycling` activation with its `duty`, `on_s`
  and `period_s`, and `blocks`: `[[start, end]]`, when it was on. A block of
  variable power (add-on 0.25.0+, only with `variable_blocks`) is one
  activation with `variable: true`, `level_w` (what was left before it) and
  `max_w` (its highest minute), and (add-on 0.46.0+) `carried: true` when it
  began the day before, whose use it is; its `power_w` is its high level and `duty`
  its mean over it, and its signature is of kind `variable`. A pulse train
  (add-on 0.33.0+, only with `pulse_trains`) is a `cycling` activation
  with `pulses: true`: `power_w` the power of its pulses, `blocks` when it
  was on (the heating-up first), no steps of its own;
- `cycles`: the candidate cycles of multi-phase appliances (dishwasher,
  washing machine, dryer): `start`, `end`, `power_w` (the heating power),
  `energy_kwh`, `phases` (`kind` `heat` or `motor`, `offset_s`,
  `duration_s`, `power_w`), and `template` when it was recognised as a
  cycle of a `multiphase` signature. A recognised cycle is also one
  activation with `multiphase: true` and its `phases` (its `power_w` is its
  mean power); the activations inside it (its heating phases) are not
  listed again. A cycle found from its heatings alone (add-on 0.27.0+) has
  `skeleton: true`; the other loads between its heatings keep their own
  activations;
- `small_uses` (add-on 0.17.0+, only with `adaptive_threshold`): the uses
  under the thresholds that stand out of the noise of the curve, each with
  `start`, `end`, `power_w`, and the size of its two steps `on_w` and
  `off_w`. They are in no other field of the report. A long one (add-on
  0.19.0+) adds `long: true`, `how` (`detected`: two steps, or `completed`:
  one step and the level of the curve) and how each end was found (`on`,
  `off`: `detected` or `level`); once it is a signature of kind `small`,
  its uses are in `activations` instead (`small: true`, with the same
  `how`, `on`, `off`) and in `signatures`;
- `cold` (add-on 0.18.0+, only with `cold_appliances`): the cold appliances
  of the day, each with its model (`on_w`, `off_w`, `power_w`, `on_s`,
  `period_s`, `duty`), its runs (`cycles`: `start`, `end` and `how`:
  `detected`, `completed`, `placed` or `filled`), where it was not followed
  (`estimated`), and `energy_kwh` with its estimated part `estimated_kwh`.
  Each one is also in `signatures` with kind `cold`;
- `peaks`: the day's top episodes (up to 5, above 80 % of the day's own
  maximum, so a normal day always has some) and what was running
  (`registry_id` on the signature parts). The parts never add up to more
  than the house draws (add-on 0.23.0+): the known loads, then the
  signatures, are scaled down to what is left, as in the curve, with the
  power before in `scaled_from_w`, so `unexplained_w` is never negative.
  `notable` is `true` when the episode reaches `peak_threshold_w`;
- `quality`: number of samples, steps (without those the sub-meters'
  reports made), longest gap, computing time; `submeters` (add-on 0.16.0+):
  per measured sub-meter with something to say, `explained_steps` and the lag
  of its isolated changes against the grid meter (`changes`, `located`,
  `lag_s` the median, `lag_min_s`, `lag_max_s`; 0 when it reports between the
  same two grid readings, positive when late); with a PV sensor (add-on
  0.16.0+), `solar_held` (the readings set aside because their solar value
  was about to move) and `solar_interval_s` (how long the solar sensor takes
  to report a change of the production, `null` on a day without enough
  changes); `meters` (add-on 0.17.0+): the reporting intervals of the grid
  meter and of the solar meter while it produces (`grid`, `solar`:
  `median_s`, `p90_s`), the step detector's window (`window_s`), the noise of
  the curve apart from the solar hours and during them (`noise_w.no_solar`,
  `noise_w.solar`, in W; `null` with too few readings) and the smallest step
  the curve can show at its quietest (`visible_w`); with `adaptive_threshold`,
  `low_steps` (the steps kept under the thresholds);
- `ground_truth` (add-on 0.11.0+, only while an appliance learns from a
  sensor): per taught appliance, `key`, `entity_id`, its `runs` that day
  (`start`, `end`, `energy_kwh`, `power_w`, `max_w`, `kind`, `duty`, and
  `on_s`/`period_s` for a cycling run, `phases` for a multi-phase one),
  `covered` (the periods the sensor reported), `covered_s` and `energy_kwh`.
  A connected appliance (add-on 0.14.0+) adds `mode: "state"`,
  `program_recorded` when it has a programme state, and per run `source:
  "state"`, `baseline_w`, `program`, `counter_kwh` and `named_phases`
  (`state`, `offset_s`, `duration_s`, `power_w`);
- `config`: the sensors used, derived from the Energy dashboard; `tracked`
  gives each device's role that day, and `submeters` (add-on 0.40.0+) the
  sub-meters subtracted that day with the share of the day each one had a
  reading (`entity_id`, `name`, `estimated`, `coverage`). A device of the Energy dashboard whose
  sensor is unavailable when a past day is analysed (again) is a sub-meter of
  that day if it has readings on it, subtracted over the hours they cover
  (#104); its `unavailable` finding then carries `history: true` and the
  `coverage` of the day, or `history: false` when it had none and was left
  out. Today's rule (available now) still decides for the live view;
- `findings`: what is worth checking (sensor without power sensor,
  unavailable device, estimated device far from what was measured...):
  `{kind, entity_id, detail, params}`. `kind` is stable and `params` holds
  what the sentence is made of (add-on 0.11.0+), so the panel writes it in
  the user's language; `detail` is the English sentence.

## Signature registry

An appliance used once a day is an isolated case in each daily report: it
only becomes recognisable across days. The registry clusters the activations
of all the stored days together, each one weighted by its age with an
exponential decay: with the default half-life of 30 days, a use from 30 days
ago counts half, 60 days a quarter, and so on. Recent habits dominate, a
replaced appliance fades out within weeks, and a rare appliance (used once a
week or a few times a year) stays known as long as its weight is meaningful.

Each signature keeps:

| Field | Description |
|---|---|
| `id` | Stable identity, for example `short-2000w` (steady, under 10 min), `medium-...` (10 to 60 min), `long-...` (over 1 h), `cyc-1400w` (cycling session), `cycle-2000w` (multi-phase cycle, named after its heating power), `cold-80w` (cold appliance, add-on 0.18.0+) or `small-90w` (a small appliance on for hours, add-on 0.19.0+). |
| `kind`, `band` | `steady`, `cycling`, `multiphase`, `cold` or `small`; `short`, `medium`, `long`, `session`, `cycle`, `cold` or `small`. A `cold` signature also has its model (`on_w`, `off_w`, `on_modes_s`, `run_s`, `pause_s`) and `estimated_kwh`, the part of its energy estimated where it was not followed; one use is one run of the compressor. |
| `label`, `appliance` | Name and key of the Home Assistant appliance this signature belongs to (`null` when none). A named signature is never forgotten. |
| `power_w`, `duration_s` | Typical power and duration (weighted medians). |
| `on_s`, `period_s`, `duty` | Typical cycle of a cycling session or of a thermostat's bursts (`null` for steady loads). |
| `weight` | Weighted number of uses (each use counts 1 when new, 0.5 after one half-life). |
| `count`, `days_seen` | Raw number of uses and of days with a use, over the stored history. |
| `per_week` | Weighted uses per week. |
| `first_seen`, `last_seen` | First and last day with a use. |
| `hours` | Weighted uses per local hour (24 values). |
| `energy_kwh`, `weighted_energy_kwh` | Energy of the stored uses, raw and weighted. |
| `examples` | The most recent uses: `day`, `start`, `end` (unix time), `power_w`. |
| `occurrences` | Every use of the last 60 days as `[start, duration_s, power_w]` (unix time, seconds, watts), sorted by start, at most 600 (the most recent ones): the day raster of the panel (add-on 0.9.0+). |
| `phases`, `cycle_kwh` | `multiphase` only: the template, its phases in order (`kind` `heat` or `motor`, `offset_s`, `duration_s`, `power_w`), and the typical energy of one cycle. |
| `created_at` | When the id was given (unix time). |
| `expected` | `true` for a signature declared by the user before it is seen ("Kettle, 2000 W"): no use yet; the first cluster of its group within 12 % of its power takes its id and name. |
| `held` | Add-on 0.60.0+ (#210), with `expected`: the expected signature of an appliance that learned from a plug or from its operation state. No use is matched to it, and a cluster takes its id only when its uses are shown to be the appliance's (against the appliance's runs the stored days know). `{"since", "candidate"?: {"id", "reason": "unproven" \| "shared", "uses", "correct", "false", "found"}}`: the cluster of its power that was looked at and stays an unnamed signature; `GET /api/review` marks it `held_by` (add-on 0.61.0+, #212). |
| `review` | The user's decision in the review of the panel, when there is one (see [Review](#review)). |
| `measured_by` | Only when a measured sub-meter measures this signature's appliance (add-on 0.40.0+, see [Measured by a sub-meter](#measured-by-a-sub-meter)): `entity_id`, `name`, `state` (`measured` or `unavailable`), `since` (first day of that state), `found_days`, `measured_days`, `power_w` (the sub-meter's power while it runs, `null` when not known) and `energy_ratio`. |

The id stays the same from one night to the next as long as the cluster is
still there: the clusters of the night are matched to the signatures of the
previous registry by kind, duration band and power (within 12 %). A new
cluster gets a new id. The daily reports keep their own daily cluster ids
(`signature`); the API adds the matching registry id (`registry_id`).

**Multi-phase appliances** (add-on 0.10.0+): the candidate cycles of the
stored days are clustered on their sequence of phases; a pattern seen at
least 3 times becomes a `multiphase` signature, proposed in the review like
the others. Its energy only moves to it once you name it (or validate it in
the review): from the next night, each cycle that matches its template is
one use of it, low-power phases included, and the activations inside the
cycle (its heating phases) no longer count for their own signatures.
Since add-on 0.27.0, heatings of about the same power less than 2 h 30 apart
are one cycle whatever runs between them (a dishwasher's pump may be under
the noise), two cycles of one programme are compared on their heatings and
the delays between them when that is closer, and a named programme with 2 to
4 heatings is also found from its heatings alone, at the delays its template
gives, even when another appliance runs between them (`skeleton: true` in
the report's `cycles`). A recognised cycle's power outside its heatings is at
most 1.5 times its template's there: the loads running beside it stay out.
Since add-on 0.32.0 a cycle that runs through midnight is found whole (the
analysis reads 4 h 20 after the day, for the cycles only): the day it
starts on lists it in `cycles`, once; the next day does not list it but,
for a named programme, has it among its `activations` too (it starts before
the day) so that its heating after midnight is not a use of its own. Each
day's `energy_kwh` counts the hours it has of the cycle, and the hourly
statistics count one use, on the day of the start. `ahead_s` in the report
is how long after the day was read (15600 when complete).
Since add-on 0.34.0 a heating that ends a few seconds before the appliance
switches another element on (one low reading between two levels, which the
step detector read as one small rise) is a use that ends there, and the
element that follows a short use of its own: such a programme's first
heating was missing from its cycles.
Since add-on 0.36.0 that changeover shows the appliance's second element (a
burst under 5 minutes that starts within a minute of the end of a heating,
at another power): the bursts of that power in the 2 h 30 after the cycle's
last heating are in the cycle, and one of at least 2 min 30 is a heating of
it, with its own phase (`kind: heat`, its start, length and power). A short
burst of another power, or after a cycle that showed no second element, is
left alone (a kettle). A candidate that low activity stretches past 4 hours
after its last heating is cut there instead of being dropped.
Since add-on 0.37.0 the heatings are chained by power: one joins the latest
chain of its own power (within 15 %, at most 2 h 30 after its last heating),
so another appliance heating at another power between a cycle's heatings, or
over one of them, no longer cuts the cycle (it is a chain of its own, and
its heatings stay out of the cycle). Two entries of `cycles` may then
overlap in time, and so may two recognised cycles (`multiphase` in
`activations`): what the load draws besides their heatings is counted once,
in the one nearest to its template first. An unrelated heating of the
cycle's own power between its heatings is still chained with them.
Since add-on 0.47.0 a heating joins the chain closest in power (not the
latest within 15 %), and a chain never spans more than the longest cycle
(4 h): the next heating starts another chain, so two runs back to back or a
heater cycling for hours give candidates instead of nothing. The registry
then looks for the programmes it has seen whole at least twice inside the
candidates that are like no other (more heatings than the programme: an
unrelated use of its power between them, two runs in one candidate): the
part that has the programme's heatings at its delays counts as a cycle of it
(`count`, `days_seen`, `hours`, `occurrences`), while `phases` and
`cycle_kwh` stay learned from the whole cycles. A candidate of a single
heating that lies between the heatings of a recurring programme's cycle does
not count towards a signature of its own (three cycles elsewhere do).
Since add-on 0.50.0 a chain longer than the longest cycle is cut in two
where the longer piece is the shortest (two runs back to back are two
candidates), and two kinds of candidates are no longer listed in `cycles`:
one heating whose low activity goes on after the candidate's end and weighs
more energy than the heating (a kettle or an oven, then the evening's
lights and television), and one whose "low activity" is at the heating
power or whose heating phase lasts more than 2 h 30 (an undeclared water
heater the steps did not pair whole). In the registry the programmes that
already recur take their cycles inside the other candidates first.
Since add-on 0.51.0 a use that is not on the curve all along (in a whole
minute of its span the load holds less than half its power: the steps
paired its switch-on with a switch-off that was not its own) claims, while
a heating of a candidate runs, at most what the load holds besides that
heating; it was taken out of the heating whole, which then read too low.
Since add-on 0.53.0 the steps no longer make such a pair in the first
place: a switch-off is not given to a switch-on when, in a whole minute
between the two, the house draws less than half the pair's power above its
base (the load was off: an appliance of 770 W that ran four minutes was a
use of an hour, closed by another appliance's switch-off). The switch-off
takes the next closest switch-on the curve allows, or stays alone. Other
appliances running at that time hold the curve up: the test can miss such a
pair, it does not refuse a use that is there.
Since add-on 0.56.0 a pair whose switch-on and switch-off are far apart in
size (three quarters of what the pairing tolerates, or more) must also show
once the uses whose steps agree are taken out of the curve while they run
(40 % of its power): another appliance running no longer makes one use of
two appliances' steps.
Since add-on 0.64.0 a pair made while a switched load in step mode runs (a
water heater on its relay) must also show once that load is taken out: the
readings where the relay's load draws, between two steps of its own, and
the curve holds it are read without it, and their median must stay 40 % of
the pair's power above the base. Under a water heater every switch-on of
its three hours passed with any switch-off of its size (a half-minute dip
of the heater itself closed by a hob's switch-off two hours later).
Since add-on 0.65.0 the pairs are also judged together: each one must show
(the median of the curve over it, 40 % of its power) once the switched
loads and every other pair are taken out, and where one does not, the pair
the curve holds least on its own is dropped first. Several pairs over the
same hours that the curve only holds one of, or a pair under a water
heater that is itself found as a pair, no longer pass. A relay whose
on-period has a step at one end only counts from that step for as long as
the curve holds its load.
Since add-on 0.55.0 the two steps of a pair the curve does not support are
paired again instead of being left alone (a switch-off only with a
switch-on more recent than the one it was dropped with): short uses whose
switch-off had first gone to an older switch-on are found. Since add-on
0.57.0 the same holds for the switch-on of such a pair: it only takes a
switch-off earlier than the one it was dropped with (freed from a pair of
seven minutes, a switch-on no longer makes a use of hours with a
switch-off of another appliance across a busy lunch). Whether a use
is on the curve all along is read on the points the step detector read (a
late solar reading set aside), and the live view applies the same rule to
its feed, with the base load of the last analysed day.
Since add-on 0.58.0 a candidate is a cycle of a named programme only when
the steps hold its heatings: under each heating phase that matches a heating
of the template, the uses of heating power the steps found must amount to
at least 77 % of the phase's power. A phase is read on the curve, where the
loads of a busy hour add up: two uses of 1.6 kW among the loads of a meal
being cooked read as a heating of 2.2 kW, and a lunch was counted as a run
of the dishwasher.
A heating the steps did not find at all is still recognised from the curve.

The registry also remembers the **switched loads** (power and polarity
learned on the days with transitions, with the same decay; a day without
transitions keeps the last known values, and the learned power is used when
a day has nothing to measure it; since add-on 0.62.0, #214, a load is found
inverted only when at least two of its switch's changes of the day, and
half of them, come with a step of the house, the state the switch is in
when the day's history starts is not a change, and what an older version
learned from a day turned over on a single transition is forgotten) and the threshold of the **notable peaks**:
80 % of the highest power of the last `peak_window_days` days, or of the day
itself when higher, to follow the seasons (a fixed `peak_threshold_w` replaces
it). Every daily report still lists the day's top episodes; only those that
reach this threshold are flagged `notable`. During the first days the
threshold is simply 80 % of the day's maximum; the days of the first
backfill, analysed newest first, only know the days stored before them.

## Storage

Everything is kept in `/data` (included in the add-on backups) and stays
bounded, whatever the age of the installation:

| Kept | Retention | Order of size |
|---|---|---|
| Full daily report, with the per-minute curve and, since 0.28.0, the power of each smart plug and sensor (`reports/`, gzip) | `report_retention_days` (90 days) | ~2 MB (about 0.6 MB more with 30 measured devices, 3.3 MB at the very most) |
| Day summary: everything but the curve (`summaries/`, gzip) | until the weight of its activations falls below 1 % (~200 days with a 30-day half-life) | ~1 MB |
| Signature registry (`registry.json`) | while a signature's weight is above 1 %; forever once it is named; the 100 most recently ignored ones after they fade out | tens of KB |
| Energy Mapper statistic id of each published appliance (`statistic_ids.json`) | forever | a few KB |
| The user's appliances, pushed by the integration (`appliances.json`) | until replaced | a few KB |
| State changes of the candidate entities, per day (`changes/`, gzip) | 31 days | ~10–100 KB per day |
| Entity suggestions of the signatures to review (`suggestions.json`) | replaced every night | a few KB |
| Self-test results, one entry per device tested per night (`self_test.json`) | 60 days | a few KB |

Pruning runs after each nightly analysis. The registry is rebuilt from the
day summaries if it is missing or unreadable. Reports stored as plain JSON
by version 0.1 are compressed on start.

## Internal API

The Energy Mapper integration reads the reports from the add-on on port 8099
of the internal network (the port is not exposed on the host). The add-on
announces itself to Home Assistant through Supervisor discovery.

| Request | Answer |
|---|---|
| `GET /api/health` | `{"status": "ok", "version": "0.13.0", "last_run": <unix time or null>, "days": <number of full reports>, "signatures": <registry size>, "storage_bytes": <size of /data>}` |
| `GET /api/days` | `{"days": [...], "summary_days": [...], "generated": {"YYYY-MM-DD": <unix time>}}`: days with a full report, and older days with only a summary, oldest first; `generated` tells when each full report was made |
| `GET /api/report/YYYY-MM-DD` | The report with the registry ids, or 404. For a day with only a summary: `curve` is empty and `curve_pruned` is `true` |
| `GET /api/hourly/YYYY-MM-DD` | The energy of each appliance per hour of that day (below), or 404 when the day has no per-minute curve |
| `GET /api/signatures` | The signature registry (below) |
| `POST /api/analyze?day=YYYY-MM-DD` | Analyses that day now: `{"day": "...", "ok": true}`, or `{"day": "...", "ok": false, "error": "<code>", "message": "..."}` |
| `GET /api/settings` | The settings pushed by the integration and what applies without them (below) |
| `PUT /api/settings` | Replaces the settings (JSON object, below): `{"settings": {...}}` as stored, or 400 `invalid_settings` |
| `GET /api/appliances` | The user's appliances: `{"appliances": [...], "estimate_marks": [...]}` (below) |
| `PUT /api/appliances` | Replaces them: `{"appliances": [...], "estimate_marks"?: [...]}` as stored, or 400 `invalid_appliances` |
| `GET /api/review` | The signatures to review, waiting and ignored, with their entity suggestions (below) and, for a `var-…` signature that is probably another power level of a variable appliance already named (0.52.0+), `part_of`; also for a long steady signature (uses of an hour or more) at a power that appliance was seen at, probably a whole run of it (0.54.0+, `"via": "run"`) |
| `POST /api/review` | `{"id", "action": "validate", "wait", "ignore", "restore" or "reopen" (0.29.0+), "appliance"?}`: records a decision: `{"signature": {...}}` with its `review_state`; 404 `not_found`, 400 `invalid_review` |
| `POST /api/signatures` | `{"kind": "steady" or "cycling", "band": "short", "medium" or "long", "power_w", "label"}`: the signature of an appliance not seen yet: `{"signature": {...}, "created": true}`; an existing unnamed signature at that power is returned as is (`created: false`); 409 `conflict` when it already belongs to another appliance |
| `GET /api/teaching` | The learning status of the appliances taught by a sensor (see [Learning from a measured device](#learning-from-a-measured-device)) |
| `POST /api/teaching` | `{"appliance": <key>}`: the signature learned for it, `{"signature", "created", "learned"}` |
| `GET /api/self_test` | The success rate of each measured device hidden by the nightly self-test (see [Self-test](#self-test)) |
| `GET /api/live?since=<seq>&wait=<s>` | The [live view](#live-view), a long-poll: a snapshot without `since`, else what changed after it |
| `GET /api/live/stats` | The live view's state and timings (does not start it) |
| `POST /api/live/guided` | The guided mode's [search for the stop](#guided-mode-the-stop) (add-on 0.31.0+): `{"action", "session", "event_id"?, "name"?, "t_off"?, "outcome"?}` → `{"session", "guided"}`; 404 `not_found`, 409 `session_ended`, 422 `invalid_stop`, 400 `invalid_guided` |
| `GET /api/live/event?id=<id>&session=<session>` | One event of the running live session, to label it: `{"session", "event"}`; 404 `not_found` (cancelled, or gone 15 minutes after it ended), 409 `session_ended` |
| `GET /api/examples` | The [labelled examples](#labelled-examples) of each appliance, found again in the analysed days |

`GET /api/signatures` answers:

```json
{
  "version": 1,
  "updated_at": 1800000000.0,
  "half_life_days": 30,
  "power_tol": 0.12,
  "days": 120,
  "first_day": "2027-01-10",
  "last_day": "2027-05-09",
  "signatures": [
    {
      "id": "short-2000w", "kind": "steady", "band": "short", "label": null,
      "power_w": 2010, "duration_s": 150, "on_s": null, "period_s": null, "duty": null,
      "weight": 21.4, "count": 118, "days_seen": 97, "per_week": 6.9,
      "first_seen": "2027-01-10", "last_seen": "2027-05-09",
      "hours": [0, 0, 0, 0, 0, 0, 0, 4.1, 3.2, 0.5, 0, 0, 0, 0, 0, 0, 0, 0, 1.2, 2.6, 0.8, 0, 0, 0],
      "energy_kwh": 9.9, "weighted_energy_kwh": 1.8,
      "examples": [{"day": "2027-05-09", "start": 1810000000.0, "end": 1810000150.0, "power_w": 2004}],
      "occurrences": [[1809740000, 140, 2016], [1809913000, 155, 1998], [1810000000, 150, 2004]],
      "created_at": 1789000000.0
    }
  ],
  "switched_loads": [
    {
      "entity_id": "switch.water_heater", "name": "Water heater", "power_w": 2400,
      "inverted": false, "on_states": ["on"], "weight": 18.2, "days_seen": 95,
      "first_seen": "2027-01-10", "last_seen": "2027-05-09"
    }
  ],
  "peak": {"window_days": 30, "relative": 0.8, "reference_w": 7200, "threshold_w": 5760, "days": 30}
}
```

Signatures are sorted by decreasing weight. Before the first analysis the
lists are empty and `peak` is `null`.

### Hourly energy

`GET /api/hourly/YYYY-MM-DD` splits the day's per-minute curve into UTC hours,
the way Home Assistant stores long-term statistics (24 hours, 23 or 25 on DST
days; with a half-hour time zone offset the first and last hours are shared
with the neighbouring days, each day counting only its own minutes):

```json
{
  "day": "2027-05-09", "start": 1809900000.0, "end": 1809986400.0,
  "time_zone": "Europe/Paris", "generated_at": 1809990000.0, "resolution_s": 60,
  "hours": [
    {"start": 1809900000, "house": 0.41, "base": 0.21, "other": 0.05,
     "known": {"switch.water_heater": 0.15}, "signatures": {"short-2000w": 0.0333}}
  ],
  "energy_kwh": {"house": 9.8, "base": 4.9, "other": 1.2, "base_w": 205,
                 "known": {"switch.water_heater": 3.6}, "signatures": {"short-2000w": 0.21}},
  "last_active": {"known": {"switch.water_heater": 1809930000.0}, "signatures": {"short-2000w": 1809980000.0}},
  "uses": {"known": {"switch.water_heater": 1}, "signatures": {"short-2000w": 3}},
  "names": {"switch.water_heater": "Water heater"}
}
```

Energies are in kWh. Switched loads are keyed by entity id and signatures by
**registry id**: each minute of a daily signature is shared among its
activations running in that minute, in proportion of their energy, and each
share goes to the registry signature of its activation (`?` when it matches
none). `last_active` is the end of the last minute with some energy, `uses`
the number of activations (signatures) or on-periods (switched loads).

### Settings

The integration keeps the user's settings in Home Assistant and pushes them
with `PUT /api/settings` (on save and when it starts). They are stored in
`/data/settings.json` and take precedence, key by key, over the add-on
options; a key that is absent falls back to the add-on option, then to the
default (or, for the sensors, to the Energy dashboard). `PUT {}` removes them
all, and the add-on then behaves exactly as configured by its options.

Accepted keys (all optional; `null`, `""` and `[]` mean "absent"):

| Key | Value |
|---|---|
| `grid_entity`, `grid_export_entity`, `pv_entity`, `battery_entity`, `house_entity` | A `sensor.` entity id (`house_entity`: add-on 0.21.0+) |
| `grid_invert`, `battery_invert` | `true` or `false` |
| `submeters_mode` | `automatic` (default) or `manual`: `manual` makes `submeters` the exact list, possibly empty ("no sub-meters", even over the add-on option) |
| `submeters` | List of `sensor.` entity ids (replaces those of the Energy dashboard; stored with `submeters_mode: manual`) |
| `excluded_submeters` | List of `sensor.` entity ids: automatic sub-meters (Energy dashboard or add-on option) not subtracted; not with `manual` |
| `switched_loads` | List of `{"entity_id", "name"?, "on_states"?: [...], "variable"?: true}` (added to, or replacing, those of the Energy dashboard; `variable`, add-on 0.26.0+: its power varies while it runs, see [Blocks of variable power](#blocks-of-variable-power)) |
| `excluded_switched_loads` | List of entity ids: switches of the Energy dashboard not measured as switched loads (their estimate is subtracted like any other); a switched load of `switched_loads` or of an appliance is still measured |
| `step_threshold_w` | 50 to 10000 |
| `night_step_threshold_w` | 50 to the step threshold (that of the settings, else of the add-on options, else 300) |
| `adaptive_threshold` | `true` / `false` (add-on 0.17.0+) |
| `cold_appliances` | `true` / `false` (add-on 0.18.0+; acts only with `adaptive_threshold`) |
| `reactive_power` | `true` / `false` (add-on 0.20.0+; acts only with `adaptive_threshold`) |
| `variable_blocks` | `true` / `false` (add-on 0.25.0+) |
| `pulse_trains` | `true` / `false` (add-on 0.33.0+) |
| `reactive_entity` | `sensor.*`: the reactive power or power factor sensor of the grid meter (add-on 0.20.0+); `automatic.reactive_entity` is the one found on the grid meter's device |
| `peak_threshold_w` | 100 to 100000 |
| `analysis_time` | `HH:MM` (or `HH:MM:SS`, stored as `HH:MM`); applies after the next analysis |
| `backfill_days` | 0 to 365 |
| `half_life_days`, `peak_window_days` | 1 to 365 |
| `report_retention_days` | 7 to 3650 |
| `review_min_uses`, `review_min_days` | 2 to 1000 and 1 to 365: a signature is proposed for review once seen this many times on this many different days (5 and 3) |
| `review_wait_days`, `review_wait_factor` | 1 to 365 and 1.2 to 10: a signature put on hold comes back after this many days, or once its uses reached this multiple of the number it had (14 and 2) |
| `review_suggest_score` | 50 to 100 (%): an entity is suggested for a signature when its state changes at this share of the signature's starts and stops (80) |
| `self_test_devices` | 0 to 10: measured devices hidden per night by the self-test, 0 disables it (1) |

An unknown key or an invalid value refuses the whole request (400,
`{"error": "invalid_settings", "message": "<key>: ..."}`); the body is limited
to 64 KB. `GET /api/settings` answers:

```json
{
  "settings": {"pv_entity": "sensor.solar_power"},
  "options": {"backfill_days": 30},
  "defaults": {"analysis_time": "04:30", "backfill_days": 30, "half_life_days": 30,
               "report_retention_days": 90, "peak_window_days": 30, "grid_invert": false,
               "battery_invert": false, "step_threshold_w": 300.0, "peak_threshold_w": null,
               "review_min_uses": 5, "review_min_days": 3, "review_wait_days": 14, "review_wait_factor": 2.0,
               "review_suggest_score": 80, "self_test_devices": 1},
  "automatic": {"grid_entity": "sensor.grid_power", "grid_export_entity": null,
                "pv_entity": null, "battery_entity": null, "submeters": [],
                "switched_loads": [{"entity_id": "switch.water_heater", "name": "Water heater", "on_states": ["on"]}]}
}
```

`options` are the add-on options among these keys, `defaults` the values of
the scalar keys without settings (add-on option, else default), and
`automatic` the sensors the analysis uses without settings (Energy dashboard
and add-on options), read live from Home Assistant (`null` when it cannot be
read).

### Appliances

The appliances are managed in Home Assistant (one config subentry each) and
the integration pushes the whole list after every change, with
`PUT /api/appliances`; the add-on stores it in `/data/appliances.json` and
applies it:

```json
{"appliances": [
  {"key": "load:switch.water_heater", "name": "Water heater",
   "statistic_id": "energy_mapper:load_switch_water_heater_energy",
   "sources": [{"type": "switched_load", "entity_id": "switch.water_heater", "on_states": ["on"]}]},
  {"key": "signature:short-2000w", "name": "Kettle",
   "sources": [{"type": "signature", "id": "short-2000w", "kind": "steady", "band": "short", "power_w": 2000}]},
  {"key": "signature:long-500w", "name": "Dryer",
   "sources": [{"type": "submeter", "entity_id": "sensor.dryer_plug_power"}]}
]}
```

- a **signature** source gets the appliance's name as `label` in the registry
  (labels no appliance declares are cleared: deleting an appliance in Home
  Assistant forgets its name). A declared signature missing from the registry
  is recreated from its `kind`, `band` and `power_w`;
- a **switched load** source is analysed as a switched load named after the
  appliance (on-states: the declared ones, else those of the settings, else
  `on`; the polarity is still detected automatically);
- a **sub-meter** source is subtracted before the analysis, in addition to the
  sub-meters of the settings or of the Energy dashboard.

An appliance with several sources is the result of a merge: the integration
adds their energy. A source belongs to one appliance only; the keys are
unique; at most 200 appliances of 20 sources.

An appliance may also have a `teacher`, `{"entity_id": "sensor.oven_plug_power",
"since": <unix time>}` (add-on 0.11.0+, #14): a power sensor that measures it
for a while, a temporary smart plug. While it teaches, the sensor is never
subtracted, whatever else declares it (a sub-meter source of the appliance, a
device of the Energy dashboard, the settings): the appliance stays in the
whole-house curve exactly as it will once the plug is gone. Each analysed day
keeps the sensor's runs in `ground_truth` (see [Reports](#reports)). A sensor
teaches one appliance only.

A **connected appliance** teaches from its operation state instead (add-on
0.14.0+, #79): `{"entity_id": "sensor.dryer_operation_state", "since": ...,
"mode": "state", "on_states": ["run"], "phase_entity"?, "energy_entity"?,
"program_entity"?}`. Nothing is hidden from the analysis; these entities are
read with the other histories and each day keeps the runs of the state,
measured on the house curve (see [Learning from a measured
device](#learning-from-a-measured-device)).

An appliance may also have `examples` (add-on 0.12.0+, #17), at most 20: the
uses labelled in the panel's *Live* tab, see [Labelled examples](#labelled-examples).
They do not change the analysis options (labelling never restarts the live
view).

With the list, the integration may send `estimate_marks` (add-on 0.48.0+,
#175): the energy sensors of the Energy dashboard you marked as estimates in
the panel (`["sensor.oven_template_energy"]`, at most 200). The add-on does
not subtract them as sub-meters (role `marked` in the report's
`config.tracked`): their load stays in the house curve. Absent means none
(an older integration, or no mark); an add-on before 0.48.0 refuses the key,
so the integration sends it only to a newer one.

### Labelled examples

When you label a step of the *Live* tab ("this is the toaster"), the
integration keeps a **labelled example** in the appliance's subentry (so in
every Home Assistant backup) and pushes it with the appliance:

```json
{"t_on": 1800000000.0, "t_off": 1800000130.0, "power_w": 850,
 "source": "live", "created": 1800000200.0, "signature_id": "short-850w"}
```

`t_off` is `null` while the stop is not known (the integration completes it
when the live event stops); `source` is `live` (a line of the feed) or
`guided` (the "I switch an appliance on" mode); `signature_id` is the
signature named at the time; `live` (`{"id", "session"}`) is the live event
while the example is open.

`GET /api/examples` says what the analysed days make of them, for each
appliance with examples:

```json
{"last_day": "2027-03-09", "appliances": [
  {"key": "appliance:toaster", "name": "Toaster", "measured": false,
   "total": 3, "found": 2, "other": 0, "pending": 1,
   "signature": null,
   "link": {"id": "short-850w", "kind": "steady", "band": "short", "power_w": 850,
            "count": 23, "label": null},
   "replace": [], "conflict": null, "disagreement": [],
   "examples": [
     {"t_on": 1800000000.0, "t_off": 1800000130.0, "power_w": 850, "source": "live",
      "status": "found", "reason": null, "signature_id": "short-850w",
      "activation": {"day": "2027-03-09", "start": 1800000001, "end": 1800000128, "power_w": 846}},
     {"t_on": 1800090000.0, "t_off": null, "power_w": 850, "source": "guided",
      "status": "pending", "reason": "day_not_analysed", "signature_id": null, "activation": null,
      "small_use": null}
   ]}
]}
```

1. **Find**: the activation of the day that overlaps the example by at least
   half of the shorter of the two (the rule of the teaching evaluation, #14);
   for an open example, the activation that starts within 30 s of `t_on`. Its
   registry signature is the one the analysis recognises.
2. **Link**: when the appliance has no signature the analysis has seen yet
   (none, or only expected ones), the signature most examples were found as
   is proposed in `link` (with its `count` of past uses), replacing the
   expected ones in `replace`; the integration makes it a source of the
   appliance and records the review's *validate* decision. When that
   signature belongs to another appliance: `conflict` (`{"id", "appliance"}`).
3. **Refine**: once linked, the signature gets the appliance's name as its
   label (as any signature source).
4. **Measure**: each example is `found` (recognised as one of the
   appliance's signatures), `other` (as another signature, `owner` when it
   belongs to another appliance; listed in `disagreement`) or `pending` with
   a `reason`: `day_not_analysed` (today), `day_missing` (no stored summary:
   the analysis failed or the day was pruned), `no_activation`,
   `small_untracked` or `too_small` (below the step threshold, see below),
   `not_in_registry`, or `measured` (the appliance is measured by a switch
   or a power sensor: its uses are not in the curve). `found` of `total` is
   the recognition shown on the appliance's card.

An example with no activation and a power below the step threshold (the
night one when it applies) is not tracked. Whether the curve can show it is
decided from the measured noise of the curve, as for
[learning from a measured device](#learning-from-a-measured-device)
(add-on 0.18.2+): `small_untracked` when its power reaches the smallest step
the curve can show (`quality.meters.visible_w`, the median of the last 14
analysed days): seen on the whole-house curve, too small to be tracked yet;
`too_small` under it: too low for the whole-house curve; and `too_small`
too while no report has the figure yet. With `adaptive_threshold`, one of
the day's `small_uses` that overlaps the example by the rule of step 1 is
the curve showing it: `small_untracked` whatever the noise, with that small
use in `small_use` (`{"day", "start", "end", "power_w"}`, else null). The
example stays `pending` in both cases: small uses do not reach the registry.

### Learning from a measured device

`GET /api/teaching` gives, for each appliance with a teacher, what was learned
from the stored days taught by that sensor:

```json
{"teachers": [{"key": "submeter:sensor.oven_plug_power", "name": "Oven",
  "entity_id": "sensor.oven_plug_power", "since": 1800000000, "days": 6,
  "first_day": "2027-03-04", "last_day": "2027-03-09", "uses": 5, "energy_kwh": 7.9,
  "learned": {"kind": "steady", "band": "medium", "power_w": 2400, "duration_s": 2700,
              "uses": 5, "runs": 5, "recognisable": true, "phases": [], ...},
  "signature": {"id": "medium-2400w", "in_registry": true, "linked": false, ...},
  "conflict": null, "blocked": null,
  "evaluation": {"uses": 5, "found": 5, "missed": 0, "detections": 5, "correct": 5,
                 "false": 0, "precision": 1.0, "recall": 1.0, "f1": 1.0,
                 "truth_kwh": 7.9, "detected_kwh": 7.6, "energy_ratio": 0.962},
  "per_day": [{"day": "2027-03-04", ...}]}]}
```

- **Runs**: the sensor's readings hold until the next one (`unavailable` is no
  data). The appliance runs from 20 W; pauses under 10 minutes stay in one
  run; runs under a minute or never reaching 50 W are standby noise. A run is
  `multiphase` with heating (800 W or more, at least 5 min), at least 10 min
  between 50 and 800 W (a pump, a motor) and the length of a cycle (30 min to
  4 h); `cycling` when its high level is crossed 6 times or more with a duty
  of at most 85 %; `steady` otherwise.
- **Learned signature**: the most frequent kind; its median power while on and
  duration band (steady), on-time, period and duty (cycling), or the template
  of its most frequent programme (multi-phase). `recognisable` is false below
  the step threshold: the analysis does not track it. `visible` (add-on
  0.17.0+) tells whether the curve can show it at all, from the noise
  measured on the last 14 analysed days (`quality.meters.visible_w`): false
  is "too low for the whole-house curve"; before any report has the figure it
  equals `recognisable`.
- **Signature**: the registry signature it is: the one its uses are matched to
  (same group, power within 12 %), or for a multi-phase one the nearest
  template within the cycle distance. `in_registry: false` when there is none
  yet (it is then evaluated as the expected signature it would be);
  `conflict` names another appliance that already owns it.
- **Its own, or other appliances'** (add-on 0.59.0+, #207): the registry
  signature nearest its power may have been made by other appliances of that
  power. `blocked` is `{"reason", "id"}` when the learning days do not show
  it is the appliance's: `unproven` (the curve found none of the appliance's
  uses with it) or `shared` (two or more of its uses are outside the
  appliance's runs, and more than inside: the curve does not tell those
  appliances apart). `POST /api/teaching` then answers 422 `not_validated`
  or `shared`, and the signature stays unnamed in the review. Keep the
  sensor as a sub-meter of the appliance: it measures it exactly. Not judged:
  a signature already linked to the appliance, an expected one nobody used
  yet, a multi-phase template.
- **No signature of that power yet** (add-on 0.60.0+, #210): *Finish* creates
  an expected signature, **held** (`held` in the registry). The first
  cluster that forms at that power later is no longer given to the
  appliance: it takes the signature only when its uses are shown to be the
  appliance's, with the same test, against the runs the stored days know
  (the plug's or the state's runs of the learning days, kept in the day
  summaries; afterwards the runs of an operation state still followed,
  `known_loads[].intervals` of each day). Otherwise the cluster is an
  unnamed signature of its own in the review, and `held.candidate` says why
  (`unproven`, `shared`). Once the plug is removed nothing can show that a
  new cluster is the appliance's: name it in the review if it is, or keep
  the plug as a sub-meter. Since add-on 0.61.0 (#212) `GET /api/review`
  marks that cluster `held_by` (`{"key", "name", "reason", "uses",
  "correct", "false", "found"}`) and the panel's review card says why it
  was not given to the appliance; the learning card warns before *Finish*
  when the curve found none of the appliance's uses and no signature of
  its power exists (nothing could ever bind it once the plug is gone).
- **Evaluation**: the curve-based detections of that signature on the taught
  days (its activations, and for a multi-phase one the candidate cycles within
  the template distance) against the runs. A detection and a run match when
  they overlap by at least half of the shorter; detections outside the
  periods the sensor reported are left out. `precision` = correct / detections,
  `recall` = found / uses.

**Small appliance** (add-on 0.22.0+, #80, experimental; needs
`adaptive_threshold`): an appliance under the smallest step tracked
(`recognisable: false`) that the curve can still show (`visible: true`) is no
longer refused. What is learned is what the **whole-house curve** shows when
the plug says the appliance runs, and the status has a `small` block:

```json
"small": {"state": "learning",
          "template": {"power_w": 91.2, "on_w": 93.0, "off_w": 89.4, "tol_w": 12.0,
                       "reactive_var": -38.5, "min_s": 2700, "max_s": 16200,
                       "runs": 6, "seen": 5, "both": 4},
          "observed": 6, "seen": 5, "evaluated_days": 2,
          "evaluation": {"uses": 3, "found": 3, "covered": 3, "detections": 3,
                         "correct": 3, "precision": 1.0, "recall": 1.0,
                         "inside_ratio": 0.97, "outside_ratio": 0.0, ...},
          "bar": {"min_uses": 5, "recall": 0.7, "precision": 0.8}}
```

- **Template**: the on-step and the off-step of the house curve at the plug's
  edges (they may differ, and differ from the plug's power), the tolerance on
  them, the reactive power when the meter reports it (`reactive_power`), and
  the durations searched (0.75 of the shortest use to 1.5 of the longest).
  It exists once the curve showed a step of three uses (`seen` of `runs`).
- **Other stops** (add-on 0.30.0+, #120): the plug measures its own appliance,
  the house meter sees what stops with it. Each day keeps, with each use,
  every low step down of the house curve at the plug's stop (`house.stop`:
  seconds from the plug's edge, size, reactive power of what stopped). A stop
  that is not the usual one and that two uses showed (the appliance and what
  shares its power strip; the last stage of an appliance that stops in
  stages) is added to the template: `stops: [{"w", "tol_w", "seen",
  "reactive_var"?}]`. With a reactive power in the template such a stop is
  only accepted when its own reactive power is known and agrees; the use
  keeps the power of its start. A stop in stages then ends at its last
  stage. Stops that come with something different each time (the lights
  that go off with the television) are not learned.
- **Evaluation**: from then on each night searches the day for the template
  learned from the days **before**, without changing the analysis, and the
  result is kept with the day. A use is `found` when one detection is that
  use (each covers half of the other), a detection is `correct` when the
  plug's uses cover half of it; `inside_ratio` and `outside_ratio` are the
  detections' energy inside and outside the plug's uses, against the plug's.
- **State**: `learning`; `unseen` (the curve shows fewer than half of the
  uses: it cannot be learned); `ready` once at least 5 uses were searched for,
  70 % of them found and 80 % of the detections right; `unreliable` otherwise.
- `POST /api/teaching` answers `422 not_validated` until the state is
  `ready`. It then creates a signature of kind `small` named
  `taught-<power>w`, with the template: the daily analysis searches for it
  before the blind search of the long small uses, its uses are activations
  with `taught` (its id), and a blind signature of the same power keeps the
  uses the template did not take. Its energy starts with the next analysed
  day.
- An edge whose reactive power agrees with the template's is trusted more
  than the level of the curve; one whose reactive power is another one is
  never the appliance's. Without a reactive power the template cannot tell
  the appliance from another one of its power: the evaluation then shows
  the wrong detections, and the state ends `unreliable`.
- Under the bar, keep the plug as a sub-meter of the appliance (*Stop
  learning*). On the reference installation a television of 93 W that is
  mostly switched on while the hob runs stays under it: see
  `docs/design.md`, § 4.16.
- The nightly self-test covers the taught signature when its plug is kept as
  a sub-meter of the appliance.

**Connected appliance** (add-on 0.14.0+, #79): the teacher is an operation
state (`mode: "state"`). Since add-on 0.39.0 with integration 0.31.0 (#142)
an appliance followed by an operation state gets this teacher by itself (no
`since`), the stored days are read once for their runs (one history request
a day, at the first catch-up), a run that ends after midnight belongs to the
day it starts in and is measured whole (`until` in the day's `ground_truth`;
`cut: true` on a run still going at the end of the hours read after the day,
which is not learned from), and `POST /api/teaching` answers
`422 not_validated` until the curve found the learned signature at least
`min_found` (2) times (`"force": true` passes). Each period in one of `on_states` (pauses under 10
minutes inside it) is a run, measured on the day's curve: the residual load
(the house without the sub-meters and the other switched loads) above its
baseline around the run (the mean of the 20 minutes before and after, without
their highest 20 %). No power step is needed: a slow start or phases of very
different powers are measured as they are; the kind and phases of a run are
then found as for a sensor. With a phase state, each run lists its
`named_phases` with their mean power, and `learned.named_phases` their medians
in cycle order. With a programme state, each run has its `program`, and
`learned.programs` lists them (uses, kind, power, duration, energy and the
template of a multi-phase one); a multi-phase appliance learns the template of
its most used programme (`learned.program`). `program_recorded: false` says the
recorder keeps no history of the programme state (an excluded domain): one
signature is then learned for all programmes. With an energy counter
(`energy_entity`, kWh or Wh), each run has the `counter_kwh` counted from its
start to 20 minutes after its end (a coarse counter reports late); once the
runs have counted at least 1 kWh, `learned.counter_ratio` = counted / measured
and the energy of one use (`learned.energy_kwh`, `cycle_kwh`) is the measured
one times that ratio (`learned.measured_kwh` keeps the curve's). The status
adds `mode`, `on_states`, `phase_entity`, `energy_entity`, `program_entity`
and `program_recorded`.

`POST /api/teaching` with `{"appliance": <key>}` returns the signature to link
to the appliance, `{"signature", "created", "learned", "programs"}`: the registry's own,
or a new expected signature named after the appliance (with the learned
template for a multi-phase one, so the analysis recognises its cycles at
once). `programs` (add-on 0.14.0+): the signatures of the other programmes of a
multi-phase connected appliance (used at least twice, with heating, and whose
template differs from the learned one), `[{"signature", "created"}]`. Errors: `404 not_found` (no appliance with a teacher),
`422 not_learned` (no use seen yet), `422 not_recognisable` (below the step
threshold), `409 conflict` (another appliance owns it; `id`).

### Self-test

After a pass, the newest day it analysed is analysed once more, in memory,
for up to `self_test_devices` measured devices (1 by default): each time with
that device **not subtracted**, so that its power stays hidden in the curve
as if it had no sensor. The candidates are the subtracted sub-meters that
measure (not the estimates of the Energy dashboard); they take turns, the
device whose last test is the oldest first (never tested first, then by
entity id). The histories already read are reused: no extra request to Home
Assistant. The hidden report is never stored, and the registry, the real
report and the statistics never change; a failure only costs the test.

For each test, the device's own readings give its runs that day (as for
[learning from a measured device](#learning-from-a-measured-device)). The
signature to look for is learned from its runs of the day and of its
previous tests. A subtracted device never reaches the registry: a signature
the registry holds near its power was made by other appliances, so the device
is looked for as the expected signature its own runs make, standing for those
of that power in a copy of the registry (add-on 0.59.0+, #207; only a
signature of the device's own appliance or a multi-phase template is taken
from the registry). Its detections in the hidden day are compared with the
runs (precision, recall, energy). The uses the **real** analysis of the day
gives that signature too are there without the device: they are other
appliances of the same power, counted apart (`others`) and not as wrong
detections, nor in the energy found. `own_share` is, of all the uses of that
power on the tested nights, the share that is the device's (null when there
is no other): what a signature of that power would be worth without its
meter. A signature below the step threshold is not looked for (no
hidden analysis): the device is reported as too low for the curve, or, when
the measured noise of the curve lets it show (`learned.visible`, add-on
0.17.0+), as seen on the curve but too small to be tracked yet.

`GET /api/self_test` answers, over the last 60 days:

```json
{"enabled": true, "devices_per_night": 1, "window_days": 60, "min_uses": 5,
 "last_day": "2027-03-09",
 "devices": [{"entity_id": "sensor.water_heater_power", "name": "Water heater",
   "appliance": null, "state": "ok", "tests": 6, "nights": 6,
   "first_day": "2027-02-01", "last_day": "2027-03-09",
   "uses": 6, "found": 5, "detections": 5, "correct": 5,
   "recall": 0.833, "precision": 1.0, "truth_kwh": 15.1, "detected_kwh": 14.2,
   "energy_ratio": 0.94, "others": 0, "own_share": null,
   "rate": 0.833, "trend": "stable",
   "learned": {"kind": "steady", "band": "long", "power_w": 2500, ...},
   "signature": {"id": "long-2500w", "in_registry": false, ...},
   "history": [{"day": "2027-02-01", "uses": 1, "found": 1, "detections": 1, "correct": 1}]}]}
```

- `state`: `ok` (a success rate), `not_enough_data` (fewer than `min_uses`
  true uses tested: `rate` is null, never 0 %), `not_recognisable` (below the
  step threshold) or `no_use` (the device never ran yet).
- `rate`: the share of the true uses found again (the recall over its tests).
- `trend`: `up`, `down` or `stable`: the recall of the newer half of the tests
  against the older half (10 points or more), null while either half has
  fewer than 3 uses.
- `tests`: nights the hidden day was evaluated; `nights`: all the nights the
  device was picked.

### Review

The Energy Mapper panel asks the user about the signatures seen often enough
to be an appliance (`review_min_uses` uses on `review_min_days` different
days). Each signature of the registry is in one review state:

| `review_state` | When |
|---|---|
| `proposed` | Seen often enough, no decision: shown in the *To review* section. Also a signature sent back to review (below), whatever its number of uses |
| `waiting` | Put on hold: until its uses reach `review_wait_factor` times the number at the decision, or `review_wait_days` days later |
| `ignored` | Never proposed again, until restored. Also a signature validated for an appliance that was deleted since |
| `validated` | Named (a signature source of an appliance), or validated by linking it to a switch or a power sensor of an appliance that still exists |
| `immature` | Not seen enough yet |
| `measured` | A measured sub-meter measures its appliance (add-on 0.40.0+, below): nothing to name, so it is not listed, whatever was decided before except *ignored*. Counted in `counts.measured` |

The decision is stored in the registry signature as `review`
(`{"state": "waiting", "at", "count", "until_count", "until"}`,
`{"state": "ignored", "at"}`, `{"state": "validated", "at", "appliance"}` or
`{"state": "proposed", "at"}`) and follows its id from night to night. An ignored signature is kept after it
fades out (the 100 most recently ignored), so that the same appliance seen
again later keeps the decision. `GET /api/review` answers the signatures
`proposed` (most energy first), `waiting` and `ignored`, each with its
`review_state`:

```json
{
  "criteria": {"min_uses": 5, "min_days": 3, "wait_days": 14, "wait_factor": 2.0},
  "now": 1810000000.0,
  "counts": {"proposed": 2, "waiting": 1, "ignored": 0, "validated": 4, "measured": 0},
  "signatures": [{"id": "medium-2100w", "review_state": "proposed", "...": "registry fields",
                  "suggestions": [{"entity_id": "fan.attic", "score": 0.92, "on_share": 1.0,
                                   "off_share": 0.83, "explained": 0.9, "matches": 11, "steps": 12,
                                   "days": 5, "days_compared": 6, "on_states": ["on"],
                                   "inverted": false, "match": "edge"},
                                  {"entity_id": "climate.room", "attribute": "hvac_action",
                                   "match": "containment", "score": 0.97, "contained": 0.97,
                                   "time_share": 0.3, "lift": 3.23, "baseline": 0.4, "used": 0.8,
                                   "matches": 40, "sessions": 41, "days": 20, "days_compared": 20,
                                   "chance": 1e-20, "shifted_chance": 1e-12,
                                   "on_states": ["heating"], "inverted": false,
                                   "appliance": {"key": "load:switch.radiator", "name": "Radiator",
                                                 "via": "device"}}]}],
  "suggest": {"computed_at": 1810000000.0, "days": 30, "candidates": 42, "attribute_candidates": 3,
              "min_score": 0.8,
              "unrecorded_domains": ["media_player"], "unrecorded_entities": 3}
}
```

`POST /api/review` with `"action": "validate"` needs the key of the
appliance (`appliance`) the integration created for it: the add-on only
records the decision, the appliance itself is pushed with
`PUT /api/appliances`.

**Back to review** (add-on 0.29.0, integration 0.25.0): `"action": "reopen"`
is the decision of a signature that was named by mistake. The integration
stops declaring it (its `label` is cleared by `PUT /api/appliances`), then
sends `reopen`: the signature is `proposed` again, even when it was not seen
often enough to be proposed on its own, until another decision (validate,
wait, ignore, or restore, which goes back to the rule of the number of
uses). Unlike a deleted appliance, it is not `ignored`. What happens to the
appliance and to its energy history is the integration's business (see the
README, *Appliances in Home Assistant*).

### Measured by a sub-meter

An appliance measured by a smart plug or a sub-meter has nothing to
estimate: its power is subtracted before the analysis, so no signature is
found for it. But the plug may be missing for a while (unavailable for a
week, or bought after the appliance was recognised): on those days the
appliance is in the whole-house curve, gets a signature, and you may name
it. Once the plug measures again, that signature is a duplicate of the plug.

After each night's registry update (add-on 0.40.0+), the add-on compares
every signature that is not ignored with every measured (not estimated)
sub-meter over the stored days. They are the same load when:

- **they alternate**: the signature was found on at least 3 days the
  sub-meter did not measure, the sub-meter measured at least 3 days, and the
  signature is found on at most one in ten of those. The absence must mean
  something: for an appliance found on a share *p* of the days without the
  sub-meter, the chance of not finding it on the *n* measured days,
  (1 − *p*)ⁿ, must be under 5 % (an appliance used twice a week needs about
  ten measured days, a fridge three);
- **they are the same size**: a day of the sub-meter and a day of the
  signature use the same energy within a factor 2 (medians), and the
  sub-meter's power while it runs (the level at which it uses half of its
  energy, standby apart) is the signature's within 30 %. That power is
  kept in the day summaries (`submeters[].running_w`, add-on 0.44.0+), for
  the days summarised before it is read from the per-minute detail of their
  full report while it is kept. Without either, the energies must be within
  a factor 1.5.

The days a sub-meter measured only in part are left out: each report lists
its sub-meters with the share of the day they had a reading
(`config.submeters[].coverage`; a day counts as measured from 90 %, as not
measured under 10 %). For the reports made before, a day with both next to
a day without the sub-meter is taken as such a day.

The signature then has `measured_by`: the sub-meter (`entity_id`, `name`),
`state` (`measured` when it measured the last analysed day, else
`unavailable`: the appliance is in the curve again and the signature counts
it) and `since`, the first day of that state. The mark stays while nothing
contradicts it (the signature found again on the days the sub-meter
measures), also once the days it was found on are forgotten. It is removed
at once when the integration declares an appliance with both the signature
and the sub-meter as sources (merged: the sub-meter counts the appliance,
the signature the days without it), and never given to an ignored
signature. The integration (0.35.0+) also raises one notice per such
appliance in **Settings → Repairs**, linking to the *Appliances* tab; it goes
away once the appliance is merged or deleted, or the mark removed.

What it changes: the signature is not proposed in the review while the
sub-meter measures (`review_state` `measured`), and is proposed again, with
`measured_by`, when the sub-meter is unavailable; the integration (0.32.0+)
shows it on the appliance's card with *Merge* and *Delete* and keeps the
appliance out of the Energy dashboard. When the appliance has other sources
that are not measured (integration 0.40.0+, #195), only that signature is a
duplicate (merged into the appliance by mistake): the card and the Repairs
notice offer to send it back to review instead, and the appliance stays in
the Energy dashboard. The analysis itself does not read it.

Limits: an appliance that shares its power with another one still in the
curve (two kettles, one on a plug) keeps being "found" on the measured days
and is not marked; nothing is detected before three measured days. Before
add-on 0.44.0 a sub-meter that switched more than 288 times a day had no
usable power detail; its compact profile is computed from the full
per-minute power.

### Entity suggestions

Every night, after the registry update, the add-on compares the signatures
`proposed` and `waiting` (at most 50) with the state changes of the
**candidate entities**: lights, switches, input booleans, fans, climate,
humidifier and water heater entities (their state: the HVAC or operation
mode), media players, binary sensors, and sensors of the `enum` device class
(an operation state). Diagnostic and configuration entities, Energy Mapper's
own entities, the meters and sub-meters the analysis uses and the excluded
switched loads are left out (at most 500). The switched loads and the
entities linked to an appliance are compared too: a signature matching one
is probably a part of that appliance.

Two **attributes** are compared as if they were states, for their domain
only (at most 50 entities): `hvac_action` of `climate` entities (`heating`,
`idle`... while the state stays `heat`) and `action` of `humidifier`
entities. A suggestion of an attribute has `attribute`.

The changes of a day, and the state at midnight, are read once from the
recorder (right after the day is analysed; the days of the last 30 analysed
before, or before 0.8.0, are read at the next nightly run; attributes in a
separate request with attributes) and kept 31 days in `/data/changes`. An
entity changing more than 100 times a day (300 for an attribute) is not
compared that day.

For each signature and entity, over the last 30 days, two tests:

- **Edge** (`match: "edge"`): each start (*on* step) and end (*off* step) of
  the signature's activations is matched when the entity changes within
  twice the meter's sampling interval (60 to 300 s) into one of its *on
  states* (the states it enters more often at on steps than at off steps;
  *off* for a pilot-wire relay) for an on step, or into another state for an
  off step. `score` is the share of the steps matched, `on_share` and
  `off_share` the same per kind of step, and `explained` the share of the
  entity's own changes that happen near a step. Suggested when `score` is at
  least `review_suggest_score` (80 %), at least 5 steps are matched on 3
  different days, and `explained` is at least 30 % (an entity that changes
  all the time is never suggested).
- **Containment** (`match: "containment"`), for an entity that stays in a
  state for long periods while the load runs inside them (a thermostat
  heating for an hour while its radiator cycles): the on states are those
  holding a larger share of the signature's on-time than of the entity's
  time; `score` (`contained`) is the share of the signature's on-time spent
  in them, `time_share` the share of the entity's time in them, `lift`
  their ratio, `sessions` the signature's uses grouped when less than 30
  minutes apart, `matches` those spent mostly inside, `chance` the
  probability of that many sessions inside by chance (binomial, with
  `time_share`), `shifted_chance` the same if the sessions followed the clock
  but ignored the entity (each session moved to the same hours of the other
  days; `baseline` is the mean share of those days on which it would be
  inside), and `used` the share of the entity's on periods with a use.
  Suggested when `contained` is at least `review_suggest_score`, at least 5
  sessions are inside on 3 different days, `lift` is at least 2, `used` at
  least 10 %, and both `chance` and `shifted_chance` at most 10⁻⁴ (add-on
  0.15.0+, #82): an entity on half of the time or more, or whose periods
  come back at the same hours every day (a heating or filtration schedule),
  is never suggested on containment.

The edge matches come first, by score, then the containment ones by `lift`; the best 3 are kept. A
suggested entity that belongs to an appliance (one of its sources, or in the
same Home Assistant device as one) has `appliance`: the panel proposes to
merge the signature into it. `suggest.unrecorded_domains` lists the
candidate domains none of whose entities is recorded (recorder exclusions).

### Live view

The panel's *Live* tab shows the house power of the last 15 minutes and every
step as it happens, so that you can say which appliance it was. The add-on
runs the nightly detector on a stream of readings: what you see live is what
the night sees.

It costs nothing while nobody looks. The first `GET /api/live` starts a
`live` thread that reads the configuration of the night (meters, sub-meters,
switched loads), subscribes to the state changes of those entities only, and
replays the last 15 minutes of the recorder history (an appliance switched on
just before is seen). Readings are turned into samples 5 seconds behind the
clock (PV and grid are not reported together). It reconnects when Home
Assistant goes away and fills the gap from the history, ranks the candidates
again when the signature registry changes (nightly update, review decision),
and starts again when the settings or the appliances' sources change. After
**2 minutes without a request** it unsubscribes and frees its buffers. If
processing falls more than **30 seconds behind** it stops, logs it, and
refuses to start again for 5 minutes (`overloaded`). The nightly analysis
runs in its own thread and is never affected. The option `live_view: false`
disables it.

`GET /api/live` takes `since` (the `seq` of the previous answer; none for a
snapshot) and `wait` (seconds, at most 25, the default). It answers as soon
as something is new, or after `wait` with nothing new (same `seq`, empty
lists); it is also the "someone is watching" signal. A `since` from before
the running session (the view restarted, or the add-on did) gets a snapshot:
`reset: true`. `seq` is opaque and only increases, across restarts too.

```json
{
  "seq": 1800000000123, "session": 1800000000101, "available": true, "reset": false,
  "history_s": 900, "threshold_w": 300, "night_threshold_w": null, "time_zone": "Europe/Paris",
  "curve": [[1800000000.0, 2310, 2310], [1800000002.0, 2305, 2305]],
  "events": [
    {
      "id": 7, "seq": 1800000000123, "t_on": 1799999950.0, "delta_w": 2010,
      "state": "confirmed", "running": true, "t_off": null, "off_w": null,
      "duration_s": null, "power_w": 2010, "session": null, "pv_moved": false,
      "confidence": "likely", "steps": [[1799999950.0, 2010]],
      "candidates": [
        {
          "source": "signature", "signature_id": "short-2000w", "label": "Kettle",
          "appliance": "signature:short-2000w", "kind": "steady", "band": "short",
          "power_w": 2000, "score": 0.97, "confidence": "likely",
          "reason": {"power_w": 2000, "distance": 0.04, "usual_hour": true,
                     "per_week": 6.9, "expected": false, "pv_moved": false}
        }
      ]
    }
  ],
  "now": {
    "ts": 1800000002.0, "house_w": 2305, "residual_w": 2305, "grid_w": 2305,
    "pv_w": 0, "battery_w": 0, "submetered_w": 0, "submeters": [],
    "running": [7], "unidentified_w": 295, "pv_quiet": null,
    "switches": [{"entity_id": "switch.water_heater", "name": "Water heater",
                  "appliance": null, "on": false}]
  }
}
```

- `curve`: `[time, house W, residual W]` per sample (the residual is the
  house minus the sub-meters: what the detector looks at); `null` when the
  solar production is unknown. The snapshot holds the last 15 minutes, a
  later answer only the new samples.
- `events`: the lines of the feed. A snapshot holds the events of the last
  15 minutes and those still running (not the cancelled ones); a later answer
  the events that appeared or changed, each whole, with the `seq` of its last
  change: a provisional step confirmed or `cancelled` (a spike: remove the
  line), an off-step that completes it (`t_off`, `off_w`, `duration_s`;
  `closed_by` is then `null`, or `baseline`, `drop` or `user` when the
  [guided mode](#guided-mode-the-stop) closed it, add-on 0.31.0+), a
  new cycle of a `session`, new candidates (the registry changed, or the
  elapsed time ruled a duration band out). The bursts of a thermostat are
  one event each until the fourth regular one; they then become one
  `session` (the earliest event, `confirmed`) and the events of the other
  bursts are `cancelled`, as is each later burst once it has joined the
  session (add-on 0.16.0+). `id` stays the same for the whole
  life of an event and is never reused by the add-on process. `delta_w` is
  negative for an off-step whose switch-on was not seen. `candidates`: the 3
  best, from registry signatures (`signature_id`) or switched loads that
  changed within 30 s (`source: "switch"`, `entity_id`); `confidence` is
  `likely` (score ≥ 0.6), `maybe` (≥ 0.3) or `unknown`.
- `now`: the last sample, the sub-meters (`appliance`: the key of the
  appliance it is a source of), the switched loads and their state, the
  running events (newest first) and the power they do not explain
  (`unidentified_w`). `null` before the first sample.
- `threshold_w`: the step threshold; smaller steps are not seen.
- `night_threshold_w`: the [night threshold](#night-threshold), `null` when it
  does not apply (option empty, or no PV sensor). `now.pv_quiet` tells
  whether it applies now (the solar production of the last minute is below
  20 W; `null` when it is off or unknown). With it, a step is confirmed once
  the minute of solar production after it is known (about a minute later).
  With sub-meters that measure (add-on 0.16.0+), a step is likewise confirmed
  only once none of them can explain it any more (about a minute after it),
  and a step a sub-meter's late report made is `cancelled`.

When the view cannot run: `{"seq", "available": false, "reason"}` with
`reason` `disabled` (option off), `starting` (the first snapshot is not ready
within `wait`: ask again), `overloaded` (with `retry_at`) or `error` (with
`error`: `{"code", "message"}`, codes `ha_error`, `no_grid`, `internal`, and
`retry_at`, 30 s later).

#### Guided mode: the stop

In the panel's guided mode ("I'm switching an appliance on") the user says
which switch-on is the appliance, then switches it off. The feed closes an
event with a confirmed off-step of about the size of its switch-on (within
`max(60 W, 25 %)`), as the night pairs its steps. That misses the stop of a
small appliance whose start passed the step threshold but whose stop does
not, a stop in stages or as a ramp, a stop another load moved with, an
off-step smaller than the on-step, and it comes minutes late on a slow
meter. Since add-on 0.31.0 the panel tells the add-on what the user did,
and the add-on looks for the stop of *that* event in the level of the house:

| `action` | Needs | What it does |
|---|---|---|
| `arm` | `name`? | The user is about to switch it on (logged) |
| `on` | `event_id`, `name`? | That event is the appliance. The level before its switch-on is kept (the *baseline*). From then on its stop is also "the level is back to the baseline, within `max(30 W, 15 %` of the on-step`)`, for three readings (two on a meter slower than 20 s), after a fall of half the on-step at least within 90 s" |
| `reject` | `event_id` | It is not (logged) |
| `off` | `event_id` | The user says it is off. The stop is looked for in what was read up to 30 s later (three reports of a slow meter; one minute more with a solar meter), with wider rules: back to the baseline within `max(40 W, 30 %)` for two readings (one on a slow meter), whatever came and went since if it is not of the size of the appliance; else a drop of 50 % to 160 % of the on-step, in one step or spread over two minutes, that did not come back up. Asked again once `wait_s` has passed, it gives the verdict |
| `stop` | `event_id`, `t_off` | The user gives the stop (after the switch-on): the event is closed there |
| `end` | `outcome`? | The guided use is over (logged) |

`session` is the `session` of the live answers. The answer is `{"session",
"guided": {"event_id", "baseline_w", "said_off", "until", "stopped", "how",
"stop", "settled", "best", "level_w", "wait_s"} | null}`: `how` is `step`
(the feed's own pairing), `baseline`, `drop` or `user`; `wait_s` how long to
wait before asking `off` again; `settled` that no clear stop was seen, and
`best` then the largest lasting drop since the switch-on, `{"ts", "start",
"drop_w", "before_w", "after_w"}`, or `null`. A stop found closes the event
in the stream (`running: false`, `t_off`, `closed_by`); its power is the mean
of its two steps as for any event, the fall counting for the off-step when
it is between 50 % and 160 % of the on-step (at most 125 % of it), else the
on-step. The off-steps of that stop, in the 3 minutes before it or confirmed
in the 90 s after it, open no line of their own.

Every decision is logged at INFO level, with the name the user typed, so
that a stop that was not seen can be explained afterwards:

```
guided mode «Radiator»: waiting for a switch-on (step threshold 300 W, meter every 8.0 s)
guided mode «Radiator»: event 12 is the appliance: +930 W at 18:02:05Z (provisional), baseline 412 W, step threshold 300 W, meter every 8.0 s
guided mode «Radiator»: event 12: confirmed, +932 W at 18:02:05Z, baseline 412 W
guided mode «Radiator»: event 12: the user says it is off at 18:09:40Z; looking for the stop up to 18:10:10Z (level now 880 W, baseline 412 W)
guided mode «Radiator»: event 12: no clear stop in the 58 reading(s) from 18:02:05Z to 18:10:10Z: level 878 W, baseline 412 W, on-step 932 W; largest lasting drop 310 W at 18:08:51Z (1188 W -> 878 W)
guided mode «Radiator»: event 12: stop given by the user at 18:08:51Z (fall read there 310 W, kept 932 W)
guided mode «Radiator»: event 12: guided use ended (saved)
```

Limits: a stop hidden by another load switching on in the same seconds
cannot be read in the curve (the user is asked for its time); while the
appliance runs, a load of the same size that was on before it and stops
makes the level come back to the baseline, as it would pair in the feed.

`GET /api/live/stats` answers `{"enabled", "state"` (`idle`, `starting`,
`running`, `overloaded`, `error`, `disabled`), `"error", "retry_at", "seq",
"session", "started_at", "last_request", "entities", "interval_s",
"readings", "readings_per_s", "samples", "steps", "events", "reconnects",
"lag_s", "max_lag_s", "process_ms": {"median", "p99", "max"}` (per processing
round, about once a second), `"buffers": {"curve", "events", "readings"}}`.

Error codes: `invalid_day` (400: not a date, or a day that is not over),
`no_grid` (422: no grid power sensor found), `no_data` (422: no grid data in
the recorder for that day), `partial_day` (422: the recorder history starts
after midnight), `ha_error` (502: Home Assistant unreachable), `internal`
(500).

## Running outside the Supervisor

With Home Assistant Container or Core there is no Supervisor: the service
runs in a container of its own, built from `Dockerfile.standalone`, and talks
to Home Assistant with a long-lived access token (your profile → Security →
Long-lived access tokens). No image is published yet
([#19](https://github.com/sylvaing/ha-energy-mapper/issues/19)): build it from
a clone of the repository.

```sh
docker build -f energy_mapper/Dockerfile.standalone -t energy-mapper energy_mapper
```

Then run it next to Home Assistant, for example with Docker Compose:

```yaml
services:
  energy-mapper:
    image: energy-mapper
    container_name: energy-mapper
    restart: unless-stopped
    environment:
      HA_URL: http://homeassistant:8123   # as seen from this container
      HA_TOKEN: <long-lived access token>
    volumes:
      - energy_mapper_data:/data         # reports, registry, settings
    # Only when Home Assistant uses the host network; never "8099:8099":
    # ports:
    #   - "127.0.0.1:8099:8099"

volumes:
  energy_mapper_data:
```

- `HA_URL` is the address of Home Assistant as seen from the container: the
  service name when both are in the same Compose project, the address of the
  machine when Home Assistant uses `network_mode: host`.
- In the integration (**Add integration → Energy Mapper**), enter the address
  of the service as seen from Home Assistant: `http://energy-mapper:8099` on a
  shared network, where no `ports` are needed; `http://localhost:8099` when
  Home Assistant uses the host network, with the port published on
  `127.0.0.1` only.
- The image runs as user 1000. A named volume, as above, takes the ownership
  of the image's `/data` and works as is. With a bind mount instead
  (`./energy_mapper:/data`), create the folder and make it writable by that
  user first (`mkdir energy_mapper && sudo chown 1000 energy_mapper`):
  Docker otherwise creates it owned by root, and the service stops at start
  (`PermissionError: '/data/reports'`).
- Options are read from `/data/options.json` (same keys as above); without the
  file the defaults apply, and the integration's options cover the rest.
- The reports follow the time zone of Home Assistant; `TZ` only changes the
  timestamps of the service's own log.
- **The API has no authentication**: anyone who reaches port 8099 can read
  the reports (when the household is home, asleep or away) and change the
  settings and the appliances. Under the Supervisor it is only reachable on
  Home Assistant's internal network; here, it must not be reachable from any
  other machine: no `ports` on a shared network, `127.0.0.1` only otherwise,
  never `0.0.0.0` nor a reverse proxy.

For development, the service also runs straight from a clone of the
repository:

```sh
cd energy_mapper/app
HA_URL=http://homeassistant.local:8123 HA_TOKEN=<token> \
  DATA_DIR=/tmp/energy_mapper PORT=8099 python3 main.py
```

## Limits

- Appliances shorter than two meter readings cannot be seen: a meter that
  reports every 10 seconds is much better than one every minute.
- The analysis needs the full history of the grid power sensor: do not
  exclude it from the recorder.
- A meter that stays silent for a while (Home Assistant records a reading
  when its value changes, some meters drop readings): since add-on 0.35.0 an
  appliance that switches during a silence of up to 5 minutes is seen at the
  first reading after it, so its use is counted up to that reading. What
  changes during a longer silence is not seen.
- Appliances below `step_threshold_w` (or, while the solar panels produce
  nothing, below `night_step_threshold_w`) and loads whose power varies
  continuously (EV chargers, inverter heat pumps) are not recognised well yet.
  An oven's irregular pulses are many small signatures unless `pulse_trains`
  is on (add-on 0.33.0+, with [its own limits](#pulse-trains)).
  With `adaptive_threshold` the smaller uses are found where the curve is
  quiet and listed apart (`small_uses`); only the regular ones (a fridge, a
  freezer) are named and tracked, with `cold_appliances`, and the small
  appliances that stay on for hours and come back (add-on 0.19.0+), when
  the level of the curve shows them from start to end. Two small appliances
  of the same power are one signature, unless the grid meter reports a power
  factor and `reactive_power` is on (add-on 0.20.0+), and then only at
  night and while the house draws little.
  Multi-phase appliances: a cycle whose heating is mixed with another load
  is not recognised, one that starts more than 3 hours before midnight and
  ends after it is only counted up to midnight, and a heat-pump
  dryer has no heating phase (follow its state instead). See the
  [README](https://github.com/sylvaing/ha-energy-mapper#limits) for the full
  list and the roadmap.
