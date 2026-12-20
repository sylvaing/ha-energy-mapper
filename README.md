# Energy Mapper

**Find the appliances of your home in the curve of the whole-house power meter, without a
smart plug on each of them.** Energy Mapper is a Home Assistant add-on and integration for
non-intrusive load monitoring (NILM): every night it analyses the previous day, splits the
house consumption into base load, measured devices, switch-driven appliances and recurring
"signatures", and explains the peaks. Everything runs locally.

*[Version française plus bas](#français).*

> **Status: experimental.** The nightly report is complete; appliances get their own devices,
> sensors and hourly energy for the Energy dashboard, and can be renamed, re-linked, merged,
> deleted or added by hand; the signatures to review are listed in the panel, with the
> entity each one probably is (see the [roadmap](#roadmap)). Feedback from installations other than the developer's is very welcome.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/sylvaing/ha-energy-mapper/main/docs/images/panel-dark.png">
  <img alt="The Energy Mapper panel, Today tab: house consumption with its split, timeline of the appliances, what used energy and the peaks (synthetic data)" src="https://raw.githubusercontent.com/sylvaing/ha-energy-mapper/main/docs/images/panel-light.png">
</picture>

*The sidebar panel on a made-up household (synthetic data from the developer harness).*

## Contents

- [What it does, and what it does not](#what-it-does-and-what-it-does-not)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Reading the panel](#reading-the-panel)
- [Appliances in Home Assistant](#appliances-in-home-assistant)
- [Privacy](#privacy)
- [Limits](#limits)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [Licence and credits](#licence-and-credits)
- [Français](#français)

Technical details: [design document](docs/design.md) and the
[add-on documentation](energy_mapper/DOCS.md) (also shown in the add-on's *Documentation* tab).

## What it does, and what it does not

**It does:**

- read, once a night, yesterday's history of the grid meter (and of the solar production,
  battery, sub-meters and switches) from the Home Assistant recorder;
- configure itself from the **Energy dashboard**: grid, solar, battery and individual devices
  are found there, with the power sensor (W) that goes with each energy sensor (kWh);
- rebuild the house load (grid + solar + battery), remove what is already measured
  (sub-meters), and look in the rest for **steps**: sudden changes of at least 300 W (by
  default) when an appliance switches on or off;
- measure the real power of appliances driven by a **switch** (a water heater on a relay, a
  pilot-wire radiator), including those that run when their switch is *off*;
- group the remaining steps into **activations** (one use of one appliance) and the
  activations into **signatures** (for example "about 2 kW for 3 minutes, mornings and
  evenings"), learned across days with a progressive forgetting;
- show a daily report in a sidebar panel: an energy summary, a timeline of each appliance's
  runs (or a stacked per-minute chart), the day's peaks with what was running, the switched
  loads and the signature registry, plus what is worth checking in your Energy dashboard
  setup.

**It does not:**

- **meter** anything. Every figure for a signature or a switched load is an **estimate** from
  one meter; only sub-meters are measured. Do not use it for billing;
- name appliances. A signature is `short-2000w`, not "kettle": naming signatures (which then
  become appliances like the switched ones) is the next step of v1;
- change your configuration or the Energy dashboard on its own: the add-on never calls a
  service, and the integration only adds its own devices, sensors and statistics; the one
  changes it makes to the Energy dashboard, *Replace … in the Energy dashboard* and *Add to
  the Energy dashboard* (below), wait for your confirmation and can be undone;
- work in real time for its figures: the analysis runs at night on the previous day. The
  *Live* tab shows the steps as they happen, to label appliances, but the appliances' power
  and on/off entities are not live yet (planned for v2).

**What it recognises well today:** appliances that draw a steady power of a few hundred watts
or more and switch cleanly: kettle, oven, toaster, water heater, electric radiators, the
heating phases of a dishwasher or washing machine; and **cycling** loads that switch on and
off every minute or so at the same power (an induction hob at medium power, an oven
thermostat), which are grouped into one session with their duty cycle. A heater regulating on
its own thermostat (on for some tens of seconds every few minutes, up to every 15 minutes) is
one cycling use too, from its fourth regular burst.

**What it recognises badly today:**

- loads below the step threshold (300 W by default; with solar panels, the *smallest
  appliance at night* lowers it while they produce nothing): lighting, electronics, fridges
  (they end up in the base load or in "unexplained"; the experimental *cold appliances*
  option finds fridges and freezers, and the *threshold adapted to the noise* a small
  appliance that stays on for hours, see the settings);
- loads whose power varies continuously: EV chargers that modulate, inverter heat pumps and
  air conditioners, induction hobs at high power. The experimental *blocks of variable power*
  option (add-on 0.25.0) makes one use of each block that ramps up, modulates and comes back
  down, measured by its energy, but the steps its modulation makes can still be paired into
  short uses next to it, until you name its signature. A measured EV charger or heat pump is
  best declared as a sub-meter; one whose entity tells when it runs (a charging state, a
  compressor sensor) can be declared *variable* (add-on 0.26.0, see *Appliances in Home
  Assistant*);
- multi-phase appliances (dishwasher, washing machine, dryer): their heating and low-power
  phases are grouped into **cycles**, and each recurring programme is proposed as one
  *multi-phase cycle* signature ("Cycle with 2 kW heating, ~1 h 30", with its phases); once
  you name it, its cycles are counted as one use, low-power phases included. Since add-on
  0.27.0 a programme whose low phases the curve does not show (a dishwasher's pump of a few
  tens of watts between two heatings) is learned from its heatings and the delay between
  them, and recognised even when another appliance runs between its heatings: on the
  reference installation, its dishwasher's eco programme is proposed from the curve alone and,
  once named, 6 of its 10 cycles are found (against its Home Connect state), with their
  energy within a few percent. Since add-on 0.32.0 a cycle that runs through midnight (a
  delayed start in off-peak hours, the second heating after midnight) is found whole: the
  day it starts on reports it, each day counts the energy of its own hours, and that
  installation finds 7 of its 10 cycles. Since add-on 0.34.0 a heating that ends a few
  seconds before the appliance switches another element on (one low reading between two
  levels) is a use of its own, where it never ended before. Since add-on 0.36.0 the short
  runs of that second element in the hours that follow belong to the cycle, and one of a
  few minutes is a heating of it (a top-up heating, shorter than a heating phase and of
  another power than the first: it was a plain use, like a kettle). Since add-on 0.37.0
  another appliance heating at another power between a cycle's heatings, or over one of
  them (a towel rail, an oven, a car charging: the usual night of a house that starts its
  loads at the same off-peak hour), no longer cuts the cycle in pieces: the programme is
  learned on those nights too. Since add-on 0.47.0 a programme seen whole twice is also found
  inside the cycles that hold more than it (an unrelated use of the same power between its
  heatings, two runs back to back), which then count as cycles of it, and a load that only
  ever heats in the middle of another appliance's cycle is no longer proposed as a cycle of
  its own. Since add-on 0.50.0 a single heating followed by the evening's lights and
  television is no longer a candidate cycle, an undeclared water heater is no longer proposed
  as a cycle, and two runs back to back are both learned from. Since add-on 0.51.0 a use
  the steps paired wrongly across a cycle's heating (it is not on the curve all along) is no
  longer taken out of that heating, and since add-on 0.53.0 the steps no longer make such a
  pair: a switch-on is not given a switch-off across a whole minute where the house draws
  less than half the pair's power (the live view's feed follows the same rule since add-on
  0.55.0, which also pairs again the two steps of a pair the curve does not support; since
  add-on 0.56.0 a pair whose two steps are far apart in size must also show once the surer
  uses running with it are taken out of the curve; since add-on 0.57.0 a switch-on
  freed from a dropped pair no longer takes a switch-off later than the one it was dropped
  with; since add-on 0.64.0 a pair made while a switched load runs, a water heater on its
  relay, must also show once that load is taken out of the curve; since add-on 0.65.0 each
  pair must show once every other pair is taken out too). Since add-on 0.58.0 a candidate whose "heating" is smaller loads adding up to the
  programme's heating power over a busy hour (the steps found uses of 1.6 kW under a phase
  of 2.2 kW) is no longer counted as a cycle of that programme. A
  heating mixed with
  another load, and a heat-pump dryer (no heating phase: follow its state instead) are not
  recognised, and one appliance can give several such signatures (one per programme)
  ([#26](https://github.com/sylvaing/ha-energy-mapper/issues/26));
- events shorter than two meter readings, and several appliances of similar size switching
  at the same moment (some pairings are then wrong).

## Requirements

- **Home Assistant OS or Supervised** (the add-on needs the Supervisor), on **amd64** or
  **aarch64** (Raspberry Pi 4/5 included: a day is analysed in a few seconds at most).
  With Home Assistant Container or Core, the service runs in a standalone container built
  from `energy_mapper/Dockerfile.standalone` (no published image yet,
  [#19](https://github.com/sylvaing/ha-energy-mapper/issues/19)): see
  [Running outside the Supervisor](energy_mapper/DOCS.md#running-outside-the-supervisor).
- **Home Assistant 2025.10 or later** for the integration, add-on **0.14.0 or later** to
  learn from a connected appliance, 0.11.0 to
  learn an appliance from a smart plug and for the nightly self-test, 0.9.0 for the day raster of the review (0.8.0 for the attribute suggestions and merges, 0.7.0 for the entity suggestions, 0.6.0 for the review of the signatures, 0.5.0 for the appliance
  management, 0.4.0 for the appliance statistics; developed and tested on 2026.10 and
  2026.11; the panel uses Home Assistant's own date picker when available, and a plain date
  field otherwise).
- [HACS](https://hacs.xyz) to install the integration (or a manual copy).
- A **power sensor of the grid meter** (W or kW), recorded by the recorder (do not exclude it).
  The faster it reports, the better: every 1 to 10 s is ideal (P1 port, Shelly EM/Pro EM,
  Linky TIC…); every 60 s works, but short uses are missed.
- Recommended: the **Energy dashboard** configured (grid, and solar, battery and individual
  devices if you have them). Without it, choose the grid sensor in the settings.

## Installation

### 1. The add-on

[![Add the repository to your Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fsylvaing%2Fha-energy-mapper)

1. **Settings → Add-ons** (called *Apps* in recent versions) **→ Add-on store → ⋮ →
   Repositories**, add `https://github.com/sylvaing/ha-energy-mapper` (or use the button above).
2. Install **Energy Mapper** (the image is built on your machine, which takes a few minutes),
   then **Start** it. Nothing has to be configured if the Energy dashboard is set up.
3. On its first start, the add-on analyses the past days still held by the recorder (up to
   30, newest first; the recorder keeps 10 days by default). Its log shows each day analysed.

### 2. The integration

1. In **HACS → ⋮ → Custom repositories**, add `https://github.com/sylvaing/ha-energy-mapper`
   with the type **Integration**.
2. Download **Energy Mapper** from HACS, then **restart Home Assistant**.

Without HACS: copy `custom_components/energy_mapper` into the `custom_components` folder of
your configuration and restart.

### 3. Connect them

Once the add-on runs, Home Assistant **discovers** it: **Settings → Devices & services**
shows *Energy Mapper* under *Discovered*; select **Add** and confirm. The **Energy Mapper**
panel then appears in the sidebar.

If it is not discovered, add the integration by hand (**Add integration → Energy Mapper**).
When the add-on is installed on this Home Assistant, its address is proposed: keep it. It is
`http://<hostname>:8099`, where `<hostname>` is shown on the add-on's *Info* page (for example
`xxxxxxxx-energy-mapper`; `local-energy-mapper` for a local copy of the add-on). The port is
only reachable from Home Assistant, not from your network. For a standalone container, enter
`http://energy-mapper:8099` on a network shared with Home Assistant, or
`http://localhost:8099` when Home Assistant uses the host network (see
[Running outside the Supervisor](energy_mapper/DOCS.md#running-outside-the-supervisor):
the port must not be reachable from other machines).

## Configuration

### Automatic, from the Energy dashboard

With the Energy dashboard set up, there is nothing to configure. The add-on reads it live
before each analysis:

| In the Energy dashboard | Used as |
|---|---|
| Grid consumption (and return) | The grid power sensor; several grid meters (one per phase) are summed; separate import and export sensors are combined. A grid meter that never counted is ignored. |
| Solar production | The solar power sensor; several inverters are summed. |
| Home battery | The battery power sensor (check its sign: positive must mean discharging). |
| Individual device with its own power sensor | A **sub-meter**: its power is subtracted before the analysis. A device "included in" another one is never subtracted twice. |
| Individual device estimated from a `switch` or `input_boolean` (for example a [powercalc](https://github.com/bramstroker/homeassistant-powercalc) sensor with a `source_entity`) | A **switched load**: its real power is measured on the house curve each time the switch changes. powercalc is optional, only used as a hint. |
| Device without power sensor, or unavailable | Not used, and reported in *Things to check*. A past day analysed again still subtracts a device unavailable now over the hours it has readings on that day ([#104](https://github.com/sylvaing/ha-energy-mapper/issues/104)). |

### The options of the integration

**Settings → Devices & services → Energy Mapper → Configure.** The form is pre-filled with
what the add-on uses (Energy dashboard first, then the add-on options, then the defaults).
Change only what is wrong: a field left as found keeps following the Energy dashboard, and
only the values that differ are saved. The settings are kept in Home Assistant (and in its
backups), pushed to the add-on on save and each time Home Assistant starts, and take
precedence over the add-on options. The top of the form lists the sub-meters and switched
appliances that come from the Energy dashboard, and your changes (excluded, added or changed).

| Section | Setting | Default | Notes |
|---|---|---|---|
| Sensors | Grid power, *positive when exporting* | Energy dashboard | The whole-house meter, positive when importing; tick the box if yours is the other way round. |
| | Grid export power | Energy dashboard | Only for meters that report import and export as two positive sensors. |
| | Solar power | Energy dashboard | |
| | Battery power, *positive when charging* | Energy dashboard | Positive when discharging. |
| | Sub-meters to subtract | Automatic | *Automatic*: those of the Energy dashboard; remove one from the list to ignore it (new ones of the Energy dashboard still come). *Only the sensors of the list*: your own list (adding a sensor the Energy dashboard does not list makes the list yours). *None*: subtract nothing. |
| | Sub-meters | Energy dashboard | Power sensors of measured appliances, subtracted before the analysis. |
| Switched appliances | Entity, name, on-states | Energy dashboard | Those of the Energy dashboard, plus yours: an entry here adds one or changes the one with the same entity; removing one of the Energy dashboard from the list excludes it. *On-states*: the states in which the appliance runs (`on` by default). The **polarity is detected automatically**: a pilot-wire radiator whose relay cuts the heating when `on` is found and shown as *Inverted*, once at least two of its changes in a day, and half of them, come with a step of the house (add-on 0.62.0+; a switch that does not change in the day is left as it is). Appliances (below) are the simpler way to add one. |
| | Excluded switches | empty | Switches never measured nor proposed as appliances. Removing a switched appliance of the Energy dashboard from the list above, or deleting an appliance driven by a switch, adds its switch here; remove it to measure it again. An estimate of the Energy dashboard driven by an excluded switch is subtracted like any other estimate. |
| Thresholds | Smallest appliance (step threshold) | 300 W | Smaller detects more appliances, and more noise. |
| | Smallest appliance at night | empty | Only with a solar production sensor. Smaller steps, down to this value (50 W to the step threshold, 150 W is a good start), are also kept while the solar panels produce nothing: below 20 W in the minute before and after the step. It catches small evening appliances (TV, lighting) without the false midday steps that come from the solar and grid meters drifting apart. Without a solar sensor it has no effect: lower the step threshold instead. |
| | Threshold adapted to the noise of the curve | off | Experimental. Power changes smaller than the thresholds above are also kept where they stand out of the measured noise of the curve (at least 40 W and 4 times the noise of the last 30 minutes): a fridge at night, for example. These small uses are listed apart in the daily report; they are not proposed for review nor tracked yet, and everything else is analysed as without the option. |
| | Cold appliances (fridge, freezer) | off | Experimental, needs the threshold adapted to the noise. The small uses that come back regularly (a compressor that runs a few minutes, pauses, starts again) are learned in the quiet hours and followed through the day: each such appliance is a signature of its own ("runs in cycles all day, about 80 W, every 43 min"), proposed for review and named like the others. Where it cannot be followed (busy hours), its energy is estimated from the rhythm learned at night, and shown as an estimate. |
| | Blocks of variable power (heat pump) | off | Experimental. What the analysis leaves unexplained that rises by at least the smallest appliance within a few minutes (one step or a ramp) and stays up for a quarter of an hour or more is one use, whatever its power does meanwhile: an inverter heat pump, an air conditioner, an EV charge that modulates. Each block is measured by its energy above the level before it; blocks of similar power make one signature ("up to 1.3 kW, varying, ~1 h 30, at night"), proposed for review. Nothing else of the analysis changes. |
| | Pulse trains (oven) | off | Experimental (add-on 0.33.0, integration 0.29.0). An oven keeping its temperature switches its full power on for some tens of seconds, at irregular intervals: without the option, each pulse is a use of its own and a bake becomes a dozen signatures. With it, at least 6 short pulses of the same power, no more than 2 minutes apart, are one use ("runs in cycles, about 3.3 kW"), with the heating-up before them, and all bakes are one signature to name. The pulses are taken out of the curve before the rest is analysed, so what runs during a bake is found under it. A heater's regular bursts and the appliances the analysis already finds are not changed. |
| | Fixed peak threshold | empty | Empty: a peak is *notable* above 80 % of the highest power of the recent days. Set a value (for example your subscribed power) to use it instead. |
| Analysis and storage | Time of the nightly analysis | 04:30 | Applies after the next analysis. |
| | Past days analysed on start | 30 | Limited by what the recorder still holds. |
| | Signature half-life | 30 days | Age at which a past use counts half in the signature registry. Shorter forgets replaced appliances faster; longer keeps rare ones known longer. |
| | Keep full reports | 90 days | Full reports keep the per-minute curve; older days keep a summary (totals, peaks, activations). |
| | Peak reference window | 30 days | Notable peaks are relative to the highest power of these days, to follow the seasons. |
| | Self-test: measured devices per night | 1 | After the nightly analysis, this many sub-meters are hidden in a copy of the analysis to check that the curve finds them again (see *Self-test* below). 0 disables it. |
| Review of the signatures | Notify in Repairs | on | One notice in **Settings → Repairs** while signatures wait in the *To review* tab of the panel. |
| | Uses / different days before a signature is proposed | 5 / 3 | A signature is proposed once it was seen that many times on that many different days. |
| | *Wait*: propose again after | 14 days | A signature put on hold comes back after these days, or once its uses reached… |
| | *Wait*: or after this many times more uses | 2 | …twice the number it had (6 uses: back at 12). |
| | Entity suggestions: minimum match | 80 % | An entity is suggested for a signature when its state changes at this share of the signature's starts and stops (at least 5 of them, on 3 different days). |

The same settings exist as **add-on options** (*Configuration* tab of the add-on), useful
without the integration. See the [add-on documentation](energy_mapper/DOCS.md#configuration).

## Reading the panel

The panel follows your Home Assistant theme (light and dark), language (English and French)
and number and time formats, and adapts to narrow screens (mobile app). Four tabs split it:
**Today** (the selected day, for the whole household), **Appliances** (one card per
appliance, and every signature), for administrators **To review** with the number of signatures waiting
for a name (*Today* shows a banner while some wait), and **Live** (what the house does right
now, below). The tab and the day are kept in the address, so a view can be bookmarked.

- **Day picker**: Home Assistant's date picker, with presets *Yesterday*, *Day before
  yesterday*, *Highest use (30 days)* and *Last notable peak*. Administrators can **analyse a
  day** again (after changing the settings, for example).
- **To review** (administrators): the recurring signatures seen often enough to be an
  appliance (5 uses on 3 different days by default), **one at a time**. A progress card at the
  top counts the named, to review, waiting and ignored signatures and shows how much of their
  energy is already explained; chips filter the queue: *Most energy first*, *With a
  suggestion*, *Waiting*, *Ignored*. On the left, the queue (name, uses per week, energy):
  tick several to **Wait**, **Ignore** or **Restore** them at once. On the right, the current
  signature: power, usual duration, runs per week, energy, first seen, a **day raster** of its
  uses over the last 60 days (one row per day, the most recent on top, 0 to 24 h; each use a
  block as wide as it lasted, darker when more powerful; weekends tinted; a thin strip of the
  usual hours above): it shows whether it runs at the same time every day, on weekdays only, or
  at a drifting time. Select a use (or press Enter on it) to open its day zoomed on it. Then up
  to three recent **examples drawn on the house curve**, which open their day the same way. Below, the form: a name and *How to track it*, then **Validate and
  next**, **Wait** or **Ignore**; keyboard shortcuts **V**, **W** (wait), **I** and the arrows.
  On a phone the queue becomes a "1 of 34" stepper. What the choices do:
  - **Curve only**: a **new appliance** (give it a name: Energy Mapper creates
    the appliance, its sensors and hourly energy statistics from the signature); an appliance
    **driven by a switch** without power measurement (relay-driven water heater, pilot-wire
    radiator: its state becomes the ground truth and Energy Mapper measures its power); or an
    appliance **with a power sensor** (a smart plug: it becomes a sub-meter, subtracted before
    the analysis, so its steps no longer appear). The switch or sensor is picked with Home
    Assistant's entity picker;
  - **Probably: Attic fan (92 %)**: the entity whose state changes when the signature starts
    and stops, found by Energy Mapper (see below). **Use** fills the form with it (linked as
    the switch, named after it); the other suggested entities are one click away, and any other
    entity can still be chosen. A thermostat found by its *heating* periods is shown as
    **Living room (heating)**: it names a new appliance, it is not linked as a switch;
  - **Probably part of Radiator: …** and **Merge**: the entity found already
    belongs to an appliance (it is one of its switches or sensors, or in the same device), so
    the signature is probably a part of it, such as a radiator cycling on its own thermostat
    while its pilot-wire relay allows heating. Merging adds the signature to the appliance:
    its energy is added to the appliance's, past days included. *How to track it* also
    offers **Merge into an appliance** for any appliance;
  - **Wait**: hide it until there is clearly more data (twice as many uses, or 14 days later);
  - **Ignore**: never propose it again. The *Ignored* filter brings one back (*Restore*).
    A signature whose appliance you deleted is listed there too.

  Decisions are kept by the add-on (in Home Assistant backups). A single notice in
  **Settings → Repairs** says how many signatures wait for a review and links to this
  section; it disappears when nothing is left, and can be turned off in the options.

  **Entity suggestions.** Every night, for each signature to review, the add-on compares its
  starts and stops of the last 30 days with the state changes of your entities that may tell
  when an appliance runs: lights, switches, input booleans, fans, climate, humidifier and water
  heater entities (their mode), media players, binary sensors, and sensors reporting an
  operation state (`enum` device class, such as a washing machine's programme state), plus
  what thermostats and humidifiers are doing (their `hvac_action` and `action` attributes:
  *heating*, *idle*…). An entity is
  suggested when its state changes within a minute or two (twice the meter's reporting
  interval) of at least 80 % of the starts and stops, at least 5 times on 3 different days,
  and when at least 30 % of its own changes happen at those times (an entity that changes all
  the time is never suggested). The states it is in while the appliance runs are learned too:
  a pilot-wire relay that is *off* while its radiator heats, or a washing machine reporting
  *running*, is linked with the right states. An entity that stays in a state for long
  periods while the appliance runs inside them (a thermostat *heating* for an hour while its
  radiator switches on and off) is suggested when at least 80 % of the signature's running
  time falls in that state, on enough separate uses that chance cannot explain it, and when
  the appliance runs in at least 30 % of those periods (an entity that is on most of the time
  is never suggested). Entities already linked to an appliance are compared too: they lead to
  a merge. The first suggestions appear after the first nightly
  analysis following the update (the past days are then read once from the recorder).
  Entities the recorder does not keep cannot be compared: the section says which kinds of
  entities are not recorded at all. Lights and small devices below the step threshold
  (300 W) never match: suggestions mostly help with large loads (heaters, fans, connected
  appliances, audio and video equipment).
- **Summary**: house consumption in large type, the day's highest power and its time, grid
  import and solar (with what was exported), then a **split bar** of the house consumption,
  with the energy and share of each part: **base load** (the always-on power, a low
  percentile of the day), **measured by plugs and sensors**, **estimated** (devices whose
  power is only an estimate, e.g. lights estimated by an estimation integration), **named
  appliances** (switched loads and named signatures), **still to name** (signatures without
  a name yet) and **unexplained**. Select a part to highlight it in the timeline.
- **The day, appliance by appliance**: a timeline with one row per appliance of the day
  (switched loads, plugs and sensors, signatures), its running periods as blocks on a
  0–24 h axis and its kWh, under a thin strip of the house power. Appliances still to name
  are dashed, with their provisional name in italics; cycling appliances are striped. The
  notable peaks are shaded on the strip and listed as chips: select one to zoom on it,
  *Whole day* to come back. Select a row to highlight that appliance. *Stacked curve*
  switches to the same split per minute, stacked, with the house and solar lines, the
  notable threshold (dashed) and the peaks shaded; zoom with the slider or the mouse wheel.
  Each appliance keeps its colour from one day to the next.
- **What used energy**: one row per appliance of the day, by energy, with its colour, a
  short detail (runs and time span, *in cycles*, time on for switched loads) and kWh. Each
  smart plug and each sensor is a row of its own, *measured* or *estimated*, with its runs
  above its standby (add-on 0.28.0 and integration 0.24.0; beyond the 8 largest of the day
  they are folded into *Other plugs and sensors*; days analysed by an older add-on keep one
  row for all of them). A plug or sensor that only drew its standby that day (a charger with
  no car) has no runs, only its kWh (integration 0.28.0). Base load and unexplained are rows too. Appliances still to name
  are in italics with a dashed dot. Select a row to highlight that appliance in the timeline;
  administrators can open an unnamed one in *To review*.
- **Peaks**: the day's top episodes (up to 5) with what was running at the maximum and the
  unexplained power. A peak is **notable** when it reaches the notable threshold (80 % of the
  highest power of the last 30 days, or your fixed threshold). Select a peak to zoom on it.
- **N things to check** (collapsed): what the analysis found in your setup, such as a device
  without a power sensor, an unavailable sensor, a battery whose sign should be checked, or a
  **tracking gap** (a switch-driven device whose declared energy is far from what was
  measured, typically an estimate configured at a few watts for a 2 kW water heater).
- **Appliances** (tab): one card per appliance with how it is tracked (*Recognised in the
  curve*, *Switch*, *Power sensor*, or *Merged* sources; estimated or measured), its energy
  and runs on the selected day (the same figures as *Today*), the last day it ran and its
  daily energy over the last 7 days as small bars, from the appliance's energy statistics.
  *7 days* and *30 days* sum those statistics instead. Select a card to see that appliance
  highlighted on *Today*; administrators have a *Settings* link to the integration page, where
  an appliance is renamed, linked or merged, and, on an appliance recognised in the curve,
  *Back to review* when it was named by mistake (see
  [Appliances in Home Assistant](#appliances-in-home-assistant)). Below, collapsed under **All signatures**, the
  signature registry and the switched loads (the power learned from the curve, the number of
  days seen, and *Inverted* when the appliance runs while its switch is off).
- **Signatures** (under *All signatures*): the appliances recognised across days, most frequent first: steady or
  cycling (with on-time and period), typical power and duration, uses per week, last seen, the
  usual hours of the day, and *Seen this day*. A signature you have not named yet shows a
  provisional name built from what it is, such as *2.6 kW appliance, ~50 min, in the
  evening* or *900 W appliance in cycles, at night*, everywhere in the panel. Its id
  (`short-2000w`, `medium-…`, `long-…`, `cyc-1500w`), shown below it, gives the duration band
  (under 10 min, 10 to 60 min, over 1 h, cycling) and the power when it was first seen; it
  stays the same from one night to the next.

- **Live** (tab, [#17](https://github.com/sylvaing/ha-energy-mapper/issues/17)): what the
  house does right now, to name appliances by switching them on. It runs **only while the tab
  is open** (a pulsing dot on the tab while it streams). From top to bottom:
  - **the curve of the last 15 minutes**: the house power, the part not identified in grey, and
    a marker on each switch-on: **?** to label, **✓** known. Select a marker to label it;
  - **Now**: the current power in large type, the appliances probably running (recognised
    ones, *Looks like…* for an unnamed signature, *Unknown, +850 W*), the plugs and sensors
    drawing power, the switches that are on, the rest (*Background and not identified*) and a
    split bar;
  - **What just happened**: one line per switch-on, newest first; its stop completes the line
    (*ran for 2 min 10 s*); alternating steps of the same size are one line (*switches on and
    off, 8 times in 6 min*). A line says *new*, *seen before* (an unnamed signature),
    *known* or *labelled by you*, is greyed while provisional (a spike disappears), and says
    when the solar output moved at the same time (never suggested automatically). *To label*
    filters the lines still to name. For administrators: **It's…** opens the labelling under
    the line (a zoom of the step, the 3 best candidates with why, such as *Seen 23 times,
    without a name · same power · usually at this time*, and a score; a name, with frequent
    names for that power; how to track it: curve, switch or power sensor; and a sentence
    saying what saving will do). Naming a step that matches an unnamed signature is the
    review's *Validate*; a known appliance gets an example. **Ignore** only hides the line;
    the **⋯** menu's *Never propose this again* is the review's *Ignore*;
  - **I'm switching an appliance on** (administrators): type its name, click *I'm switching
    it on*, switch it on within 2 minutes; Energy Mapper shows the step it saw (*Detected:
    +850 W at 14:32:05, is it?*), waits for you to switch it off (or *Finish without the
    stop*) and saves it. Two steps at once are both offered; a change too small for the curve
    says so and suggests a measuring plug instead (*Teach it with a temporary plug*). The stop is taken
    when the house power is back to what it was before the switch-on, so a small appliance, a
    stop in stages or one that another appliance moved with is seen too (add-on 0.31.0+).
    If it is not, click **It is off**: Energy Mapper looks harder for a short while, then
    never keeps you waiting: *No clear stop seen. Use the power drop at 14:41:10?* with the
    curve since the switch-on, a field to give the time of the stop yourself, *Finish without
    the stop* or *Cancel*. The add-on's log tells what each guided use saw (`guided mode
    «name»: …`);
  - **Good to know**: the limits below.

  Limits of the live view: a step is provisional after about 3 meter readings (5–10 s) and
  confirmed after 20–40 s (about a minute with measured sub-meters, whose late reports must
  not be taken for an appliance, or with the night threshold); appliances under the step
  threshold (300 W) make no step; two
  appliances switched on in the same second make one step; a washing machine or dishwasher
  shows by its first phase only (label it: the night rebuilds the whole cycle).

  <img alt="The Live tab: the house curve of the last 15 minutes with markers, what just happened, what runs now and the guided mode (synthetic data)" src="https://raw.githubusercontent.com/sylvaing/ha-energy-mapper/main/docs/images/panel-live.png">

Days older than the report retention keep their totals, peaks and signatures, without the
curve.

<img alt="The panel on a phone-sized screen (synthetic data)" src="https://raw.githubusercontent.com/sylvaing/ha-energy-mapper/main/docs/images/panel-mobile-light.png" width="320">

## Appliances in Home Assistant

Each **appliance** is an entry of its own on the integration page (**Settings → Devices &
services → Energy Mapper**, under *Appliances*), with a device under the *Energy Mapper*
service device. Appliances are created automatically for the **switched loads** (once their
power has been learned) and, from the *To review* tab of the panel, for the **signatures
you validate**. From the integration page you can:

- **add** one by hand (*Add appliance*): driven by a switch (a relay, a pilot wire), or not
  seen yet, described by its power and a typical use ("Kettle, 2000 W, short"): its first use
  is recognised by that power. Tick *Power varies while it runs* for an EV charger, an
  inverter heat pump or air conditioner whose entity (a relay, a charging state, a compressor
  sensor) tells when it runs (add-on 0.26.0): it is then measured over each of its runs,
  whatever its power does, and the power changes inside a run are its own, never other
  appliances to review (an appliance used during one of its runs is counted in it). Without
  such an entity, with the *blocks of variable power* option, name its `var-…` signature in
  the review: its blocks then take back the uses its modulation made, also those of a run the
  pairing took first (a hot-water run; add-on 0.49.0), and leave alone the appliances seen on
  their own: a signature you named or validated, or seen three times away from its blocks.
  Its power follows the weather and the hot water, so it can have several `var-…` signatures:
  since add-on 0.52.0 those you named for it cover one range of power, every block in that
  range is its own without a new signature to review, and a new `var-…` signature next to
  that range is offered to it in the review ("Probably another power level of Heat pump",
  integration 0.38.0): *Validate* merges it into the appliance, or choose another way to
  track it if it is something else. A whole run of it the pairing made one long steady use of
  (a hot-water run) has a signature of its own (`long-…`): since add-on 0.54.0 one whose uses
  last an hour or more, at a power the appliance was seen at, is offered to it the same way
  ("Probably a whole run of Heat pump", integration 0.39.0); a kettle or an oven at that power
  is not;
- **rename** it (its menu → *Reconfigure* → *Rename*): the device, its entities and its energy
  statistic take the new name; entity ids and statistic ids do not change;
- **change its link**: to another switch (and on-states), or to a **power sensor** that
  measures it (a smart plug): it then becomes a sub-meter, subtracted before the analysis,
  and its sensors here stop (use the plug's own energy in the Energy dashboard); a signature
  linked to a switch becomes a switched load. The energy recorded so far is kept;
- **merge** another appliance into it, when two of them are the same appliance (two
  signatures of one machine, or a signature that is in fact a switched load): their energy is
  added from then on, the other one's past hours are added to this one's statistic, and the
  other one is deleted;
- send it **back to review** (its menu → *Reconfigure* → *Back to review*, or *Back to review*
  on its card of the panel's *Appliances* tab; integration 0.25.0), when you named a signature
  and it turns out not to be that appliance, without knowing yet what it is: the signature
  loses its name and is proposed again in *To review*, with its suggested entities, its uses
  and the examples you gave it. An appliance that had nothing else is removed (device and
  sensors), but **its energy history is kept**: naming the same signature again, whatever the
  name, gets it back with its past energy. An appliance that also has a switch, a power sensor
  or other signatures only loses that signature; the energy of its stored days is counted
  again without it. The panel offers *Undo* right after. If the appliance was in the Energy
  dashboard, Home Assistant's *Repairs* offers to put the dashboard back as it was;
- **delete** it: its device, entities and statistic are removed. A signature loses its name
  and is no longer proposed (deleting means "not interested": use *Back to review* when you
  only named it wrong); a switch is excluded (see the options) so it does not come back.

The appliances are kept in Home Assistant (and its backups) and sent to the add-on after each
change; a reinstalled integration takes back those the add-on holds.

**Teach it with a temporary plug** ([#14](https://github.com/sylvaing/ha-energy-mapper/issues/14)): a
smart plug (or any power sensor) put on an appliance for a few days can teach it its
signature, so that it keeps being tracked from the whole-house curve once the plug goes
elsewhere. On the appliance's card of the panel's *Appliances* tab (administrators), *Teach
it with a temporary plug*, pick the sensor that measures only this appliance and confirm. It
is not offered for an appliance driven by a relay (the relay measures it already), and an
appliance a plug already measures can only be taught by that plug (integration 0.30.0+). While it learns,
Energy Mapper does not subtract that sensor (the appliance stays in the curve, as it will
without the plug) and keeps, for each analysed day, when the plug says the appliance really
ran. The card shows the days and uses seen, the signature learned (steady, in cycles, or the
phases of a dishwasher-like cycle), and how well the curve finds it: the uses found (recall)
and the share of right detections (precision). *Finish* (after a confirmation) links the
learned signature to the appliance and removes the plug from its sources: unplug it, the
appliance is now tracked from the curve. When other appliances draw about the same power and
most of the uses of that signature are theirs, *Finish* is not offered
([#207](https://github.com/sylvaing/ha-energy-mapper/issues/207), add-on 0.59.0, integration
0.41.0): the curve does not tell them apart, the card says to keep the plug as a sub-meter of
the appliance (*Stop learning*), and that signature stays in the review for the appliances
that make it. It is not offered either while the curve has found none of the appliance's uses
with a signature that others made. When there is no signature of that power yet, *Finish*
creates one that waits for its uses
([#210](https://github.com/sylvaing/ha-energy-mapper/issues/210), add-on 0.60.0): the first
group of uses of that power that appears later is given to the appliance only when it is
shown to be its own (uses at the times the plug, or the appliance's operation state, says it
ran); otherwise it shows up in the review as an unnamed signature, to name yourself if it is
that appliance. Once the plug is unplugged nothing can show it any more. The review card of that
signature says it is near the appliance's power and why it was not given to it, and the
learning card warns before *Finish* when the curve has found none of the appliance's uses
([#212](https://github.com/sylvaing/ha-energy-mapper/issues/212), add-on 0.61.0, integration
0.42.0): learn a few more days, or keep the plug as a sub-meter. *Stop learning* drops what was learned. An appliance
below the step threshold (300 W by default) cannot be learned this way, unless the
*threshold adapted to the noise of the curve* is on: a **small appliance** the curve can
still show is then learned, experimentally
([#80](https://github.com/sylvaing/ha-energy-mapper/issues/80), add-on 0.22.0), from what the
whole-house curve shows when the plug says it runs (its start and its stop as the house meter
sees them, its reactive power when the meter reports it, how long it runs; since add-on 0.30.0
also a second way of stopping seen at least twice, with what shares its power strip or in
stages, [#120](https://github.com/sylvaing/ha-energy-mapper/issues/120)). Once the curve
showed three uses, each night searches the day for it with what the days before taught, and the card
says how many uses were found, how many detections were right, and how much of its energy
was found or was another appliance's. *Finish* is only offered once five uses were searched
for, 70 % of them found and 80 % of the detections right; otherwise the card advises keeping
the plug as a sub-meter of the appliance. Expect it to work for an appliance that starts and
stops on its own, in quiet hours, and whose meter reports a reactive power; a television
switched on while the hob is running is not found.

**Learn from a connected appliance** ([#79](https://github.com/sylvaing/ha-energy-mapper/issues/79)):
many washing machines, dryers and dishwashers report in Home Assistant an **operation state**
(`run` / `stop` / `pause`), often their **phase** (drying, cooling, rinsing…), a cumulative
**energy counter** (often coarse: 0.1 kWh every 15 minutes) and the running **programme**, but
no useful power sensor (some stay at 0 W while the appliance runs). *Learn from a connected
appliance* (top of the *Appliances* tab, administrators; *Learn to recognise it from its running
state* on the card of an appliance already tracked by such a state) lists the devices that have an operation state,
proposes its entities (operation state and the states in which it runs, phase state, energy
counter, programme; a control that only offers `run` / `pause` / `stop` is no programme),
says which ones the recorder does not keep, and starts learning once you
confirm (a new appliance can also be tracked by its state at once). Each run is then
measured on the whole-house curve (what the house draws above its usual level around the run,
so a slow start or a cycle of very different phases is measured as it is), its phases named
with their power, and its energy checked against the counter once it has counted at least 1 kWh.
The card shows the energy of a use, the phases, the programmes seen and how well the curve
finds the appliance; *Finish* adds the learned signature (one per programme when the programme
is recorded) and keeps the state as a source. Without a counter or a programme, the state
alone is enough.

**No button to press** ([#142](https://github.com/sylvaing/ha-energy-mapper/issues/142), add-on
0.39.0, integration 0.31.0): an appliance tracked by an operation state learns its signature by
itself, from the day it is created (and after the update for those you already have), with the
days already stored (and, for a state that appears late in Home Assistant's start, within
seconds of the start: integration 0.33.0+). Its card shows the learning as above; nothing changes in its energy
meanwhile. A cycle that ends after midnight is one use. *Finish* is offered once the curve
found the appliance at least twice with what it learned; an appliance the curve cannot tell
apart (a heat-pump dryer's slow, low power) simply stays measured by its state. *Stop learning*
is remembered. If the recorder does not keep the state, the card says so: nothing can be
learned from it. A relay (`switch`…) does not learn: its power steps are its own already.

**Appliances tracked by an operation state** (a `sensor` such as `run` / `stop`): since add-on
0.14.0 each run is measured over the whole run instead of from a power step at the start and
the end, so an appliance that starts slowly (a heat-pump dryer) or whose power changes during
the cycle (a dishwasher) gets its energy. Relays (`switch`, `input_boolean`…) are measured from
their steps as before. A power sensor that stays flat while its device's energy counter
increases is no longer subtracted: a *Power sensor stuck* finding suggests learning the
appliance from its state.

**Counted once** ([#130](https://github.com/sylvaing/ha-energy-mapper/issues/130), add-on
0.41.0): what the curve finds during such an appliance's run was counted in the appliance and
again as uses of its own (a dishwasher's heatings became a signature to name in the review).
Now a use found inside the run that matches what the appliance is known to draw (the signatures
linked to it, or what its state taught so far: the heatings of its cycle, its level) is its
own and no longer listed apart; any other use is another appliance's and is taken out of the
run. Before anything is known about the appliance (its first runs), only the uses that look
like the run itself are its own (add-on 0.45.0,
[#166](https://github.com/sylvaing/ha-energy-mapper/issues/166)): those of a power that makes
up at least a quarter of what the run drew (its heatings), and those under the level it holds;
a kettle or an appliance on a plug used meanwhile stays a use. Two
such appliances running together no longer hold each other's power. Limit: a kettle of the
same power as the appliance's heating, used during its run, is counted in it.

**Labelled examples** ([#17](https://github.com/sylvaing/ha-energy-mapper/issues/17), from the
*Live* tab): when you say which appliance a step was ("this is the toaster"), the use
(start, stop, power) is kept as a **labelled example** of that appliance, at most 20 per
appliance, in its settings in Home Assistant (so in every backup). Naming a step that matches an
unnamed signature is the review's *Validate*; a new appliance whose start and stop are known is
recognised from its first night (its signature is created at once), one labelled before its stop
when the stop comes or at night. Each night the add-on finds the examples again in the analysed
day, links the appliance to the signature they were found as when it has none yet, and the card
shows how many of your labelled uses the curve finds. An example below the step threshold is not
tracked: the card says whether the measured noise of the curve lets it show ("the whole-house
curve shows it, but appliances this small are not tracked yet") or not ("too low for the
whole-house curve").

**Self-test** ([#15](https://github.com/sylvaing/ha-energy-mapper/issues/15)): how well does
the curve find an appliance it cannot see? Each night, after the analysis, the add-on takes one
of your sub-meters (a device measured by its own power sensor), analyses the day once more
**with that device hidden** in the curve, as if it had no sensor, and checks against its sensor
whether its uses were found. The devices take turns, one per night by default (the setting
*Self-test: measured devices per night*; 0 switches it off); the real report, the signatures
and the statistics never change. The *Appliances* tab shows a *Self-test* card to every user:
for each device, "found again 83 % of the time" over the last 60 days, the number of tests,
the uses found, the precision (share of right detections), the energy found, and the trend
(improving, stable, getting worse). When other appliances of the house draw the same power,
the line adds "18 other uses of the same power (other appliances)" (add-on 0.59.0,
integration 0.41.0, [#207](https://github.com/sylvaing/ha-energy-mapper/issues/207)): those
uses are there even with the device subtracted, so they are not counted as wrong detections
of it, but without its sensor the curve could not tell them from it. A device with fewer than 5 uses tested shows "not enough
data yet", and one below the step threshold "too low for the whole-house curve" or, when the
measured noise of the curve lets it show, "seen on the whole-house curve, too small to be
tracked yet".

| Sensor | Value |
|---|---|
| *Appliance* Energy yesterday | kWh of the last analysed day (attribute `day`) |
| *Appliance* Uses yesterday | Number of uses that day (on-periods of a switched load) |
| *Appliance* Last seen | When it last used energy |
| *Appliance* Typical power | The learned power (diagnostic) |
| Energy Mapper Unexplained energy yesterday | What no appliance explains, kWh |
| Energy Mapper Base load | The always-on power of the last analysed day |
| Energy Mapper Last analysis | When the add-on last analysed a day |

**Energy dashboard:** the analysis runs at night, so an energy sensor would put the whole day
into the hour of the analysis. Instead, the hourly energy of each appliance is written into
Home Assistant's long-term statistics with the right hours (like the delayed data of utility
integrations), as `energy_mapper:load_switch_water_heater_energy` for example. In **Settings →
Dashboards → Energy → Individual devices → Add device**, pick the statistic named after the
appliance. A day's hours appear the morning after, once the night's analysis is done. When an appliance appears, all the stored days (up to `report_retention_days`) are
imported at once; a day analysed again replaces its hours without double counting.

Do not add an appliance that is already tracked in the Energy dashboard by another sensor
(for example a powercalc estimate of the same switch): it would be counted twice. Use
**Replace … in the Energy dashboard** instead ([#13](https://github.com/sylvaing/ha-energy-mapper/issues/13)):
on the appliance's card of the panel's *Appliances* tab (administrators), the line *Energy
dashboard* names the individual device that is probably this appliance (an estimate driven
by its switch or attached to the switch's own device), and the button says what it does:
*Replace Boiler in the Energy dashboard*. After you confirm, that device is replaced by the
appliance's statistic, at the same place, in one change: never both. Only an **estimate** is
ever replaced (an energy sensor with a `source_entity`, such as powercalc's, or a Riemann sum
or utility meter of one); a real measurement (a smart plug, a CT clamp, a template) never is,
the integration refuses it too: the analysis subtracts that measurement, and losing it in the
dashboard would bring the device back as a signature (integration 0.30.0+). The Energy dashboard then shows Energy Mapper's figures for the past
days the statistic covers too. *Undo* puts the former device back. If you delete the
appliance later, a Repairs issue offers to put the former device back.

**A template that estimates an appliance**
([#164](https://github.com/sylvaing/ha-energy-mapper/issues/164), integration 0.36.0+). A
template sensor (or a Riemann sum / utility meter of one) may compute a fixed power while a
switch is on, an estimate, or add up real meters, a measurement: Home Assistant cannot tell,
so Energy Mapper counts it as a measurement. When the Energy dashboard has such devices, the
*Appliances* tab (administrators) lists them under **Computed devices of the Energy
dashboard**, each *Counted as a measurement* with **Mark as an estimate**. Mark the ones that
only estimate an appliance: nothing changes in the Energy dashboard, but an appliance may now
replace them, and the analysis no longer subtracts them as sub-meters, so their load is found
like any other ([#175](https://github.com/sylvaing/ha-energy-mapper/issues/175), add-on
0.48.0+ with integration 0.37.0+, from the next analysis). A marked template is never *suggested* (nothing ties it to a switch), so the
card of an appliance nothing in the dashboard is probably offers **Replace a device of the
Energy dashboard** next to *Add*: pick the device among the estimates of the dashboard (a
device not suggested for this appliance comes with a reminder to check it really is this
appliance), confirm, and it is replaced as above; *Undo* puts it back. **Count as a
measurement** removes the mark. Only a template (or a sum of one) can be marked, never a
sensor of a device integration (a smart plug, a CT clamp): the integration refuses it.

When nothing in the Energy dashboard tracks the appliance yet (typically an appliance found
from its signature alone, such as a fridge), the card offers **Add to the Energy dashboard**
([#108](https://github.com/sylvaing/ha-energy-mapper/issues/108)): after you confirm, the
appliance's statistic is added as a new individual device, optionally inside a sub-meter
whose circuit feeds it; nothing else changes. Add it only if no plug or sub-meter of the
dashboard already measures this appliance on its own (it would be counted twice; when one is
probably it, the card proposes *Replace* instead). Neither is offered for an appliance a
sensor of its own measures (merged with a plug): there is nothing to estimate. *Remove*
takes that entry out again, and deleting the appliance raises a Repairs issue that offers
to.

**An appliance a plug now measures**
([#141](https://github.com/sylvaing/ha-energy-mapper/issues/141), add-on 0.40.0+ and
integration 0.32.0+). When a smart plug is missing for a while (unavailable for a week, or
bought after the appliance was recognised), its appliance is in the whole-house curve and
Energy Mapper finds it; you may have named it. Once the plug measures again there is
nothing left to estimate, and the appliance is a duplicate of the plug. The add-on sees it
by itself after a few days (the signature was found on the days without the plug, is gone
since the plug measures, and has the plug's power and daily energy) and the card says *Now
measured by Freezer plug (since 5 March)*, with two actions instead of *Add* and *Replace*:

- **Merge with Freezer plug**: one appliance of the two. The plug measures it; the
  signature only fills the days the plug is missing. The name and the energy history are
  kept;
- **Delete this duplicate**: the plug is enough. The signature is ignored and the appliance
  removed with its history; the days the plug is missing are then not estimated.

**Settings → Repairs** also tells you, one notice per such appliance, with a link to the
*Appliances* tab (integration 0.35.0+,
[#162](https://github.com/sylvaing/ha-energy-mapper/issues/162)); the notice goes away once
you merged or deleted it, or when the add-on no longer sees the plug as measuring it. The
plug's power while it runs is kept in the day summaries (add-on 0.44.0+), so the detection
also works on days whose full report is no longer kept.

When the appliance has **other sources** and only one of its signatures is measured
(integration 0.40.0+, [#195](https://github.com/sylvaing/ha-energy-mapper/issues/195)),
that signature was merged into it by mistake: say a 1.3 kW signature of the microwave that
was mostly the induction hob, found before the hob had its clamp. Merging the microwave with
the clamp or deleting it would be wrong, so the card says *Its signature … is measured by Hob
clamp* and offers **Send … back to review** instead: the microwave keeps its name, its other
signature and its history, and stays in the Energy dashboard; you can then ignore the
signature in *To review*. The Repairs notice names that signature and does the same when
you submit it.

Such a signature is not proposed in *To review* either while the plug measures; if the plug
stops reporting it is proposed again, with a note saying since when.

Each card says how the appliance is tracked ("Recognised in the curve · estimated", "Switch ·
measured", "Running state · measured over each run", "Measured by its sensor", "Being taught
by a plug"), and the **?** next to *Settings* lists the card's actions with one line each on
what it does and when to use it: in particular, *Back to review* (it is not this appliance:
the signature is proposed again, its history kept) is not *Delete* in the settings ("not
interested": the signature is ignored, its history cleared). Live power and
on/off states come with real-time detection
([#17](https://github.com/sylvaing/ha-energy-mapper/issues/17)).

## Privacy

- **Everything stays local.** No cloud service, no account, no telemetry: the add-on only
  talks to Home Assistant through the Supervisor, and the integration only to the add-on.
- The add-on only **reads** Home Assistant (states, entity registry, Energy dashboard settings
  and recorder history); it never calls a service. The integration writes only its own
  devices, sensors and statistics.
- The live view (the *Live* tab, #17) follows the state changes of the meters and
  switched loads the analysis already reads, **only while the tab is open**, keeps 15 minutes
  in memory and stores nothing; it stops 2 minutes after the tab is closed. The add-on option
  `live_view: false` turns it off entirely. The uses you label there are kept with the
  appliance in Home Assistant (20 at most per appliance).
- Its data (daily reports, day summaries, the signature registry, the settings) lives in the
  add-on's `/data` folder, is **included in Home Assistant backups**, and stays bounded (a few
  MB) whatever the age of the installation.
- The panel and its websocket commands need a logged-in Home Assistant user; analysing a day
  and reviewing signatures require an administrator.

## Limits

- An **estimation**, not a measurement: errors of a few percent to tens of percent on a
  signature are normal, more during heavy simultaneous use (cooking).
- The **step threshold** sets the smallest visible appliance (300 W by default). With solar
  panels, the *smallest appliance at night* lowers it only while they produce nothing. The
  experimental *threshold adapted to the noise of the curve* (add-on 0.17.0, off by default)
  also keeps the smaller uses that stand out of the measured noise, down to 40 W in a quiet
  night, and lists them apart in the daily report: they are not named nor tracked, except the
  regular ones. The experimental *cold appliances* option (add-on 0.18.0, off by default)
  makes a signature of each fridge or freezer it finds among them; in the busy hours it
  cannot follow their cycles and estimates their energy from the rhythm of the quiet hours.
  Two cold appliances with the same power steps are not told apart, and the live view does
  not show them. With the adapted threshold (add-on 0.19.0), a small appliance on for hours
  (a television at about 100 W) is found as one use when the level of the curve shows it from
  start to end, and becomes a signature once it came back on several days; in a busy
  evening, when another small load stops while it is on, it is cut short or missed. While
  an appliance followed by its state (a dishwasher, a dryer) draws, the level cannot be
  read: since add-on 0.63.0 the use is still found around such a cycle (whole when the cycle
  is in its middle, from the end of the cycle when it started during it), not when it lies
  wholly inside it.
- **Ovens**: an oven holds its temperature with short full-power pulses at irregular
  intervals, which the analysis reads as a dozen small signatures. With the experimental
  *pulse trains* option (add-on 0.33.0, off by default) a bake is one use of one signature;
  a pause of more than 2 minutes cuts it in two, a bake of fewer than 6 pulses is not found,
  the fan and the lamp are not counted, and the live view does not show it.
- **Variable loads**: with the experimental *blocks of variable power* option (add-on 0.25.0,
  off by default), a block that only shows as unexplained energy (a heat pump's ramp, its
  modulation, its end in stages) becomes one use, a stop of up to 5 minutes (a defrost)
  included since add-on 0.38.0, and a block running at midnight counted once, on the day it
  started, since add-on 0.46.0; a low stage close to the house's own load ends the block (only an entity telling when the
  appliance runs follows it: declare it *variable*, see *Appliances in Home Assistant*), two
  variable appliances running at once are one block, an unpaired steady load of a quarter of an hour or more becomes a block too, and
  the live view does not show them.
- The **meter rate** sets the shortest visible use: an appliance must last at least two meter
  readings. When the meter stays silent for a while (no reading for more than three of its
  usual intervals), an appliance that switches meanwhile is seen at the first reading after
  the silence (add-on 0.35.0; before, its stop was lost and the use never counted), if the
  silence lasts 5 minutes at most.
- With **solar panels**, the grid and the solar sensors do not report together: since add-on
  0.16.0 the readings taken while the solar value is about to move are set aside, so a
  passing cloud is no longer taken for an appliance. This needs a solar power sensor that
  reports a change within a minute (else *Things to check* says so), and the *Live* tab then
  shows a daytime step up to a minute later.
- The analysis needs the **full day of history** of the grid power sensor in the recorder: do
  not exclude it, and keep at least a couple of days (`purge_keep_days`). A day whose history
  starts after midnight is not analysed.
- A use that starts or ends while another appliance of a similar power switches can be
  paired wrongly; uses longer than 6 hours are not paired.
- Signature ids are names, not appliances: one appliance can produce several signatures (each
  phase of a programme) and two appliances of the same power can share one.
- Three-phase installations are analysed on the sum of the phases (per-phase analysis:
  [#18](https://github.com/sylvaing/ha-energy-mapper/issues/18)).
- The texts of *Things to check* are in English with an add-on older than 0.11.0.
- Entity suggestions compare the **state** of the entities and two attributes only
  (`hvac_action` of thermostats, `action` of humidifiers). A suggestion found by its long
  periods (containment) or by an attribute names an appliance or leads to a merge; it is not
  used as a switch that measures the appliance. Since add-on 0.15.0 a containment suggestion
  needs an entity specific to the load: not on half of the day or more, and not on at the same
  hours every day (heating comfort schedules, pool filtration…), since most loads follow the
  clock too. The other side of it: a load that only runs inside a fixed daily schedule is not
  suggested from it either (an entity that switches with the load still is).

## Roadmap

See the [milestones](https://github.com/sylvaing/ha-energy-mapper/milestones):

- [**v0 – Nightly report**](https://github.com/sylvaing/ha-energy-mapper/milestone/1): done.
  Read-only nightly analysis, sidebar panel.
- [**v1 – Validate & track**](https://github.com/sylvaing/ha-energy-mapper/milestone/2): review
  signatures in the panel (name one, or link it to an existing switch or power sensor), with
  the entity each one probably is, one entry per appliance and per-appliance entities and
  hourly energy statistics, "take
  over tracking" in the Energy dashboard, learning from measured devices, a nightly self-test with a success rate (done), variable loads, and
  a benchmark on public NILM datasets ([#28](https://github.com/sylvaing/ha-energy-mapper/issues/28)).
- [**v2 – Live**](https://github.com/sylvaing/ha-energy-mapper/milestone/3): a *Live* tab to
  see steps as they happen and label appliances by hand
  ([#17](https://github.com/sylvaing/ha-energy-mapper/issues/17), done; live entities for
  automations come next), per-phase analysis, recognition of multi-phase appliance cycles.
- [**v3 – Publish**](https://github.com/sylvaing/ha-energy-mapper/milestone/4): release
  process, default HACS and add-on store listing, standalone Docker image for Container/Core.

## Contributing

Issues and pull requests are welcome. Please open an issue first for anything large. The
repository contains **no real consumption data**: tests and the panel's development harness
use synthetic households only; real recorder extracts stay outside the repository (see
`tools/replay_csv.py`). `tools/benchmark.py` measures the engine on such an extract, with the
sub-meters as ground truth: run it before and after a change of the engine. It scores each
measured device through the signature registry and, without it, by the uses of similar power
that cover its runs. `--cycle-truth ENTITY=STATE` scores the multi-phase cycles against a
connected appliance's operation state, the appliance left in the curve; `--learn-state
ENTITY=STATE` replays what an appliance tracked by its state learns from it; `--rehearse
ENTITY` replays a plug that teaches on every day, as in the add-on, and with
`--service-reports DIR` compares each day's rehearsal with the add-on's reports.

Layout: `energy_mapper/` is the add-on (with the engine library `app/nilm_core/`, standard
library only), `custom_components/energy_mapper/` the integration, `frontend/` the panel
(TypeScript, Lit, ECharts), `tests/` the engine and add-on tests, `tests_integration/` the
integration tests.

```sh
# engine and add-on: standard library only (Python 3.12+)
python3 -m unittest discover -s tests
ruff check . && ruff format --check .

# integration: Home Assistant test environment (Python 3.14)
pip install -r requirements_test.txt && python -m pytest

# panel (Node 24)
cd frontend && npm ci
npm run typecheck && npm test && npm run build   # or: npm run dev (rebuild on change)
python3 dev/make_sample.py                         # regenerate the synthetic sample data
cd .. && python3 -m http.server 8765               # then open http://localhost:8765/frontend/dev/index.html
```

The panel bundle `custom_components/energy_mapper/frontend/energy-mapper-panel.js` is
committed; CI checks that it matches the sources. The dev page mounts the panel with a fake
`hass` (theme, language, number and time formats, add-on states) answering from
`frontend/dev/sample/`; Home Assistant's own elements are not available there, so the panel
shows its fallbacks (a native date field instead of HA's date picker).

The add-on service also runs outside Home Assistant, against any instance, for development:

```sh
cd energy_mapper/app
HA_URL=http://homeassistant.local:8123 HA_TOKEN=<long-lived token> \
  DATA_DIR=/tmp/energy_mapper PORT=8099 python3 main.py
```

Workflow: one branch and one pull request per issue (`Closes #N` in the description). CI runs
ruff, the engine tests (Python 3.12 and 3.13), the integration tests, hassfest and HACS
validation, the add-on linter and test builds (amd64, aarch64), and the panel type check, tests
and build; it must be green before merging. Code, comments and commits are in English.

## Licence and credits

[MIT](LICENSE).

- The step pairing by closest size and the idea of cycling sessions were informed by
  [Home NILM](https://github.com/amstrad83/ha-home-nilm) (MIT).
- [NILMTK](https://github.com/nilmtk/nilmtk) is the reference toolkit for evaluating NILM
  algorithms on public datasets; Energy Mapper's benchmark will use its metrics
  ([#28](https://github.com/sylvaing/ha-energy-mapper/issues/28)).
- The panel uses [Lit](https://lit.dev) and [Apache ECharts](https://echarts.apache.org), the
  libraries of the Home Assistant frontend.

---

## Français

**Retrouvez les appareils de la maison dans la courbe du compteur général, sans prise
connectée sur chacun d'eux.** Energy Mapper est un add-on et une intégration Home Assistant
de désagrégation de la consommation (NILM, *non-intrusive load monitoring*) : chaque nuit, il
analyse la veille, répartit la consommation de la maison entre consommation de fond,
appareils mesurés, appareils pilotés par un interrupteur et « signatures » récurrentes, et
explique les pics. Tout reste en local.

> **État : expérimental.** Le rapport de nuit est complet ; les appareils ont leurs appareils
> Home Assistant, capteurs et énergie heure par heure pour le tableau Énergie, et peuvent être
> renommés, reliés autrement, fusionnés, supprimés ou ajoutés à la main ; les signatures à
> examiner sont listées dans le panneau, avec l'entité qu'elles sont probablement (voir la
> [feuille de route](#feuille-de-route)). Les retours d'autres installations que celle du
> développeur sont très bienvenus.

<img alt="Le panneau Energy Mapper en français (données synthétiques)" src="https://raw.githubusercontent.com/sylvaing/ha-energy-mapper/main/docs/images/panel-fr.png">

*Le panneau sur un foyer imaginaire (données synthétiques du banc de développement).*

Détails techniques (en anglais) : [document de conception](docs/design.md) et
[documentation de l'add-on](energy_mapper/DOCS.md) (aussi dans l'onglet *Documentation* de
l'add-on).

### Ce qu'il fait, et ce qu'il ne fait pas

**Il :**

- lit, une fois par nuit, l'historique de la veille du compteur réseau (et de la production
  solaire, de la batterie, des sous-compteurs et des interrupteurs) dans l'enregistreur
  (*recorder*) de Home Assistant ;
- se configure à partir du **tableau Énergie** : réseau, solaire, batterie et appareils
  individuels y sont trouvés, avec le capteur de puissance (W) qui va avec chaque capteur
  d'énergie (kWh) ;
- reconstitue la consommation de la maison (réseau + solaire + batterie), retire ce qui est
  déjà mesuré (sous-compteurs) et cherche dans le reste des **marches** : des variations
  brusques d'au moins 300 W (par défaut) quand un appareil s'allume ou s'éteint ;
- mesure la puissance réelle des appareils **pilotés par un interrupteur** (chauffe-eau sur
  relais, radiateur sur fil pilote), y compris ceux qui chauffent quand l'interrupteur est
  sur *off* ;
- regroupe les marches restantes en **utilisations** (une marche d'un appareil), et les
  utilisations en **signatures** (par exemple « environ 2 kW pendant 3 minutes, matin et
  soir »), apprises au fil des jours avec un oubli progressif ;
- affiche un rapport quotidien dans un panneau de la barre latérale : bilan énergétique,
  frise des marches de chaque appareil (ou courbe empilée minute par minute), pics de la journée avec ce qui tournait, appareils
  pilotés et registre des signatures, plus ce qui mérite d'être vérifié dans votre
  configuration Énergie.

**Il ne :**

- **mesure** rien : chaque chiffre d'une signature ou d'un appareil piloté est une
  **estimation** à partir d'un seul compteur ; seuls les sous-compteurs sont mesurés. Ne
  l'utilisez pas pour facturer ;
- nomme pas les appareils : une signature s'appelle `short-2000w`, pas « bouilloire ».
  Nommer les signatures (qui deviennent alors des appareils comme les appareils pilotés),
  c'est la prochaine étape de la v1 ;
- modifie pas de lui-même votre configuration ni le tableau Énergie : l'add-on n'appelle
  jamais de service, et l'intégration n'ajoute que ses propres appareils, capteurs et
  statistiques ; les seuls changements qu'elle fait au tableau Énergie, *Remplacer … dans le
  tableau de bord Énergie* et *Ajouter au tableau de bord Énergie* (plus bas), attendent votre confirmation et
  peuvent être annulés ;
- fonctionne pas en temps réel pour ses chiffres : l'analyse tourne la nuit sur la veille.
  L'onglet *En direct* montre les marches au moment où elles arrivent, pour étiqueter les
  appareils, mais les entités de puissance et de marche des appareils ne sont pas encore en
  direct (prévu en v2).

**Ce qu'il reconnaît bien aujourd'hui :** les appareils qui consomment une puissance stable
de quelques centaines de watts ou plus et s'allument franchement : bouilloire, four,
grille-pain, chauffe-eau, radiateurs électriques, les phases de chauffe du lave-vaisselle ou
du lave-linge ; et les appareils **cycliques** qui s'allument et s'éteignent toutes les minutes
environ à la même puissance (plaque à induction à puissance moyenne, thermostat du four),
regroupés en une seule session avec leur rapport cyclique. Un radiateur qui régule sur son
propre thermostat (quelques dizaines de secondes de chauffe toutes les quelques minutes,
jusqu'à toutes les 15 minutes) forme aussi une seule utilisation cyclique, à partir de sa
quatrième rafale régulière.

**Ce qu'il reconnaît mal aujourd'hui :**

- les appareils sous le seuil de marche (300 W par défaut ; avec des panneaux solaires, le
  *plus petit appareil la nuit* l'abaisse quand ils ne produisent rien) : éclairage,
  électronique, réfrigérateurs (ils finissent dans la consommation de fond ou dans « non
  expliqué » ; l'option expérimentale *appareils de froid* retrouve les réfrigérateurs et
  les congélateurs, voir les réglages) ;
- les appareils dont la puissance varie en continu : borne de recharge qui module, pompe à
  chaleur et climatisation *inverter*, plaque à induction à pleine puissance. L'option
  expérimentale *blocs de puissance variable* (add-on 0.25.0) fait un seul usage de chaque
  bloc qui monte en rampe, module puis redescend, mesuré par son énergie, mais les marches de
  sa modulation peuvent encore être appariées en usages courts à côté, jusqu'à ce que vous
  nommiez sa signature. Une borne ou une pompe à chaleur mesurée se déclare de préférence en
  sous-compteur ; celle dont une entité dit quand elle fonctionne (un état de charge, un
  capteur de compresseur) peut être déclarée *variable* (add-on 0.26.0, voir *Les appareils
  dans Home Assistant*) ;
- les appareils à plusieurs phases (lave-vaisselle, lave-linge, sèche-linge) : leurs phases
  de chauffe et de faible puissance sont regroupées en **cycles**, et chaque programme
  récurrent est proposé comme une seule signature *cycle à plusieurs phases* (« Cycle avec
  chauffe de 2 kW, ~1 h 30 », avec ses phases) ; une fois nommée, ses cycles comptent pour une
  seule utilisation, phases de faible puissance comprises. Depuis l'add-on 0.27.0, un
  programme dont la courbe ne montre pas les phases basses (la pompe de quelques dizaines de
  watts d'un lave-vaisselle entre deux chauffes) est appris par ses chauffes et le délai entre
  elles, et reconnu même quand un autre appareil tourne entre ses chauffes : sur l'installation
  de référence, le programme éco du lave-vaisselle est proposé à partir de la courbe seule et,
  une fois nommé, 6 de ses 10 cycles sont trouvés (comparés à son état Home Connect), avec leur
  énergie à quelques pour cent près. Depuis l'add-on 0.32.0, un cycle qui passe minuit (un
  départ différé en heures creuses, la seconde chauffe après minuit) est trouvé en entier :
  le jour où il commence le rapporte, chaque jour compte l'énergie de ses propres heures, et
  cette installation trouve 7 de ses 10 cycles. Depuis l'add-on 0.34.0, une chauffe qui
  s'arrête quelques secondes avant que l'appareil n'enclenche une autre résistance (un seul
  relevé bas entre deux niveaux) est une utilisation à part entière, alors qu'elle ne se
  terminait jamais. Depuis l'add-on 0.36.0, les courtes mises en marche de cette seconde
  résistance dans les heures qui suivent font partie du cycle, et celle de quelques minutes
  en est une chauffe (une chauffe d'appoint, plus courte qu'une phase de chauffe et d'une
  autre puissance que la première : c'était une utilisation ordinaire, comme une bouilloire).
  Depuis l'add-on 0.37.0, un autre appareil qui chauffe à une autre puissance entre les
  chauffes d'un cycle, ou par-dessus l'une d'elles (un sèche-serviettes, un four, une voiture
  en charge : la nuit ordinaire d'une maison qui lance ses appareils à la même heure creuse),
  ne coupe plus le cycle en morceaux : le programme est appris ces nuits-là aussi.
  Depuis l'add-on 0.47.0, un programme vu deux fois en entier est aussi retrouvé à l'intérieur
  des cycles qui contiennent autre chose (une utilisation sans rapport, de la même puissance,
  entre ses chauffes ; deux cycles à la suite), qui comptent alors comme des cycles de ce
  programme, et un appareil qui ne chauffe jamais qu'au milieu du cycle d'un autre n'est plus
  proposé comme un cycle à part entière.
  Depuis l'add-on 0.50.0, une chauffe isolée suivie des lumières et de la télévision de la
  soirée n'est plus un cycle candidat, un chauffe-eau non déclaré n'est plus proposé comme un
  cycle, et deux cycles lancés à la suite servent tous les deux à l'apprentissage.
  Depuis l'add-on 0.51.0, une utilisation mal appariée par les marches, à cheval sur une
  chauffe d'un cycle (elle n'est pas sur la courbe tout du long), n'est plus retranchée de
  cette chauffe ; depuis l'add-on 0.53.0, les marches ne font plus cet appariement : un
  allumage ne reçoit pas une extinction par-dessus une minute entière où la maison tire moins
  de la moitié de la puissance de la paire (le fil de la vue en direct suit la même règle
  depuis l'add-on 0.55.0, qui apparie aussi de nouveau les deux marches d'une paire que la
  courbe ne confirme pas ; depuis l'add-on 0.56.0, une paire dont les deux marches sont de
  tailles éloignées doit aussi se voir une fois retranchées de la courbe les utilisations
  plus sûres qui tournent en même temps ; depuis l'add-on 0.57.0, un allumage libéré d'une
  paire écartée ne prend plus une extinction postérieure à celle avec laquelle il a été
  écarté ; depuis l'add-on 0.64.0, une paire faite pendant qu'un appareil piloté tourne, un
  chauffe-eau sur son relais, doit aussi se voir une fois cet appareil retranché de la
  courbe ; depuis l'add-on 0.65.0, chaque paire doit se voir une fois toutes les autres
  paires retranchées elles aussi). Depuis l'add-on 0.58.0, un candidat dont la « chauffe » est une addition de
  charges plus petites qui atteint la puissance de chauffe du programme pendant une heure
  chargée (les marches ont trouvé des utilisations de 1,6 kW sous une phase de 2,2 kW)
  n'est plus compté comme un cycle de ce programme.
  Une chauffe
  mêlée à une autre charge et un sèche-linge à pompe à chaleur (sans chauffe : suivez plutôt
  son état) ne sont pas reconnus, et un appareil peut donner plusieurs signatures de ce type
  (une par programme)
  ([#26](https://github.com/sylvaing/ha-energy-mapper/issues/26)) ;
- les événements plus courts que deux mesures du compteur, et plusieurs appareils de
  puissance voisine qui basculent au même moment (certaines associations sont alors fausses).

### Prérequis

- **Home Assistant OS ou Supervised** (l'add-on a besoin du Supervisor), sur **amd64** ou
  **aarch64** (Raspberry Pi 4/5 compris : une journée s'analyse en quelques secondes au plus).
  Avec Home Assistant Container ou Core, le service tourne dans un conteneur autonome
  construit depuis `energy_mapper/Dockerfile.standalone` (pas encore d'image publiée,
  [#19](https://github.com/sylvaing/ha-energy-mapper/issues/19)) : voir
  [Running outside the Supervisor](energy_mapper/DOCS.md#running-outside-the-supervisor).
- **Home Assistant 2025.10 ou plus récent** pour l'intégration, add-on **0.14.0 ou plus
  récent** pour apprendre d'un appareil connecté, 0.11.0 pour apprendre un appareil d'une
  prise connectée et pour l'auto-test de nuit, 0.9.0 pour la grille jour par
  jour de l'examen (0.8.0 pour les suggestions d'attribut et
  les fusions, 0.7.0 pour les suggestions
  d'entité, 0.6.0 pour l'examen des signatures, 0.5.0 pour la
  gestion des appareils, 0.4.0 pour leurs statistiques ; développée et testée sur
  2026.10 et 2026.11 ; le panneau utilise le sélecteur de date de Home Assistant quand il est
  disponible, un simple champ de date sinon).
- [HACS](https://hacs.xyz) pour installer l'intégration (ou une copie manuelle).
- Un **capteur de puissance du compteur réseau** (W ou kW), enregistré par le *recorder* (ne
  l'excluez pas). Plus il est rapide, mieux c'est : toutes les 1 à 10 s c'est l'idéal (port
  P1, Shelly EM/Pro EM, TIC du Linky…) ; toutes les 60 s ça marche, mais les utilisations
  courtes sont manquées.
- Recommandé : le **tableau Énergie** configuré (réseau, et solaire, batterie et appareils
  individuels si vous en avez). Sans lui, choisissez le capteur réseau dans les réglages.

### Installation

#### 1. L'add-on

[![Ajouter le dépôt à votre Home Assistant](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fsylvaing%2Fha-energy-mapper)

1. **Paramètres → Modules complémentaires** (*Applications* dans les versions récentes)
   **→ Boutique → ⋮ → Dépôts**, ajoutez `https://github.com/sylvaing/ha-energy-mapper` (ou
   utilisez le bouton ci-dessus).
2. Installez **Energy Mapper** (l'image est construite sur votre machine, ce qui prend quelques
   minutes), puis **démarrez-le**. Rien à configurer si le tableau Énergie est en place.
3. À son premier démarrage, l'add-on analyse les jours passés encore présents dans le
   *recorder* (jusqu'à 30, du plus récent au plus ancien ; le *recorder* garde 10 jours par
   défaut). Son journal affiche chaque jour analysé.

#### 2. L'intégration

1. Dans **HACS → ⋮ → Dépôts personnalisés**, ajoutez
   `https://github.com/sylvaing/ha-energy-mapper` avec le type **Intégration**.
2. Téléchargez **Energy Mapper** depuis HACS, puis **redémarrez Home Assistant**.

Sans HACS : copiez `custom_components/energy_mapper` dans le dossier `custom_components` de
votre configuration, puis redémarrez.

#### 3. Les relier

Une fois l'add-on démarré, Home Assistant le **découvre** : **Paramètres → Appareils et
services** affiche *Energy Mapper* dans *Découverts* ; choisissez **Ajouter** et confirmez.
Le panneau **Energy Mapper** apparaît alors dans la barre latérale.

S'il n'est pas découvert, ajoutez l'intégration à la main (**Ajouter une intégration →
Energy Mapper**). Quand l'add-on est installé sur ce Home Assistant, son adresse est proposée :
gardez-la. C'est `http://<nom d'hôte>:8099`, où le nom d'hôte figure sur la page *Infos* de
l'add-on (par exemple `xxxxxxxx-energy-mapper` ; `local-energy-mapper` pour une copie locale de
l'add-on). Le port n'est accessible que depuis Home Assistant, pas depuis votre réseau. Pour un
conteneur autonome, saisissez `http://energy-mapper:8099` sur un réseau partagé avec Home
Assistant, ou `http://localhost:8099` quand Home Assistant utilise le réseau de l'hôte (voir
[Running outside the Supervisor](energy_mapper/DOCS.md#running-outside-the-supervisor) : le
port ne doit pas être accessible depuis d'autres machines).

### Configuration

#### Automatique, depuis le tableau Énergie

Avec le tableau Énergie en place, il n'y a rien à configurer. L'add-on le relit avant chaque
analyse :

| Dans le tableau Énergie | Utilisé comme |
|---|---|
| Consommation du réseau (et retour) | Le capteur de puissance réseau ; plusieurs compteurs (un par phase) sont additionnés ; des capteurs séparés d'achat et de revente sont combinés. Un compteur qui n'a jamais compté est ignoré. |
| Production solaire | Le capteur de puissance solaire ; plusieurs onduleurs sont additionnés. |
| Batterie domestique | Le capteur de puissance de la batterie (vérifiez son signe : positif doit vouloir dire décharge). |
| Appareil individuel avec son propre capteur de puissance | Un **sous-compteur** : sa puissance est retirée avant l'analyse. Un appareil « inclus dans » un autre n'est jamais retiré deux fois. |
| Appareil individuel estimé à partir d'un `switch` ou d'un `input_boolean` (par exemple un capteur [powercalc](https://github.com/bramstroker/homeassistant-powercalc) avec une `source_entity`) | Un **appareil piloté** : sa puissance réelle est mesurée sur la courbe de la maison à chaque changement de l'interrupteur. powercalc est facultatif, utilisé seulement comme indice. |
| Appareil sans capteur de puissance, ou indisponible | Non utilisé, et signalé dans *À vérifier*. Un jour passé analysé à nouveau soustrait quand même un appareil indisponible maintenant, sur les heures où il a des relevés ce jour-là ([#104](https://github.com/sylvaing/ha-energy-mapper/issues/104)). |

#### Les options de l'intégration

**Paramètres → Appareils et services → Energy Mapper → Configurer.** Le formulaire est
pré-rempli avec ce que l'add-on utilise (le tableau Énergie d'abord, puis les options de
l'add-on, puis les valeurs par défaut). Ne changez que ce qui est faux : un champ laissé tel
quel continue de suivre le tableau Énergie, et seules les valeurs différentes sont
enregistrées. Les réglages sont gardés dans Home Assistant (et dans ses sauvegardes), envoyés
à l'add-on à l'enregistrement et à chaque démarrage de Home Assistant, et passent avant les
options de l'add-on. Le haut du formulaire liste les sous-compteurs et appareils pilotés qui
viennent du tableau Énergie, et vos changements (exclus, ajoutés ou modifiés).

| Section | Réglage | Par défaut | Remarques |
|---|---|---|---|
| Capteurs | Puissance réseau, *positif en revente* | Tableau Énergie | Le compteur général, positif à l'achat ; cochez la case si le vôtre est inversé. |
| | Puissance de revente | Tableau Énergie | Seulement pour les compteurs qui donnent achat et revente en deux capteurs positifs. |
| | Puissance solaire | Tableau Énergie | |
| | Puissance batterie, *positif en charge* | Tableau Énergie | Positif en décharge. |
| | Sous-compteurs à retirer | Automatique | *Automatique* : ceux du tableau Énergie ; retirez-en un de la liste pour l'ignorer (les nouveaux du tableau Énergie arrivent quand même). *Seulement les capteurs de la liste* : votre propre liste (ajouter un capteur que le tableau Énergie ne liste pas fait de la liste la vôtre). *Aucun* : ne rien retirer. |
| | Sous-compteurs | Tableau Énergie | Capteurs de puissance d'appareils mesurés, retirés avant l'analyse. |
| Appareils pilotés | Entité, nom, états de marche | Tableau Énergie | Ceux du tableau Énergie, plus les vôtres : une ligne ici en ajoute un ou modifie celui de même entité ; retirer de la liste un appareil du tableau Énergie l'exclut. *États de marche* : les états dans lesquels l'appareil fonctionne (`on` par défaut). Le **sens est détecté automatiquement** : un radiateur sur fil pilote dont le relais coupe la chauffe quand il est sur `on` est reconnu et affiché *Inversé*, dès qu'au moins deux de ses changements d'état dans la journée, et la moitié d'entre eux, s'accompagnent d'une marche de la maison (add-on 0.62.0+ ; un interrupteur qui ne change pas d'état dans la journée est laissé tel quel). Les appareils (plus bas) sont le moyen le plus simple d'en ajouter un. |
| | Interrupteurs exclus | vide | Interrupteurs jamais mesurés ni proposés comme appareils. Retirer de la liste ci-dessus un appareil piloté du tableau Énergie, ou supprimer un appareil piloté, ajoute son interrupteur ici ; retirez-le pour le mesurer à nouveau. Une estimation du tableau Énergie pilotée par un interrupteur exclu est retirée comme toute autre estimation. |
| Seuils | Plus petit appareil (seuil de marche) | 300 W | Plus bas détecte plus d'appareils, et plus de bruit. |
| | Plus petit appareil la nuit | vide | Seulement avec un capteur de production solaire. Des marches plus petites, jusqu'à cette valeur (de 50 W au seuil de marche, 150 W pour commencer), sont aussi retenues quand les panneaux solaires ne produisent rien : moins de 20 W la minute avant et après la marche. On voit ainsi les petits appareils du soir (télé, éclairage) sans les fausses marches de midi, dues aux compteurs solaire et réseau qui dérivent un peu l'un de l'autre. Sans capteur solaire, aucun effet : baissez plutôt le seuil de marche. |
| | Seuil adapté au bruit de la courbe | désactivé | Expérimental. Les variations de puissance plus petites que les seuils ci-dessus sont aussi retenues quand elles se détachent du bruit mesuré de la courbe (au moins 40 W et 4 fois le bruit des 30 dernières minutes) : un réfrigérateur la nuit, par exemple. Ces petits usages sont listés à part dans le rapport quotidien ; ils ne sont ni proposés à la revue ni suivis pour l'instant, et tout le reste est analysé comme sans l'option. |
| | Appareils de froid (réfrigérateur, congélateur) | désactivé | Expérimental, demande le seuil adapté au bruit. Les petits usages qui reviennent régulièrement (un compresseur qui tourne quelques minutes, s'arrête, repart) sont appris pendant les heures calmes et suivis toute la journée : chaque appareil de ce genre devient une signature à part (« tourne en cycles toute la journée, environ 80 W, toutes les 43 min »), proposée à la revue et nommée comme les autres. Là où il ne peut pas être suivi (heures chargées), son énergie est estimée d'après le rythme appris la nuit, et présentée comme une estimation. |
| | Blocs de puissance variable (pompe à chaleur) | désactivé | Expérimental. Ce que l'analyse laisse inexpliqué et qui monte d'au moins le plus petit appareil en quelques minutes (une marche ou une rampe), puis reste élevé un quart d'heure ou plus, devient un usage, quoi que fasse sa puissance entre-temps : une pompe à chaleur *inverter*, une climatisation, une recharge de voiture qui module. Chaque bloc est mesuré par son énergie au-dessus du niveau d'avant ; les blocs de puissance voisine forment une signature (« jusqu'à 1,3 kW, variable, ~1 h 30, la nuit »), proposée à la revue. Le reste de l'analyse ne change pas. |
| | Trains d'impulsions (four) | désactivé | Expérimental (add-on 0.33.0, intégration 0.29.0). Un four qui tient sa température enclenche sa pleine puissance quelques dizaines de secondes, à intervalles irréguliers : sans l'option, chaque impulsion est un usage et une cuisson devient une douzaine de signatures. Avec elle, au moins 6 impulsions courtes de même puissance, espacées de 2 minutes au plus, forment un seul usage (« fonctionne par cycles, environ 3,3 kW »), avec la montée en température qui les précède, et toutes les cuissons font une signature à nommer. Les impulsions sont retirées de la courbe avant le reste de l'analyse : ce qui tourne pendant une cuisson est trouvé dessous. Les salves régulières d'un radiateur et les appareils que l'analyse trouve déjà ne changent pas. |
| | Seuil fixe des pics | vide | Vide : un pic est *notable* au-dessus de 80 % de la puissance la plus haute des derniers jours. Une valeur (par exemple la puissance souscrite) la remplace. |
| Analyse et stockage | Heure de l'analyse de nuit | 04:30 | S'applique après la prochaine analyse. |
| | Jours passés analysés au démarrage | 30 | Limité par ce que le *recorder* contient encore. |
| | Demi-vie des signatures | 30 jours | Âge auquel une utilisation passée compte pour moitié dans le registre des signatures. Plus court oublie plus vite un appareil remplacé ; plus long garde plus longtemps les appareils rares. |
| | Conservation des rapports complets | 90 jours | Les rapports complets gardent la courbe minute par minute ; les jours plus anciens gardent un résumé (totaux, pics, utilisations). |
| | Fenêtre de référence des pics | 30 jours | Les pics notables sont relatifs à la puissance la plus haute de ces jours, pour suivre les saisons. |
| | Auto-test : appareils mesurés par nuit | 1 | Après l'analyse de la nuit, ce nombre de sous-compteurs est caché dans une copie de l'analyse pour vérifier que la courbe les retrouve (voir *Auto-test* plus bas). 0 le désactive. |
| Examen des signatures | Signaler dans Réparations | oui | Un seul avis dans **Paramètres → Réparations** tant que des signatures attendent dans l'onglet *À examiner* du panneau. |
| | Utilisations / jours différents avant de proposer une signature | 5 / 3 | Une signature est proposée dès qu'elle a été vue ce nombre de fois sur ce nombre de jours différents. |
| | *Attendre* : proposer de nouveau après | 14 jours | Une signature mise en attente revient après ces jours, ou quand ses utilisations ont atteint… |
| | *Attendre* : ou après ce multiple d'utilisations | 2 | …le double de son nombre (6 utilisations : retour à 12). |
| | Suggestions d'entité : concordance minimale | 80 % | Une entité est suggérée pour une signature quand son état change à cette part des démarrages et arrêts de la signature (au moins 5, sur 3 jours différents). |

Les mêmes réglages existent comme **options de l'add-on** (onglet *Configuration* de
l'add-on), utiles sans l'intégration. Voir la
[documentation de l'add-on](energy_mapper/DOCS.md#configuration).

### Lire le panneau

Le panneau suit le thème de Home Assistant (clair et sombre), sa langue (anglais et
français) et ses formats de nombres et d'heures, et s'adapte aux écrans étroits (application mobile).
Quatre onglets le partagent : **Ma journée** (le jour choisi, pour tout le foyer), **Appareils**
(une carte par appareil, et toutes les signatures), pour les administrateurs **À examiner** avec le
nombre de signatures qui attendent un nom (*Ma journée* affiche un bandeau tant qu'il y en a),
et **En direct** (ce que fait la maison en ce moment, plus bas). L'onglet et le jour sont gardés
dans l'adresse : une vue peut être mise en favori.

- **Choix du jour** : le sélecteur de date de Home Assistant, avec les raccourcis *Hier*,
  *Avant-hier*, *Conso. max. (30 j)* et *Dernier pic notable*. Les administrateurs peuvent
  **analyser un jour** à nouveau (après un changement de réglages, par exemple).
- **À examiner** (administrateurs) : les signatures récurrentes vues assez souvent pour être
  un appareil (5 utilisations sur 3 jours différents par défaut), **une à la fois**. Une carte
  de progression en haut compte les signatures nommées, à examiner, en attente et ignorées et
  montre quelle part de leur énergie est déjà expliquée ; des puces filtrent la file : *Plus
  énergivores d'abord*, *Avec suggestion*, *En attente*, *Ignorées*. À gauche, la file (nom,
  utilisations par semaine, énergie) : cochez-en plusieurs pour les **Attendre**, **Ignorer**
  ou **Rétablir** d'un coup. À droite, la signature en cours : puissance, durée habituelle,
  fréquence, énergie, première apparition, une **grille jour par jour** de ses utilisations sur
  les 60 derniers jours (une ligne par jour, la plus récente en haut, de 0 à 24 h ; chaque
  utilisation est un bloc aussi large que sa durée, plus foncé quand elle est plus puissante ;
  week-ends teintés ; une fine bande des heures habituelles au-dessus) : on voit s'il tourne à
  heure fixe, en semaine seulement ou à une heure qui dérive. Sélectionnez une utilisation (ou
  Entrée dessus) pour ouvrir son jour zoomé dessus. Puis jusqu'à trois **exemples dessinés sur
  la courbe de la maison**, qui ouvrent leur jour de la même façon. En dessous, le formulaire : un nom et *Comment le suivre*, puis
  **Valider et passer au suivant**, **Attendre** ou **Ignorer** ; raccourcis clavier **V**,
  **A** (attendre), **I** et les flèches. Sur téléphone, la file devient un sélecteur « 1 sur
  34 ». Ce que font les choix :
  - **Sur la courbe seulement** : un **nouvel appareil** (donnez-lui un nom : Energy
    Mapper crée l'appareil, ses capteurs et ses statistiques d'énergie horaires à partir de la
    signature) ; un appareil **commandé par un interrupteur** sans mesure de puissance
    (chauffe-eau sur relais, radiateur sur fil pilote : son état devient la référence et
    Energy Mapper mesure sa puissance) ; ou un appareil **avec un capteur de puissance** (une
    prise connectée : il devient un sous-compteur, soustrait avant l'analyse, ses marches
    n'apparaissent plus). L'interrupteur ou le capteur se choisit avec le sélecteur d'entités
    de Home Assistant ;
  - **Probablement : Ventilateur des combles (92 %)** : l'entité dont l'état change quand la
    signature démarre et s'arrête, trouvée par Energy Mapper (voir plus bas). **Utiliser**
    remplit le formulaire avec elle (reliée comme interrupteur, nom pré-rempli) ; les autres entités
    suggérées sont à un clic, et toute autre entité reste possible. Un thermostat trouvé par
    ses périodes de chauffe s'affiche **Salon (heating)** : il nomme un nouvel appareil, il
    n'est pas relié comme interrupteur ;
  - **Probablement une partie de Radiateur : …** et **Fusionner** : l'entité
    trouvée appartient déjà à un appareil (c'est l'un de ses interrupteurs ou capteurs, ou elle
    est dans le même appareil Home Assistant), donc la signature en fait probablement partie,
    comme un radiateur qui cycle sur son propre thermostat pendant que son relais de fil pilote
    autorise la chauffe. La fusion ajoute la signature à l'appareil : son énergie s'ajoute à
    celle de l'appareil, jours passés compris. *Comment le suivre* propose aussi **Fusionner
    avec un appareil** pour n'importe quel appareil ;
  - **Attendre** : la masquer jusqu'à avoir nettement plus de données (deux fois plus
    d'utilisations, ou 14 jours plus tard) ;
  - **Ignorer** : ne plus jamais la proposer. Le filtre *Ignorées* permet de revenir en
    arrière (*Rétablir*). Une signature dont vous avez supprimé l'appareil y figure aussi.

  Les décisions sont gardées par l'add-on (dans les sauvegardes de Home Assistant). Un seul
  avis dans **Paramètres → Réparations** indique combien de signatures attendent et renvoie à
  cette section ; il disparaît quand il n'y a plus rien, et peut être désactivé dans les
  options.

  **Suggestions d'entité.** Chaque nuit, pour chaque signature à examiner, l'add-on compare
  ses démarrages et arrêts des 30 derniers jours avec les changements d'état de vos entités
  qui peuvent dire quand un appareil fonctionne : lumières, interrupteurs, booléens
  (`input_boolean`), ventilateurs, thermostats, humidificateurs et chauffe-eau (leur mode),
  lecteurs multimédia, capteurs binaires, et capteurs d'état de fonctionnement (classe `enum`,
  comme l'état du programme d'un lave-linge), ainsi que ce que font les thermostats et les
  humidificateurs (leurs attributs `hvac_action` et `action` : *heating*, *idle*…). Une entité est suggérée quand son état change à une
  minute ou deux près (deux fois l'intervalle du compteur) d'au moins 80 % des démarrages et
  arrêts, au moins 5 fois sur 3 jours différents, et quand au moins 30 % de ses propres
  changements tombent à ces moments (une entité qui change sans cesse n'est jamais
  suggérée). Les états dans lesquels l'appareil fonctionne sont appris aussi : un relais de
  fil pilote *éteint* pendant que son radiateur chauffe, ou un lave-linge qui indique
  *en marche*, est relié avec les bons états. Une entité qui reste longtemps dans un état
  pendant que l'appareil fonctionne à l'intérieur (un thermostat qui chauffe une heure pendant
  que son radiateur s'allume et s'éteint) est suggérée quand au moins 80 % du temps de marche
  de la signature tombe dans cet état, sur assez d'utilisations distinctes pour que le hasard
  ne l'explique pas, et quand l'appareil fonctionne dans au moins 30 % de ces périodes (une
  entité allumée presque tout le temps n'est jamais suggérée). Les entités déjà reliées à un
  appareil sont comparées aussi : elles mènent à une fusion. Les premières suggestions arrivent
  après la première analyse de nuit qui suit la mise à jour (les jours passés sont alors lus
  une fois dans le *recorder*). Les entités que le *recorder* ne garde pas ne peuvent pas
  être comparées : la section indique quels types d'entités ne sont pas enregistrés du tout.
  Les lumières et petits appareils sous le seuil de marche (300 W) ne correspondent jamais :
  les suggestions servent surtout pour les gros appareils (chauffages, ventilateurs,
  appareils connectés, audio et vidéo).
- **Bilan** : la consommation de la maison en grand, la puissance la plus haute du jour et son
  heure, le réseau et le solaire (avec ce qui a été revendu), puis une **barre de
  répartition** de la consommation de la maison, avec l'énergie et la part de chaque partie :
  **consommation de fond** (la puissance permanente, un bas centile de la journée),
  **mesuré par prises et capteurs**, **estimé** (appareils dont la puissance n'est qu'une
  estimation, comme des lumières estimées par une intégration d'estimation), **appareils
  nommés** (appareils pilotés et signatures nommées), **à nommer** (signatures encore sans
  nom) et **non expliqué**. Sélectionnez une partie pour la mettre en évidence dans la
  frise.
- **La journée, appareil par appareil** : une frise avec une ligne par appareil de la
  journée (appareils pilotés, prises et capteurs, signatures), ses périodes de marche en
  blocs sur un axe de 0 à 24 h et ses kWh, sous une fine bande de la puissance de la maison.
  Les appareils à nommer sont en pointillés, avec leur nom provisoire en italique ; les
  appareils en cycles sont hachurés. Les pics notables sont surlignés sur la bande et listés
  en pastilles : sélectionnez-en un pour zoomer dessus, *Toute la journée* pour revenir.
  Sélectionnez une ligne pour mettre l'appareil en évidence. *Courbe empilée* affiche la même
  répartition minute par minute, empilée, avec les courbes de la maison et du solaire, le
  seuil notable (en pointillés) et les pics surlignés ; zoomez avec le curseur ou la molette.
  Chaque appareil garde sa couleur d'un jour à l'autre.
- **Ce qui a consommé** : une ligne par appareil de la journée, par énergie, avec sa
  couleur, un court détail (nombre de fois et plage horaire, *en cycles*, durée allumée pour
  les appareils pilotés) et les kWh. Chaque prise connectée et chaque capteur a sa propre
  ligne, *mesuré* ou *estimé*, avec ses périodes de marche au-dessus de sa veille (add-on
  0.28.0 et intégration 0.24.0 ; au-delà des 8 plus gros de la journée, ils sont regroupés
  dans *Autres prises et capteurs* ; les jours analysés par un add-on plus ancien gardent une
  seule ligne pour tous). Une prise ou un capteur qui n'a consommé que sa veille ce jour-là
  (une borne sans voiture) n'a pas de période de marche, seulement ses kWh (intégration
  0.28.0). La consommation de fond et le non expliqué sont aussi des lignes. Les appareils à nommer sont en italique
  avec un point en pointillés. Sélectionnez une ligne pour mettre l'appareil en évidence dans
  la frise ; les administrateurs peuvent ouvrir l'examen d'un appareil sans nom.
- **Pics** : les épisodes les plus hauts de la journée (jusqu'à 5) avec ce qui tournait au
  maximum et la puissance non expliquée. Un pic est **notable** quand il atteint le seuil notable
  (80 % de la puissance la plus haute des 30 derniers jours, ou votre seuil fixe).
  Sélectionnez un pic pour zoomer dessus.
- **N points à vérifier** (repliés) : ce que l'analyse a trouvé dans votre configuration,
  comme un appareil sans capteur de puissance, un capteur indisponible, une batterie dont le
  signe est à vérifier, ou un **écart de suivi** (un appareil piloté dont l'énergie déclarée
  est loin de ce qui a été mesuré, typiquement une estimation réglée à quelques watts pour un
  chauffe-eau de 2 kW).
- **Appareils** (onglet) : une carte par appareil avec sa façon d'être suivi (*Reconnu dans
  la courbe*, *Interrupteur*, *Capteur de puissance*, ou sources *Fusionné* ; estimé ou
  mesuré), son énergie et ses utilisations le jour choisi (les mêmes chiffres que *Ma
  journée*), le dernier jour où il a tourné et son énergie par jour sur les 7 derniers jours
  en petites barres, d'après les statistiques d'énergie de l'appareil. *7 jours* et *30 jours*
  font la somme de ces statistiques. Choisissez une carte pour voir l'appareil mis en évidence
  dans *Ma journée* ; les administrateurs ont un lien *Réglages* vers la page de
  l'intégration, où l'on renomme, relie ou fusionne un appareil, et, sur un appareil reconnu
  dans la courbe, *Remettre en examen* quand il a été nommé par erreur (voir
  [Les appareils dans Home Assistant](#les-appareils-dans-home-assistant)). Dessous, repliés sous
  **Toutes les signatures**, le registre des signatures et les appareils pilotés (la puissance
  apprise sur la courbe, le nombre de jours vus, et *Inversé* quand l'appareil fonctionne
  interrupteur éteint).
- **Signatures** (sous *Toutes les signatures*) : les appareils reconnus au fil des jours, les plus fréquents d'abord :
  continu ou cyclique (avec durée de marche et période), puissance et durée typiques,
  utilisations par semaine, dernière fois vue, heures habituelles, et *Vue ce jour*. Une
  signature pas encore nommée porte partout dans le panneau un nom provisoire tiré de ce
  qu'elle est, comme *Appareil de 2,6 kW, ~50 min, le soir* ou *Appareil de 900 W en
  cycles, la nuit*. Son identifiant (`short-2000w`, `medium-…`, `long-…`, `cyc-1500w`),
  affiché dessous, donne la tranche de durée (moins de 10 min, 10 à 60 min, plus d'1 h,
  cyclique) et la puissance lors de sa création ; il reste le même d'une nuit à l'autre.

- **En direct** (onglet, [#17](https://github.com/sylvaing/ha-energy-mapper/issues/17)) : ce
  que fait la maison en ce moment, pour nommer les appareils en les allumant. Il ne tourne
  **que quand l'onglet est ouvert** (un point qui pulse sur l'onglet pendant le direct). De haut
  en bas :
  - **la courbe des 15 dernières minutes** : la puissance de la maison, la part non identifiée
    en gris, et un repère sur chaque démarrage : **?** à étiqueter, **✓** connu. Cliquez un
    repère pour l'étiqueter ;
  - **Maintenant** : la puissance actuelle en gros, les appareils probablement en marche
    (reconnus, *Ressemble à…* pour une signature sans nom, *Inconnu, +850 W*), les prises et
    capteurs qui consomment, les interrupteurs allumés, le reste (*Fond et non identifié*) et
    une barre de répartition ;
  - **Ce qui vient de se passer** : une ligne par démarrage, la plus récente en haut ; l'arrêt
    complète la ligne (*a fonctionné 2 min 10 s*) ; des marches alternées de même taille font
    une seule ligne (*s'allume et s'éteint, 8 fois en 6 min*). Une ligne dit *nouveau*, *déjà
    signalé* (une signature sans nom), *connu* ou *étiqueté par vous*, est grisée tant qu'elle
    est provisoire (un pic disparaît), et signale quand le solaire a bougé en même temps
    (jamais suggéré automatiquement). *À étiqueter* filtre les lignes encore à nommer. Pour les
    administrateurs : **C'est…** ouvre l'étiquetage sous la ligne (un zoom de la marche, les 3
    meilleurs candidats avec la raison, par exemple *Déjà signalé 23 fois, sans nom · même
    puissance · d'habitude à cette heure*, et un score ; un nom, avec les noms fréquents à
    cette puissance ; comment le suivre : courbe, interrupteur ou capteur de puissance ; et une
    phrase qui dit ce que fera l'enregistrement). Nommer une marche qui correspond à une
    signature sans nom revient à la *valider* dans la revue ; un appareil connu reçoit un
    exemple. **Ignorer** masque seulement la ligne ; *Ne plus me proposer*, dans le menu
    **⋯**, est la décision *Ignorer* de la revue ;
  - **J'allume un appareil** (administrateurs) : tapez son nom, cliquez *Je vais l'allumer*,
    allumez-le dans les 2 minutes ; Energy Mapper montre la marche vue (*Détecté : +850 W à
    14:32:05, c'est bien lui ?*), attend que vous l'éteigniez (ou *Terminer sans l'arrêt*) et
    l'enregistre. Deux marches à la fois sont proposées toutes les deux ; une variation trop
    faible pour la courbe est signalée, avec le conseil d'une prise de mesure (*Lui apprendre sa
    signature avec une prise temporaire*). L'arrêt est pris quand la puissance de la maison est revenue à ce qu'elle était
    avant l'allumage : un petit appareil, un arrêt par paliers ou un arrêt en même temps qu'un
    autre appareil sont vus aussi (add-on 0.31.0+). Sinon, cliquez **Il est éteint** :
    Energy Mapper cherche mieux pendant un court moment, puis ne vous laisse jamais
    attendre : *Pas d'arrêt net. Utiliser la baisse de puissance de 14:41:10 ?* avec la
    courbe depuis l'allumage, un champ pour indiquer vous-même l'heure de l'arrêt, *Terminer
    sans l'arrêt* ou *Annuler*. Le journal de l'add-on dit ce que chaque utilisation guidée a
    vu (`guided mode «nom»: …`) ;
  - **À savoir** : les limites ci-dessous.

  Limites du direct : une marche est provisoire après environ 3 relevés du compteur (5 à
  10 s) et confirmée après 20 à 40 s (environ une minute avec des sous-compteurs mesurés, dont
  les annonces en retard ne doivent pas être prises pour un appareil, ou avec le seuil de
  nuit) ; un appareil sous le seuil de marche (300 W) ne fait pas
  de marche ; deux appareils allumés à la même seconde ne font qu'une marche ; un lave-linge ou
  un lave-vaisselle n'apparaît que par sa première phase (étiquetez-la : la nuit reconstitue le
  cycle entier).

  <img alt="L'onglet En direct : la courbe des 15 dernières minutes avec ses repères, ce qui vient de se passer, ce qui tourne et le mode guidé (données synthétiques)" src="https://raw.githubusercontent.com/sylvaing/ha-energy-mapper/main/docs/images/panel-live.png">

Les jours plus anciens que la conservation des rapports gardent leurs totaux, pics et
signatures, sans la courbe.

### Les appareils dans Home Assistant

Chaque **appareil** est une entrée à part sur la page de l'intégration (**Paramètres →
Appareils et services → Energy Mapper**, sous *Appareils*), avec son appareil Home Assistant
rattaché à l'appareil de service *Energy Mapper*. Les appareils sont créés automatiquement
pour les **appareils pilotés** (dès que leur puissance a été apprise) et, depuis l'onglet
*À examiner* du panneau, pour les **signatures que vous validez**. Depuis la page de l'intégration, vous pouvez :

- en **ajouter** un à la main (*Ajouter un appareil*) : piloté par un interrupteur (relais, fil
  pilote), ou pas encore vu, décrit par sa puissance et une utilisation typique
  (« Bouilloire, 2000 W, courte ») : sa première utilisation est reconnue à cette puissance.
  Cochez *Sa puissance varie pendant qu'il fonctionne* pour une borne de recharge, une pompe
  à chaleur ou une climatisation *inverter* dont une entité (un relais, un état de charge, un
  capteur de compresseur) dit quand elle fonctionne (add-on 0.26.0) : elle est alors mesurée
  sur chacune de ses marches, quoi que fasse sa puissance, et les variations de puissance
  pendant une marche sont les siennes, jamais d'autres appareils à examiner (un appareil
  utilisé pendant une de ses marches est compté dedans). Sans une telle entité, avec l'option
  *blocs de puissance variable*, nommez sa signature `var-…` dans la revue : ses blocs
  reprennent alors les usages nés de sa modulation, y compris ceux d'une marche que
  l'appariement avait prise d'abord (une production d'eau chaude ; add-on 0.49.0), et laissent
  tranquilles les appareils vus seuls : une signature que vous avez nommée ou validée, ou vue
  trois fois en dehors de ses blocs. Sa puissance suit la météo et l'eau chaude, elle peut donc
  avoir plusieurs signatures `var-…` : depuis l'add-on 0.52.0, celles que vous avez nommées
  pour elle couvrent une seule plage de puissance, tout bloc dans cette plage est le sien sans
  nouvelle signature à examiner, et une nouvelle signature `var-…` voisine de cette plage lui
  est proposée dans la revue (« Probablement un autre niveau de puissance de Pompe à
  chaleur », intégration 0.38.0) : *Valider* la fusionne dans l'appareil, ou choisissez un
  autre suivi s'il s'agit d'autre chose. Une marche entière dont l'appariement a fait une seule
  longue utilisation stable (une production d'eau chaude) a sa propre signature (`long-…`) :
  depuis l'add-on 0.54.0, celle dont les utilisations durent une heure ou plus, à une puissance
  où l'appareil a été vu, lui est proposée de la même façon (« Probablement une marche entière
  de Pompe à chaleur », intégration 0.39.0) ; une bouilloire ou un four à cette puissance ne
  l'est pas ;
- le **renommer** (son menu → *Reconfigurer* → *Renommer*) : l'appareil, ses entités et sa
  statistique d'énergie prennent le nouveau nom ; les identifiants d'entités et de
  statistique ne changent pas ;
- **changer son lien** : vers un autre interrupteur (et ses états de marche), ou vers un
  **capteur de puissance** qui le mesure (une prise connectée) : il devient alors un
  sous-compteur, retiré avant l'analyse, et ses capteurs ici s'arrêtent (utilisez l'énergie de
  la prise dans le tableau Énergie) ; une signature reliée à un interrupteur devient un
  appareil piloté. L'énergie déjà enregistrée est conservée ;
- **fusionner** un autre appareil dans celui-ci, quand les deux sont le même appareil (deux
  signatures d'une même machine, ou une signature qui est en fait un appareil piloté) : leurs
  énergies s'additionnent ensuite, les heures passées de l'autre sont ajoutées à la
  statistique de celui-ci, et l'autre est supprimé ;
- le **remettre en examen** (son menu → *Reconfigurer* → *Remettre en examen*, ou *Remettre en
  examen* sur sa carte dans l'onglet *Appareils* du panneau ; intégration 0.25.0), quand vous
  avez nommé une signature et que ce n'est finalement pas cet appareil, sans savoir encore ce
  que c'est : la signature perd son nom et est proposée à nouveau dans *À examiner*, avec ses
  entités suggérées, ses utilisations et les exemples que vous lui avez donnés. Un appareil
  qui n'avait rien d'autre est retiré (appareil et capteurs), mais **son historique d'énergie
  est conservé** : nommer à nouveau la même signature, quel que soit le nom, le retrouve avec
  son énergie passée. Un appareil qui a aussi un interrupteur, un capteur de puissance ou
  d'autres signatures ne perd que cette signature ; l'énergie de ses jours conservés est
  recomptée sans elle. Le panneau propose *Rétablir* juste après. Si l'appareil était dans le
  tableau de bord Énergie, les *Réparations* de Home Assistant proposent de remettre le
  tableau comme avant ;
- le **supprimer** : son appareil, ses entités et sa statistique disparaissent. Une signature
  perd son nom et n'est plus proposée (supprimer signifie « pas intéressé » : utilisez
  *Remettre en examen* quand le nom était simplement faux) ; un interrupteur est exclu (voir
  les options) pour ne pas revenir.

Les appareils sont gardés dans Home Assistant (et ses sauvegardes) et envoyés à l'add-on
après chaque changement ; une intégration réinstallée reprend ceux que l'add-on connaît.

**Lui apprendre sa signature avec une prise temporaire** ([#14](https://github.com/sylvaing/ha-energy-mapper/issues/14)) :
une prise connectée (ou tout capteur de puissance) posée sur un appareil pendant quelques
jours peut lui apprendre sa signature, pour qu'il reste suivi dans la courbe de la maison une
fois la prise partie ailleurs. Sur la carte de l'appareil, dans l'onglet *Appareils* du
panneau (administrateurs), *Lui apprendre sa signature avec une prise temporaire*, choisissez
le capteur qui ne mesure que cet appareil et confirmez. Ce n'est pas proposé pour un appareil
piloté par un relais (le relais le mesure déjà), et un appareil qu'une prise mesure déjà ne
peut apprendre que de cette prise (intégration 0.30.0+). Pendant l'apprentissage, Energy Mapper ne soustrait pas ce capteur
(l'appareil reste dans la courbe, comme il le sera sans la prise) et garde, pour chaque jour
analysé, les moments où la prise dit que l'appareil a vraiment fonctionné. La carte montre les
jours et les utilisations vus, la signature apprise (stable, en cycles, ou les phases d'un
cycle de lave-vaisselle) et la façon dont la courbe la retrouve : les utilisations retrouvées
(rappel) et la part de détections justes (précision). *Terminer* (après confirmation) relie la
signature apprise à l'appareil et retire la prise de ses sources : débranchez-la, l'appareil
est désormais suivi dans la courbe. Quand d'autres appareils consomment à peu près la même
puissance et que la plupart des utilisations de cette signature sont les leurs, *Terminer*
n'est pas proposé ([#207](https://github.com/sylvaing/ha-energy-mapper/issues/207), add-on
0.59.0, intégration 0.41.0) : la courbe ne les distingue pas, la carte conseille de garder la
prise comme sous-compteur de l'appareil (*Arrêter l'apprentissage*), et cette signature reste
dans la revue pour les appareils qui la produisent. Il ne l'est pas non plus tant que la
courbe n'a retrouvé aucune utilisation de l'appareil avec une signature faite par d'autres.
Quand aucune signature de cette puissance n'existe encore, *Terminer* en crée une qui attend
ses utilisations ([#210](https://github.com/sylvaing/ha-energy-mapper/issues/210), add-on
0.60.0) : le premier groupe d'utilisations de cette puissance qui apparaît ensuite n'est
donné à l'appareil que s'il est montré que ce sont les siennes (des utilisations aux moments
où la prise, ou l'état de fonctionnement de l'appareil, dit qu'il tournait) ; sinon il
apparaît dans la revue comme une signature sans nom, à nommer vous-même si c'est bien cet
appareil. Une fois la prise débranchée, plus rien ne peut le montrer. La carte de revue de
cette signature dit qu'elle est proche de la puissance de l'appareil et pourquoi elle ne lui a
pas été donnée, et la carte d'apprentissage prévient avant *Terminer* quand la courbe n'a
retrouvé aucune utilisation de l'appareil
([#212](https://github.com/sylvaing/ha-energy-mapper/issues/212), add-on 0.61.0, intégration
0.42.0) : apprenez quelques jours de plus, ou gardez la prise comme sous-compteur. *Arrêter l'apprentissage* oublie ce qui a été appris. Un
appareil sous le seuil de marche (300 W par défaut) ne peut pas être appris ainsi, sauf si le
*seuil adapté au bruit de la courbe* est activé : un **petit appareil** que la courbe montre
encore est alors appris, à titre expérimental
([#80](https://github.com/sylvaing/ha-energy-mapper/issues/80), add-on 0.22.0), à partir de
ce que la courbe de la maison montre quand la prise dit qu'il fonctionne (son démarrage et
son arrêt tels que le compteur de la maison les voit, sa puissance réactive quand le compteur
la donne, ses durées ; depuis l'add-on 0.30.0, aussi une seconde façon de s'arrêter vue au
moins deux fois, avec ce qui partage sa multiprise ou par étapes,
[#120](https://github.com/sylvaing/ha-energy-mapper/issues/120)). Dès que la courbe a montré trois utilisations, chaque nuit le recherche
dans la journée avec ce que les jours précédents ont appris, et la carte dit combien d'utilisations
ont été retrouvées, combien de détections étaient justes, et quelle part de son énergie a été
retrouvée ou appartenait à un autre appareil. *Terminer* n'est proposé qu'une fois cinq
utilisations recherchées, 70 % d'entre elles retrouvées et 80 % des détections justes ; sinon
la carte conseille de garder la prise comme sous-compteur de l'appareil. Cela fonctionne pour
un appareil qui démarre et s'arrête seul, à des heures calmes, avec un compteur qui donne une
puissance réactive ; un téléviseur allumé pendant que la plaque de cuisson fonctionne n'est
pas retrouvé.

**Apprendre d'un appareil connecté** ([#79](https://github.com/sylvaing/ha-energy-mapper/issues/79)) :
beaucoup de lave-linge, sèche-linge et lave-vaisselle indiquent dans Home Assistant un **état de
fonctionnement** (`run` / `stop` / `pause`), souvent leur **phase** (séchage, refroidissement,
rinçage…), un **compteur d'énergie** cumulé (souvent grossier : 0,1 kWh tous les quarts d'heure)
et le **programme** en cours, mais pas de capteur de puissance utile (certains restent à 0 W
pendant que l'appareil fonctionne). *Apprendre d'un appareil connecté* (en haut de l'onglet
*Appareils*, administrateurs ; *Apprendre à le reconnaître d'après son état de marche* sur la
carte d'un appareil déjà suivi
par un tel état) liste les appareils qui ont un état de fonctionnement, propose ses entités
(état de fonctionnement et états pendant lesquels il fonctionne, état de la phase, compteur
d'énergie, programme ; une commande qui n'offre que `run` / `pause` / `stop` n'est pas un
programme), signale celles que l'enregistreur ne conserve pas, et lance
l'apprentissage une fois confirmé (un nouvel appareil peut aussi être suivi par son état tout
de suite). Chaque cycle est alors mesuré sur la courbe de la maison (ce que la maison consomme
au-dessus de son niveau habituel autour du cycle : un démarrage progressif ou un cycle aux
phases très différentes est mesuré tel quel), ses phases nommées avec leur puissance, et son
énergie vérifiée avec le compteur dès qu'il a compté au moins 1 kWh. La carte montre l'énergie
d'une utilisation, les phases, les programmes vus et la façon dont la courbe retrouve
l'appareil ; *Terminer* ajoute la signature apprise (une par programme quand le programme est
enregistré) et garde l'état comme source. Sans compteur ni programme, l'état seul suffit.

**Aucun bouton à presser** ([#142](https://github.com/sylvaing/ha-energy-mapper/issues/142),
add-on 0.39.0, intégration 0.31.0) : un appareil suivi par un état de fonctionnement apprend sa
signature tout seul, dès sa création (et après la mise à jour pour ceux que vous avez déjà),
avec les jours déjà enregistrés. Sa carte montre l'apprentissage comme ci-dessus ; son énergie
ne change pas pendant ce temps. Un cycle qui se termine après minuit est une seule utilisation.
*Terminer* est proposé quand la courbe a retrouvé l'appareil au moins deux fois avec ce qu'elle
a appris ; un appareil que la courbe ne distingue pas (la puissance faible et lente d'un
sèche-linge à pompe à chaleur) reste simplement mesuré par son état. *Arrêter l'apprentissage*
est retenu. Si l'enregistreur ne conserve pas l'état, la carte le dit : rien ne peut en être
appris. Un relais (`switch`…) n'apprend pas : ses marches de puissance sont déjà les siennes.

**Appareils suivis par un état de fonctionnement** (un `sensor` comme `run` / `stop`) : depuis
l'add-on 0.14.0, chaque cycle est mesuré sur toute sa durée au lieu d'une marche de puissance
au début et à la fin, si bien qu'un appareil qui démarre lentement (un sèche-linge à pompe à
chaleur) ou dont la puissance change pendant le cycle (un lave-vaisselle) a son énergie. Les
relais (`switch`, `input_boolean`…) sont mesurés par leurs marches comme avant. Un capteur de
puissance qui reste fixe pendant que le compteur d'énergie de son appareil augmente n'est plus
soustrait : une remarque *Capteur de puissance bloqué* propose d'apprendre l'appareil de son
état.

**Compté une seule fois** ([#130](https://github.com/sylvaing/ha-energy-mapper/issues/130),
add-on 0.41.0) : ce que la courbe trouve pendant le cycle d'un tel appareil était compté dans
l'appareil et encore comme des utilisations à part (les chauffes d'un lave-vaisselle devenaient
une signature à nommer dans la revue). Désormais une utilisation trouvée pendant le cycle qui
correspond à ce que l'on sait de l'appareil (les signatures qui lui sont liées, ou ce que son
état a appris jusque-là : les chauffes de son cycle, son niveau) est la sienne et n'est plus
listée à part ; toute autre utilisation est celle d'un autre appareil et est retirée du cycle.
Tant que l'on ne sait rien de l'appareil (ses premiers cycles), seules les utilisations qui
ressemblent au cycle lui-même sont les siennes (add-on 0.45.0,
[#166](https://github.com/sylvaing/ha-energy-mapper/issues/166)) : celles d'une puissance qui
fait au moins un quart de ce que le cycle a consommé (ses chauffes), et celles qui restent sous
le niveau qu'il tient ; une bouilloire ou un appareil sur prise utilisé pendant ce temps reste
une utilisation à part.
Deux appareils de ce type qui tournent ensemble ne contiennent plus la puissance l'un de
l'autre. Limite : une bouilloire de la même puissance que la chauffe de l'appareil, utilisée
pendant son cycle, est comptée dans celui-ci.

**Exemples étiquetés** ([#17](https://github.com/sylvaing/ha-energy-mapper/issues/17), depuis
l'onglet *En direct*) : quand vous dites quel appareil a fait une marche (« c'est le
grille-pain »), l'utilisation (début, fin, puissance) est gardée comme **exemple étiqueté** de
cet appareil, 20 au plus par appareil, dans ses réglages de Home Assistant (donc dans toute
sauvegarde). Nommer une marche qui correspond à une signature sans nom revient à la *valider*
dans la revue ; un nouvel appareil dont le début et la fin sont connus est reconnu dès sa
première nuit (sa signature est créée tout de suite), un appareil étiqueté avant son arrêt quand
l'arrêt arrive ou la nuit. Chaque nuit, l'add-on retrouve les exemples dans la journée analysée,
relie l'appareil à la signature sous laquelle ils ont été retrouvés s'il n'en a pas encore, et
la carte indique combien de vos utilisations étiquetées la courbe retrouve. Un exemple sous le
seuil de marche n'est pas suivi : la carte dit si le bruit mesuré de la courbe permet de le voir
(« la courbe de la maison le montre, mais les appareils aussi petits ne sont pas encore suivis »)
ou non (« trop faible pour la courbe de la maison »).

**Auto-test** ([#15](https://github.com/sylvaing/ha-energy-mapper/issues/15)) : la courbe
retrouve-t-elle un appareil qu'elle ne voit pas ? Chaque nuit, après l'analyse, l'add-on prend
un de vos sous-compteurs (un appareil mesuré par son propre capteur de puissance), analyse la
journée une seconde fois **en cachant cet appareil** dans la courbe, comme s'il n'avait pas de
capteur, et vérifie avec son capteur si ses utilisations ont été retrouvées. Les appareils
passent à tour de rôle, un par nuit par défaut (le réglage *Auto-test : appareils mesurés par
nuit* ; 0 le désactive) ; le vrai rapport, les signatures et les statistiques ne changent
jamais. L'onglet *Appareils* montre une carte *Auto-test* à tous les utilisateurs : pour chaque
appareil, « retrouvé 83 % du temps » sur les 60 derniers jours, le nombre de tests, les
utilisations retrouvées, la précision (part des détections justes), l'énergie retrouvée et la
tendance (en progrès, stable, en baisse). Quand d'autres appareils de la maison consomment la
même puissance, la ligne ajoute « 18 autres utilisations de même puissance (d'autres
appareils) » (add-on 0.59.0, intégration 0.41.0,
[#207](https://github.com/sylvaing/ha-energy-mapper/issues/207)) : ces utilisations sont là
même quand l'appareil est soustrait, elles ne comptent donc pas comme de fausses détections,
mais sans son capteur la courbe ne saurait pas les distinguer des siennes. Un appareil avec moins de 5 utilisations testées
affiche « pas encore assez de données », et un appareil sous le seuil de marche « trop faible
pour la courbe de la maison » ou, quand le bruit mesuré de la courbe le laisse voir, « visible
sur la courbe de la maison, trop petit pour être suivi pour l'instant ».

| Capteur | Valeur |
|---|---|
| *Appareil* Énergie hier | kWh du dernier jour analysé (attribut `day`) |
| *Appareil* Utilisations hier | Nombre d'utilisations ce jour-là (périodes de marche d'un appareil piloté) |
| *Appareil* Dernière utilisation | Quand il a consommé pour la dernière fois |
| *Appareil* Puissance habituelle | La puissance apprise (diagnostic) |
| Energy Mapper Énergie inexpliquée hier | Ce qu'aucun appareil n'explique, en kWh |
| Energy Mapper Consommation de fond | La puissance permanente du dernier jour analysé |
| Energy Mapper Dernière analyse | La dernière analyse d'un jour par l'add-on |

**Tableau Énergie :** l'analyse tourne la nuit, un capteur d'énergie mettrait donc toute la
journée dans l'heure de l'analyse. À la place, l'énergie heure par heure de chaque appareil
est écrite dans les statistiques long terme de Home Assistant avec les bonnes heures (comme
les données différées des intégrations de fournisseurs d'énergie), par exemple
`energy_mapper:load_switch_water_heater_energy`. Dans **Paramètres → Tableaux de bord →
Énergie → Appareils individuels → Ajouter un appareil**, choisissez la statistique qui porte
le nom de l'appareil. Ses heures apparaissent le lendemain matin. Quand un appareil apparaît,
tous les jours conservés (jusqu'à `report_retention_days`) sont importés d'un coup ; un jour
analysé à nouveau remplace ses heures sans double comptage.

N'ajoutez pas un appareil déjà suivi dans le tableau Énergie par un autre capteur (par
exemple une estimation powercalc du même interrupteur) : il serait compté deux fois.
Utilisez plutôt **Remplacer … dans le tableau de bord Énergie**
([#13](https://github.com/sylvaing/ha-energy-mapper/issues/13)) : sur la carte de l'appareil,
dans l'onglet *Appareils* du panneau (administrateurs), la ligne *Tableau de bord Énergie*
nomme l'appareil individuel qui est probablement cet appareil (une estimation pilotée par son
interrupteur ou rattachée à l'appareil de l'interrupteur), et le bouton dit ce qu'il fait :
*Remplacer Chaudière dans le tableau de bord Énergie*. Après confirmation, il est remplacé par
la statistique de l'appareil, à la même place, en un seul changement : jamais les deux. Seule
une **estimation** est remplacée (un capteur d'énergie avec un `source_entity`, comme ceux de
powercalc, ou une somme de Riemann ou un compteur de consommation d'une estimation) ; une
vraie mesure (une prise connectée, une pince, un template) jamais, l'intégration le refuse
aussi : l'analyse soustrait cette mesure, et la perdre dans le tableau ferait revenir
l'appareil comme une signature (intégration 0.30.0+). Le tableau Énergie montre alors les chiffres d'Energy
Mapper aussi pour les jours passés que couvre la statistique. *Rétablir* remet l'ancien. Si
vous supprimez l'appareil ensuite, un problème dans Réparations propose de remettre l'ancien.

**Un template qui estime un appareil**
([#164](https://github.com/sylvaing/ha-energy-mapper/issues/164), intégration 0.36.0+). Un
capteur template (ou une somme de Riemann / un compteur de consommation d'un template) peut
calculer une puissance fixe quand un interrupteur est allumé, une estimation, ou additionner de
vrais compteurs, une mesure : Home Assistant ne peut pas le dire, Energy Mapper le compte donc
comme une mesure. Quand le tableau Énergie en contient, l'onglet *Appareils* (administrateurs)
les liste sous **Appareils calculés du tableau de bord Énergie**, chacun *Compté comme une
mesure* avec **Marquer comme estimation**. Marquez ceux qui ne font qu'estimer un appareil :
rien ne change dans le tableau Énergie, mais un appareil peut désormais les remplacer, et
l'analyse ne les soustrait plus comme des sous-compteurs : leur consommation est trouvée comme
les autres ([#175](https://github.com/sylvaing/ha-energy-mapper/issues/175), module
complémentaire 0.48.0+ avec l'intégration 0.37.0+, dès la prochaine analyse). Un
template marqué n'est jamais *proposé* (rien ne le relie à un interrupteur) : la carte d'un
appareil que rien dans le tableau n'est probablement propose donc **Remplacer un appareil du
tableau de bord Énergie** à côté d'*Ajouter* : choisissez l'appareil parmi les estimations du
tableau (un appareil qui n'a pas été proposé pour celui-ci vient avec un rappel de vérifier
que c'est bien lui), confirmez, il est remplacé comme ci-dessus ; *Rétablir* le remet.
**Compter comme une mesure** retire la marque. Seul un template (ou une somme d'un template)
peut être marqué, jamais un capteur d'une intégration d'appareil (une prise connectée, une
pince) : l'intégration le refuse.

Quand rien dans le tableau Énergie ne suit encore l'appareil (typiquement un appareil trouvé
par sa seule signature, comme un réfrigérateur), la carte propose **Ajouter au tableau de
bord Énergie** ([#108](https://github.com/sylvaing/ha-energy-mapper/issues/108)) : après
confirmation, la statistique de l'appareil est ajoutée comme nouvel appareil individuel,
éventuellement à l'intérieur d'un sous-compteur dont le circuit l'alimente ; rien d'autre ne
change. Ne l'ajoutez que si aucune prise ni aucun sous-compteur du tableau ne mesure déjà cet
appareil seul (il serait compté deux fois ; quand l'un d'eux est probablement lui, la carte
propose plutôt *Remplacer*). Aucun des deux n'est proposé pour un appareil qu'un capteur à
lui mesure (fusionné avec une prise) : il n'y a rien à estimer. *Retirer* enlève cette
entrée, et supprimer l'appareil ouvre un problème dans Réparations qui le propose.

**Un appareil qu'une prise mesure désormais**
([#141](https://github.com/sylvaing/ha-energy-mapper/issues/141), add-on 0.40.0+ et
intégration 0.32.0+). Quand une prise connectée manque un temps (indisponible une semaine,
ou achetée après la reconnaissance de l'appareil), son appareil est dans la courbe de la
maison et Energy Mapper le trouve ; vous l'avez peut-être nommé. Quand la prise mesure à
nouveau, il n'y a plus rien à estimer, et l'appareil fait doublon avec la prise. L'add-on
le voit tout seul au bout de quelques jours (la signature était trouvée les jours sans la
prise, ne l'est plus depuis que la prise mesure, et a la puissance et l'énergie quotidienne
de la prise) et la carte dit *Désormais mesuré par Prise congélateur (depuis le 5 mars)*,
avec deux actions à la place d'*Ajouter* et de *Remplacer* :

- **Fusionner avec Prise congélateur** : un seul appareil. La prise le mesure ; la
  signature ne comble que les jours où la prise manque. Le nom et l'historique d'énergie
  sont conservés ;
- **Supprimer ce doublon** : la prise suffit. La signature est ignorée et l'appareil retiré
  avec son historique ; les jours où la prise manque ne sont alors pas estimés.

**Paramètres → Réparations** vous le signale aussi, un avis par appareil concerné, avec un
lien vers l'onglet *Appareils* (intégration 0.35.0+,
[#162](https://github.com/sylvaing/ha-energy-mapper/issues/162)) ; l'avis disparaît une fois
l'appareil fusionné ou supprimé, ou quand l'add-on ne voit plus la prise le mesurer. La
puissance de la prise en marche est gardée dans les résumés des jours (add-on 0.44.0+) : la
détection marche aussi sur les jours dont le rapport complet n'est plus conservé.

Quand l'appareil a **d'autres sources** et qu'une seule de ses signatures est mesurée
(intégration 0.40.0+, [#195](https://github.com/sylvaing/ha-energy-mapper/issues/195)),
cette signature lui a été fusionnée par erreur : par exemple une signature de 1,3 kW du
micro-ondes qui était surtout la plaque à induction, trouvée avant que la plaque ait sa
pince. Fusionner le micro-ondes avec la pince ou le supprimer serait faux : la carte dit *Sa
signature … est mesurée par Pince plaque* et propose **Remettre … en examen** à la place ;
le micro-ondes garde son nom, son autre signature et son historique, et reste dans le
tableau de bord Énergie ; vous pouvez ensuite ignorer la signature dans *À examiner*. L'avis
de Réparations nomme cette signature et fait de même quand vous le validez.

Une telle signature n'est pas non plus proposée dans *À examiner* tant que la prise mesure ;
si la prise ne répond plus, elle est proposée à nouveau, avec une note qui dit depuis quand.

Chaque carte dit comment l'appareil est suivi (« Reconnu dans la courbe · estimé »,
« Interrupteur · mesuré », « État de marche · mesuré à chaque fonctionnement », « Mesuré par
son capteur », « En apprentissage avec une prise »), et le **?** à côté de *Paramètres* liste
les actions de la carte avec une ligne chacune sur ce qu'elle fait et quand l'utiliser : en
particulier, *Remettre en examen* (ce n'est pas cet appareil : la signature est proposée à
nouveau, son historique conservé) n'est pas *Supprimer* dans les paramètres (« pas
intéressé » : la signature est ignorée, son historique effacé).
La puissance et l'état de marche en direct viendront avec la détection en temps réel
([#17](https://github.com/sylvaing/ha-energy-mapper/issues/17)).

### Vie privée

- **Tout reste en local.** Aucun service en ligne, aucun compte, aucune télémétrie : l'add-on
  ne parle qu'à Home Assistant, par le Supervisor, et l'intégration qu'à l'add-on.
- L'add-on ne fait que **lire** Home Assistant (états, registre des entités, réglages du
  tableau Énergie et historique du *recorder*) ; il n'appelle jamais de service.
  L'intégration n'écrit que ses propres appareils, capteurs et statistiques.
- La vue en direct (l'onglet *En direct*, #17) suit les changements d'état des
  compteurs et interrupteurs que l'analyse lit déjà, **seulement quand l'onglet est ouvert**,
  garde 15 minutes en mémoire et n'enregistre rien ; elle s'arrête 2 minutes après la
  fermeture de l'onglet. L'option `live_view: false` de l'add-on la coupe complètement. Les
  utilisations que vous y étiquetez sont gardées avec l'appareil dans Home Assistant (20 au
  plus par appareil).
- Ses données (rapports quotidiens, résumés, registre des signatures, réglages) sont dans le
  dossier `/data` de l'add-on, **incluses dans les sauvegardes de Home Assistant**, et restent
  bornées (quelques Mo) quel que soit l'âge de l'installation.
- Le panneau et ses commandes websocket demandent un utilisateur Home Assistant connecté ;
  analyser un jour et examiner les signatures demandent un administrateur.

### Limites

- Une **estimation**, pas une mesure : quelques pour cent à quelques dizaines de pour cent
  d'erreur sur une signature sont normaux, davantage quand beaucoup d'appareils tournent en
  même temps (cuisine).
- Le **seuil de marche** fixe le plus petit appareil visible (300 W par défaut). Avec des
  panneaux solaires, le *plus petit appareil la nuit* l'abaisse seulement quand ils ne
  produisent rien. Le *seuil adapté au bruit de la courbe*, expérimental (add-on 0.17.0,
  désactivé par défaut), retient aussi les usages plus petits qui se détachent du bruit
  mesuré, jusqu'à 40 W par nuit calme, et les liste à part dans le rapport quotidien : ils ne
  sont ni nommés ni suivis, sauf ceux qui reviennent régulièrement. L'option expérimentale
  *appareils de froid* (add-on 0.18.0, désactivée par défaut) fait une signature de chaque
  réfrigérateur ou congélateur qu'elle y trouve ; pendant les heures chargées elle ne peut pas
  suivre leurs cycles et estime leur énergie d'après le rythme des heures calmes. Deux
  appareils de froid aux mêmes marches de puissance ne sont pas distingués, et la vue en
  direct ne les montre pas. Avec le seuil adapté (add-on 0.19.0), un petit appareil allumé
  des heures (un téléviseur à environ 100 W) est retrouvé comme un seul usage quand le
  niveau de la courbe le montre du début à la fin, et devient une signature une fois revenu
  sur plusieurs jours ; lors d'une soirée chargée, quand une autre petite charge s'arrête
  pendant qu'il est allumé, il est coupé court ou manqué. Tant qu'un appareil suivi par son
  état (lave-vaisselle, sèche-linge) consomme, le niveau ne peut pas être lu : depuis
  l'add-on 0.63.0 l'usage est tout de même retrouvé autour d'un tel cycle (entier quand le
  cycle est en son milieu, à partir de la fin du cycle quand il a commencé pendant), pas
  quand il est tout entier à l'intérieur.
- **Fours** : un four tient sa température par de courtes impulsions à pleine puissance, à
  intervalles irréguliers, que l'analyse lit comme une douzaine de petites signatures. Avec
  l'option expérimentale *trains d'impulsions* (add-on 0.33.0, désactivée par défaut), une
  cuisson est un usage d'une seule signature ; une pause de plus de 2 minutes la coupe en
  deux, une cuisson de moins de 6 impulsions n'est pas trouvée, la ventilation et la lampe ne
  sont pas comptées, et la vue en direct ne la montre pas.
- **Charges variables** : avec l'option expérimentale *blocs de puissance variable* (add-on
  0.25.0, désactivée par défaut), un bloc qui n'apparaît que comme énergie inexpliquée (la
  rampe d'une pompe à chaleur, sa modulation, sa fin par paliers) devient un usage, arrêt de
  5 minutes au plus (un dégivrage) compris depuis l'add-on 0.38.0, et un bloc en cours à minuit
  compté une seule fois, le jour de son départ, depuis l'add-on 0.46.0 ; un palier bas proche de la
  consommation propre de la maison termine le bloc, deux appareils variables en même temps font
  un seul bloc, une charge constante non appariée d'un
  quart d'heure ou plus devient aussi un bloc, et la vue en direct ne les montre pas.
- Le **rythme du compteur** fixe l'utilisation la plus courte visible : un appareil doit
  durer au moins deux mesures. Quand le compteur reste silencieux un moment (aucune mesure
  pendant plus de trois de ses intervalles habituels), un appareil qui bascule entre-temps
  est vu à la première mesure après le silence (add-on 0.35.0 ; avant, son arrêt était perdu
  et l'utilisation jamais comptée), si le silence dure 5 minutes au plus.
- Avec des **panneaux solaires**, le capteur du réseau et celui du solaire ne donnent pas
  leurs mesures au même instant : depuis l'add-on 0.16.0, les mesures prises quand la valeur
  du solaire est sur le point de bouger sont mises de côté, et un nuage qui passe n'est plus
  pris pour un appareil. Il faut pour cela un capteur de puissance solaire qui signale un
  changement en moins d'une minute (sinon *À vérifier* le dit), et l'onglet *En direct*
  affiche alors une marche de jour jusqu'à une minute plus tard.
- L'analyse a besoin de **toute la journée d'historique** du capteur de puissance réseau dans
  le *recorder* : ne l'excluez pas, et gardez au moins quelques jours (`purge_keep_days`). Un
  jour dont l'historique commence après minuit n'est pas analysé.
- Une utilisation qui commence ou finit au moment où un autre appareil de puissance voisine
  bascule peut être mal associée ; les utilisations de plus de 6 heures ne sont pas
  associées.
- Une signature est un nom, pas un appareil : un appareil peut produire plusieurs signatures
  (chaque phase d'un programme) et deux appareils de même puissance peuvent en partager une.
- Les installations triphasées sont analysées sur la somme des phases (analyse par phase :
  [#18](https://github.com/sylvaing/ha-energy-mapper/issues/18)).
- Les textes de *À vérifier* sont en anglais avec un add-on antérieur à 0.11.0.
- Les suggestions d'entité ne comparent que l'**état** des entités et deux attributs
  (`hvac_action` des thermostats, `action` des humidificateurs). Une suggestion trouvée par ses
  longues périodes (inclusion) ou par un attribut nomme un appareil ou mène à une fusion ; elle
  n'est pas utilisée comme interrupteur qui mesure l'appareil. Depuis l'add-on 0.15.0, une
  suggestion par inclusion demande une entité propre à la charge : pas allumée la moitié de la
  journée ou plus, ni aux mêmes heures chaque jour (plages de confort du chauffage, filtration
  de la piscine…), car la plupart des charges suivent aussi l'horloge. Le revers : une charge
  qui ne tourne que dans un horaire quotidien fixe n'est pas suggérée par celui-ci non plus
  (une entité qui commute avec la charge l'est toujours).

### Feuille de route

Voir les [jalons](https://github.com/sylvaing/ha-energy-mapper/milestones) :

- [**v0 – Rapport de nuit**](https://github.com/sylvaing/ha-energy-mapper/milestone/1) :
  terminé. Analyse de nuit en lecture seule, panneau.
- [**v1 – Valider et suivre**](https://github.com/sylvaing/ha-energy-mapper/milestone/2) :
  revue des signatures dans le panneau (en nommer une, ou la relier à un interrupteur ou un
  capteur de puissance existant), avec l'entité qu'elle est probablement, une entrée par
  appareil, entités par appareil, statistiques d'énergie heure par heure et « prendre en
  charge le suivi » dans le tableau Énergie, apprentissage à partir des appareils mesurés,
  auto-test de nuit avec un taux de réussite (faits), charges variables, et évaluation
  sur des jeux de données NILM publics ([#28](https://github.com/sylvaing/ha-energy-mapper/issues/28)).
- [**v2 – En direct**](https://github.com/sylvaing/ha-energy-mapper/milestone/3) : un onglet
  *En direct* pour voir les marches au moment où elles arrivent et étiqueter les appareils à la
  main ([#17](https://github.com/sylvaing/ha-energy-mapper/issues/17), fait ; les entités en
  direct pour les automatisations suivent), analyse par phase, reconnaissance des cycles des
  appareils à plusieurs phases.
- [**v3 – Publication**](https://github.com/sylvaing/ha-energy-mapper/milestone/4) : processus
  de version, référencement par défaut dans HACS et la boutique d'add-ons, image Docker
  autonome pour Container/Core.

### Contribuer

Tickets et *pull requests* bienvenus ; ouvrez d'abord un ticket pour tout changement
important. Le dépôt ne contient **aucune donnée de consommation réelle** : les tests et le
banc de développement du panneau n'utilisent que des foyers synthétiques.
`tools/benchmark.py` mesure le moteur sur un extrait réel gardé hors du dépôt, avec les
sous-compteurs comme vérité : à lancer avant et après un changement du moteur. Il note chaque
appareil mesuré à travers le registre des signatures et, sans lui, par les usages de puissance
voisine qui recouvrent ses utilisations. `--cycle-truth ENTITÉ=ÉTAT` note les cycles à
plusieurs phases contre l'état de fonctionnement d'un appareil connecté, laissé dans la
courbe ; `--learn-state ENTITÉ=ÉTAT` rejoue ce qu'un appareil suivi par son état en apprend ;
`--rehearse ENTITÉ` rejoue une prise qui apprend tous les jours, comme dans l'add-on, et avec
`--service-reports DOSSIER` compare la répétition de chaque jour aux rapports de l'add-on.
Les commandes de
test (unittest pour le moteur, pytest pour l'intégration, npm pour le panneau, ruff) et le
fonctionnement des *pull requests* sont décrits dans la section
[Contributing](#contributing). Code, commentaires et commits en anglais.

### Licence et remerciements

[MIT](LICENSE).

- L'association des marches par taille la plus proche et l'idée des sessions cycliques
  viennent en partie de [Home NILM](https://github.com/amstrad83/ha-home-nilm) (MIT).
- [NILMTK](https://github.com/nilmtk/nilmtk) est la boîte à outils de référence pour évaluer
  les algorithmes NILM sur des jeux de données publics ; l'évaluation d'Energy Mapper
  utilisera ses métriques ([#28](https://github.com/sylvaing/ha-energy-mapper/issues/28)).
- Le panneau utilise [Lit](https://lit.dev) et [Apache ECharts](https://echarts.apache.org), les
  bibliothèques du frontend de Home Assistant.
