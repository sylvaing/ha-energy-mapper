# Energy Mapper: design

This document describes how Energy Mapper works as of add-on 0.6.0 and integration 0.4.0:
the architecture, the analysis engine, how the Energy dashboard is used, storage, the APIs
and the reasons behind the main choices. User documentation: the [README](../README.md) and
the [add-on documentation](../energy_mapper/DOCS.md).

## Contents

1. [Goals and constraints](#1-goals-and-constraints)
2. [Architecture](#2-architecture)
3. [Data flow](#3-data-flow)
4. [The engine](#4-the-engine)
5. [Using the Energy dashboard](#5-using-the-energy-dashboard)
6. [Storage and retention](#6-storage-and-retention)
7. [Add-on HTTP API](#7-add-on-http-api)
8. [Integration: websocket API, appliances and statistics](#8-integration-websocket-api-appliances-and-statistics)
9. [Settings and precedence](#9-settings-and-precedence)
10. [Design choices](#10-design-choices)
11. [Known limits](#11-known-limits)
12. [Roadmap pointers](#12-roadmap-pointers)

## 1. Goals and constraints

Recognise the appliances of a home from the curve of its whole-house meter (and its solar
production), then, step by step, bring their consumption into the Home Assistant Energy
dashboard as the user names them (non-intrusive load monitoring, NILM).

- **Never put Home Assistant at risk**: no heavy computation in the Home Assistant process.
- **Read-only by default**: observe and propose. v0 never writes to Home Assistant; later
  versions change the configuration only after the user confirms, one appliance at a time.
- **Work for everyone**: no PV or PV, signed or import/export grid meters, W or kW, one or
  several phases, a battery, meters reporting every second or every minute, with or without
  an Energy dashboard. No hard-coded threshold that only fits one home.
- **Everything local**: consumption data reveals the habits of a household. No cloud, no
  telemetry.
- **Small hardware**: one day analysed in a few seconds at most on a Raspberry Pi 4.
- **No real consumption data in the repository**: tests and the panel's dev harness use
  synthetic households; real extracts stay outside (`tools/replay_csv.py`, and
  `tools/benchmark.py` to measure the engine on them, § 8.11).

## 2. Architecture

The design follows the Frigate model: an add-on does all the computation, an integration
provides the Home Assistant side, and a panel shows the results inside the Home Assistant
frontend.

```mermaid
flowchart LR
  subgraph HA["Home Assistant Core"]
    REC[(Recorder)]
    EN[Energy dashboard prefs]
    subgraph INT["Integration energy_mapper"]
      CF[Config and options flows]
      CO[Coordinator: health poll, settings push]
      WS[Websocket commands]
      PS[Panel registration and static bundle]
      SE[Appliance devices and sensors]
      RP[Repairs notice]
    end
  end
  subgraph FE["Browser / companion app"]
    P["energy-mapper-panel (Lit + ECharts)"]
  end
  subgraph AO["Add-on energy_mapper (container)"]
    API[HTTP API :8099]
    SV[Scheduler and Analyzer]
    NC[nilm_core library]
    ST[(/data)]
  end
  P -- "hass.callWS" --> WS
  WS -- HTTP --> API
  CO -- "GET /api/health, PUT /api/settings, PUT /api/appliances, GET /api/days, /api/signatures, /api/hourly, /api/review" --> API
  CO -- "external statistics (hourly kWh)" --> REC
  CO --> SE
  CO --> RP
  CF -- "GET/PUT /api/settings" --> API
  SV -- "REST history, websocket (read-only), via the Supervisor proxy" --> REC
  SV --> EN
  SV --> NC
  SV --> ST
  API --> ST
  AO -. "Supervisor discovery" .-> CF
```

| Part | Where | Role |
|---|---|---|
| `nilm_core` | `energy_mapper/app/nilm_core/` | The engine: pure functions on lists of `(timestamp, value)`, standard library only, no Home Assistant import, no I/O, no clock. Testable and replayable offline. |
| Add-on service | `energy_mapper/app/` | Reads Home Assistant through the Supervisor (`homeassistant_api: true`, no token to create), derives the configuration from the Energy dashboard, runs the nightly analysis, maintains the signature registry and the storage, serves the internal HTTP API, announces itself through Supervisor discovery. |
| Integration | `custom_components/energy_mapper/` | Finds the add-on (discovery or manual address), keeps the user's settings in its config entry and pushes them to the add-on, relays the add-on API to the frontend as websocket commands, registers the sidebar panel, publishes the appliances as devices with sensors and imports their hourly energy into the long-term statistics (§ 8.1). No analysis. |
| Panel | `frontend/` → `custom_components/energy_mapper/frontend/energy-mapper-panel.js` | Sidebar panel running inside the Home Assistant frontend, built with the same libraries (Lit 3, ECharts 6) and styled only with Home Assistant theme variables. |

The integration and the panel never talk to Home Assistant's recorder for the analysis (the
integration only writes the appliances' statistics to it), and the add-on never talks to the
browser: the user only ever sees Home Assistant.

## 3. Data flow

### Nightly run

```mermaid
sequenceDiagram
  participant S as Scheduler (add-on)
  participant HA as Home Assistant (Supervisor proxy)
  participant E as nilm_core
  participant D as /data
  S->>HA: websocket: get_config, energy/get_prefs, get_states, config/entity_registry/list
  S->>S: derive(): AnalysisConfig, tracked devices, findings
  S->>D: registry.json: learned power of the switched loads
  loop each missing day, newest first (catch-up)
    S->>HA: REST /api/history/period (day - 3 h context .. end of day)
    S->>E: analyze(histories, config, start, end)
    E-->>S: daily report
    S->>S: + day, time_zone, addon_version, config, findings (+ tracking gaps)
    S->>D: reports/DAY.json.gz and summaries/DAY.json.gz
    opt newest day of the pass: self-test (§ 8.7)
      S->>E: analyze(same histories, copy of config without one sub-meter)
      E-->>S: hidden report (never stored)
      S->>D: self_test.json
    end
  end
  S->>D: prune (report retention, summary forgetting)
  S->>E: registry.update(previous, all summaries, now)
  E-->>S: registry
  S->>D: registry.json
  opt days of the last 30 without stored entity changes (once per day)
    S->>HA: REST /api/history/period (candidate entities, the day)
    S->>HA: REST /api/history/period with attributes (climate, humidifier entities)
    S->>D: changes/DAY.json.gz
  end
  S->>E: correlation.suggest(summaries, registry, signatures to review, changes, initial states)
  S->>D: suggestions.json
```

- **When**: on start, then every day at `analysis_time` (04:30 by default) in Home
  Assistant's time zone. Each pass catches up: yesterday and up to `backfill_days` days back
  that have no report yet, newest first. It stops at a *partial day* (the recorder history
  starts more than an hour after midnight: purged) or after three consecutive days without
  data. A failed day never stops the loop; Home Assistant outages are retried after 1, 5, 15
  and 60 minutes.
- **What a day is**: `[00:00, 24:00)` local time (23 or 25 hours on DST days). Histories are
  read from 3 hours before midnight so that loads already on at midnight are seen, and (add-on
  0.32.0+, #131) up to 4 h 20 after the end of the day, as far as the recorder has them
  (`CycleConfig.lookahead_s`): those hours are read **for the multi-phase cycles only** (§ 4.9,
  point 7; add-on 0.46.0+, also for the blocks of variable power running at midnight,
  § 4.17; add-on 0.67.0+, for the long small uses on at midnight, § 4.14; and, add-on
  0.39.0+, to measure whole the runs of an appliance that learns from its
  operation state, § 8.6), split from the day's history before anything else reads it (`split_histories`).
  The report keeps how long was read (`ahead_s`). A day analysed before those hours exist (a
  restart just after midnight, an `analysis_time` before 04:20) is analysed with what there
  is; the next passes analyse it again once they are recorded (`_analysed_days`: yesterday and
  the day before, when their `ahead_s` is short).
- **History request**: REST history with `minimal_response`, `no_attributes` and
  `significant_changes_only=0`, for the grid, solar, battery, sub-meter and switch entities
  and the energy sensors of the switched devices (for the tracking gaps). The entity
  suggestions read their candidates the same way, plus one request *with* attributes (not
  minimal) for the few entities whose attributes are compared (§ 8.4).
- **Self-test** (§ 8.7): the newest day a pass analyses is analysed again in memory with one
  measured device (`self_test_devices`, 1 by default) not subtracted, from the histories
  already read.
- **After a pass that analysed something** (or once a day otherwise), the storage is pruned
  and the signature registry updated, then the entity suggestions are computed (§ 8.4).
  `POST /api/analyze` does the same for one day. A pass with nothing to analyse never calls
  Home Assistant: it recomputes the suggestions from the stored changes only.

### Viewing a report

```mermaid
sequenceDiagram
  participant P as Panel
  participant I as Integration
  participant A as Add-on
  P->>I: energy_mapper/status
  I->>A: GET /api/health
  P->>I: energy_mapper/days, energy_mapper/signatures
  I->>A: GET /api/days, GET /api/signatures
  P->>I: energy_mapper/report {day}
  I->>A: GET /api/report/DAY
  A-->>I: report + registry ids (annotate_report)
  I-->>P: same JSON
  P->>I: energy_mapper/day_stats {days} (date picker presets)
  I->>A: GET /api/report/DAY (4 at a time, totals cached)
```

**Names of the signatures in the panel** (`frontend/src/names.ts`, unit tested, #52). A
signature with a label shows it. One without gets a provisional name built from the
signature itself, in the user's language: the power rounded ("940 W", "2.6 kW"), the usual
duration rounded ("~50 min", "~1 h 30") or "in cycles" for a cycling one ("Cycle with
2.1 kW heating, ~1 h 30" for a multi-phase one, § 4.9), and when it runs,
from the registry's 24-hour histogram: the part of the day holding most of the uses
(morning 6–11 h, midday 11–14 h, afternoon 14–18 h, evening 18–22 h, night 22–6 h), two
parts ("at midday and in the evening"), or "all day" when they are spread. A missing field
leaves its part out (a daily signature not matched to the registry has no hours). The chart
legend, its tooltip, the peaks, the signature table and the review use it; the registry id
stays as secondary text or tooltip, for debugging. Two alike names in the legend get a
number ("(2)"), since the legend toggles series by name.

**Tabs** (`frontend/src/tabs.ts`, unit tested, #47). The panel header holds four tabs
in the style of Home Assistant's `ha-tab` (own buttons, `role="tablist"`, arrow keys, Home
and End move between them; on a `narrow` screen they share the width, each as wide as its label): **Today** (the day
picker, summary card, the day card (timeline or stacked chart), what used energy, peaks,
findings and the quality line),
**Appliances** (one card per appliance, then the signature registry and the switched
loads collapsed under "All signatures", #54), **To review** (administrators whose add-on has a review; a badge counts the proposed signatures)
and **Live** (every user, § 8.10; a pulsing dot while it streams).
The tab is kept in the URL, `?tab=today|appliances|review|live`, next to `?day=` (replaced, not
pushed, like the day); `?review=1`, the link of the Repairs notice, opens *To review* and is
replaced by `tab=review`. A non-administrator asking for `tab=review` gets *Today*. On
*Today*, administrators see a banner "N appliances waiting for a name → Start reviewing"
while signatures are proposed; it opens *To review*. An example of a signature in *To review*
switches back to *Today*, on its day, zoomed on it.

**Summary card** (`splitParts`, `categorySeries`, `maxPowerTime` in `frontend/src/data.ts`,
unit tested, #48). On *Today*, one card: the house consumption in large type, then one
secondary line with the highest power and its time (the curve maximum, else the highest
peak), the grid import, and the solar with its export (only when the installation has PV).
Below, a **split bar**, one segmented bar in the HA graph palette, and its legend with kWh
and share of each category: base load, measured by plugs and sensors, estimated, **named
appliances** (switched loads and signatures with a label or merged into an appliance),
**still to name** (the other signatures, the unclassified cluster included) and unexplained.
Empty categories are left out; reports without `estimated` (add-on < 0.8.1) count all the
sub-metered energy as measured. Base load, measured and estimated have the colours of their
chart series; named and still to name use graph colours 2 and 26. Selecting a legend item
(a button, `aria-pressed`) or a segment selects that category, again to clear it: the
selection is panel state (`selectedCategory`): the timeline highlights its rows and the
chart dims the other series. On a `narrow` screen the legend has two columns.

**The day, appliance by appliance** (`frontend/src/timeline.ts`, unit tested, #49). Under
the summary, a full-width card whose default view is a **timeline**, drawn with plain
markup and CSS (not ECharts): rows are real buttons (keyboard, focus ring, `aria-pressed`),
names stay text that wraps or ellipsises with the HA font, the theme variables apply
directly in light and dark, and the layout reflows on phones without recomputing a canvas.
On top, a thin **house strip** on the same axis: the highest house power of each slice of
the visible window (one slice per curve point, at most 144, `houseBuckets`), in SVG bars,
with the notable peaks shaded in the error colour; its maximum at the row end. Then one row
per appliance of the day (`timelineRows`): the rows of *What used energy*, same set, order,
colours and names, without the base load and the unexplained rest (they run all day). Each
row holds its running periods as blocks on the shared axis and its kWh at the end:
signatures run in their `activations` (a cycling session is one striped block; the report
has no individual cycles), or where the curve has their power when the report has no
activations for them; switched loads run where the per-minute curve has some of their power
and each measured or estimated device where it is above its standby (`seriesPeriods`, the
same periods the list counts; one row per device since #64, see *What used energy*). The
running floor (`runningFloor`) of a device is a tenth of its highest power of the day, at
least 5 W; for a measured device (integration 0.28.0+, #144) also its standby plus half of it
and at least 5 W more, the standby being the 10th percentile of its power over the day: a
charger with no car whose standby wanders between 1 and 7 W, or a rack drawing 50 W all day,
has no run at all (its energy, no blocks) instead of a run at each crossing of 5 W. An
estimated device has no standby of its own (its power is its on-power while its state says
on), so a light on all along is one run. A device on more than 90 % of the day keeps its runs
when it was really off at some time: its 1st percentile (not its minimum, one minute of
dropout) is under the first floor while its 10th is above it, a pump filtering 22 h out of
24 or a freezer, and the first floor is kept. Limit: a device on more than 99 % of the day
has its running level taken as its standby, and a standby drawing all day that is cut for
more than 1 % of the day is counted as runs. `visibleBlocks` clips the periods to the window, merges those
closer than about 2 px (1/600 of the window) and keeps a minimum width so a one-minute run
stays visible. Unnamed signatures have dashed blocks and their provisional name in italics.
A day whose curve is pruned still shows the signature rows (from the activations), without
the strip. The axis (`axisTicks`) uses a round step from the start of the day (5 min to 12
h) so that at most 9 labels fit (5 on `narrow`); the end of the day reads 24:00 in 24-hour
locales. Under the strip, the **notable peaks** are chips (power, time of the maximum, the
two largest parts): a chip, or a shaded peak on the strip, restricts the window to the peak
± 30 min (`peakZoom`, the chart's peak zoom); the chip of the shown peak is pressed and a
"Whole day" chip resets. Selecting a peak in *Peaks*, or an example in *To review*, zooms
whichever view is shown. A row label or its track selects the appliance (`selectedAppliance`,
as in the list); the selected appliance, or the rows of the selected category of the split
bar (`selectedCategory`), are highlighted and the others dimmed (selecting the base load or
the unexplained rest, which have no row, dims nothing). "Show all" in the card header clears
the selection. A "Timeline" / "Stacked curve" toggle (chips, `aria-pressed`) switches to the
stacked ECharts chart below, which keeps its own zoom; the timeline window resets with the
day. On a `narrow` screen the name and the kWh go above the track, which takes the width.

**What used energy** (`usageRows`, `usageDetail`, `seriesPeriods` in `frontend/src/data.ts`,
unit tested, #50). Under the day card, on the left, one row per chart series with some energy,
by decreasing energy, the unexplained rest last: colour dot (the colour of the series), name,
a short detail, a bar proportional to the largest row, and kWh. Base load ("221 W always
on") is one row. **Each measured or estimated device is a row** (#64, integration 0.24.0+
with add-on 0.28.0+; `expandSubmeters`, `deviceSeries`, `runningFloor`): its name, its
energy from the report's `submeters`, and "measured · 2 runs · 05:57 – 21:51" (or
"estimated · …"), where a run is a period of the curve above its standby: more than a tenth
of its highest power of the day, and 5 W. On loading a report, the panel rebuilds the power
of each device at each point of the curve from its changes, scaled at each point so that the
measured devices add up to the curve's `submetered − estimated` and the estimated ones to
`estimated` (the changes are kept with a tolerance; the stack still adds up to the house).
The 8 largest devices of the day (`DEVICE_ROWS`) have their own row, series (`sub:<entity
id>`) and colour; the others are folded per kind into "Other plugs and sensors" and "Other
estimated devices" ("5 devices · measured · …"), under the ids and colours of the aggregated
series (`submetered`, `estimated`); a fold of one device is that device. A report without
`submeters` (older add-on) keeps one row for all the plugs and sensors and one for the
estimates ("measured · 05:57 – 21:51": the span where the curve has some of it), and a
summary whose curve is pruned still has one row per device, without periods. The split bar
keeps its two categories (measured, estimated), which highlight their rows; switched loads give their on periods in the curve and
their time on ("2 runs · on for 2 h 25"); signatures their activations of the day and their
span ("1 run · 18:44 – 19:40", "in cycles · 06:31 – 07:26"; without `activations` the daily
counts and the curve). A signature without a name (no label, not merged) is "to name": its
provisional name in italics and a dashed dot. A row is a button (`aria-pressed`): it selects
that appliance, again to clear it; the selection is panel state (`selectedAppliance`, the
chart series id), the timeline highlights its row and the chart dims the other series, and
"Show all" clears it. Selecting an appliance clears the category of the split bar and the other way
round; a selected category highlights its rows. For administrators with a review, an
unnamed signature has a *Review* icon button: it opens *To review* on that signature (in the
filter that lists it) and focuses its title. On a `narrow` screen the bar goes under the name.

On the right (stacked below on narrow widths), **Peaks**, compact: per peak, the power, the
time window and "notable", then what ran with the names of the list and their power
(`peakParts`: the devices a measured or estimated part names are shown one by one, with the
colour of their row; the unnamed rest only from 5 % of the part), and the unexplained power; selecting a peak zooms the timeline (or the chart) on it. Below, the findings,
collapsed under "N things to check" (`<details>`), written in the user's language from their
`kind` and `params` (§ 5). The switched loads card is on
*Appliances* only.

**Appliances tab** (`frontend/src/appliances.ts`, unit tested, #54). The day picker
(without *Analyse*), then one card per appliance, the config subentries of the integration
(`energy_mapper/appliances`). A card shows the name; how it is tracked, from its sources:
*Recognised in the curve* (signature), *Switch* (switched load), *Power sensor* (sub-meter),
or *Merged: …* for several, and *estimated* or *measured*; the energy of the period; the runs
of the day; the last day the add-on saw it run (the latest `last_seen` of its signatures
and switched loads in the registry); and a mini histogram of its daily energy over the 7 days
ending on the selected day (30 for the 30-day period), the selected day in full colour. The
day's energy and runs come from the rows of *What used energy* of that day's report (the
series of its switched loads, matched by entity through `known_loads`, and of its
signatures, `sig:<registry id>`), so the card agrees with *Today*; a day without a report
falls back to the statistics. The daily energy comes from Home Assistant's long-term
statistics that the integration imports for each appliance (§ 8.1): one
`recorder/statistics_during_period` request (`period: "day"`, `types: ["change"]`) for the
30 days ending on the selected day, made while the tab is shown and again after a refresh or
an analysis; days are those of Home Assistant's time zone. Period chips *Day* / *7 days* /
*30 days* (`aria-pressed`) are shown when the statistics could be read: the 7- and 30-day
cards give the sum and "used N of 7 days" instead of runs. Without statistics (an older
Home Assistant, or none imported yet) the cards show the day of the report only, with a
hint. An appliance measured by a power sensor only has no series in the report and no
statistic of its own: its card says its energy is in its own sensor. Cards are sorted by
the energy of the period, then by name; a card is the dot colour of its chart series. A card
that ran that day is a button: it selects its series on *Today* (`selectedAppliance`, the
series with most energy for a merged appliance) and switches tab, where the timeline and the
list highlight it. Administrators get a *Settings* link on each card to the integration page
(`/config/integrations/integration/energy_mapper`, through Home Assistant's own navigation),
where the appliance's subentry is reconfigured (rename, link, merge); non-administrators see
the cards without it. Below the cards, the signature registry (table, or a list on `narrow`
screens) and the switched loads are collapsed under "All signatures (N)" (`<details>`),
open when the integration is older than 0.7.0 (no cards). The grid has as many columns as fit
240 px; on a phone the cards take the width. A card also shows the learning from a measured device and, for
administrators, its actions (§ 8.6).

**Narrow widths** (#53). The panel fits from 360 px up without horizontal page scroll:
toolbars and chips wrap, long names and entity ids break (`overflow-wrap: anywhere` on the
panel), the name column of the tables wraps and a table still too wide scrolls inside its
card (`.table-wrap`), the signatures become a list when Home Assistant reports `narrow`,
and the chart takes the width of its card. Manual test, in the dev harness
(`frontend/dev/index.html`) with the browser's device toolbar at 360, 390 and 768 px, light
and dark, `en` and `fr`, admin and `admin=0`, and the `empty`/`unavailable` scenarios:
expand the lists, click a peak (chip and list), select a timeline row, step through *To review* (scenario `many`: 30+ synthetic signatures), then check in the console that
`document.documentElement.scrollWidth <= innerWidth`. Names and entity ids much longer
than the sample's (edit `dev/sample/*.json` locally) must wrap, not widen the page.

## 4. The engine

`nilm_core.analyze()` turns raw histories into a daily report. Across days,
`nilm_core/registry.py` keeps the signature registry (§ 4.8) and
`nilm_core/correlation.py` scores entities against the signatures to review (§ 8.4).

```mermaid
flowchart TD
  H[Raw histories: grid, export, PV, battery, sub-meters, switches] --> S[build_samples: house and residual signal]
  S --> D[detect_steps: level changes >= threshold]
  D --> SE[SubmeterEchoes: mark the steps left by misaligned sub-meters]
  SE --> K[resolve_switched_load: learn power, auto polarity, mark steps]
  K --> C[find_cycling_sessions: alternating steps of similar size]
  C --> P[pair_steps: on-step closest in size]
  P --> V[validate_activations: drop phantom pairings]
  V --> B[group_bursts: a thermostat's regular bursts are one cycling use]
  B --> MC[find_cycles: candidate multi-phase cycles]
  MC --> MA[attribute: recognised cycles replace their activations]
  MA --> G[cluster: daily signatures]
  D -. low steps, with the options .-> CO[cold.detect: regular low-power cycles learned and followed]
  CO -. the low steps left .-> SM[small uses; the long ones accepted on the level of the curve]
  SM --> R
  MA -. with the option .-> VB[variable blocks: what is left that rises and stays up]
  SM -.-> VB
  VB --> R
  G --> R[curve, totals, peaks, quality: report]
  CO --> R
  R --> RG[registry.update across days]
```

### 4.1 The signal (`signal.py`)

- **House load** = grid + PV + battery, where the grid is signed (+ import, − export, or
  `import − export` with two meters), PV is positive and the battery is + when discharging.
  **Residual** = house − sub-meters: what the analysis looks at.
- Several meters of the same kind (one per phase, several inverters) are summed on the union
  of their timestamps; the sum is unknown while one of them is.
- Unit factors per entity (kW → W) come from `unit_of_measurement`; `grid_invert` and
  `battery_invert` flip a sign.
- **Declared power sensors.** Since Home Assistant 2025.11 a grid, solar or battery source of
  the Energy dashboard may carry its power statistic (`stat_rate`, also the sensor Home
  Assistant generates from `power_config`: `…_inverted`, `…_net_power`), in Home Assistant's
  sign convention. `derive()` uses it before guessing the power sensor from the energy
  sensor's device; a declared battery raises no `battery_sign`. An invert option is not
  applied to a declared sensor (no manual `grid_entity` / `battery_entity`; for the grid, all
  its sensors declared): ticked after a `battery_sign` finding on the guessed raw sensor, it
  would invert the declared one again. The finding `invert_ignored` tells the user to untick
  it. A manual entity keeps honouring the option.
  A grid source with a `stat_rate` and no import meter (a power-only connection, allowed
  since 2025.11) is read; an export meter alone is still skipped. A `device_consumption`
  entry may carry a `stat_rate` too: it is the device's sub-meter, unless the guessed sensor
  is in `excluded_submeters` or `teachers`, where the user's choice was made on the guessed
  one (the declared sensor would otherwise be subtracted behind it).
- The grid meter drives the timeline: one sample per grid reading. Other series are
  piecewise constant (Home Assistant records a state when it changes).
- **House meter** (#97, `house_entity`, only by hand: the Energy dashboard has no such
  source). A meter downstream of the battery and the inverter drives the timeline instead
  and gives `Sample.house`; grid, PV and battery are held at its readings (as the
  sub-meters: 5 minutes, then 0) and only feed the totals, `Sample.pv` for the night
  threshold, and the peaks' breakdown. Meters polled at different instants (a cloud
  battery, a late inverter) then make no false step, so the solar doubt (§ 4.2,
  `hold_doubtful` / `SolarHold`) and `slow_solar_meter` are off; an unknown PV no longer
  makes the house unknown. For the same reason the live detector marks no step `pv_moved`
  (§ 9). What reads the curve after the detector (the small uses, the cold appliances,
  § 4.12–4.14) reads this one unchanged; the night threshold and the cold appliances' quiet
  hours still follow the production, although it no longer disturbs the curve (kept as it
  is: lifting it is a separate, measured change). The reactive power (§ 4.15) is the grid
  meter's while the steps are the house meter's: it is not read (`quality.reactive`:
  `usable` false, `reason: "house_meter"`). The meter must sit upstream of every sub-meter
  subtracted from it; nothing can check that. `derive()` still needs a grid power sensor
  (`no_grid` otherwise), and drops a `house_entity` absent from the states
  (finding `unavailable`), back to grid + PV + battery. `SampleBuilder` follows the same
  rule (the night and live samples stay equal, tested).
- **Unavailable sources**: PV keeps its last value for 5 minutes, then counts 0 if it was
  already near zero (night, ≤ 50 W) and *unknown* otherwise (an inverter timeout in daylight
  must not create a multi-kW fake step); samples with unknown PV have no house value. Sub-meters
  and the battery keep their last value for 5 minutes, then count 0.
- These rules are applied to one grid reading by `sample_at`, shared by the nightly
  `build_samples` and the live `SampleBuilder` (§ 4.11).
- The grid and the solar meters do not report together: a sample whose solar value is about
  to move is not trusted by the step detector (the *solar doubt*, § 4.2). The samples
  themselves, the curve and the energies are unchanged.
- A sample keeps what each sub-meter took out of the residual (`Sample.subs`): a sub-meter does
  not report with the grid meter, and § 4.12 finds the steps that leaves.

### 4.2 Steps (`steps.py`)

An appliance switching is a **step** in the residual load. For each reading that jumps by at
least 60 % of the threshold, the median of the readings in a window before and after is
compared; a difference of at least `step_threshold_w` (300 W) is a step. Windows are 20 s or
3.1 × the meter's median reporting interval, whichever is larger (at least three readings per
side), which makes the detector robust to single-sample spikes (motor inrush, meter noise)
and adapts it to meters reporting every 1 s to 60 s. Neighbouring candidates of the same sign
are merged, keeping the largest.
The live view (§ 4.11) runs the same detector on a stream (`StepStream`). The steps left by
sub-meters that do not report with the grid meter are then marked (§ 4.12).

**Silence of the meter** (#149, add-on 0.35.0, `level_before`). Home Assistant records a
reading when its value changes, and some meters drop readings: the curve can stay without a
reading for longer than the window while the load is steady (a contributor's 15 s meter
says nothing for one to three minutes several times a day, often right after a large rise).
The window before the reading that ends such a silence is empty, and that reading was not
judged at all: an appliance that stopped during the silence left a rise with no fall, and
never paired. The level before that reading is now the one that **held through the silence**,
as a state holds until the next one:

- the last reading before the silence, when the level changed at that reading: it stands out
  of the readings of the window before it by more than `SILENCE_K` (4) times their robust
  spread, or it is alone (the meter went silent right after a rise: the detector made a step
  of that rise from this one reading, and the fall is measured from it too);
- else the median of that window with it: one reading of a noisy level (a hob that swings by
  several hundred watts every few seconds) tells less than all of them, and taken alone it
  made a false step at the end of the silence on the reference installation.

The step is **dated at the reading that ends the silence**: the change happened at some time
in it, no later, and the whole engine holds a reading until the next one (the energy of the
curve too). This holds for a silence of at most `SILENCE_S` (300 s, the time the other meters'
values are held); past that it is a hole in the data (a restart, a meter offline) and no step
is made of what changed in it, as before. Nothing changes where a window has a reading, so a
meter without silences longer than its window (20 s, or 3.1 reporting intervals) gives the
same steps, byte for byte; the night threshold, the adaptive threshold (every reading is
measured, those after a silence too) and the live stream use the same level, so the live view
still confirms the steps of the night (it shows the provisional step at the first reading
after the silence).

Measured (2026-12-04, after the changeovers below). On the contributor's 10 days (house
meter alone): 2 116 steps against 2 102 and 15 more uses, each a rise that had no fall. On the
dishwasher nights of #131, the 2.2 kW burst that follows the first heating (22:38 to 22:40,
its rise comes from the changeover, its fall from the silence) and the second heating
(2.26 kW from 00:33 to 00:37) are uses; a heat pump's morning of 3 h 40 is one use (460 W:
its stop was in a silence), and a 2.27 kW heating of 13 minutes opens a candidate cycle.
One candidate cycle goes: its low phases were that heat pump's power, now a use of its own,
and what is left of it is a lone heating. On the reference installation (15 days,
the add-on's configuration; one silence of 6 h 48, a hole, and 41 of 47 s to 5 min, 15 s
meter): 2 steps more out of 3 940 and 2 low ones, which make two uses more, both real pulses
of a hob (0.76 and 1.5 kW for a minute); the benchmark (§ 8.11) gives the same scores for
the measured devices, the television and the dishwasher's cycles, 263.1 steps a day against
262.9, and 9.96 kWh against 9.98 for one cold appliance. Its first configuration (8 days, no
adaptive threshold) gives the same result, byte for byte.
Limits: the sub-meters' echoes (§ 4.12) and the reactive power (§ 4.15) are not measured on
a step that follows a silence (they need readings in the window before it); a silence of
more than 5 minutes still hides what changed in it; and the use is counted up to the end of
the silence, so up to its length too long.

**Changeovers** (#150, `changeover.py`, add-on 0.34.0+). The medians that make the detector
deaf to a single reading also hide a load that stops a few seconds before another starts: a
dishwasher ends a 1.5 kW heating and switches a 2.2 kW element on six seconds later, a meter
reporting every 15 s shows one low reading between the two levels, and the detector reports
the **net** change, +0.7 kW, dated in the dip (two steps of any size when the meter then stays
silent: the window after holds the dip and one reading). None of the three steps pairs (§ 4.5):
the heating never ends, the burst ends three times bigger than it began. So, in the nightly
analysis, the readings around each step of the fixed thresholds are searched for a **dip**
(`split_changeovers`, called by `report._detect` right after the detector, before the
sub-meters and everything else read the steps):

- a run of readings shorter than the merge window (the next reading less than `merge_s` after
  its first one): longer, the detector tells the two steps apart;
- the load is **steady** on both sides: the readings of the detector's window before the dip,
  and after it, stay within half the step threshold of their median, the level of that side;
- every reading of the dip is at least `step_threshold_w` under both levels;
- the two levels differ by `step_threshold_w`: the same load switching off and on again
  leaves the level where it was, and no step;
- an on-step of the size of the fall into the dip (the pairing tolerance, 25 % or 60 W) came
  in the 6 hours before: a load that was running stops there. A low reading that stops
  nothing (a meter glitch next to a real step) is left alone.

The detector's steps dated in the dip are then replaced by the two that happened: an off-step
at the first reading of the dip (level before → dip) and an on-step at the first reading after
it (dip → level after). The pairing does the rest: the heating is one use that ends in the
dip, the burst a short use of its own, as the same element's later bursts are. Splitting
rather than absorbing the burst into the heating was chosen because it is what the readings
say (the level falls back to where it was before the heating), because the two powers differ
(one use has one power: a 1.5 kW use carrying a 2.2 kW tail would move the signature's power
and its energy), and because the cycles (§ 4.9) then read the heating at its own length and
power: it is the anchor of a candidate, the burst a short use of heating power next to it, as
a kettle would be.

The steadiness is what keeps the rule away from the loads the detector already reads in its
own way: a hob modulating, a thermostat's bursts (§ 4.5), an oven's pulses (§ 4.18), a motor
starting up have no steady level on one side of their pauses, and keep their steps as they
were. On the reference installation (15 days) four changeovers are found: its multi-phase
cycles are unchanged and one more run of its measured pump is found whole. On a contributor's
house (9 days, a meter reporting on change) four are, all at the end of a dishwasher's first
heating, which becomes a use on each (it was on none), and nothing else in the reports
changes. The live view (§ 4.11) does not split them: it
shows the net step, and the night reads the two.

**Night threshold** (#77, `night_step_threshold_w`, empty by default). On a solar
installation, a lower threshold also finds false steps in the daytime: the PV and grid meters
drift slightly apart while the sun is up, and most of those artefacts do not coincide with a
PV jump. So the lower threshold applies only where PV produces nothing:

- candidates are looked for with the lower of the two thresholds (jumps of 60 % of it);
- a step of at least `step_threshold_w` is always kept, as before;
- a smaller step, of at least `night_step_threshold_w`, is kept only when the PV production
  is known and its median stays below 20 W in `[t − 60 s, t)` and in `[t, t + 60 s)`
  (`steps.pv_quiet`, on the `Sample.pv` values of the day; `report.find_steps`).

Small candidates are judged before the merge, so where PV produces the steps are exactly
those without the option. The option has no effect without a PV meter
(`AnalysisConfig.low_step_threshold()` is None), nor when it is not below the step threshold:
the analysis is then byte-identical. The offline comparison that chose this rule (against a
lower threshold everywhere, and against dropping only the steps where PV jumped) is in issue
#77.

**Noise-adaptive threshold** (#88, `adaptive_threshold`, off by default). The fixed
thresholds were chosen for the worst hour of the curve, a cloudy midday, and apply at 3 a.m.
too. On the reference installation the noise of the residual load (the robust spread of the
detector's own statistic, § 4.7 `quality.meters`) is about 3 W from midnight to 5 a.m., 12 to
16 W in a calm morning or afternoon, 25 to 55 W under the midday sun, and above 100 W in the
hours where a thermostat cycles; a freezer's steps (+81 W on, −74 W off, medians at night) are
twenty times the night noise and were never found. With the option on:

- every reading is measured (`d`, the difference of the medians after and before it), not
  only those that jump, and a `NoiseTracker` keeps the **noise** around it:
  1.4826 × the median of `|d|` over the readings of the last 30 minutes (`NoiseConfig.window_s`).
  A median does not see an appliance that switches (a few readings in thirty minutes); it
  rises when the sky changes or when something cycles for half an hour. It is causal: it
  needs nothing after the reading's own window;
- the adaptive threshold is `max(40 W, 4 × noise)` (`floor_w`, `k`); it is not known before
  30 readings (`min_readings`);
- the steps of the fixed thresholds (the step threshold, and the night threshold where PV is
  quiet) are found **exactly as with the option off**: same candidates, merged among
  themselves only (`StepMerger`);
- a change the fixed thresholds do not keep is a **low** candidate when it is at least the
  adaptive threshold, under the fixed one that applies, and its reading jumps by 60 % of the
  adaptive threshold (`low_candidate`). Low candidates are merged per direction (the largest
  of those closer than the merge delay), and one within the merge delay of a candidate of the
  fixed thresholds of the same direction is a part of that step and is dropped. The result is
  a `Step` with `low = True`.

So the fixed thresholds are an upper bound: where the curve is noisy (four times the noise
above them) nothing is added, and the option never removes nor changes a step. The night
threshold no longer has to be lowered to see small appliances; it keeps one role, deciding
which steps are *not* low and so reach the review as before.

**Small uses** (`report.small_uses`). What the low steps make is kept apart from everything
else: `analyze` gives the steps of the fixed thresholds to the switched loads, the cycling
sessions, the pairing, the bursts, the cycles and the signatures, as without the option (the
report is then identical, field for field, apart from what follows). Afterwards:

1. the low steps a sub-meter's misaligned reports left are marked `explained_by` it, as the
   others were (§ 4.12), in a pass of their own on a second `SubmeterEchoes` fed with copies
   of the other steps, so that what explains those does not change (a 70 W appliance on a
   plug that reports late leaves ±70 W steps in the residual load);
2. the low steps a **switched load's transition** makes are marked `explained_by` that load
   (#99, `known.explain_low_steps`): a relay driving a 100 W pump leaves a low step each time
   it switches, which the installation already knows. The rule is the one of the other steps
   (§ 4.3): the largest free step of the right sign within 30 s of each transition, kept when
   its size agrees with the load's power within 20 % (or 20 W). That power is the one the
   steps of the fixed thresholds gave when they measured the load (one just above the step
   threshold, some of whose edges fall under it: same polarity too); for a load they never
   saw it is the median of the low steps at its transitions, in the polarity more of them
   agree with (`auto_polarity`). A step a sub-meter explained stays that sub-meter's, and an
   operation-state load (run mode, § 4.3) marks none, as it marks no other step;
3. the low steps left, and the steps of the fixed thresholds nothing used, are paired
   (`pair_steps`, sizes within 25 % or 20 W), a pair needing at least one low step;
4. the pairs are validated on the load like any use (§ 4.5).

The steps of a switched load are only **left out**: the load itself (`known_loads`: its
power, its matched transitions, its on-periods, its energy in the curve) is still what the
steps of the fixed thresholds make of it, so a load that only shows in the low steps keeps a
power of 0 and no energy. Measuring it from its low steps would move energy from *other* to
the switched loads with the option on, on the strength of steps that are kept or not with
the noise of the hour (an on-period counts when one of its edges is seen): left for when
the low steps are trusted for more than a list.

On the reference installation (§ 8.11) nothing moves: its two switched loads draw 0.9 and
1.8 kW, both measured by the fixed thresholds, and none of the 35 low steps found within
30 s of one of their transitions over the 8 days (50 to 200 W) has their size, so none is
explained and the benchmark is equal figure for figure (41.9 small uses a day before and
after). The rule is exercised by the synthetic days of `tests/test_switched_low_steps.py`
(a 100 W pump on a relay next to an 80 W fridge, in either polarity; the same pump as a
regular cycle, which the cold appliances would otherwise learn).

Since add-on 0.19.0 (#110) the pairing comes **after** the cold appliances (§ 4.13), without
the low steps their detected and completed runs took, and starts with the long small uses
(§ 4.14): a pair of half an hour or more must be supported by the level of the curve.

They are reported as `small_uses` (`{start, end, power_w, on_w, off_w}`: a compressor starts
higher than it stops) and, but the long ones that came back (§ 4.14), never reach
`activations`, the daily signatures, the registry, the review, the curve's breakdown nor the
statistics: on a real curve there are tens of them a day
(42 on the reference installation), most of them unnamed small loads, and naming them one by
one is not the point. Their steps are the input of the cold-appliance detector (§ 4.13,
#89), which proposes only the regular groups.

How the parameters were chosen (reference installation, 8 November days, the freezer hidden
and scored without the registry, § 8.11; 110 cycles of ~64 W):

| | Cycles found | Detections right | Small uses a day |
|---|---|---|---|
| `k` = 3 | 64 % | 70 % | 54 |
| **`k` = 4** | **52 %** | **82 %** | **42** |
| `k` = 5 | 43 % | 82 % | 36 |
| `k` = 6 | 34 % | 96 % | 31 |
| window 15 min (`k` = 5) | 46 % | 76 % | 34 |
| window 60 min (`k` = 5) | 36 % | 89 % | 36 |
| floor 30 W / 50 W (`k` = 5) | 43 % / 43 % | 83 % / 86 % | 37 / 34 |

`k` = 4 is the lowest value that does not cost precision. The floor does not matter on this
curve between 30 and 50 W (the night noise is 3 W, so the floor is what applies at night):
40 W is half the smallest step looked for and ten times the night noise. A second, shorter
window that would let the threshold rise within minutes was tried (5 to 15 minutes, the
higher of the two noises): it lost a quarter of the cycles found for the same precision, so
the single window is kept. Relaxing the 60 % jump rule for low candidates gave no steady gain
either. With `k` = 4, by night (no solar production) 56 % of the cycles are found and 92 %
of the detections are right; in the solar hours 45 % and 50 % (8 detections). The cycles
missed are those whose step meets a larger one, falls in an hour where the noise is high
(an evening of cooking, a thermostat cycling), or whose reading does not jump by 60 % of the
threshold; a detection often covers two cycles (an off-step missed, the on-step paired with
the next one). The cold-appliance detector (§ 4.13) finishes that job. On synthetic noise alone, a day whose solar hours
have 40 to 90 W of noise keeps one false low step every other day (against more than 100 at
a fixed 40 W) and none finds a partner to make a use (`tests/test_adaptive_threshold.py`).

The live view runs the same rule (§ 4.11). Limit: the noise is that of the last 30 minutes,
so the threshold follows a sudden change of the noise with a delay (about half the window).

**Solar doubt** (#86, `steps.SolarHold`, always on with a PV meter). The house load is
grid + solar, two meters that do not report together. When a cloud passes, the grid reading
moves at once and the solar reading comes later: a step appears, then cancels itself. On the
reference installation (8 November days, a grid meter every 15 s or faster, a solar meter
every 6 s that skips readings), half of the daytime steps of 300 to 600 W were such
artefacts. So before the detector sees them, the samples whose solar value is in doubt are
set aside:

- the **doubt** of a sample is how far the next different solar value of the samples is
  from its own, when that value comes within 60 s (`PV_LATE_S`): the production may already
  have been there, and the load with it. No doubt while the production is below 20 W
  (`PV_QUIET_W`), nor when it does not change within the minute;
- a sample whose doubt reaches half the step threshold (`SOLAR_DOUBT`) is not trusted: the
  detector gets the level before the doubt instead, the median of the last three trusted
  samples, for as long as the doubt lasts;
- so a cloud that the solar meter tells late gives no step, and an appliance that switched
  meanwhile gives one step with its real size, at the first trusted sample (a few seconds
  to a minute late).

Why this rule and not another: a solar value held for a long time is usually not stale,
since Home Assistant only records a value that changed (on the reference installation the
value changed by 10 W or less after 86 % of the silences of more than a minute), so an age
limit would discard good data; only the next value tells. Dropping the steps that the
doubt can explain (first prototype) left their partner steps orphan (the off-step of an
appliance dropped, its on-step then paired with another appliance), where holding the level
judges the step from both sides of the doubt. And a test on "the solar value moved by the
opposite amount within 3 minutes" is not sharp enough: with the solar series shifted in
time (a placebo), it fires on 28 % of the daytime steps of 300 to 600 W, against 32 % in
place. The mean lag between the two meters was measured too (3 to 6 s on the reference
installation): shifting the solar series by it changes the roughness of the load by 4 %, so
it is not done.

`report.find_steps` runs `hold_doubtful` on the residual and the `Sample.pv` of the day, then
the detector as before; without a PV meter nothing runs and the analysis is byte-identical.
The report's `quality` gets `solar_held` (the samples set aside) and `solar_interval_s`
(§ 5, finding `slow_solar_meter`). On synthetic cloudy days (`tests/synth.cloudy_day`: 78
cloud edges a day, a solar meter every 30 s) the ~105 false steps a day become none, and the
switches of appliances turned on within 20 s of a cloud edge are found in 99 % of the cases
(222 of 224 on 6 days; 65 % before, the cloud changing the size of the step; 95 % with a
solar meter every 60 s). Limits: a solar meter that needs
more than 60 s to tell a change (finding `slow_solar_meter`), or whose values are themselves
late by more than a few seconds (a meter every 30 s whose values are 15 s old leaves 3 false
steps a day of 160 on the same days), and the reverse case of a grid meter slower than the solar meter.

Other users of the threshold: switched loads (§ 4.3) keep `step_threshold_w` in their
tolerance (`max(20 %, threshold / 2)`), so their matching does not loosen; teaching
(§ 8.6), the self-test (§ 8.7) and the labelled examples (§ 8.9) do not track an appliance
(`recognisable` false, `too_small`) below the smallest fixed threshold that applies
(`smallest_step_w()`: the night one with a PV meter).

**Too low for the whole-house curve** (#88). Whether the curve can show an appliance at all
is no longer said from the configured threshold but from the measured noise: each report
carries `quality.meters.visible_w`, the smallest step its curve can show at its quietest
(`max(40 W, 4 × noise)` with the lowest of the noises measured apart from and during the solar
hours, `quality.meter_quality`), and the service takes the median of the last 14 reports
(`quality.visible_w`). `groundtruth.learn` sets `visible` on the learned signature: true at or
above the fixed threshold, and under it when the power reaches `visible_w`; before any report
has the figure, `visible` is `recognisable` (the former verdict). So a 70 W freezer on a quiet
curve is `recognisable: false, visible: true`: the panel says that the curve shows it but that
appliances this small are not tracked yet, and keeps "too low for the whole-house curve" for
those under the noise. `recognisable` still decides what is taught and self-tested, since the
small uses do not reach the registry. The labelled examples (§ 8.9) follow the same rule
(#100): an example under the fixed threshold with no activation is `small_untracked` at or
above `visible_w` and `too_small` under it, or before any report has the figure.

### 4.3 Switched loads (`known.py`)

An appliance driven by a Home Assistant entity without its own power sensor (a water heater
on a relay, a radiator on a pilot-wire relay). The entity tells *when* it may run; the steps
tell *whether* it drew power (a hot tank's thermostat may be open) and *how much*.

1. On-periods are the intervals in one of `on_states` (unavailable states do not end a period).
2. Near each transition (± 30 s), the largest free step of the right sign is a candidate; the
   **power** is the median candidate size (falling back to the power learned on previous days
   when there is no transition that day).
3. Candidates within 20 % (or half the threshold) of that power are kept and marked as
   explained; an on-period counts only if it started or ended with such a step.
4. **Automatic polarity**: the opposite states are tried too, and the polarity confirmed by more
   steps wins; the report then says `inverted: true`. A pilot-wire radiator heats while its
   relay is *off*. Turning a load over needs **real evidence** (#214, add-on 0.62.0+): at
   least two of the switch's changes confirmed by a step (`FLIP_MIN_MATCHED`), and at least
   half of all its changes of the day (`FLIP_MIN_SHARE`). One step that happens to fall next
   to one change is none: the load would be held on for as long as the switch stays in its
   usual state, at the power of another appliance.
5. **The state the history starts in is not a change** (#214, `known._initial`). Home
   Assistant gives the state at the start of the window (`start - context_s`) first; so is
   the first state known after an unavailability the history starts in. An on-period that
   begins there has no start to look a step at (it is kept only when it *ends* with a
   confirmed step), and it does not count in `transitions`. A switch that never changes in
   the day, or whose only edges are `unavailable` blips, therefore learns no power, has no
   on-period and marks no step, in either polarity and whatever power was learned before.
   `analyze` passes the start of the histories down (`since`); a direct call without it
   counts every state as a change, as before.

   Before that, a switch that stayed `off` for the whole day while some appliance started
   within 30 s of the start of the history was found inverted on that one step (`transitions`
   1, `matched` 1) and on for 24 h at that appliance's power: it took the whole `other`
   energy and the cold appliances' with it, hid the day's small uses, and the registry
   learned a power for it. On the reference installation one day had a water heater turned
   over on one matched change of two (0 in its own polarity: the tank was hot), on for
   10.4 h at the 610 W of another appliance.

Switched loads are resolved first, so their steps are never reused as anonymous activations.

**Operation states: measured over the run** (#79, `known.resolve_state_load`). A connected
appliance's operation state (`run` / `stop`, a `sensor` entity, usually of the `enum` device
class) bounds its whole cycle, but the appliance may have no step at all: a heat-pump dryer
rises by ~400 W over three minutes, close to the threshold; a dishwasher starts with its pump
and heats 20 minutes later. A step at the transitions measures nothing, or the wrong power for
the whole cycle (2 kW × 3 h). So a switched load whose entity is a `sensor`
(`SwitchedLoadConfig.measure`, overridable with `mode`) is measured from the residual load
over each run, after the relays (their power taken out):

1. Runs: the on-periods, joined across pauses shorter than 10 min (`max_gap_s`), of 1 min to
   8 h (`max_run_s`: longer ones have too much else in them).
2. Baseline (`baseline_w`): the readings of the 20 minutes before the start and of the 20
   minutes after the end (after a 2-minute skip, a ramp down), without their highest 20 %
   (a kettle next to the run), averaged; when the two sides differ by more than 150 W, the
   lower side (something else ran on the other). A trimmed mean rather than a median: a fridge
   cycling at 40 % duty is part of the background during the run too, and a median of short
   windows lands on its on or off level (18 % low on the synthetic dryer).
3. Each run's profile is `max(residual − baseline, 0)`, piecewise constant; a run under 50 W on
   average (a delayed start) does not count. The load's `power_w` is the median of the runs'
   mean powers (the registry's memory and the typical power sensor); `matched` counts the
   transitions of the counted runs, so the registry learns it like a relay.
4. The curve uses the profile minute by minute (`KnownLoad.energy_ws`, `power_at`), first, as
   for every switched load. Such a load is **transparent** to the detection (`claims` false):
   it marks no step and `find_cycles` does not take its power out, so the appliance's own
   activations and cycle candidates still exist (its signature can be learned and validated;
   in the curve they get what the load left, normally nothing). No automatic polarity: an
   operation state's other states are not "on".

Relays (every other domain) are measured from their steps exactly as before: the analysis of
a day without operation-state loads is unchanged. A relay that switches during the run is not
counted in it (its power is taken out first).

**Counted once** (#130, add-on 0.41.0, `known.settle_runs`, `report.settle_known`). Being
transparent, such a load had everything the house drew during its run **and** the uses the
curve found meanwhile were uses of their own: its heatings (a signature proposed in the review,
of an appliance already known) and whatever else was used. The curve capped the totals (the
load first), but the uses, the day's signatures and the registry held the energy twice. Once the
step engine has the day's uses (cycles recognised), and before they are clustered, the runs are
settled:

1. *Whose use.* A use is **inside** a run when it starts and ends within it, 2 minutes allowed
   on each side (`inside_margin_s`: the state is reported late, the load ramps down). One that
   starts before the run or goes on after it is another appliance's, whole: never half-claimed.
   A use inside is the load's **own** when it agrees with its `Envelope`
   (`SwitchedLoadConfig.envelope`, `known.own_uses`): a recognised cycle of a linked signature
   or within the match distance of its cycle; a use of one of its levels (15 %); a steady use
   that starts within 5 minutes of where its cycle heats, lasts 0.5 to 2 times that heating and
   draws that heating's power or more (another programme heats harder, or something started in
   the same reading); a use of the power of one of its heatings (15 %), the nearest to where the
   cycle puts them first, for at most twice the cycle's heating time (an oven of that power is
   not a third heating). A use inside the runs of two loads goes to the one known to draw it
   (the shortest run first).

   **Without an envelope** (#166, add-on 0.45.0, `known.like_run`): the first runs, or an
   appliance whose runs never agree. Until 0.41.0 every use inside the run was its own (the
   state says the appliance runs, nothing says what else does): nothing was counted twice, but
   an appliance on a plug used during a dishwasher's run disappeared in it. Now the run itself
   is the reference. It is measured (`measure_run`) on the load without the uses that are surely
   not its own (those that cross its bounds, those a known load took), and a use inside is the
   load's own when:
   - its power **makes up the run**: the uses inside of that power (`alike_tol`, 15 %) hold at
     least `own_share` (a quarter) of the energy of the run (`run_shares`). The two heatings of
     a dishwasher hold 36 to 100 % of its runs on the reference data; a use of a plug's
     appliance or a kettle, under 10 %. The single use that is a steady appliance's whole run
     holds all of it;
   - or it draws no more than the **level** of the run (`level_tol`, 25 % allowed): what the run
     holds at least half of its time **besides the uses found in it** (`_level_w`). The steps of
     a heat-pump dryer are under its level. The uses are left out of the level because at a busy
     hour they are most of what a short run shows (a 76-minute run at lunch time: 1260 W with
     them, 440 W without, and a 700 W plug appliance in it).

   A recognised cycle is judged on its share alone. The others stay uses and the run is measured
   without them (step 3), as with an envelope. A use that looks like the runs of two such loads
   goes to the one it weighs the most in. Why not the registry ("a signature seen outside the
   runs is another appliance's"): after two weeks the reference registry has a signature every
   100 W or so, the dishwasher's 2 kW included (kettle, oven), so it tells nothing. Why not
   "a power seen twice in the run": a hob cycling next to the dishwasher repeats more than its
   heatings do. Limits: a long use that weighs a quarter of the run is taken (an oven for a
   quarter of an hour), as is a use of the power of the heatings; when the appliance is a small
   part of what the house drew during its run, its heatings stay uses (counted once all the
   same).
2. *The envelope* (`teaching.envelope_of`, set by the service on each analysis). The registry
   signatures linked to the appliance (after *Finish*: their ids, the template of a multi-phase
   one, the power of the others), and, while its state teaches (#142), what `learn` made of its
   runs so far once `ENVELOPE_MIN_USES` (2) of them agree: one run may hold a neighbour's use.
   The ground truth it is learned from is measured apart (`day_state_truth`, on the report's
   curve), so the envelope does not feed itself.
3. *Measured again.* Each load is measured (`measure_run`, baseline and excess) on the residual
   load **without the uses that are not its own**: a neighbour just before or after the run no
   longer raises its baseline, one during the run is no longer in it. A run under `min_w`
   without them is no longer a run (its uses stay uses).
4. *Two loads at once.* Each one's excess held the other. The run that started last is measured
   first: what the other drew just before it started, besides its own uses (`_level_before`),
   is taken out of the load it is measured on for as long as the other runs, so its two
   baselines agree; its profile (besides its own uses, already out) is then taken out of the
   load the others are measured on.

An own use is not an activation: it is in no signature, in no registry count, and is reported
in `own_uses` (`load`: the entity). The candidate cycles (`cycles`) are untouched, so the
registry still learns the appliance's template and the state learning is still validated by
what the curve finds: for a multi-phase appliance the candidates near its template, for the
others the own uses of its signature (`groundtruth.detections(own=…)`). After *Finish* the
appliance has its state and its signature: inside a run the recognised cycle is the run (an own
use), outside the runs the state covers (the integration down) it is found by the curve alone.

Limits. A use of the power of one of its heatings during the run is counted in it (bounded by
the heating time). What the curve did not find as a use (a slow ramp, a load under the
threshold) stays in the run, as a low load next to a multi-phase cycle does (§ 4.9). With no
envelope, the appliances used during the run are in it. Two loads at once are told apart by
what each drew before the other started: a first approximation when both vary.

*On recorded days* (two weeks, a dishwasher and a heat-pump dryer followed by their state,
`--learn-state`): 46 uses are the loads' own; the uses found during the runs carry 11.5 kWh
instead of 21.8 next to 18 kWh of loads; the registry signature made of the dishwasher's
heatings goes from 20 uses (9.2 kWh) to 7 (3.7 kWh, the other appliances of that power); the
dishwasher's evening runs are unchanged (0.87 to 1.09 kWh), a run with cooking next to it
goes from 1.28 to 1.03 kWh, and a run started during the dryer's from 0.90 to 0.98 kWh while
the dryer's stays at 1.0 kWh. The hidden sub-meters' scores and the cycle truth are unchanged.

**Variable loads** (#16, `SwitchedLoadConfig.variable`; `switched_loads[].variable` in the
settings, `variable` on an appliance's switched-load source). An EV charger or an inverter
heat pump whose entity tells when it runs (a charging state, a compressor's binary sensor, a
relay) but whose power varies while it runs: measured from its steps, its modulation (a
charge that follows the sun from 7 to 4 kW and back) would be paired into uses of nothing
real, which reach the review as questions. Declared variable, it is measured like an
operation-state load (mode `variable`, `known.PROFILED`): over each run, its profile above
the baseline around it, runs up to 12 hours (`variable_max_run_s`: an overnight charge), the
relays' power taken out first. Unlike an operation state it **claims its steps**: every
free step within a minute of one of its runs (`variable_margin_s`, `known.mark_inside`), and
with the adaptive threshold every free low step within a minute (`explain_low_steps`), is
`explained_by` it, so nothing of its modulation is paired, becomes a signature or reaches the
review; and its power is taken out of the multi-phase candidates and of what the variable
blocks (§ 4.17) look at (`claims` true). The report says `mode: "variable"` with `runs`. A
use of another appliance inside one of its runs is counted in it (its steps are claimed
too); outside its runs everything is as before. Without a variable load the analysis is
unchanged.

### 4.4 Cycling sessions (`activations.py`)

Some loads switch on and off every few tens of seconds at the same power (an induction hob at
medium power, an oven thermostat). Pairing these steps one by one would produce dozens of tiny
"appliances", so they are grouped first: alternating up/down steps of at least 600 W, within
20 % of the running median size, at most 120 s apart, at least 6 steps. A session has a power,
a duty cycle, a cycle count, a median on-time and period. When another appliance switches at
the same instant as a cycle, the meter sees one combined step (e.g. +1.4 kW hob + 2.8 kW oven);
that step is split, the cycle's share joins the session and the remainder becomes a new step
that can be paired with the other appliance.

### 4.5 Pairing and validation (`activations.py`)

- Each off-step closes the open on-step **closest in size** (within 25 % or 60 W), not the most
  recent one: with several loads on, the off-step of a kettle must not close the water heater
  that started before it. Ties go to the most recent. Open on-steps older than 6 hours are
  dropped.
- **No pair across a minute where the load is off** (#184, add-on 0.53.0+;
  `LoadLevel.absent`, the `level` of `pair_steps`). An on-step is not a candidate for an
  off-step when, in a whole minute between the two (the minutes of the two steps apart), the
  load above the base holds less than **half** the pair's power (`ABSENT_SHARE`; half and
  not more, as for `_Load.absent` of § 4.9 point 12: a minute's mean moves with the noise
  and with the base). The case, on the reference installation with nothing declared: 770 W
  on at 09:56 and off at 09:59:59, the house 130 W above its base at 10:00. Two on-steps of
  that size from 09:15, whose off-steps were not seen, were still open: the off-step of
  09:59:59 (−753 W) was closer in size to one of them (+737 W) than to its own (+789 W),
  that pair of 45 minutes was dropped by the validation (below), which frees the steps but
  pairs nothing again, and the on-step of 09:56 was closed by an off-step of another
  appliance at 10:57. The validation let that one through: an hour with one minute off is
  far from its 10 % of low readings. With the level, the pair of 09:15 is refused **when it
  is chosen**, so the off-step takes its own on-step (09:56 → 09:59:59), and the later
  off-steps theirs (10:46 → 10:52, 10:54 → 10:57, each visible on the curve).
  - The level is read on the points the detector read (a late solar reading set aside,
    #86), in minutes, a minute without a reading holding the last one. On the raw curve,
    30 s of a production the solar meter had not reported yet lowers a minute's mean by
    most of a pump's power: measured, a pump of 950 W lost its run of 4 h 30 that way.
  - The switched loads and whatever else runs are **not** taken out: they only raise the
    level, so the test can miss a wrong pair (another load running where this one was off),
    never refuse a load that is there. An absence is final for an on-step (every later
    off-step spans the same minute): it stays unpaired, as any step without its match.
  - Not applied to the small uses of the adaptive threshold (`small_uses` has its own test
    of the level, `pair_ok`; half of 60 W is within what the base estimate is off by:
    measured again in #231, § 4.14). The live view's pairing applies it since add-on
    0.55.0 (§ 5.1, #189).
- **The steps of a dropped pair are paired again** (#189, add-on 0.55.0+; `paired_uses`).
  The validation (below) frees the two steps of a pair it drops; until 0.55.0 nothing
  paired them again, and a short use was lost with a wrong pair: its off-step had gone to
  an older on-step closer in size, where the curve still held more than half that power
  (so the level above said nothing) and less than the validation asks. `paired_uses` pairs,
  validates, and pairs again the steps left, at most `PAIR_PASSES` (4) times, until a pass
  makes nothing new.
  - **An off-step of a dropped pair only takes an on-step more recent** than the one it
    was dropped with (`refused` of `pair_steps`). The load was not there from that on-step
    to the off-step, so it was not from an earlier one either; a longer span would pass
    the validation only because its low readings weigh less in it. Measured without that
    rule: an off-step of 488 W dropped with an on-step 4 minutes before it took one
    93 minutes before, across a hob's cycling that held the curve up, and that use hid a
    small use of five hours. With it the later passes make short pairs: on the reference
    days (the add-on's configuration) they add 31 uses and replace 3, 28 of the 31 under
    15 minutes and 16 under a minute, an on-step and an off-step of the same size (462 W /
    −461 W 17 s apart, whose off-step had gone to an on-step of 462 W three minutes
    before). In a busy hour a pair of 17 minutes
    (+606 W, the rest of a hob's combined step, and −464 W) was made although the curve
    comes back to its level in between, another use holding the low readings up; the
    level of a long small use is unknown under it, and one of five hours was no longer
    found: since add-on 0.56.0 the validation drops it (net of the surer uses, #198,
    below). Another long small use, of an hour and a half at 93 W, goes with a right pair: a
    burst that joins its series makes the cycling use start eight minutes earlier.
  - **An on-step of a dropped pair only takes an off-step earlier** than the one it was
    dropped with (#200, add-on 0.57.0+; `ended` of `pair_steps`): the rule above,
    mirrored. The load was not there from the on-step to that off-step, so it is not to a
    later one either, and a longer span passes the validation only because the readings
    that refused the pair weigh less in it. Together: a step of a dropped pair only takes
    a partner **inside the span it was dropped with**; a step that was in no dropped pair
    pairs as in the first pass (the pump's run of 2.6 kWh above is such a pair: an on-step
    left alone by the first pass and an off-step freed from an older on-step).
    - The case, on the reference installation: +417 W and −511 W seven minutes apart,
      dropped net of a use of 333 W (#198). The on-step then took an off-step of −481 W
      2 h 35 later, across a lunch: the two steps differ by 0.61 of the tolerance (a
      "sure" pair), and the readings stay 3.6 times its power above the base, held by the
      other uses of the lunch. Where it overlapped a use of 495 W (+498 / −492 W, 1 h 25),
      the uses of one power checked together (#107) kept the long one, better "supported"
      alone, and dropped the other.
    - Tried and not kept: the rule only for the pairs the validation drops alone (first
      stage; the case is dropped by the third and is not caught); only for those dropped
      net of the surer uses (catches the case; the figures against the truths are the
      same as with every stage). The absence is as well founded for the three stages as
      it is for the off-step, so one rule for both steps. Judging a later pair net of the
      surer uses instead (the other idea of #200) comes after the check of the uses of one
      power: the use of 495 W would already be dropped.
    - Measured on the reference installation (15 days, the add-on's configuration, against
      add-on 0.56.0): the use of 449 W goes, the use of 495 W is back, and a pair of ten
      minutes at 1586 W that the sum with the long use had dropped; elsewhere 3 short
      uses go or are paired with another step, a use of 189 W of 66 minutes ends ten
      minutes earlier on another off-step, and one signature of long small uses is back
      (190 W, 4 uses). Every figure against a truth (pump, plugs, television, cold
      appliances, the dishwasher's cycles) is the same on all the benchmark's flag sets
      but one: with `--variable --pulses` the dishwasher's cycles are 9 right of 11
      again, as before 0.56.0 (9 of 10 there). The cycle too many is read on that lunch,
      around the pair of 1586 W; 0.56.0 lost it only because the wrong use of 449 W had
      that pair dropped. The synthetic evaluations of the cycles are unchanged to the
      last figure.
  - **All the pairs are validated together at each pass**, those kept before and the new
    ones: where two of the same power overlap and the load cannot carry both, the one the
    load supports best stays (the validation's own order), whichever pass made it, and the
    steps of the other are free for the next pass. Keeping the pairs of the first pass
    whatever comes after was measured too: the same short uses, and one pump run fewer
    found (a pair of the first pass over its start kept its on-step).
  - Measured on the reference installation (15 days, against add-on 0.54.0), each
    measured appliance hidden in turn. The add-on's configuration: the pump 11 of 15 runs
    found by its signature for 10 (14 detections, 13 right, for 13 and 12; energy 67 %
    for 62 %: one whole run of 2.6 kWh on a day where none was found), 26 right
    detections of 26 by the uses of its power for 24 of 24; a 676 W
    plug (5 runs): 5 of 5 right detections outside the solar hours for 4 of 4, and by its
    signature 23 detections for 20 with the same 3 runs found (17 % right for 20 %: three
    more short uses of other appliances of that power); the other 676 W plug (one run of
    4 minutes, not found) 18 detections for 15. The dishwasher's programme, the
    television on its test plug and the cold appliances: unchanged. The first
    configuration: the pump 6 of 8 runs for 5 (plain thresholds), 11 of 15 for 10. Nothing
    declared: the dishwasher 8 of 10 as before, its energy 59 % of the run mode's for
    60 %. With `--variable --pulses`: the pump 14 of 15 as before by the uses of its
    power (24 detections, all right, for 26). The long small uses (no truth) regroup:
    3.5 a day for 3.7, two signatures of four uses each (140 W, 190 W) fall under the
    uses that make one. The synthetic evaluations of the cycles are unchanged to the
    last figure. With the size tolerance halved in the later passes (measured, not
    kept) the wrong pair above is not made, and neither is the pair of the pump's run.
  - Measured on the reference installation (15 days, `tools/benchmark.py`, against add-on
    0.52.0). Nothing declared, the morning of the case: the uses are 09:56 → 09:59:59
    (771 W), 10:46 → 10:52 (786 W) and 10:54 → 10:57 (718 W) for 09:56 → 10:57 (766 W)
    and 10:54 → 11:47 (678 W). The add-on's configuration, each measured appliance hidden
    in turn: the pump 10 of 15 runs found by its signature as before (13 detections for
    12, 92 % right), 11 for 10 by the uses of its power whatever their signature
    (24 detections for 23, all right); the dishwasher's programme 8 runs of 10 for 7
    (8 right of 9 for 7 of 8, energy 95 % for 94 %); a television on a test plug the
    analysis does not know: the same 3 runs of 9, 22 detections for 24, their energy
    outside its runs 59 % of its own for 81 %; the cold appliances unchanged. The first
    configuration (fixed thresholds): the pump 6 of 8 for 5 by the uses of its power, the
    rest unchanged. One loss on both: the single run of a 676 W plug (4 minutes) is no
    longer "found" by the uses of its power; it was covered by a use of 800 W lasting
    3 h 37 made of an unrelated on-step and its own off-step (counted as a wrong
    detection), which is no longer made, and its own on-step is not a step. Three more
    days (December): a thermostat's bursts of 900 W, three of which were paired with one
    another's steps and dropped, are all paired and become one cycling use of 70 minutes
    (§ burst series); three long small uses of three hours that crossed it are no longer
    found (the level is unknown while a use is on), and with them 4 of the 19 freezer runs
    of 65 that the uses of its power covered. Synthetic evaluations of the cycles: eco
    programme (20 days, seeds 3–6) unchanged to the last figure; three appliances
    (60 days): seed 7 unchanged, seeds 11 and 13 one more cycle right each.
- **Validation** drops phantom pairings: steps from clouds (grid and PV are not sampled
  together) or from two unrelated appliances can be paired into a load lasting hours, during
  which the load falls back to the base. A low percentile (10 %) of the load during the
  activation must stay above `base + 0.6 × power`.
- **Overlapping uses of one power are checked together** (#107). The closest size may pair
  the off-step of one cycle of an appliance with the on-step of another, and each such use
  passes on its own while the house never draws their sum (six uses of 400 W at once under
  a load of 300 W, three of 2.2 kW for a 3.9 kW rise). One appliance cannot run twice at
  once: wherever a use overlaps another of about its power (the pairing tolerance), the load
  must carry `base + 0.8 × the sum of the powers of every use running there` (`JOINT_SHARE`).
  The uses the load supports best alone (`(low − base) / power`) are kept first, then the
  shorter ones; a use that breaks the rule is dropped and its steps are free again. Uses of
  different powers are not judged together by this check: in a busy hour (a hob modulating
  next to a long load) the first kept may be the wrong ones (since add-on 0.65.0 all the
  pairs are judged together last, in another order: #226, below).
  On the reference installation (15 days, its sub-meters and switched loads), the negative
  peaks disappear and 0 to 6 uses a day go, 0 to 1.3 kWh a day of stacked signatures going
  back to `other` (the busiest evenings and lunches); the quiet days are unchanged.
- **A pair of two steps far apart in size is judged net of the surer uses** (#198, add-on
  0.56.0+; `NET_MISMATCH`, `NET_SHARE`). The load a use is measured against is the whole
  house's: while another load runs, the low readings never come near the base, and an
  on-step and an off-step of two appliances pass as one use although the curve is back to
  its level between them. The case that showed it: +606 W (one part of a hob's ring, gone
  a minute later in a combined step) and −464 W seventeen minutes later (a load come on in
  another combined step), over a use of 290 W and a small one of 137 W: the low readings
  stay 430 W above the base, more than `0.6 × 535 W`, and nothing of 535 W is there. The
  hob's bursts are not what holds the readings up (a burst is over in half a minute, the
  low percentile is read between them): the longer use under the pair is.
  - **Which pairs are doubted.** Two steps of one load are about the same size; the
    pairing accepts up to 25 % (60 W at least) for want of a better match. The *mismatch*
    of a pair is the difference of its two steps as a share of that tolerance (`_mismatch`:
    0 the same size, 1 the most `pair_steps` pairs). A pair at `NET_MISMATCH` (0.75) or
    more is doubtful; the others are sure. +606 / −464 W is at 0.94, +281 / −300 W at 0.27.
  - **The test.** For a doubtful pair that overlaps sure uses, the power of each sure use
    is taken out of the readings it runs at, and the low percentile (10 %) of what is left
    must stay above `base + NET_SHARE × power` (0.4: under the 0.6 of the test alone, the
    powers taken out being estimates too). A pair too short to judge (fewer than three
    readings) is kept. A dropped pair frees its steps, which the next pass pairs again
    (`paired_uses`).
  - **Only sure uses are taken out**, and only doubtful pairs are judged: a pair is never
    doubted on the word of another doubtful pair (the result does not depend on an order),
    and a pair whose steps agree is never dropped by this test. That is its limit: two
    unrelated steps of the same size over another load still pass it (#219 and #226, below).
  - Tried and not kept, on the reference days: judging **every** pair net of the uses kept
    before it (349 pairs dropped in 15 days; the long pairs of small powers, which the
    load always "supports", are kept first and accuse the real uses above them; a pump's
    uses and a dishwasher's heatings are lost), and judging every pair net of the better
    matched ones without a threshold (147 dropped, the dishwasher's energy from 95 % to
    92 %). With the threshold between 0.75 and 0.9 the figures against the truths do not
    move, but for a use of the pump gained; from 0.6 down, uses of the pump and of the
    plugs start to move.
  - Measured on the reference installation (15 days, the add-on's configuration): 8 uses
    go (5 of ten minutes or less, all in a busy lunch or evening), 3 are paired with
    another step, and two long small uses hidden under them are found (five hours at
    137 W, three and a half at 86 W); one of 40 minutes at 149 W is now a use of the fixed
    thresholds. The pump hidden from the analysis keeps the run of 2.6 kWh the second pass
    found; every figure against a truth (pump, plugs, television, cold appliances, the
    dishwasher's cycles) is the same or better on all the benchmark's flag sets (with
    `--variable --pulses`, the dishwasher's cycles go from 9 right of 11 to 9 right of 10).
- **A pair made under a switched load must show once that load is taken out** (#219, add-on
  0.64.0+; `validate_activations(taken=…)`, `report.drawn_by_relays`, `HELD_SHARE`). The
  limit the point above ends on, where it costs most: a water heater on its relay holds the
  curve 1.8 kW above the base for three hours, so every on-step of those hours passes with
  any off-step of its size. On the reference installation: the heater drops out for 36 s
  (−1684 W, +1880 W) and its way back up is closed two hours later by an off-step of
  1897 W among a hob's steps; an on-step of 1011 W whose load is gone in two stages within
  five minutes is closed 2 h 26 later by one half of a 20-second dip; four uses of 370 to
  720 W over the same two hours of a lunch under a curve that holds 490 W besides the
  heater, base included. Each such use is then subtracted by everything that reads the
  curve "once what is explained is taken out": the level of the long small uses (§ 4.14)
  was 50 W to 3.4 kW **under zero** in 622 of the 18 059 minutes it knew on the 15
  reference days (13 days, up to 141 minutes of one; 89 % of them under the water heater
  at midday), and in 17 minutes on 9 of the 14 following days.
  - **Which readings.** `drawn_by_relays` gives the watts of the relays (switched loads in
    step mode, § 4.3) that **draw** at a time: their learned power over the on-periods that
    begin with a step the relay explains *and* end with one. A relay says when its load may
    draw, not that it does: a water heater whose thermostat cuts before the off-peak hours
    end has no step when the relay opens, and a use that ran under the closed relay after
    the cut was not on top of it. Of those, a reading counts when it **holds** the load
    (`HELD_SHARE`, 80 % of it above the base).
  - **The test.** The relay's power is taken out of the readings that count, and their
    **median** must stay above `base + NET_SHARE × power` (0.4, as net of the surer uses).
    Fewer such readings than 10 % of the pair's (the share of low readings a use is judged
    on), or fewer than three: not judged. A dropped pair frees its steps for the next pass.
  - **The median, not the low percentile.** Tried first: the relay taken out of every
    reading that holds it, and the usual tests on what is left (10th percentile above
    `base + 0.6 × power`). It removes more wrong pairs (158 minutes under zero left of
    622) and loses the pump: its runs of four hours by day are under the clouds, where a
    late solar reading lowers one reading in ten by a kilowatt, and they only passed
    because the water heater covered those readings (11 runs of 15 found by its signature
    → 7, energy 65 % → 35 %). In most of its readings the pump is there; a pair of two
    unrelated steps is in none.
  - **Each pair alone.** Tried: the pairs under the relay judged the shortest first, each
    net of those kept before it (as #198 tried for every pair). Fewer minutes under zero
    again, one pump run fewer by its signature (11 → 10, energy 65 % → 61 %): the short
    pair kept first is not always the right one. Left out; what stays wrong (several pairs
    over the same hours that the curve holds one at a time, a wrong pair under a load that
    is itself a pair and not a relay) is caught where it does harm, by the level (§ 4.14),
    and since add-on 0.65.0 at the source, in another order (#226, next point).
  - Measured on the reference installation (15 days, every flag set of the benchmark,
    against add-on 0.63.0, together with the rule of § 4.14): the pump hidden from the
    analysis, the plugs, the cold appliances and the dishwasher's cycles are the same on
    every flag set (the pump one more right detection by the uses of its power; a 57 W
    electrolyser 3 of 11 detections right for 3 of 13); nothing moves with nothing
    declared; 43 → 40 signatures on the plain thresholds. The television on its plug:
    § 4.14.
- **The pairs are last judged together** (#226, add-on 0.65.0+; `_together`,
  `MUTUAL_SHARE`, `LoadLevel.held`). After #219, 406 of the 622 minutes were still
  over-subtracted at the source (the level of § 4.14 computed without its own hiding of
  the minutes under zero; 12 of the 15 reference days), each test above taking one pair,
  or the pairs of one power, or the surer ones. Three kinds: four pairs of 370 to 720 W
  made of the steps of the start and the end of a lunch, over the same two hours, where
  the curve holds 300 to 500 W besides the water heater (each one passes); a pair of
  1121 W (+1042 W, whose load is gone in ten minutes, and −1199 W an hour later) under a
  water heater **found as a pair** on a day the history has no on-period of its relay;
  and the same under a relay whose on-period has a step at one end only (the heater's
  on-step is not found, other loads switching in the same readings, and #219 only counts
  a relay between two steps of its own).
  - **The support of a pair** is the median of the load over it, the switched loads that
    draw (as #219: where the reading holds them) and **every other pair** taken out, as a
    share of its power. No pair stays under `MUTUAL_SHARE` (0.4, as `NET_SHARE`): while
    one is, one pair is dropped and those it ran with are judged again. A pair of fewer
    than three readings is not judged. The median, as for #219, and for one more reason:
    a pair shorter than half of the one it runs under says nothing against it, so the
    long load (a heater found as a pair, a pump) holds while the pairs on top of it are
    sorted out.
  - **Which one goes first** decides everything; it is what the two attempts before lost
    the pump on (every pair net of those kept before it, #198; the shortest first under
    the relay, #219). Here: the pair the curve **holds least alone** (the same median,
    the others left in; all its power or more counts the same), then the one with the
    **least support**, then the longest. A load that is there holds its power alone
    whatever was paired over it. Two unrelated steps over a long load are held alone too
    (that is why they passed), and of the two the support is the lower for them: the
    pump under two wrong pairs of 400 and 350 W is left 150 W of its 900, the pairs
    nothing of theirs. And a pair the curve only holds half of (720 W where it holds
    400 W) goes before a small one it holds whole.
  - **A pair dropped on the word of pairs that went after it is taken back**: from the
    last dropped to the first, when the pairs left give it its share and it takes none of
    theirs away. A lamp under a wrong pair goes first (it has the least left of the
    three), and is back once the wrong pair is out.
  - **A relay with a step at one end** (`drawn_by_relays(level=…)`) is followed from that
    step for as long as the curve holds it without a break, minute by minute
    (`LoadLevel.held`, 80 % of its power as `HELD_SHARE`), up to the first whole minute
    that does not: where the thermostat may have cut. Between two steps of its own it
    counts all along as before. With no step at either end it still says nothing.
  - Not applied to the small pairs of the adaptive threshold (`small_uses`: their own
    test of the level, `pair_ok`), nor to the cycling sessions and the burst series,
    which are not pairs: a hob modulating is not taken out, and what was paired among
    its steps is judged against a curve it holds up (the limit of every test here).
  - Tried and not kept, on the reference days (minutes still under zero of the 406; the
    pump hidden from the analysis, runs found by its signature of 15, add-on
    configuration):

    | Variant | Minutes | Pump | |
    |---|---|---|---|
    | **Kept**: least held alone, then least support; taken back; relay with one step | 97 | 11 | 26 → 30 right detections by the uses of its power |
    | The least support first (no "held alone") | 111 | 11 | 26 → 28 |
    | The same, nothing taken back | 111 | 11 | one right detection fewer with `--variable --pulses` |
    | The longest first | 104 | **9** | energy 65 % → 58 %: the pump's run is the long pair |
    | Only the pairs of five minutes or more may be dropped | 103 | 11 | nothing gained |
    | Together alone, without the relay with one step | 206 | | |
    | The relay with one step alone | 402 | | |
    | And no pair across a minute the curve does not hold it in, the relay taken out (`LoadLevel.absent` on the level without the relays) | **19** | **10** | one run fewer on every flag set (6 → 5 of 8 on the plain thresholds): the heater no longer covers the minutes of the pump's run that fall under half its power, as with the low percentile of #219 |
    | Threshold 0.3 / 0.5 / 0.6 instead of 0.4 | 111 / 111 / 104 (least support first) | | |

  - Measured on the reference installation (15 days, every flag set of the benchmark,
    against add-on 0.64.0). In the 15 days 38 pairs go (14 of half an hour or more,
    11.9 kWh) and 17 are made of their steps (none of half an hour, 1.8 kWh); on the 14
    following days 6 and 3 (0.2 kWh). Minutes of the level under −50 W without its own
    hiding: 406 → 97 (12 → 8 days), and 13 → 12 on the following days (those are a relay
    closed on a load that draws nothing for a minute, not pairs). The pump hidden from
    the analysis: the same runs found by its signature on every flag set (11 of 15, 6 of
    8, 14 of 15 with `--variable`; energy 65 %), and up to 6 more right detections by the
    uses of its power (26 → 30, all right; none more on the plain thresholds). The 676 W plugs, the cold appliances, the
    freezer of the following days: the same. The dishwasher's cycles: the same runs found
    and the same right (8 of 10 and 8 of 9; 9 of 10 and 9 of 10 with `--variable
    --pulses`; 9 of 11 on the following days); their energy against the run mode's moves
    with the template (95 % → 100 %; 99 % → 92 % with `--variable --pulses`, where the
    second heating learned goes from 16 minutes to the 12 the other flag sets have, and
    one more cycle is read on a day the state was not recorded). Signatures: 47 → 44
    (40 → 40 on the plain thresholds, 42 → 43 with nothing declared, where one more
    candidate cycle is made).
  - **One figure goes the wrong way**: the television on its test plug (never declared).
    Its sessions found (4 whole of 9), its energy found inside them (48 %) and every
    figure of the following days are the same; the energy of the uses of its power
    **outside** its sessions goes from 60 % to 93 % of its own (77 % → 118 % with
    `--variable --pulses`). It is one long small use (72 W from 12:10 to 19:54) on a day
    the television is off, the very one § 4.14 names: it was refused only because the
    wrong pair of 1121 W above made 38 minutes of its span read under zero. With the
    pair gone the level is known there (280 to 500 W, for 200 W before 12:10 and after
    19:50), and the use passes the rules of § 4.14 on it. Nothing says what it is.
    What was tried against it, and why nothing was kept, is in § 4.14 (#230).
  - Limits. A wrong pair the curve holds for another reason than a pair or a relay (an
    unseen load, a hob's session) still passes, as does one that leaves the curve no
    more than its 60 % short (551 W where the curve holds 300 to 400 W: 46 of the 97
    minutes). In a lunch where a hob modulates, the median of the curve net of the water
    heater is high whatever is paired (33 of the 97).
- **A combined step is not split by the pairing** (#201: tried, not kept). Two loads
  switching within one reading of the meter give one step of their sum, which pairs with
  nothing and leaves the other steps of the two loads alone (the cycling sessions split
  the one that falls in a session, § 4.4; nothing else does). On the reference
  installation 38 on-steps and 46 off-steps of the fixed thresholds stay unpaired on an
  average day, of 278 steps. What was tried, after the passes of `paired_uses`: an unpaired
  off-step that is the **sum of two unpaired on-steps** before it, or an unpaired on-step
  that is the sum of two unpaired off-steps after it, each of the two loads there on the
  curve up to its step and their sum there while both run (`LoadLevel.absent`); the step
  is cut into two parts in proportion, the two pairs go through the validation with the
  others, and a split is undone unless both stay.
  - **The sum of two steps among forty is found by chance.** With a tolerance of 10 % on
    the sum (30 W at least), three steps in four that have a candidate have several (a hob
    modulating leaves on-steps of every size). Taking the closest sum whatever the number
    of candidates (5 %, 30 W): 44 uses more and 12 fewer in the 15 days, and the pump
    hidden from the analysis loses a run with `--variable` (13 of 15 for 14 by the uses of
    its power).
  - **Only when one combination fits** (5 %, 30 W): 30 uses more, 6 fewer; some are right
    at sight (+2847 W, then −1534 W after 45 s and −1306 W after four minutes), some are
    not (a part of 156 W closed six hours later). The pump gains one or two right
    detections by the uses of its power, and every figure of the 676 W plugs by their
    signature goes down: one to five more wrong detections, their energy 759 % of the
    plug's for 661 % (those plugs run a few minutes in 15 days; whatever comes out at
    500–850 W takes their signature); with `--variable --pulses` the television's energy
    goes from 126 % to 141 % and the dishwasher's from 92 % to 90 %. The off-steps alone,
    or the on-steps alone: the same.
  - **And the two pairs short** (both under 5 minutes, then under 2): 7 splits in the
    15 days, then 2, all plausible at sight (−797 W for +401 W and +411 W within half a
    minute before it), and nothing else moves. One more right detection of a 676 W plug
    by the uses of its power, the pump unchanged. By their signature the plugs still
    lose: under 5 minutes one more wrong detection each (two with the first
    configuration, four with `--variable --pulses`); under 2 minutes none but with
    `--variable --pulses`, two each (18 to 20 for the same 3 runs found). A tolerance of
    2 % (15 W) leaves those two.
  - **The cases that asked for it are not of that kind.** The off-step of −1383 W (a hob's
    ring of +606 W and another load) has no unpaired on-step of the size of its other
    part before it (the hob's cycling ends three minutes earlier, its steps paired among
    themselves). The on-step of +789 W is followed by −251 W, −464 W and −152 W: the
    closest two are 9 % short of it.
  - Not kept: no variant improves or keeps every figure against a truth, and the safe
    ones are worth two to seven short uses in 15 days. What would help those cases is
    upstream of the pairing: the steps the modulation of a hob hides (§ 4.4), and the
    signature a short use of an unknown appliance takes (§ 4.8).

The result is a list of **activations** (one use of one appliance): start, end, power, and
for sessions duty, on-time and period.

**Burst series** (`group_bursts`, #87). A heater regulating on its own thermostat switches on
for some tens of seconds every few minutes, for hours. Its steps are too far apart for a
session (§ 4.4), so each burst was one short activation: on the reference installation a
930 W radiator gave a "42 s appliance" used 151 times in 29 days, next to 88 short sessions of
the same radiator. Measured there, the bursts come at two levels: 40 s every 80 s while the
radiator's pilot-wire relay allows heating, and the relay itself opens for 1 to 9 minutes every
10 minutes, so that single bursts come back every 10 minutes at the end of a heating period.
After the validation, the regular bursts of the same power become one cycling use:

- a **burst** is a simple activation of at least 600 W (the sessions' minimum: a heating
  element) on for less than 5 minutes, or a cycling session. Longer, a use is one of its own,
  and may be a heating phase of a multi-phase cycle (§ 4.9, whose anchors last at least
  5 minutes: a tumble dryer's heater cycling for minutes at a time is left alone);
- bursts of the same power (20 % of the median of the series, the sessions' tolerance) less
  than 120 s apart (off to on) are one **block**: a train of bursts while the relay allows it;
- a block follows the previous one when it starts at most **15 minutes** after its start and,
  from the third block, within **25 %** of the median of the last five periods (a thermostat's
  period drifts slowly as the room warms). Start to start, so that the duty does not matter;
- a series has at least **4 blocks**. Once it has them, it may miss one block (a period of
  twice the usual one: a burst hidden by another appliance switching at the same time), and
  another short use of the same power in its middle does not end it;
- the pass is causal (each decision from the bursts before), so that the live view can follow
  the same rule (§ 4.11). A burst goes to the series it continues, the closest in power (the
  longest of those within 5 %).

Why these values, measured on the 1,165 activations of 29 stored days of the reference
installation. The rule finds 21 series: 20 of the radiator and a 2.9 kW load on for 70 s every
200 s (a thermostat by its look). The radiator's single bursts go from 151 to 72 and its short
sessions from 88 to 20; the activations shorter than 90 s from 398 to 311.

| Variant | Series | Not the radiator | Radiator's single bursts left |
|---|---|---|---|
| **The rule** (15 min, 25 %, 4 blocks, one missed) | 21 | 1 | 72 |
| No missed block | 21 | 1 | 81 |
| No regularity | 29 | 8, on 7 days (the short uses around a meal) | 58 |
| 3 blocks | 30 | 6 | 62 |
| 5 blocks | 12 | 1 | 96 |
| Period up to 10 min / 12 min / 20 min | 5 / 19 / 21 | 1 | 150 / 77 / 72 |
| Regularity 15 % / 35 % | 19 / 25 | 1 / 5 | 81 / 70 |
| From 300 W | 22 | 2 | 72 |

So 15 minutes leaves room for a 10-minute period that jitters (12 would do, 20 brings
nothing more) and two kettles twenty minutes apart are never one; without the regularity, or
with 3 blocks, chance series of unrelated short uses appear; under 600 W nothing regular is
found (and the motor bursts of a washing machine must stay phases of its cycle). The
grouping comes after the pairing rather than in `find_cycling_sessions`, because between two
bursts minutes apart other appliances switch (the alternation of the free steps is lost),
and because the radiator's short sessions are bursts of the same series.

A series is a cycling activation like a session: the median power of its bursts, their
median on-time and period (start to start, so 80 s for the radiator above), the number of
bursts, and its duty over the whole series (often under 20 %). `blocks` keeps when it was on
(`[start, end]` of each block). Its on-periods are those of its bursts, each taken on its own:
a session ending on an on-step whose off-step was not seen is not "on" until the next block.

**Exact energy of a cycling use.** `Activation.overlap_energy_wh` and `power_at` use the
on-periods of a cycling activation (each on-step followed by an off-step) instead of its mean
power: a heater on for 40 s every 4 minutes uses nothing in the three minutes between two
bursts, and the curve (§ 4.7) can only give a signature what the minute holds. The total is
unchanged (`power × duty × duration`); a hob session is only spread more exactly.

### 4.6 Daily signatures (`signatures.py`)

Activations are grouped by kind (`steady` or `cycling`) and duration band (`short` < 10 min,
`medium` 10–60 min, `long` > 1 h, `session` for cycling), then clustered greedily on power
(12 % tolerance). The id names the group and the power rounded to 50 W under 1 kW, 100 W above:
`short-2000w`, `medium-2100w`, `long-900w`, `cyc-1500w`. Daily ids depend on that day only;
the long-lived identity is the registry id (below). A burst series (§ 4.5) is `cycling` /
`session` like a hob session: it joins the `cyc-…` signature its short sessions already had.

### 4.7 The report (`report.py`)

- **Base load**: the 5th percentile of the per-minute mean of the residual load (always-on
  consumption: fridges, network, standby).
- **Curve**: per minute, the house, grid, PV and sub-metered power, then the room left
  (house − sub-metered) split into base load, switched loads, signatures and *other*
  (unexplained). Measured parts are kept as measured; estimated parts are scaled down when they
  would explain more than what is left, switched loads first.
- **Sub-meters one by one** (`submeters`, add-on 0.28.0+, #64): each measured or estimated
  device that drew something, with its name (the Energy dashboard's, or the sensor's friendly
  name for one given by hand), its energy over the buckets of the curve, and the **changes** of
  its per-minute power, `[[bucket, W]]` (`encode_changes`): the power holds until the next
  entry and is 0 before the first. Switching on and off is always kept; another change only
  when it is larger than 1 W and 2 % of the higher of the two powers, so a standby that
  flickers is one entry. At most 288 entries per device (`SUBMETER_POINTS`, one per 5 minutes
  on average): the tolerance is doubled up to 8 W and 16 % until the series fits, and a device
  that still has more (it switches every minute) gets its 5-minute means. The energy is
  integrated from the full per-minute means, never from the changes. The curve rows are not
  changed: `submetered` and `estimated` stay the sums, which is what an older panel reads.
  Each device also has a **compact profile** (add-on 0.44.0+, #162, `submeter_profile`),
  computed from the full per-minute means too, so a device that switches every minute keeps
  it exact: `running_w`, its power while it runs (`running_power`: the level at which it
  uses half of its energy among its per-minute powers above a tenth of the day's highest;
  null when it drew nothing), and `on_s`, the time it spent above that tenth. Unlike
  `power`, the day summaries keep it, so what needs a sub-meter's power (the duplicates of
  a real measurement, § 8.12) does not depend on the 7 days of full reports.
- **Totals** (`energy_kwh`) are integrated from the curve.
- **Peaks**: episodes where the house load is above 80 % of the day's maximum (samples less
  than 2 minutes apart merge into one episode), the top 5 by maximum. For each, what was running
  at the maximum (sub-meters, switched loads, activations) and the unexplained rest. The
  measured and the estimated part each name their devices (`devices`, add-on 0.28.0+): those
  drawing 5 % of the part or more, the 5 largest. A peak is
  **notable** when its maximum reaches the notable threshold (§ 4.8).
- **Quality**: number of samples, steps, seconds with unknown PV, longest gap, compute time.

### 4.8 The signature registry (`registry.py`)

An appliance used once a day is an isolated case in each daily report; it only becomes
recognisable across days. After each nightly pass the add-on rebuilds a **registry** from all
the stored day summaries.

- **Progressive forgetting, no fixed window**: every activation is weighted by its age,
  `0.5 ** (age_days / half_life_days)` (30 days by default). Recent habits dominate, a replaced
  appliance fades out within weeks, and a rare one (weekly, or a few times a year) stays known
  as "seen rarely" while its weight is meaningful. Below a weight of 1 % something is
  forgotten (about 200 days with a 30-day half-life).
- **Clustering from scratch every night** per (kind, band): seeds at the densest powers,
  nearest-centre assignment within 12 %, re-centring on the weighted median, merging of
  centres closer than 0.75 × the tolerance, until stable. The result depends only on the stored
  activations, so re-running a night gives the same clusters.
- **Stable identity**: each cluster takes the id of the previous signature it matches (same
  kind and band, power within 12 %, closest first, labelled signatures first). Unmatched
  clusters get a new id named like the daily ones. A previous signature without a cluster is
  carried forward with its weight decayed when nothing is left near its power (a rare
  appliance whose days were pruned), dropped when a neighbouring cluster took its activations,
  and dropped when its weight falls below 1 %, unless it has a user label (v1).
  A **held** expected signature (the one a learning created, #210, add-on 0.60.0, § 8.6 *A
  held expected signature*) is matched to a cluster only when the cluster's uses are shown
  to be its appliance's; otherwise the cluster keeps or gets an id of its own.
- **Per signature**: weighted and raw counts, days seen, uses per week, first and last seen,
  weighted hours histogram, weighted-median power and duration (and on-time, period and duty
  for sessions), raw and weighted energy, the three most recent examples, and the
  `occurrences` of the last 60 days (`occurrence_days`), `[start, duration_s, power_w]` integers
  sorted by start, at most 600 (`max_occurrences`, the most recent): built from the cluster's
  activations; those of days no longer stored are kept from the previous registry, a carried
  signature keeps its own pruned to the window, and a signature merged into a neighbour gives
  its old ones to it. About 20 bytes each in the compact JSON of the API (12 KB at the cap, 1 to
  2 KB for a daily appliance). A registry without them (add-on before 0.9.0) triggers the
  maintenance at the next start, so they fill at once from the stored summaries.
- **Multi-phase signatures** (§ 4.9): the candidate cycles of the stored days are clustered on
  their phase sequences; a cluster of at least `min_cycles` (3) is a signature of kind
  `multiphase`, band `cycle`, id `cycle-<heating power>w`, with its template in `phases` and
  the weighted median energy of one cycle in `cycle_kwh` (plus the usual fields; `power_w` is
  the heating power, `duration_s` the cycle's). Identity: the previous `multiphase` signature
  whose template is within `cycle_distance` (0.6), labelled first; an expected one (no template
  yet) by its power. Recognised cycles (`multiphase` activations) are not clustered with the
  steady activations.
- **Cold appliances** (§ 4.13): signatures of kind `cold`, made from the `cold` lists of the
  stored days and not from activations; they carry their model (`on_w`, `off_w`,
  `on_modes_s`, `run_s`, `pause_s`) and `estimated_kwh`.
- **Long small uses** (§ 4.14): signatures of kind `small`, clustered on the power of the
  long small uses of the stored days, kept only once they came back (4 uses on 3 days).
- **Registry ids in daily reports**: `annotate_report()` adds `registry_id` to the activations
  (nearest signature, same rule), to the daily signatures (majority of their activations; a
  cold one: the cold signature with the same steps), to the `cold` items and
  to the signature parts of the peaks. The API applies it when serving a report, so the ids are
  always the current ones.
- **A use is not held to what a measured device's runs look like** (#205: tried, not kept).
  The signature of a measured device (the self-test's, § 8.7; a teacher's, § 8.6) was the
  registry signature of its group within 12 % of its power (`teaching.resolve`), and every
  activation of that group and power is a use of it. (Since add-on 0.59.0, #207, a signature
  other appliances made is no longer the device's: § 8.6 *Its own signature*, § 8.7; the
  figures below are those of before, and what they say of telling two appliances of one
  power apart still holds.) On the reference installation
  (15 days) two plugs of 676 W resolve to a cluster of short uses centred on 700–724 W,
  which the other appliances of the house made (the plugs are subtracted from the real
  analysis): hidden, one plug has 4 right detections of 23 by that signature (17 %; 19 and
  22 % with other usual flag sets), the other none of 18. What was looked at, on the
  detections of every usual flag set of `tools/benchmark.py`, to keep a use only when it
  looks like the device's runs:
  - **The truth is a handful of runs.** One plug ran once (258 s; the curve does not show
    that run at all), the other five times (116 s to 28 min), found by four activations on
    two days: 41 s, 164 s, 114 s and 497 s, read at 681 to 700 W. Any rule is set on
    those four.
  - **Duration.** The wrong detections last 12 to 227 s, the right ones 41 to 497 s: a
    range from the device's runs (a third of the shortest to three times the longest)
    keeps 13 wrong of 19; from half the shortest it loses a right detection (a fragment of
    a longer run) for 8 wrong.
  - **Power, as the meter of the device knows it** (its runs are within 1 % of 676 W).
    Within 4 % the four right detections stay with 6 wrong of 19 (40 %), within 5 %
    7 wrong; within 3 % a right one goes. With the duration range, 4 right and 4 wrong at
    best, 4 and 6 with `--variable --pulses`. What stays is 44 to 227 s at 677 to 709 W:
    nothing stored tells it from the plug (it may be the same appliance on another
    socket). And the rule is not general: the pump (936 W on its meter) is read from the
    curve at 849 to 1047 W in the solar hours, so within 5 % it keeps 7 of its 13 right
    detections; a window per signature learned from its right detections would be learned
    here from two days.
  - **A signature of its own at the device's power**, uses going to the nearer of the two:
    3 right (2 with the first configuration, 1 with `--pulses`) and 5 or 6 wrong; and the
    clustering merges two centres 6 % apart on the next night (`MERGE_FACTOR`).
  - **Time of day**: the right detections are between 14:00 and 18:00 on two days; 5 to 8
    of the wrong ones are in the afternoon too.
  - **Reactive step**: only the long small uses carry one (§ 4.15). Read on the steps of
    the ordinary uses in a trial, it is measured for 6 of the 23 detections: −22 var for
    the right one, −71 to +32 var for the five wrong ones.
  - Not kept: no rule holds on more than these four detections, and each one that helps
    the plugs costs the pump or a right detection. What would tell such uses apart is not
    in the stored activations (the shape of the step, a reactive step for every use), and
    a truth with more runs of a short appliance is needed to judge it.
- **Switched loads memory**: power (weighted median, weight × confirmed transitions) and
  polarity (weighted vote) from the days with confirmed transitions; a day without transitions
  keeps the last values, and the add-on uses the learned power as the fallback of such a day.
  A day that found the load inverted counts only with the evidence the analysis asks for
  (#214, § 4.3: at least two confirmed transitions), so that a day summary an older version
  wrote, turned over on one transition, teaches nothing; and a memory whose last day is still
  among the summaries but no longer counts is dropped (what such days taught alone is
  forgotten at the next night), while one older than the summaries is carried as before.
- **Notable peak threshold**: 80 % of the highest of the day's maximum and the highest daily
  maximum of the `peak_window_days` (30) days before, to follow the seasons; or the fixed
  `peak_threshold_w` when set. Daily reports still list the day's own top episodes, so a normal
  day is never empty; only the flag `notable` depends on this threshold. The days of the first
  backfill (analysed newest first) only know the days stored before them.

### 4.9 Multi-phase appliances (`cycles.py`, #26)

A dishwasher, a washing machine or a tumble dryer runs a sequence of phases of very different
powers: water heating (~2 kW, 10–30 min), wash or circulation (a motor or a pump, 50–500 W,
often in bursts), spin, drying (a heater cycling on its thermostat). The step engine sees each
heating phase as an unrelated steady activation and misses the low-power phases. A first,
light version (standard library, deterministic, a few ms per day) groups them:

1. **Candidate cycles** (`find_cycles`). Per minute, the residual load minus the base, the
   switched loads and the activations longer than 2.5 h (a water heater) is *active* from
   `low_w` (50 W): a local threshold far below the step threshold. Active minutes with pauses
   shorter than `max_gap_s` (10 min) form segments. The heating-like activations (steady, at
   least 1 kW, 5 min to 2 h, not a kettle) are chained (add-on 0.27.0+): one joins a chain
   when its power is within `bridge_tol` (15 %) of the chain's last heating, it starts at
   most `bridge_s` (2 h 30) after its end (a chain that spans more than `max_cycle_s` is
   cut, add-on 0.47.0+, point 10, and 0.50.0+, point 11), **whatever runs between them**: a dishwasher's pump
   of a few tens of watts is often under the noise of the curve or mixed with the evening's
   loads, and its two heatings would otherwise be two candidates, or none. The chains are made
   by power and may interleave (add-on 0.37.0+, point 9; before, a heating was only compared
   with the one just before it in time). A candidate is looked for
   around each chain: from 20 min before its first heating to 100 min after its last (a TV or
   a fridge next to it must not stretch it for hours), within the segments of activity of its
   first and last heating, after the chains that ended before its first heating and before
   the window of those that start after its last one. Its *members* are the
   activations inside it that can be one of its phases (not a cycling session such as a hob,
   not a short burst of heating power such as a kettle, not a heating of another chain). Its own power, minute by minute, is
   the load minus the base, the switched loads, every non-member activation and the **load
   around it** (the lower of the medians of `local_base_s`, 20 min, before and after it, at
   least 0; add-on 0.27.0+: the evening's lights are no longer in it), and it is trimmed to
   its first and last minute from `low_w`. It is kept when it lasts 30 min to 4 h and has
   either at least 10 min of activity outside its heating phases or two heatings apart (the
   activity between them may be under the noise), and at least one heating phase. Since
   add-on 0.50.0 (point 11) that activity is counted under the heating power, a candidate of
   one heating whose low activity goes on after it and outweighs the heating is dropped, and
   so is one with a heating phase longer than `long_s`. A heating
   that ends seconds before another element starts is a use since add-on 0.34.0 (the
   changeovers, § 4.2): before, it never paired and its cycle had no anchor; that element's
   short heatings join the chain since add-on 0.36.0 (point 8). A burst
   series (§ 4.5) is a cycling activation, so never a member; its bursts (under 5 minutes)
   were not heating phases before either, and only its on-periods are taken out of the
   cycle's power.
2. **Phases** (`segment`). Each minute is classified (heat from 800 W, motor from 50 W, idle),
   smoothed with a median of three, split into runs; runs shorter than 5 min are merged into
   the neighbour of the closest mean power. Idle runs are not phases. A phase is
   `{kind, offset_s, duration_s, power_w}` (mean power).
3. **Distance** (`distance`). Dynamic time warping on the phase sequences, where each phase
   weighs its share of its cycle's energy, counted once (a warp step only pays for the phase it
   adds), so a short low-power phase (a fridge starting next to the cycle, a heating split in
   two) costs little; leading and trailing phases may be skipped at the highest cost times
   their weight. A pair costs `|log2 power ratio| + 0.5 |log2 duration ratio| + 2 x the
   difference of their positions in the cycle` (capped at 3): the second heating of a
   dishwasher is not the single one of a washing machine. Plus `0.5 |log2|` of the energy ratio
   and `0.25 |log2|` of the span ratio. Or, when it is smaller (add-on 0.27.0+), the
   **skeleton distance** (`skeleton_distance`): two cycles with the same number of heating
   phases, 2 to 4 (a heater cycling on its thermostat is no skeleton), compared on those
   alone: per heating, weighed by its share of the heating energy, `|log2 power ratio| +
   0.5 |log2 duration ratio|`, plus for the second and next ones half the gap between their
   delays from the first heating in tolerances (`skeleton_tol_s`, 10 min, or `skeleton_tol`,
   10 % of the delay, the larger), capped at 3. On the reference installation the eco
   programme heats twice, the second heating 93 ± 2 minutes after the first, in every cycle,
   while what the curve shows between them changes with the evening: the DTW distance between
   two of its cycles was 0.55 to 1.3, the skeleton distance is 0.08 to 0.35.
4. **Templates** (registry, § 4.8). Deterministic leader clustering with medoids (in start
   order, a candidate joins the nearest medoid within the distance or starts a cluster; medoids
   recomputed, three passes); then the programmes seen whole twice are looked for inside the
   candidates that recur nowhere (add-on 0.47.0+, point 10). The template is the medoid's phases, each one's power, duration
   and offset replaced by the weighted medians over the members' phases aligned to it; the
   offsets are counted from the first heating (add-on 0.27.0+: a candidate may start at its
   first heating, its first low phase under the noise, or minutes before it, and the median of
   raw offsets put the eco programme's second heating 71 minutes after the first instead of 93).
5. **Attribution** (`attribute`, in `analyze()`). `AnalysisConfig.cycle_templates` holds the
   templates of the `multiphase` signatures the user **validated** (named by an appliance, or
   validated in the review; `registry.cycle_templates`), so that nothing moves before the user
   agreed. A candidate within `match_distance` (0.6) of a template, trimmed to the phases the
   template aligns, becomes one `CycleActivation` of that signature and replaces its member
   activations: the heating phases no longer count for their steady signatures, and the
   low-power phases leave *other*. Its power minute by minute is the candidate's, **capped by
   the template** outside its heating members (add-on 0.27.0+, `capped`): at most `low_cap`
   (1.5) times the template's phase there (0 outside the template; during a heating member,
   1.5 times the template's median low phase, its pump), the template's first heating aligned
   with the cycle's. The loads that run beside it are no longer counted in it. `power_w` is its
   mean power. Since add-on 0.58.0 the candidate must also hold its heatings by its steps
   (point 13): a phase of the template's heating power made of smaller loads adding up is
   not that heating. The curve, the peaks, the hourly statistics (`Matcher` returns the template id
   of a `multiphase` activation) and the daily signatures (kind `multiphase`) use it like any
   activation.
6. **Recognition from the heatings** (`find_skeletons`, add-on 0.27.0+), after the
   attribution, for the validated templates with a skeleton: among the day's activations not
   in a recognised cycle, a heating-like one (steady, from 800 W, at most 2 h) that fits the
   template's first heating (power within `skeleton_power_tol`, 15 %: a heating element has
   one power; duration within `skeleton_duration`, 0.5 to 2 times), and for each next heating
   one that fits it and starts where the template puts it (within 10 min or 10 % of its
   delay), at a skeleton distance within `match_distance`. The nearest first, never two on one
   activation, never where a cycle was already recognised. The cycle spans the template from
   its first heating; its members are its heatings and the heating fragment just before or
   after one (a heating that starts with a 1 kW step for a few minutes), not a kettle boiled
   during it; its power is theirs plus what the load draws above the load around the cycle,
   capped by the template as above. The loads between its heatings (another appliance's
   heating, an oven) keep their own activations. It is reported among `cycles` with
   `skeleton: true`, and absorbed like the others. Without a validated template the reports
   are those of before, except the list of candidate cycles.
7. **A cycle and midnight** (#131, add-on 0.32.0+). A day used to be analysed on its history
   up to midnight, and a cycle was left to "the day of its start": a cycle whose heatings are
   on both sides of midnight was a candidate on neither day (one heating and a pump under
   `low_w` on the first, a cycle that began before the day on the second), and
   `find_skeletons` had the same cut. Off-peak tariffs make it the usual case of a dishwasher:
   a delayed start at 22:00 puts the second heating of a long eco programme after midnight
   every time. Three rules now:
   - **The day of its start finds it whole.** `analyze(..., ahead=...)` receives the history
     of the hours after the day (`lookahead_s` = `max_cycle_s` + `local_base_s`, 4 h 20: a
     cycle that starts before midnight ends within the longest cycle, and the load around it
     is read 20 minutes more). The cycles then read a second view of the curve
     (`_ahead_view`): the same samples going on after midnight, their steps of the fixed
     thresholds, their pairs and sessions, the switched loads. The steps are detected with the
     **day's own** reporting interval (the detector's windows follow the median gap between
     readings, § 4.2; on one installation four more hours moved it from 14 to 15 s, and 7 % of
     the day's steps with it),
     so that this view is the day's own up to midnight: a use both have is the day's very
     activation (same start and end), the others exist for the cycles only. `find_cycles` and
     `find_skeletons` are not cut at the end of the day: a cycle that **starts** in the day is
     reported by it, with its whole energy (the candidates the templates are learned from).
   - **The next day carries it.** With `carried=True` the cycles that began before the day
     and end after its start are returned too, marked `carried`: they are not in that day's
     `cycles` (one report per cycle), but a recognised one becomes a `CycleActivation` there
     as well, which absorbs the heating after midnight. The next day sees the cycle in its 3
     hours of context; one that started earlier and still runs after midnight is not seen
     whole there, and its part after midnight stays what it was (plain activations).
   - **The energy is split at midnight, not moved.** The curve and the totals of a day take
     what an activation draws during the day (`overlap_energy_wh`), for a cycle as for any use
     running through midnight: the day of the start counts the hours before midnight, the next
     day the others, and their sum is the cycle (the two days may differ by what their own
     base load changes). The hourly statistics count the use once, on the day of the start.

   **Why the look-ahead is for the cycles only.** Reading the whole day with a margin after
   midnight would close every use that runs through it on both days (it is on one today), and
   change the pairing of whole evenings (§ 8.11: measured once, by accident, in the
   benchmark). Here the day's own uses are kept as they are (`own_uses`): what the second
   view pairs differently, or after midnight, never becomes a use of the day; without a
   recognised cycle the day's activations are exactly those of before, and with one they
   only lose what the cycle absorbs. Day by day on the synthetic houses and on the reference
   installation, a report with and without `ahead` differs by its `cycles` only (and, since
   add-on 0.67.0 with the adaptive threshold, by the long small uses on at midnight, read
   the same way: § 4.14).

   The same change fixes a failure: with a validated template, a cycle recognised from its
   heatings whose template ended after the last reading of the day (two heatings late in the
   evening) read the curve past its end, and the analysis of that day failed.
8. **A second element, and its short heatings** (#151, add-on 0.36.0+). The chain of point 1
   holds heatings of one power that last at least 5 minutes. A dishwasher of a contributor's
   installation (issue #131) heats for 21 minutes at 1.5 kW, switches a 2.2 kW element on a
   few seconds later for 3 minutes, runs that element for under a minute twice in the next
   half hour, and heats a last time with it for 4 min 30, 2 h 16 after the first heating,
   every run. That last heating is shorter than an anchor and not within `bridge_tol` of the
   first: it was a plain use, the cycle ended 100 minutes after its first heating, and its
   template had one heating. Nothing on the curve tells a 2.2 kW heating of 4 minutes from a
   kettle, so neither tolerance can simply be widened: on the reference installation a kettle
   chained to the dishwasher's cycle gives it a third heating, and the programme is no longer
   recognised (the skeletons differ in length). What tells them apart is that **the cycle
   itself showed the element**:
   - **The element shown** (`_changeover`). A *burst* (steady, from `heat_w`, shorter than
     `min_phase_s`: what point 1 leaves out as a kettle) that starts within `changeover_s`
     (60 s, one bucket) of the end of a heating of the chain, or ends that close to its
     start, at **another power** (outside `bridge_tol`). One appliance switching from one
     element to the other does that; two appliances do it by chance only. The step engine
     gives these two uses since add-on 0.34.0 (§ 4.2). A burst of the heating's own power is
     not one (the heating going on after a short stop shows no other element, and the kettles
     of that power stay out).
   - **Its bursts are the cycle's** (`_second_elements`). The bursts within `bridge_tol` of
     a shown one that start after the chain's first heating and at most `bridge_s` after its
     last one join the chain, with the shown ones (until add-on 0.37.0 they also had to end
     before the next chain's first heating: with chains that interleave, point 9, another
     appliance heating before the top-up no longer stops them). They are members of the
     candidate (their energy is its own), and the window runs to 100 minutes after the last
     of them.
   - **A top-up heating** is one of them that lasts at least `topup_min_s` (2 min 30, half
     the shortest phase): it counts as a heating (two heatings apart need no low activity
     between them, as in point 1), and its heating run is a **phase whatever its length**
     (`segment(..., keep=...)`: it is not merged into the low phase around it). A heating
     phase made of bursts alone takes their start, their summed duration and their mean power
     (`_phases`): the mean of a few minute buckets, their edges included, read 1.4 to 1.7 kW
     for those 2.2 kW heatings, outside the 15 % that `find_skeletons` allows a heating, and
     the programme's heatings are compared on their power. The shorter bursts are no heating:
     a minute of the element a quarter of an hour after the first heating does not make "two
     heatings apart". The recognised cycles (`capped`) keep these phases the same way, so
     the cycles the template is learned from all carry the second heating.

   The template then has two heatings (1.6 kW for 23 minutes: the first heating and the burst
   that follows it are one heating run; 2.2 kW for 5 minutes, 2 h 16 later), the skeleton
   distance applies (point 3), and `find_skeletons` finds the programme from them: it already
   took heatings of any length (`_heat_like`), only the candidates did not.

   **A tail too long.** With its last heating later, a candidate's window (100 minutes after
   it, within the activity) can pass `max_cycle_s` (4 h) when a load runs on beside the cycle;
   such a candidate was dropped. It is now cut at 4 h when all the heatings of its chain end
   before that (and still dropped otherwise).

   **Evidence considered and not used.** *The same offset on other days*: the strongest
   sign (that heating comes 2 h 16 after the first, every run), but a day's candidates are
   found by that day's analysis, without the other days; it would be a rule of the registry
   (a burst that recurs at one delay in the days of a cluster becomes a heating of its
   template, then found by `find_skeletons`), and the way to chain a short heating of the
   first heating's own power, or of an element no changeover showed. *Low activity between
   the two*: any load running beside the cycle gives it (a heat pump did, on those nights),
   so it tells nothing of a kettle.

9. **Chains that interleave** (#132, add-on 0.37.0+). The chain of point 1 was built in start
   order, each heating against the one just before it, and a chain's window started after
   the end of the chain before it. That holds when nothing else heats around the cycle. A
   house on an off-peak tariff starts several loads at the same hour every night, and then:
   a heating of another power **between** the two heatings of a dishwasher (a towel rail,
   an oven) was "the one before" of the second heating, the chain was cut, and each heating
   alone with a pump under `low_w` is no candidate; a heating of another power that started
   **before** the first heating and ends between the two (a car charging for up to 2 h, as a
   chain of its own) pushed the dishwasher's window after its end, the first heating out of
   it. The step engine found both heatings in every such case; only the chaining lost them,
   and the programme was never proposed (once a template is validated, `find_skeletons`
   looks among all the activations and was not concerned).
   - **Chained by power** (`_chains`). A heating joins the chain whose last heating is of
     its power (`bridge_tol`) and ended at most `bridge_s` before it starts (the latest such
     chain; the closest in power since add-on 0.47.0, point 10), or starts one. A heating of another power in between is a chain of its own.
   - **Windows.** A chain bounds another only when they follow each other: a window starts
     after the last heating of the chains that **ended before its first heating**, and ends
     before the window of the chains that **start after its last heating** (20 minutes
     before their first heating): days where the heatings come one after the other give
     exactly the candidates of before. A chain that heats between its heatings, or over one
     of them, does not bound it, and the two windows overlap. Two chains of one power (two
     runs of an appliance, more than `bridge_s` apart) never overlap.
   - **Members.** A heating is of one chain: in the window of another one it is not a member
     but one of the *others*, whose power is taken out of the candidate's own, as any use
     that is not a phase of it. The activations that are no heating (under 1 kW) may be
     members of two overlapping candidates.
   - **Two candidates on the same minutes** share what the load draws besides their
     heatings. Both are reported (the registry learns from each; a single heating in the
     low activity of another appliance's cycle looks like a cycle of its own, as it did
     when it cut that cycle in three). In `attribute`, the candidate nearest to its
     template is recognised first, and the next one does not count again the power the
     first took outside its heatings (`_left`); one that shares a member with a recognised
     cycle is left as it is. `find_skeletons` still looks only where no cycle was recognised.
   - **Not changed: a heating of the cycle's own power between its heatings** (an unrelated
     2.1 kW use between two 2.2 kW heatings) joins the chain: the candidate has three
     heatings and its skeleton is not compared with the programme's two. Nothing on the
     day's curve tells it from a third heating; the delay that recurs on the other days
     would, which is the registry's knowledge (trying the candidate's sub-skeletons against
     the clusters), not the day's. Once the programme is validated it is found from its two
     heatings alone, as before (and since add-on 0.47.0 the registry looks for the
     programme inside such a candidate, point 10). And chaining by power lets an unrelated heating of the same
     power join a chain **across** another appliance's heating, which used to stop it (it
     already joined when nothing heated in between).

   Measured (synthetic house of the issue: base 250 W, noise 15 W, a 30 W pump for 5 h 10,
   2.2 kW heatings of 15 min at +51 min and +2 h 33; candidates of `analyze()`): with a
   1.5 kW load for 30 min between the heatings, none before, one with the two heatings 102
   min apart now; with 7 kW from the start for 2 h, none and one; with both, one false
   candidate before (the 7 kW load alone) and the right one now; 7 kW for more than
   `long_s`, or nothing else, one before and after. Ten evenings of the eco programme below
   with a 1.5 kW load between its heatings and 7 kW over the first one: no candidate with
   the two heatings and three single-heating templates before; ten candidates, the
   programme's template and ten cycles recognised now. The evaluations below: the eco programme (20 days, seeds 3 to
   6) keeps recall and the programme's precision at 100 %, with more of its cycles found
   as candidates (an oven between the heatings on some days) instead of from their
   heatings alone; on seed 3 a second template appears, the oven in the evening's loads
   (three recognitions that are no programme, the "oven + fridge" pattern of the other
   evaluation; more candidates of it are alike now that the cycle's activity is around it).
   The three appliances (60 days, seeds 7, 11, 13): 76, 58 and 68 cycles right (75, 59 and
   66 before), precision 0.86, 0.82, 0.94 (0.86, 0.82, 0.97). On the reference installation
   (15 days, both configurations of `tools/benchmark.py`, with `--cycle-truth`) the results
   are the same byte for byte; the candidates differ on three days of cooking at noon
   (interleaved heatings of an oven and a hob), none of them a run of the dishwasher. On
   the contributor's installation of #131 (9 days) the candidates are the same but for the
   night of 29/11, which is no better: a car charges over the cycle; with the sub-meters
   declared the first heating is not a use at all (no candidate, before and after), and
   without them the steps give a false 2.1 kW use of 106 minutes (it runs from the start of
   a short burst to the end of the top-up heating), now chained with an earlier heating of
   that power. Nothing to chain there until the steps are right.

10. **Candidates that hold more than a cycle** (#161, add-on 0.47.0+). Three cases were left
   by point 9, and a fourth came from the reference installation the day this was written.
   None can be settled by the day's curve alone: what tells a programme's heatings from the
   others is that they come back, at the same delays, on other days. So the day keeps
   everything as candidates, and the registry sorts them.
   - **The closest power** (`_chains`). A heating joined the *latest* chain within
     `bridge_tol`. On the reference installation a dishwasher heated at 2085 W, a 1735 W use
     ran for 66 minutes (cooking), and the second heating came at 1963 W: within 15 % of both
     (5.9 % and 11.6 %), it joined the use, which had ended last. Two candidates, one heating
     each, at 2.27 and 1.61 from the programme's template. A heating now joins the chain
     whose last heating is the closest in power, the latest of them when equal: one
     candidate with the two heatings 94 minutes apart, at 0.23.
   - **A chain never spans more than a cycle** (`_chains`). Heatings of one power less than
     `bridge_s` apart chained without end, and a chain longer than `max_cycle_s` made a
     candidate too long, dropped whole: two runs of a dishwasher back to back with a kettle
     of that power before (a morning of the reference installation: six heatings in 4 h 42),
     or a heater cycling on its thermostat for hours. A heating now joins a chain only when
     the chain still spans at most `max_cycle_s` (less one bucket) with it; else it starts
     the next chain, of the same power, whose window follows the first one's (point 9). No
     cut is right for every case (that morning the cut falls inside the second run: five
     heatings, then one), and it need not be: the pieces are candidates, as a chain of 3 h 50
     always was, and the next rule looks inside them. And a candidate too long because of
     the low activity **before** its first heating, when its heatings alone leave no room
     for it, is cut to end with its last heating (point 8 cut the activity after it only).
   - **The programmes found inside the other candidates** (`adopt`, in the registry after
     the clustering). A candidate with one heating too many (an unrelated 2.1 kW use between
     two 2.2 kW heatings: point 9, "not changed"), with two runs, or with a morning's
     heatings, is like no other candidate: a cluster of its own, which no rule of the day
     can avoid. For each candidate of a cluster smaller than `min_cycles`, and each cluster
     of at least two candidates whose template has a skeleton (2 to 4 heatings), the
     template's heatings are looked for among the candidate's heating phases when it has
     more of them (`_inside`, the rule of `find_skeletons` on phases: a phase that fits the
     first heating, then for each next one the phase that fits it nearest to where the
     template puts it, within `skeleton_tol_s`), at a skeleton distance within
     `cycle_distance`. Nearest first, a heating phase used once (two runs in one candidate
     give two), the **part** of the candidate they span (`_part`: the template's span from
     its first heating, those heatings and the low phases there, not the other heatings)
     joins the cluster as one more cycle, and the candidate leaves its own cluster.
     - *Seen whole twice.* A cluster of one candidate adopts nothing: no cluster is made of
       parts, so a pattern that never appears alone is never proposed. Two whole cycles and
       one part are the three cycles of a signature (`min_cycles`); each of the three shows
       the same heatings at the same delays, which is what `find_skeletons` asks of a
       recognised cycle.
     - *The template is not learned from the parts* (`Sample.part`, `template_of`). Their
       heatings are right, their low phases are those of a candidate where something else
       ran. On the reference installation, with the parts in the medians, the low phase
       between the heatings went from 79 to 55 minutes and the energy of the recognised
       cycles from 94 % to 89 % of the run mode's: `phases` and `cycle_kwh` stay those of the
       whole cycles. The parts count in `count`, `days_seen`, `weight`, `hours`,
       `occurrences` and the examples.
     - *A cluster that recurs gives nothing away*: a programme with three heatings seen
       three times is one of its own, even when two of its heatings are those of another.
   - **A single heating between the heatings of a programme** (`between`, in `_multiphase`).
     Since point 9 a towel rail or an oven that heats between the heatings of a dishwasher
     is a candidate of its own whenever the dishwasher's pump shows around it (one heating
     and low activity is what a washing machine is). Every evening, that is a signature:
     eight mornings of the eco programme with a 1.5 kW load for 30 minutes between its
     heatings gave `cycle-2100w` and a false `cycle-1500w`. Dropping such a candidate in the
     day's analysis was measured and not kept: a washing machine started during a
     dishwasher's cycle is the same picture, and two of its cycles were lost on one seed of
     the evaluation below (what the load draws just before the heating does not tell them
     apart either: a machine starts with its own motor). The registry knows more: a cluster
     is a new signature when at least `min_cycles` of its candidates are **not** a single
     heating lying between two heatings of a candidate of another recurring cluster. The
     rail seen only inside the dishwasher's cycles is never proposed; the washing machine
     that also runs alone is, from those runs, and its cycles inside the dishwasher's are
     then recognised as before (the candidates are unchanged). A signature that already
     exists keeps its identity whatever its candidates.

   Measured. The reference installation (15 days, `--cycle-truth`, the add-on's
   configuration and the first one with its sub-meters and switches): the same runs found
   (7 of 10, 7 detections right of 8, 3 from the heatings alone, energy 94 % and 93 % of the
   run mode's), the same template to the watt and the minute, learned from the same 5 whole
   cycles, and **9 cycles** counted for it instead of 5: the four others are true runs of
   the dishwasher found inside longer candidates (the first run of the morning with six
   heatings, a morning with a third heating, a run after a 30-minute heating of that
   power, a run with a second short heating after the first). The rest of the benchmark is
   byte for byte the same; the candidates differ on that one morning. The day of the 1735 W
   use (three days replayed with the add-on's configuration): two candidates before, one
   now, as above. With nothing declared at all (no sub-meter, no switch: the water heater
   is in the curve), the programme is learned from 8 cycles instead of 4 and every run has a
   candidate (10 of 10, 8 before); the false template that is the water heater (one heating
   of 160 minutes) is there before and after. The eco programme (20 days, seeds 3 to 6):
   recall and the programme's precision stay at 100 %; on seed 3 the second template (the
   oven in the evening's loads, point 9) is no longer made, and the three recognitions that
   were no programme with it (precision 85 % to 100 %). The three appliances (60 days,
   seeds 7, 11, 13): 76, 61 and 68 cycles right (76, 58 and 68 before), precision 0.87,
   0.84, 0.94 (0.86, 0.82, 0.94); on seed 11 a programme of the dryer seen whole twice gets
   its third cycle from a longer candidate.

   **Not covered.** A candidate that is one heating and the evening's loads (a 2 kW use of 9
   minutes at 20:39 on the reference installation, then 300 W of television and lights for
   an hour and a half) is still a candidate: nothing tells it from a washing machine on that
   day, and it becomes a signature only if three of them are alike. The second of two runs
   back to back when the chain is cut inside it (it is found from its heatings once the
   programme is validated, as before). Both are the subject of point 11. A third heating that DTW already tolerates (a short
   one) stays in its candidate, which is in the programme's cluster with it.

11. **What is no candidate, and where a chain is cut** (#177, add-on 0.50.0+). Three cases
   left by point 10, all on the reference installation.
   - **One heating and the house's loads after it.** 2084 W for 9 minutes at 20:39 (a
     kettle or an oven), then 300 W of television and lights: a candidate from 20:26 to
     22:30, "a heating, then 300 W for 91 minutes", and others like it (three in the 15 days
     of the benchmark). A candidate with a single heating is a cycle by its low
     activity alone, and two things show that this one is not an appliance's:
     - *it does not end.* The candidate stops 100 minutes after the heating because the
       window does (`max_after_s`), not because the load came down: in the 20 minutes after
       its end (`local_base_s`) the load is still `low_w` above the load around the
       candidate (the lower of the medians before and after it, which is here the one
       before: the house draws more after the "cycle" than before it);
     - *it weighs more than the heating*: 0.46 kWh against 0.31 kWh. An appliance that
       heats spends its energy heating (a washing machine: 0.5 kWh of heating for 0.1 to
       0.3 kWh of motor; a dishwasher's pump is a few tens of watts).

     A candidate without two heatings apart is dropped when **both** hold. Either alone
     would lose true cycles: an eco wash tumbles for more than 100 minutes after its heating
     (it goes on, but weighs less), and a short cold-ish programme beside other loads may
     weigh more in its low phases (but ends). Two heatings apart are their own evidence, as
     for `min_low_s`: the eco programme on a busy evening is untouched. What is given up: a
     washing machine started as the evening's loads come on and running beside them is no
     candidate that evening; it is learned from its other runs.
   - **A heating the steps did not pair whole.** With nothing declared, the water heater of
     the reference installation (2.2 kW for about three hours) is in the curve, with the
     solar production and the cooking of noon on it: the steps often make a use of 50
     minutes of it and leave the rest unpaired. That use is an anchor, and the two hours left
     were "activity outside the heating phases": a candidate of one heating phase of 140 to
     220 minutes, four alike in 15 days, proposed as `cycle-2200w-2` (once validated, 1
     detection right of 3 and 214 % of the dishwasher's energy). Two rules, both of what the
     words already meant: the **low activity** is counted in the minutes where the candidate
     draws from `low_w` to under `heat_w`; and a candidate with a **heating phase longer
     than `long_s`** (2 h 30, the length from which an activation is never part of a cycle)
     is dropped. The first one also drops the candidates that are a heating and nothing else
     (30 minutes at 1.8 kW, twice on one morning of the benchmark).
   - **Where a chain too long is cut** (`_cut`). Since point 10 the heating that would make a
     chain span more than `max_cycle_s` started the next chain. For two runs of the eco
     programme back to back that is the fourth heating: three heatings, then one, and
     neither piece is the programme (the first one holds a run, found by `adopt`; the second
     run is lost). The chains are now made without that limit, and one that spans more than
     the longest cycle is cut in two between the heatings that leave **the longer piece the
     shortest** (the longest pause, then the latest, between two cuts as good), each piece
     cut again while too long. Two runs are two pieces of about one length whatever the
     number of heatings of each: `h1 h2 | h1 h2`; with a kettle of that power an hour before
     the first run, `k h1 h2 | h1 h2`; an unrelated heating 2 h 20 before a run, or after
     it, is cut from it (`u | h1 h2`, where the rule of point 10 gave `u h1 | h2`). A
     heater cycling for hours gives pieces of two to four hours, as before. Cutting at the
     longest pause alone was considered: in a programme whose heatings are 94 minutes apart
     the pause between two runs (drying, then loading again) is shorter than the one inside
     a run.
   - **The programmes that recur adopt first** (`adopt`). The parts were taken nearest
     first, whatever the cluster. On the morning of the six heatings, once cut as above, the
     first piece (four heatings) held the eco programme's two and, more closely, the three
     heatings of a cluster of two other candidates; that cluster took it, then lost its own two
     candidates to the eco programme (a cluster smaller than `min_cycles` gives its
     candidates away): a "cluster" of one part, and a true run not counted. The clusters of
     at least `min_cycles` now adopt before the others; a cluster that gave a candidate away
     adopts nothing, and one that adopted gives nothing away.

   Measured. The reference installation (15 days, `--cycle-truth`): in the add-on's
   configuration and in the first one, the same runs found (7 of 10, 7 detections right of
   8, energy 94 % and 93 %), the same template, **10 cycles** counted for it instead of 9
   (the second run of the morning of the six heatings: its two heatings 93 minutes apart are
   now a candidate's), and 23 and 22 candidates instead of 26 and 25: five single-heating
   candidates less (two evenings, a late afternoon, two that were a heating alone), none of
   them over a run of the dishwasher, and that morning cut differently. The rest of the
   benchmark is byte for byte the same. With nothing declared: the false template of the
   water heater is **no longer proposed** (40 signatures instead of 41), the programme's
   results are the same (8 runs of 10 found, 8 detections right of 9, energy 60 %), from 31
   candidates instead of 39; it counts 7 cycles instead of 8 (that morning's first piece now
   ends where a 1.1 kW use of 99 minutes starts, and a 770 W use that straddles its end is
   taken out of its last heating, read 1.3 kW: not adopted), and 9 runs of 10 overlap a
   candidate instead of 10 (the tenth was under a candidate of one 221-minute heating
   phase, the water heater). The evening of the issue, replayed (2026-12-03 to 05, the
   add-on's configuration): the 20:26 candidate is gone, the 11:21 one (the dishwasher's
   run, two heatings) is unchanged. The synthetic evaluations below (eco programme, seeds
   3 to 6; three appliances, seeds 7, 11, 13) are unchanged to the last figure, candidates
   included: none of their days has such a candidate or a chain to cut.

   **Not covered.** A single heating followed by a low activity that ends, or that weighs
   less than it (20 minutes of oven, then an hour of a 100 W load that stops), is still a
   candidate. Two runs back to back of *different* lengths, or a chain cut for another
   reason than two runs, may still be cut inside a run; `adopt` then finds what is whole.
   With nothing declared, the candidates of noon are still those of a curve the steps do not
   pair well (a use that straddles the end of a candidate was taken out of its last heating:
   point 12).

12. **A use paired across a heating** (#182, add-on 0.51.0+). The case point 11 left, on the
   reference installation with nothing declared. A morning run of the dishwasher ends with a
   heating of 1979 W from 10:01 to 10:13 (the load above the base: 2.1 kW during it, 130 W
   the minute before). At 09:56 something of 770 W went on, and off before 10:00; the steps
   did not pair that off, and paired the up of 09:56 with a down of that size at 10:57, in
   the middle of another appliance's run. The "use" of 766 W from 09:56 to 10:57 is not part
   of the candidate (it ends after it: the window stops at 10:14, where the next chain's
   starts), so it is one of the `others` whose claim is taken out of the candidate's own
   power, minute by minute: the heating read 1285 W, 38 % under the programme's, and the run
   did not count for it.

   The candidate's window and members are not the cause: a use that crosses the window's end
   and does run during the heating must be taken out (the load then holds both, and the
   heating would read 2.8 kW). What is wrong is the pair, and the curve says so: at 10:00
   the load holds 130 W above the base, under a use that claims 766 W.
   - **A use the curve shows off** (`_Load.absent`): a steady use (not a cycling session,
     not a recognised cycle) with a whole minute of its span where the load above the base,
     switched loads out, is under **half** its power. Half, not the 15 % of the other
     tolerances: a minute's mean moves with the noise and with the base (a fridge that
     stops), and the test must not doubt a use that is there. Since add-on 0.55.0 (#189)
     it is `LoadLevel.absent` (§ 4.5) on **the points the step detector read** (`read` of
     `find_cycles` and `find_skeletons`: a late solar reading set aside, #86), the
     switched loads taken out of each minute (`taken`): on the raw curve half a minute of
     a production the solar meter had not reported yet could make a use that is there
     look off. Since the steps no longer pair across such a minute (0.53.0) the test only
     seldom speaks: on the reference days with nothing declared, 11 uses are in doubt with
     both readings, 3 with the raw curve only (among them a pump's run of 3 h 30 at
     911 W, which is there) and 1 with the detector's points only; with the add-on's
     configuration no use is read differently. No candidate cycle changes, and the
     benchmark is the same to the last figure in every configuration.
   - **During a heating of the cycle** (`_Load.own_power`), such a use claims at most what
     the load holds besides the heating and the uses not in doubt: `min(claim, own -
     heating)`, where `own` is the load above the base and the load around the cycle,
     without the other claims, and `heating` what the cycle's heating members draw in that
     minute by their steps. Only when the curve holds the heating itself (`own` at least
     85 % of it, `bridge_tol`): a "heating" that is a wrong pair too tells nothing, and the
     claim stays whole. A use on the curve during the heating and off later (an up paired
     with the down of a later use of the same appliance) is thus still taken out: the load
     holds it there.
   - Outside the heatings nothing changes: under a low phase nothing tells a use that is
     there from the cycle's own activity.

   Both the candidates (`find_cycles`) and the cycles found from their heatings
   (`find_skeletons`) read their own power this way.

   **Considered and not kept.** (a) *Never take out a use that crosses the window's end*
   (the issue's wording): wrong whenever the use is real. (b) *The heating's step power as a
   floor under every heating minute, whatever the other use*: tried first; it moved the
   heating powers of most candidates by a few tens of watts (every overlapping claim a
   little above what the minute means hold was cut), and on the synthetic three-appliance
   days it traded right cycles between seeds for no gain. The curve's verdict on the use
   keeps the change to the pairs that are wrong. (c) *End the use at the first minute it is
   off, everywhere*: it would also add its power to the low phases of every candidate under
   it, with nothing to show that it is theirs. (d) *Repair the pair in the step engine*: the
   right place for the day's uses, but another problem (which down was its end is not always
   on the curve), and every score of the benchmark depends on it.

   **Measured** (reference installation, 15 days, `tools/benchmark.py --cycle-truth`,
   against add-on 0.50.0). Nothing declared: that candidate's last heating reads 1794 W
   over 13 minutes (1979 W in its whole minutes, its two edge minutes included in the
   phase) instead of 1285 W, and the programme counts **8 cycles, from 7**; runs found 8 of
   10, 8 detections right of 9, energy 60 %: unchanged, as is the template's first heating
   (2227 W 14 min; the second 2081 W 11 min, unchanged); one other candidate of that
   morning reads differently. Add-on configuration and first configuration: scores,
   template, recognised cycles and the benchmark's JSON identical; five and three
   candidates read differently (heatings 5 to 200 W higher, or heatings of 1 kW that were
   read as a low activity, on the busiest middays), two of them over a run of the
   dishwasher (a heating 5 W and one 19 W higher). Synthetic evaluations: the eco
   programme (20 days, seeds 3 to 6) unchanged to the last figure; three appliances (60
   days), seeds 1 to 13: unchanged for twelve seeds, and on seed 11 one more cycle
   recognised, wrongly (a washing machine running under a tumble dryer, read as the
   dishwasher's programme; it was not recognised at all before): 74 recognised for 61
   right, from 73.

   **Not covered.** The use itself is still a use of the day, with its energy: the pairing
   is not repaired. A wrong pair under a low phase, or over a heating the steps measured
   with it (the heating's own step power is then wrong), is taken out as before.
13. **A heating phase the steps do not hold** (#204, add-on 0.58.0+). On the reference
   installation with the pulse trains (`--variable --pulses`), a Sunday lunch was read as a
   run of the dishwasher (12:13 to 15:49, distance 0.45 from the programme's template). A
   candidate's phases are read on the curve, minute by minute: its first "heating" was
   twelve minutes whose means go from 0.6 to 4.6 kW (several loads of a meal being cooked,
   not one), **2237 W** on average, where the template has a heating of 2155 W; its second one
   was a true use of 1.8 kW an hour and a half later, where the template has its second
   heating. The distance compares phases, and these were the template's. But the uses the
   steps had made under the first phase were two pairs of **1586 W and 1629 W** (the chain's
   anchors, with the 1.8 kW one: each within 15 % of the next): no element of 2.2 kW had
   been switched on. Without the pulse trains the candidate reads differently (a first
   heating of 3 kW over 7 minutes) and is not recognised.
   - **What the steps measured under a heating phase** (`_measured_w`): the power of the
     candidate's heating-like members (steady, from 800 W) while one of them is on in the
     phase. Two that run together add up (a heating that starts in two steps), two in a row
     average by their time in the phase (a heating paired in two pieces).
   - **The rule** (`heatings_held`, in `attribute`): in each heating phase the distance
     aligns with a heating of the template, that measure is at least `heating_share`
     (**0.77**) of the phase's power. A heating element has one power, and its phase is that
     power and a pump: on the reference days the steps of the true cycles read 0.87 or more
     of their phase (every configuration), on the synthetic days 0.82 at the lowest (some
     400 phases judged); the lunch's first phase reads 0.73, its second one 0.84. The measure is compared with the candidate's own phase, not
     with the template's heating: tried first, with the tolerance of the recognition from
     the heatings (15 %) and then 20 %. The steps of a true heating read 0.86 of the
     template's on the reference days with nothing declared and 0.80 on a synthetic one,
     against 0.75 for the lunch, and a cycle whose phase and steps agree was refused when
     its phase was far from the template's, which is the distance's matter.
   - **Not judged.** A heating phase with no such member under it (the steps missed the
     heating: the curve is all there is, as before). And one that draws `heating_share` of
     the template's heating in the minutes where none of them is on (at least 2 min 30 of
     them, `topup_min_s`): the heating runs without them, so it is not theirs. The synthetic
     days have the case: a washing machine's heating the steps did not pair, and a hob
     switched on five minutes into it, of which they made a pair of 1.1 kW.
   - A candidate the nearest template refuses this way may be another's (the next nearest
     within the distance whose heatings it holds). The recognition from the heatings
     (point 6) compares each heating's own step power with the template's and is unchanged.

   **Measured** (reference installation, 15 days, against add-on 0.57.0). With the pulse
   trains: that cycle goes, 9 detections right of **10**, from 9 of 11 (runs found 9 of 10,
   energy 92 %: unchanged); nothing else differs in the benchmark's result. The five other
   configurations (fixed thresholds, first configuration, nothing declared, add-on
   configuration, with `--variable`): identical. Synthetic evaluations (eco programme,
   seeds 3 to 6; three appliances, seeds 7, 11 and 13): unchanged to the last figure.

   **Not covered.** The registry learns as before: the stored candidates have their
   phases, not what the steps measured under them, so such a candidate may still count
   among a programme's cycles (with the pulse trains the programme has 11 cycles and a
   second heating of 12 minutes, against 10 and 11 minutes without them; whether that
   candidate is the difference was not checked). One false cycle is all the reference days have of the kind: the threshold stands
   between it and the true heatings, not on a distribution.

**Evaluation** on synthetic cycles (`tests/test_cycles.py`, `--eval`: a dishwasher, a washing
machine and a tumble dryer on about half of the days each, random phase durations and powers,
the motor in bursts, noise, a fridge, kettles, an oven, a hob, a water heater and a TV; 60 days,
every learned template used). Seed 7, before and after add-on 0.27.0: precision 0.85 and 0.85,
recall 0.63 and 0.71 of all the cycles (0.83 and 0.83 of the cycles that do not overlap another
appliance's: the gain is on the overlapping ones, recognised from their heatings), median
energy error per recognised cycle 7 / 3 / 9 % and 5 / 2 / 5 % (dishwasher / dryer / washing
machine; biased upwards by 8 / 7 / 12 % and 5 / 1 / 6 %), 1–3 % on the heating phases. The
false positives are almost all a recurring "oven + fridge" pattern, which the user would not
validate. Cost: about 3 ms per day for the candidates, and under 1 s for the registry's
clustering of 200 days on amd64.

An **eco programme** (`tests/test_cycles_skeleton.py`, `--eval`): a pump of 25–45 W, two
heatings of about 2 kW, the second 90–96 minutes after the first, a drying that draws nothing,
on seven days out of ten at random hours, with the loads above and a busy evening (television,
lights, a computer). 20 days, seeds 3 to 6, every learned template used:

| | before (add-on 0.22.0) | after |
|---|---|---|
| Templates learned | 1–2 | 1 |
| Recall | 17–47 % | 100 % |
| Precision | 29–100 % | 100 % |
| Median energy error per cycle | 43–136 % | 7–15 % (biased upwards by 9–27 %: the fridge and the evening's loads during its low phases are in its template) |

**On real ground truth** (reference installation, 15 days, `tools/benchmark.py
--cycle-truth`, § 8.11): a dishwasher whose Home Connect operation state is the truth, **not
declared** to the analysis (as for anyone without it), the add-on's configuration
(`--from-report`, night threshold 150 W, adaptive threshold, cold appliances). It ran 10
times: 8 times an eco programme (about 3 h 30), once a programme with three heatings, once a
short one (1 h 15).

| | before (add-on 0.22.0) | after |
|---|---|---|
| Runs with a candidate overlapping them by half | 4 of 10 | 9 of 10 |
| `multiphase` signature proposed | none | `cycle-2200w`, from 5 eco cycles: 2.18 kW 14 min, then 2.09 kW 11 min 94 min later |
| Once validated: runs found | – | 6 of 10 (4 from candidates, 2 from their heatings alone) |
| Detections where the state was known, right | – | 6 of 7 |
| Energy of the cycles found against the run mode's measure (§ 4.10) | – | 96 % |

With the cycles read through midnight (#131, add-on 0.32.0, same 15 days and configuration):
9 of the 10 runs have a candidate (8 on `main` just before it, measured the same way), and
the run whose second heating is after midnight is found, from its heatings: **7 of 10 runs
found (6 before), 7 detections right of 8 (6 of 7)**, energy 94 % of the run mode's (96 %). Nothing else moves in
the benchmark, in the add-on's configuration or in the first one (no connected appliance).

On a contributor's installation (issue #131: a dishwasher started at 22:00 every time, its
second heating at 00:33) the same replay shows what is still in the way, none of it at
midnight any more: the meter stays silent for a minute or more while the heating draws a
steady power, and the falling edge after such a silence made no step (the detector needed
readings in the window before it; fixed in add-on 0.35.0, #149, § 4.2: the second heating is
then a use, 2.26 kW from 00:33 to 00:37, and so is the burst); the first heating (1.5 kW for 21 minutes) ends in a short
burst at 2.2 kW, three steps that are no pair; and the second heating lasts 4 min 30 (under
`heat_min_s`) at 2.25 kW, half as much again as the first (over `bridge_tol`). That run is a
candidate neither before nor after this change.

With those three fixed (add-ons 0.34.0 to 0.36.0, point 8), the same replay (9 days, the heat
pump, the oven, the hob and the car declared as sub-meters; the dishwasher ran 5 times, from
22:00 to 03:10 on four nights and once on a morning): the nights of 27/11 and 01/12 are one
candidate each with both heatings, from 21:57 and 22:06 to 00:40 (1.20 and 0.98 kWh; they
stopped at 23:12 and 00:06 before, with one heating), at a distance of 0.14 from each other
(1.31 before); the night of 24/11 (no reading of the sub-meters yet: the heat pump is in it)
has both heatings too, at 0.69 and 0.57 of the others (2.0 and 2.4 before); the morning run
is a candidate (it was dropped as too long), with a third heating that is another load; the
night of 29/11 still has none (a car charging and a water heater cycling over the first
heating, which is not a use). Three cycles within the distance are needed for a signature:
these 9 days give a cluster of two, so the programme is not proposed yet on them. With the
template of that cluster given as validated, the three nights are recognised (the cycle ends
at 00:38–00:40, the heating after midnight is absorbed on both days) and the morning run is
found from its heatings alone. Without the sub-meters, the heat pump (0.3 to 1.4 kW) is in
every candidate, now up to 4 h long: the nights of 24/11 and 27/11 are at 0.15 of each other,
that of 01/12 has a third "heating" that is the heat pump (§ 4.17 is the way to take it
out). On the reference installation nothing moves (`tools/benchmark.py`, both
configurations, byte for byte): no cycle there shows a second element that is then chained.

Learned from the first 8 days only (3 eco cycles), the template finds the same runs on the 7
days after. The detection that is not the dishwasher (a pair of 2 kW heatings 86 minutes apart
on a morning) is at a distance of 0.55, near the limit; two more fall where the state was
unavailable and cannot be judged. The four runs missed: the one whose second heating is after
midnight (the day was analysed up to midnight, its candidate held one heating; found since
add-on 0.32.0, point 7), two whose
heatings run with other loads (a 2.75 kW step that is the heating plus something else;
heatings the step detector did not pair at all on a busy afternoon), and the short programme, of which there is one example. The heat-pump dryer of
the installation has no heating phase (about 450 W for an hour and a half): it is no
multi-phase cycle in this sense, and its state followed in run mode (§ 4.10, #79) is the way
to count it. Without a validated template, the 15 daily reports are those of add-on 0.22.0,
byte for byte, except their list of candidate cycles.

**Left for later**: subsequence matching of two *different* appliances run back to back in
one candidate (two runs of one programme, or a programme among other heatings, are found by
the registry since add-on 0.47.0, point 10),
the low phases of a template learned among other loads (the energy above), a cycle that
starts more than 3 hours before midnight and ends after it (the next day does not see it
whole), heatings of different powers in one
programme, merging the templates of one appliance's programmes, a phase timeline in the
panel, the CPU and memory cost on aarch64, and comparing with the other leads of #26 (hidden
semi-Markov models, deep-learning NILM).

### 4.10 Ground truth from a measured device (`groundtruth.py`, #14)

A power sensor that measures one appliance (a smart plug, an appliance's own meter) tells
exactly when it ran. `nilm_core/groundtruth.py` turns it into a ground truth, learns a
signature from it and evaluates the curve-based recognition against it. Pure (no clock, no
I/O): the add-on uses it to learn an appliance from a temporary plug (§ 8.6), and the nightly
self-test (§ 8.7) uses the same functions on a measured device it hides from the analysis.

1. **Runs** (`runs_of`). The readings are piecewise constant: a Home Assistant state holds
   until the next one (no hold limit, unlike the sub-meters of § 4.1: a plug at 0 W records
   nothing for hours), and `unavailable`/`unknown` mean no data. The appliance runs from
   `on_w` (20 W); pauses shorter than `max_gap_s` (10 min) stay inside one run (a
   dishwasher's pauses, a thermostat); runs shorter than a minute or never reaching
   `min_use_w` (50 W) are standby noise. The periods with data (`covered`) are returned too.
2. **Kind of a run**, in the engine's terms. `multiphase` when it has heating (from
   `CycleConfig.heat_w`, at least `heat_min_s`), at least `min_low_s` between `low_w` and
   `heat_w` (a pump, a motor) and the length of a cycle (`min_cycle_s` to `max_cycle_s`);
   its phases come from `cycles.segment` on its per-minute power, so they compare with the
   engine's candidates. `cycling` when its high level (half its 90th percentile) is crossed
   at least 6 times with a duty of at most 85 % (a thermostat): median on-time and period.
   `steady` otherwise; its power is the time-weighted median while at the high level.
   Raw readings, not per-minute means, decide: an oven's thermostat (2.4 kW / 0 W) has no
   time between 50 and 800 W, a dishwasher's circulation pump has a lot.
3. **Learned signature** (`learn`): the most frequent kind (ties: multi-phase, cycling,
   steady); steady: the most frequent duration band, the median power and duration of its
   runs; cycling: band `session`, the medians of power, on-time, period and duty;
   multi-phase: the runs' phase sequences are clustered like the registry's candidates
   (`cycles.cluster`, `match_distance`), the largest cluster is the programme and
   `cycles.template_of` its template; its power is the heating power. `recognisable` is
   false below the step threshold (a multi-phase one needs a heating phase).
4. **Evaluation** (`evaluate`, `merge_evaluations`, `detections`). A detection and a true
   run match when they overlap by at least `min_overlap` (half) of the shorter one;
   detections outside the covered periods are left out (nothing can say whether they are
   right). Several detections of one run all count as correct and the run as found once.
   `precision` = correct / detections, `recall` = found / runs, `f1`, and the energy ratio
   detected / true. `detections(summary, id, match, template)` lists what a stored day
   recognised as one signature: its activations whose registry id (`Matcher.match`) is it
   and, with a template, the candidate cycles within the match distance (what the analysis
   recognises once the template is validated).

**Connected appliances** (#79, `state_runs`). An operation state (`run` / `stop`) is a ground
truth of *when* without any power sensor; the curve says *how much*. A run is a period in one
of `on_states` (pauses in another state shorter than `max_gap_s` stay inside), of at least
`min_run_s`. Without `until` it is clipped to the day; with it (add-on 0.39.0+, #142: the end
of the hours read after the day, § 3 *What a day is*) a run **belongs to the day it starts in**
and is measured whole on the curve continued after midnight, the run that started the day
before being left to that day; `cut` marks the one still running at `until` (kept in the
day's truth and its energy, left out of the learning and of the evaluation, like a use the
day's end cuts). The covered periods are the day's plus the tail of such a run. Its power is what the residual load (the report's curve: the
house without the sub-meters and the other switched loads, the appliance's own run-mode load
kept) draws above the baseline around it (§ 4.3, `known.measure_run`), and `_classify` then
gives its kind, level, cycling figures and phases as for a measured run (no step needed). The
optional entities add, per run:

- a **phase state** (`drying`, `cooling`…): `named_phases`, `{state, offset_s, duration_s,
  power_w}` (mean excess power), consecutive equal states joined;
- a **programme state** (a `select` or an `enum`): `program`, the state holding most of the run;
- an **energy counter**: `counter_kwh`, its delta from the start to 20 min after the end
  (`counter_lag_s`; capped at the next run), None without a reading before the start or after a
  reset. A 0.1 kWh counter reporting every 15 minutes is wrong by up to 0.1 kWh on one run, but
  the deltas of consecutive runs telescope: over many runs only the last remainder is lost.

`learn` adds for such runs (`source: "state"`): `named_phases` (per state, the median power and
duration, in cycle order), `programs` (per programme: uses, most frequent kind, median power,
duration and energy, the template of a multi-phase one), and for a multi-phase appliance with
programmes the template of the most used programme (`program`). The counter: once the runs with
a counted energy reach `min_counter_kwh` (1 kWh, so a 0.1 kWh resolution is within 10 %),
`counter_ratio` = counted / measured, and `energy_kwh` / `cycle_kwh` are the measured ones times
that ratio (`measured_kwh` keeps the curve's): the counter is the appliance's own meter, the
curve has the appliance's neighbours in it. The power is not scaled: the signature must match
what the curve shows.

Synthetic results (`tests/test_connected.py`): a heat-pump dryer ramping over 3 minutes to
~330 W for 1 h 40 next to a fridge: the step mode measures 0 kWh, the run mode 0.49 of 0.53 kWh
(−8 %); a dishwasher cycle (two 2 kW heatings, a 90 W pump) bounded by its state: energy within
2–5 % over 10 seeds, kind `multiphase` with its heating; 8 dryer days with a 0.1 kWh counter
every 15 minutes: 4.50 kWh counted for 4.49 kWh true, ratio 0.98, energy of a use 0.568 kWh for
0.562 true (0.581 from the curve alone); two programmes give two templates and the second one's
expected signature; relays with sharp steps unchanged.

**Uses that are there without the appliance** (#207, add-on 0.59.0+). `evaluate(others=)`
takes what the same signature has on the same day analysed **with the appliance's meter
subtracted** (the self-test has that day: it is the real one). A detection that matches no
run and is one of them (same overlap rule) is another appliance of the same power: counted
in `others` / `others_kwh`, left out of `detections`, `false`, the precision and
`detected_kwh`. A detection that matches a run is right whatever else is there.
`merge_evaluations` adds them up when a part has them. Without `others` nothing changes.

Synthetic results (`tests/test_teaching.py`): an oven (2.35–2.45 kW, 35–50 min, three days
out of four) next to a fridge, kettles and a water heater, 8 days: learned `steady`/`medium`
within 60 W, recall and precision ≥ 0.9, energy ratio within 15 %; a dishwasher on 6 days:
learned `multiphase` with its five phases, recall ≥ 0.75 before and recall and precision
≥ 0.75 after its template is applied.

### 4.11 Live detection (`live.py`, #17)

The *Live* tab (#17 phase 1, add-on 0.12.0+ for the core) shows steps as they happen so that
the user can label them ("this is the toaster"). The engine runs on a stream of readings and
gives **the same steps as the night** (but a changeover, § 4.2, which the night alone splits
in two): what the user labels is exactly what the nightly analysis sees. Pure (no clock, no I/O), like the rest of the engine:

```mermaid
flowchart LR
  ST[raw states, one at a time] --> SB[SampleBuilder: samples up to a bound]
  SB --> SS[StepStream: provisional, confirmed, cancelled steps]
  SS --> LP[LivePairer: events, pairing, sessions]
  LP --> CR[CandidateRanker: top 3 per event]
```

1. **Samples** (`signal.SampleBuilder`). The states are pushed as they come; the samples
   are built up to a time bound (a few seconds behind the clock live, so that PV and grid
   readings of the same moment are both in; the next reading's time when replaying). Same
   rules as § 4.1 (`sample_at`), same sum of several meters (unknown until each has
   reported). Readings older than the hold rules need are forgotten (the last valid one is
   kept).
2. **Steps** (`steps.StepStream`). A jump is judged once the window after it is complete,
   with the same medians as `detect_steps`; a candidate is confirmed once no later one can
   be merged into it, so `window + merge` after the step (~35 s on a 10 s meter). With the
   night threshold (§ 4.2), every jump is judged once `max(window, 60 s)` has passed, as the
   minute of PV after a small step must be known (`LiveDetector` keeps the PV of the samples
   and gives `pv_quiet`); the order, and so the merges, stay those of the night. With
   sub-meters that measure, a confirmed step is held until no sub-meter can explain it any
   more, 45 s and the merge delay after it, and a step a sub-meter explains is cancelled
   (§ 4.12). With the noise-adaptive threshold (§ 4.2, #88), every reading is measured
   once its window is complete, in time order, by the night's own `NoiseTracker`,
   `low_candidate` and `StepMerger`, so the stream gives the night's steps, the `low` ones
   among them, at the same delay as without the option (the noise needs nothing later than
   the reading's window). A low step never takes a provisional step and goes no further
   than the update that lists it (`LiveStep.low`): no event, no candidate, and the feed is
   the one of the option off. Before
   that, a **provisional** step comes after 3 readings (or 10 s), from the median of what is
   known after the jump; neighbouring jumps of the same sign share one; the confirmed step
   takes the id of the nearest provisional one of the same sign, and a provisional step no
   confirmed one can claim is **cancelled** (a spike). Provisional steps between 60 % and
   100 % of the threshold (the night threshold where PV is quiet) are flagged `small` (the
   guided mode says "too small") and never
   open an event. With a PV meter, the samples pass through the same `SolarHold` as the
   night (the solar doubt, § 4.2) before the stream: none waits while the panels produce
   nothing; in production a sample reaches the stream once the solar value of the samples
   has changed, or 60 s later, so the steps (provisional and confirmed) come that much later
   than the curve. The windows come from the meter interval: given (the night's: the median
   of the day), or estimated from the last 100 readings.
3. **Events** (`live.LivePairer`): one line of the feed. A switch-on (provisional, then
   confirmed or cancelled) opens one; a confirmed off-step closes the running event closest
   in size (`pair_steps`: `max(60 W, 25 %)`, ties to the most recent); an off-step with no
   running event is an event of its own (negative `delta_w`: switched on before the view
   started). Since add-on 0.55.0 (#189) an event **the curve shows off** in a whole minute
   before the off-step is not a candidate (the night's rule, § 4.5, #184; not asked of a
   session). The detector keeps the minute means of the points it read for as long as an
   event may run (6 h) and answers with `LoadLevel.absent`; its base is `base_w`, the base
   load of the last analysed day (`live_service.last_base_w`: `energy_kwh.base_w` of the
   last summary, the very base the night's pairing used that day), or the lowest whole
   minute seen since the view started when that is lower. A base too low only lets a pair
   through; one too high could refuse a use that is there, hence the minutes seen: for
   that, the house without the load must fall by half its power under every minute the
   view has seen and under yesterday's base. Without a base (no day analysed yet) nothing
   is tested. Replayed over the 15 reference days (a view left open all day, the base of
   the day before): 274 of the feed's 1100 closed uses crossed a minute off by the
   night's own level; 3 of 856 do with the test (their day's base differs), 121 uses are
   paired otherwise (a thermostat's bursts of 50 s each closed by its own off-step
   instead of the next one's: 48 sessions for 56, the fragments of two bursts joined
   into the series they belong to, up to 56 bursts in one), and what cannot be paired
   stays as it is: 444 off-steps alone for 296, 369 switch-ons left running for 221, as
   the night leaves them unpaired. A switch-on of at least 600 W within 120 s of the off-step of an event whose
   steps are all as close and of the same size (20 % of their median) continues it as a
   **session** (the cycling rule of § 4.4), `confirmed` from the 6 steps the night needs.
   The night's split of a step combining a cycle and another appliance is not done live.
   **Burst series** (§ 4.5, #87): each closed event gives its bursts as the night would see
   them (its session from 6 steps, else its short on/off pairs), kept for 75 minutes (five
   times the longest period), and `burst_series`, the night's own function, runs on them.
   When the event completes a series (its fourth block) or continues one, the series is one
   event (`series`, a session `confirmed` at once): the earliest event still held takes the
   steps of the others, which are **cancelled** (they leave the feed, as a spike does). So a
   thermostat is one line per burst for its first three blocks, exactly what the night would
   say if it stopped there, then one line; each later burst opens a line while it is on and
   joins the series when it closes. `prune` keeps a series for 15 more minutes (its next
   burst may come) and the bursts of the events it forgets, so a 10-minute thermostat makes
   its series in the service, which forgets events after 15 minutes. Not done live: the
   validation of the pairs; and once in a series the bursts of a fast train count one by one
   where the night counts their session once (only the median power can differ).
4. **Candidates** (`live.CandidateRanker`). For each event, the registry signatures (named
   or not, not those the user ignored) of the groups it can still be in, within twice the
   registry tolerance (`Matcher.near`, the registry's own rule): a session matches
   `cycling`; a closed event the band of its duration and multi-phase appliances (it may be
   their first phase), and `cycling` too when it is a burst (at least 600 W, under 5 min: it
   may be one burst of a thermostat, whose signature is a cycling one); a running event the
   bands its elapsed time allows (`short` is out after 10 min, a session after 2 min, or
   5 min from 600 W); an orphan off-step all of them. Score =
   `exp(-d²/2)` (`d` the distance in tolerances: 1 at the center, 0.61 at the edge of the
   night's tolerance) × 0.85–1 from habits (share of its uses at this hour, uses per week).
   A switch (a switched load, or one given by the caller) that changed the same way within
   30 s scores 0.95 (0.5 if its known power is far). A step across which the PV median moved
   by half the threshold is `pv_moved`: its scores are halved, so never above "maybe".
   Levels: ≥ 0.6 `likely`, 0.3–0.6 `maybe`, else `unknown`. Ranked again when the event
   changes, and `rerank(now)` for running events.
5. **Replay** (`live.replay`) streams a stored day (the raw histories of `analyze`) reading
   by reading through the whole pipeline, with the night's meter interval by default.
6. **The stop of a guided use** (`guided.find_stop`, #129, add-on 0.31.0+). The pairing of
   3 is the right rule for a feed nobody helps; it never closes the event of an appliance
   whose stop is not one confirmed step of its size. For the one event the guided mode
   follows (`LiveDetector.guide`), more is known: the level before its switch-on (the
   **baseline**: the median of the window before it, final once the step is confirmed) and,
   later, the user's word that it is off. `find_stop` reads the points the step detector
   read since the switch-on (kept 15 minutes) with two rules:

   | Rule | Without the user's word (`WATCH`) | Once "it is off" (`SAID_OFF`) |
   |---|---|---|
   | **Back to the baseline**: the last stretch where the level (the median of the next readings) stays within the tolerance of the baseline, entered by a fall; the stop is its first reading | `max(30 W, 15 %` of the on-step`)`, 3 readings (2 from a 20 s meter), a fall of ≥ 50 % of the on-step within 90 s | `max(40 W, 30 %)`, 2 readings (1 on a slow meter), a fall of ≥ 20 % within 120 s; a rise in that stretch whose height is not the on-step's within 35 % is another load that came and went, and is looked past |
   | **A drop of the size of the switch-on**, when the level is not back: the fall ending at a reading (the largest begun within the window before it), where the level stops falling, which did not come back up to where it was | – | 50 % to 160 % of the on-step, summed over at most 120 s; the closest in size, the last of equals |

   With the user's word, only the readings up to `guided_lag_s` after it count (30 s, or
   three reports of the meter; one minute more with a solar meter, whose samples wait for
   the solar doubt). When they are all in and neither rule holds, the use is `settled` with
   `best`, the largest lasting drop (at least `max(10 W, 10 %)`), for the user to take or
   not; `guided_stop(ts)` closes the event at a time the user gave. A stop found closes the
   event through `LivePairer.close` (`closed_by`: `baseline`, `drop` or `user`): its off-step
   is the fall when that can be the appliance's own (50 % to 160 % of the on-step, capped at
   125 %), else the on-step (other loads are in the fall, or only its last stage was read),
   so `power_w` stays the mean of two steps. The off-steps of that stop are *claimed*: those
   that had opened a line of their own in the 180 s before it are cancelled, those the stream
   confirms up to 90 s after it open none (each at most 1.5 times the off-step plus the
   pairing tolerance; a step the pairing gives to another running event stays that event's).
   The feed's own pairing still applies to the guided event (`how: step`), and nothing
   changes for the others: the stream, the steps and the night are untouched. Each decision
   is a line of `LiveDetector.guided_log`, which the service logs.

   | Likely cause (#129) | The feed alone | Guided |
   |---|---|---|
   | Small appliance, inrush: +340 W at the start, 250 W when it stops (threshold 300 W) | No off-step: runs for ever | Baseline, three readings after the stop |
   | Stop in stages (930 W, two halves 40 s apart) or as a ramp over a minute | Two unknown stops of 465 W, the event runs for ever | Baseline at the end of the last stage; the two half steps leave the feed |
   | Off-step smaller than the on-step (1 kW at the start, 600 W at the stop) | An unknown stop of 600 W | Baseline; power 800 W |
   | A 150 W compressor stops in the same seconds as a 400 W appliance | An unknown stop of 550 W | Not the baseline (150 W under it): found as a drop once the user says it is off |
   | A heater starts 3 s after the stop / in the same second | One step of +1100 W | Baseline (two readings at it are enough for the median of three) / nothing to read: `settled`, the user gives the time |
   | Meter reporting once a minute | Confirmed more than 3 minutes after the stop | Second reading after the stop; the first with the user's word |

   Calibration: replayed on a real day of a meter reporting every 8 s (15 s at times) with
   electric heaters cycling in two stages, the feed's pairing left 24 of 165 switch-ons
   running for ever and paired many others with a later step of the same size. Followed one
   at a time as a guided use would, 131 were closed by the baseline rule (most within a
   minute of their start: the two-stage stops), 30 by the feed's pairing, 4 by neither. With
   the first rule off and the user's word 20 s after that stop, the search gave the same
   time within 16 s for 103 of the 122 tried. That day is no ground truth (nobody noted the
   stops) and a house that busy is the hard case; the bounds above come from it and from
   the synthetic causes.

The service that runs this pipeline while a panel watches, and its API, are in § 8.8.

Tests (`tests/test_live.py`): the samples of the stream equal those of `build_samples`
(PV dropouts, import/export, kW, several meters, battery, sub-meters); replayed synthetic
days give exactly the steps of `detect_steps` (noise, overlapping loads, multi-phase
appliances, motor bursts, solar with dropouts, recorder gaps, irregular readings, 2 s
meters, the night threshold on a solar day with meter drift, cloudy days with a slow or late
solar meter in `tests/test_solar_doubt.py`, the noise-adaptive threshold alone and with the
night threshold, the solar doubt and late sub-meters in `tests/test_adaptive_threshold.py`); closed events equal `pair_steps` (without a base; with one, `tests/test_pairing_pass.py`); a hob is one session with the night's cycle
count; on 60 uses of 6 steady appliances the right one is first in ≥ 80 % and in the top 3
in ≥ 95 %. A day of a 10 s meter replays in about 0.1 s. Burst series
(`tests/test_bursts.py`): a 1 kW heater on for 40 s every 4 minutes for 2 hours is one
cycling use at night (30 bursts, duty 0.17, 0.33 kWh, in the curve too) and one live session
with the same start, end, count, on-time, period and duty; kettles, a microwave used six
times, a hob session and eight synthetic days of multi-phase cycles are unchanged; a
dishwasher's candidate cycle is the same with a heater bursting next to it; a radiator
behind a relay (two levels) is one use; a slow thermostat makes its series with the
service's pruning. The stop of a guided use (`tests/test_guided_stop.py`, #129): `find_stop`
on hand-made readings (the baseline and how many readings say it, a dip, a level under the
baseline, a drop of the size of the on-step and one that is not, a stage of a larger fall, a
thermostat's pauses, another load between the stop and the user's word, `until`, a slow
meter); each cause of the table above as a synthetic stream fed reading by reading, where the
feed alone keeps the event running and the guided use closes it at the right time with one
line in the feed; a stop hidden by a load starting in the same second (nothing made up, the
user gives the time), an irregular meter with a gap around the stop, a clean stop (the same
use as the feed's, told earlier), the lines logged, an appliance still running when the user
says it is off, a meter gone silent, a spike followed, late off-steps opening no line.

### 4.12 Sub-meters off the grid meter's clock (`submeters.py`, #85)

The residual load subtracts each sub-meter reading by reading (§ 4.1). That is right for the
energy, but a sub-meter does not report at the instant the grid meter sees its appliance
switch. On the reference installation a Zigbee plug announces a change tens of seconds before
or after the grid meter, another one only reports every 43 s, and an appliance that modulates
every 5 s is read at different instants by its plug and by the grid meter. Between the two
reports the subtraction is wrong by the whole power of the appliance:

- a late (or early) report leaves a pulse or a hole of the appliance's power, as long as the
  lag: two steps, and a phantom activation;
- a start-up peak that lasts 3 s on the grid meter and 40 s on a plug that reports every 40 s
  digs a 40 s hole: two steps where the house load had none;
- a load that modulates faster than the meters report makes the residual jump by its power
  levels as long as it runs.

Measured on the reference installation, analysed day by day (4 days, an appliance of up to
2.4 kW that modulates on a plug, 87 changes of 300 W or more of the plug): 53 steps of 300 W
or more within a minute of them, against 42 when the plug is not subtracted at all. The
subtraction added steps instead of removing them.

**What is done.** The detection is left alone: the steps are those of `detect_steps` on the
plain residual, and the curve and the totals keep the plain subtraction. The steps the
sub-meters made are then **marked `explained_by` the sub-meter**, as a switched load marks its
own (§ 4.3), so that pairing, sessions and signatures ignore them
(`report.explained_steps`, `submeters.SubmeterEchoes`). Each sample keeps what each sub-meter
took out of the residual (`Sample.subs`), so everything is read on the grid meter's own
timeline, with the hold rules of § 4.1 already applied.

The evidence is always the same, reading by reading: where the sub-meter's subtracted value
changes, the residual load moves **against** it (the other way, by as much or more: the house
stayed, or went the other way) instead of staying still (**followed**: it moves by less than
40 % of the change, the house moved with the sub-meter).

1. **Echo**: the step is the sub-meter's report itself. Measured as the detector measured the
   step (medians of the windows before and after), the sub-meter's value steps the other way
   by the step's size; and between two readings at most `merge` apart, within `merge` of the
   step, the sub-meter makes that change while the residual makes the opposite one (within
   `max(60 W, 25 %)`, the tolerance of the pairing). The detector's medians halve a step when
   the lag is about half the window (an even number of readings), so an echo is a step of
   40 % to 100 % (plus the tolerance) of the sub-meter's change. A one-reading peak of the
   sub-meter is no change (its medians do not move).
2. **Partner**: the house's own step, which the sub-meter reported early or late. A step of
   the sub-meter's sign, within 45 s (`LAG_S`) plus `merge` of the echo (steps are dated by
   grid readings), which has the size of the sub-meter's change when measured on the load
   **with that sub-meter not subtracted** (so a halved step is recognised too). One partner
   per echo: the nearest free step before it, else the first one after it. An echo without a
   partner stays explained (the start-up peak: two echoes, no step of the house).
3. **Modulated**: within the detector's windows around the step, the sub-meter moves at least
   three times by 40 % of the step or more (two moves are one use), the house does not follow
   it (against at two of those moves at least), and the step is no larger than twice the
   largest move plus the tolerance (read late, a sub-meter that pulses by *A* is wrong by −*A*
   to +*A*).

Neither an echo nor a modulated step is accepted where, around the step, the house follows
the sub-meter more often than it goes against it: a step of the house that meets, at the same
reading, a move of a sub-meter that reports with the grid meter looks like a late report at
that reading alone.

**Unchanged where sub-meters are synchronous.** Nothing is explained without the residual
moving against a sub-meter at the very readings where it changes; a sub-meter that reports
with the grid meter is followed, so its installation gives the same steps and the same report
(tested: the report is identical but for `quality.submeters`). Without a sub-meter that
measures, the code does not run. **Estimated** sub-meters (an estimation integration's power)
are left out: they change with the state of their entity, not with a measurement. A device
**hidden** by the self-test (§ 8.7) or left in the curve by teaching (§ 8.6) is not a
sub-meter of that analysis: its steps stay.

**Why not re-time the subtraction** (apply each change of a sub-meter at the time of the
matching house step, then detect). It needs the house step of every change, found on another
signal, before the detection; on the reference installation most false steps come from a load
that modulates, where no change can be matched to one step, and a sample-level correction
tried offline removed 83 steps but created 44 new ones elsewhere. Marking steps can only
remove steps, never create or move one; the detector and its live twin stay as they are; and
a step waits for one bounded delay in the live view. Its limit: a real step of another
appliance that falls inside a lag or a modulation is measured on a disturbed load (wrong size,
or merged with an artefact), as before.

**Live** (§ 4.11). The explanation is fed the steps in time order and looks no further than
`LAG_S + merge` around one, so the live detector runs the same code on the same steps and
samples: a step the stream confirmed stays provisional until every step within that reach is
known (the stream has nothing pending before it, `StepStream.settled`), then comes out
confirmed, or cancelled with `explained_by` (its event is cancelled). With the night
threshold nothing changes in practice (a step already waits a minute); without it, a step is
confirmed about a minute after it instead of 35 s. Without a sub-meter that measures, nothing
waits.

**Measured lag** (`quality.submeters`, `SubmeterEchoes.lags`). For each sub-meter that
measures, the report gives the steps its reports explained and, for its isolated changes of
at least the smallest step threshold (no other change of half that within the lag and the
window), the lag between its report and the grid reading where the load without that
sub-meter jumps by the same size: 0 when the report falls between that reading and the one
before it (the subtraction is then right), positive when the sub-meter reports late, negative
when early. `changes`, `located`, the median `lag_s`, `lag_min_s`, `lag_max_s`. Teaching
(§ 8.6, #80) can read it to know how far a plug's instants are from the house's.

**With the solar doubt (§ 4.2) and the burst series (§ 4.5).** The sub-meters are read against
the points the detector read: the samples once the solar doubt is set aside, each with what
the sub-meters took out of it, in the night (`report.explained_steps`) and live (the points
that leave `SolarHold`). While a reading is set aside the load is held at its level, so a
change of a sub-meter there counts as followed, never as evidence. The doubt dates a step of
the house up to a minute late, which can put it out of an echo's reach: it then stays (a
limit, tested). Explained steps are not paired, so they never become bursts: a plug that
reports each burst of a thermostat 30 s late no longer makes a phantom series.

Real data (reference installation, 9 days analysed day by day with the rest of 0.16.0 at
work; the grid meter reports every 6 to 15 s, so the detector's window is 20 to 47 s depending
on the day). Around the 87 changes above: 53 steps of 300 W or more before, 10 after (42
without subtracting the plug), and of the 3 activations of 90 s or less that started there 1
is left. Over the 9 days 55 steps are explained: 46 by that plug (modulation, and reports
15 s late), 5 by a freezer's plug (its start-up peaks, 400 to 540 W held for one 43 s
reading), 3 by a pump's meter channel (an off reported 15 s late, with the house's own step
as partner, and the first reading after an outage) and 1 by another plug; the days go from
2752 to 2689 steps, 363 to 360 activations (a phantom activation of 3 hours, an on-step
closed by a plug's echo, is gone: its 0.9 kWh return to "unexplained") and 167 to 164 daily
signatures. The measured lags of the isolated changes are 0 to 0.6 s for the meter channel
and 2 to 6 s for the two plugs. On the 8 whole days of the benchmark (§ 8.11), against the
same engine without the explanation, the steps go from 297.6 to 296.6 per day, the registry
keeps its 45 signatures and the measured device its scores. The live replay gives the
night's steps and explanations on each of the 9 days. One false explanation was found and
fixed on the way (a pump's one-reading inrush right after another appliance switched off:
rule 1), and a sample-level correction was dropped (see above).

Tests (`tests/test_submeters.py`, synthetic): a 1.5 kW appliance on a plug that reports up to
45 s late on a 20 s interval, or up to 45 s early, 24 switchings: every step it leaves is
explained and the steps left are exactly those of the same house without the appliance, on
regular and irregular grid readings; the report has the activations of the house without it;
a freezer whose 3 s start-up peak lasts 40 s on its plug, 38 starts: the same; a hob that
pulses every 13 s on a plug read every 5 s: at most a quarter of its steps left, and none
explained when the plug reports with the grid meter, whatever switches during the session; a
synchronous plug with another appliance of the same power switching within 45 s: no step
explained, report unchanged; estimated sub-meter: nothing explained; self-test: the hidden
device keeps its steps and is found 12 times out of 12; live equals night on all of them,
with the night threshold and with the estimated interval too; a day of clouds seen late by
the solar meter with the plug late or early: live equals night, and the steps left are those
of the same day without the appliance (but for the limit above); a heater that bursts every
5 minutes on a plug 30 s late: a phantom series without the explanation, none with it.

### 4.13 Cold appliances (`cold.py`, #89)

A fridge or a freezer is the most favourable appliance under the thresholds: a compressor
that runs a few minutes, pauses and starts again, day and night, all year. Lowering the
threshold is not enough to name it (§ 4.2: the noise-adaptive threshold finds half of a
freezer's cycles, a detection often covers two, and tens of other small uses a day come with
them). On the reference installation the reason is plain once the low steps are listed: at
night **every edge is there**, and the pairing is what fails. Two such appliances run, one
of +82 W / −73 W for 9 min every 43, one of +117 W / −91 W for 4.6 min every 22 with a
14-minute run every fourth one; a compressor starts higher than it stops, so the off-step of
the larger one is the size of the on-step of the smaller one, and "the on-step closest in
size" (§ 4.5) mixes them. So these appliances have their own model, behind the option
`cold_appliances` (off by default; it needs `adaptive_threshold`, and does nothing without
it).

**Input.** The `low` steps of the adaptive threshold that no sub-meter and no switched load
explains (§ 4.2; the unpaired ones too), the curve the detector read, and the cold models the registry already holds
(`AnalysisConfig.cold_models`). The small uses are not read: their pairing is the problem
(they are made afterwards, from the steps the cold appliances left, § 4.14).

**Learning** (`learn`), in the quiet stretches only: no solar production at the two edges of
a run (`PvQuiet`, with a solar meter) and no step of the fixed thresholds within 5 minutes
of it (`Quiet`).

1. Every on-step is tried with every off-step that follows it within an hour (off-step from
   0.55 to 1.2 times the on-step), unless another edge of the same size lies in between: a
   periodic appliance would else pair each start with a later stop too.
2. The pairs of one appliance are **dense** in (on-step, off-step, run length): within 12 %
   or 8 W on each step and 20 % or 45 s on the length. The pairs of two different appliances
   are not: their length is anything. The densest group (at least 5 runs) is taken, each edge
   in one run only, its edges are removed, and the search goes on.
3. **Regularity.** The usual pause of a group is its shortest common one (the longer ones
   are holes). A group is a rhythm when at least 4 of its pauses are that one within 15 %,
   and at least 60 % of them are it, or it with up to 3 runs missing in between (longer
   pauses are not judged: the chain was not followed there). A load of constant power and
   length switched at any time (a fan on a timer) fails here. A period above 2 hours is not a
   compressor.
4. Two groups with the same steps are one appliance, since the curve cannot tell their edges
   apart: their union when it is a chain at least as regular as each (the long run of the
   example above), else the larger one alone. The runs of the same steps that fill a hole of
   the chain are adopted whatever their length.

**The model** (`Model`) is a two-state machine with explicit durations: `on_w`, `off_w`,
`power_w` (the mean power of a run, measured on the curve above the level before and after
it, on the runs during which no other low step occurs), the usual run lengths (`on_modes_s`,
the most frequent first; `on_s` is the first), the mean run `run_s`, the usual pause
`pause_s`; `period_s` = `run_s` + `pause_s`, `duty` = `run_s` / `period_s`.

**Following** (`follow`) is the best path of that machine through the low steps of the whole
day, quiet or not (sizes within 1.5 times the learning tolerance: the noisy hours measure
worse). The candidate runs:

| Run | What it is | Score |
|---|---|---|
| `detected` | An on-step and an off-step of the model's sizes, a usual length apart | 2 |
| `detected` | The same with another length under one period, no other edge of the appliance in between (a door left open) | 1.5 |
| `completed` | One step; the other edge **found in the curve** where a usual length says it is due | 1.2 |
| `placed` | One step; the other edge not found, placed by the mean run | 0.6 |

An edge is looked for in the curve (`find_edge`) with the detector's statistic on 60 s
medians, at every reading of the window where it is due (the usual length ± its tolerance):
it is one when the largest move in the right direction is 0.5 to 1.5 times the model's step
and 3 times the noise of the window. This is the edge "under the adaptive threshold": where
the model says one is due, a lower bar than the detector's is enough.

A dynamic programme keeps the chain of non-overlapping runs with the highest total score
minus the cost of its transitions. From one run to the next, the pause is the usual one
(a quadratic cost, 1 at twice the 30 % tolerance), or the usual one with one or two
runs missing (0.5 each: they are **filled**, evenly, and moved to their edges when the
curve shows both), or anything else (1.5: the chain is broken there); no pause under 40 %
of the usual one. So a detection that spans two runs (an off-step and the next on-step
missed) is two completed runs, a run without any step between two others is filled, and a
stray step of the right size does not pay for the break it causes. The appliances are
followed one after the other, the one with the most runs learned first, and a step belongs
to one of them only.

**The estimate.** Where more than two runs are missing, the appliance is not followed, and
no run is reported: its energy there is the duty learned in the quiet hours times the mean
power (`estimated`: `[{start, end, power_w}]`), also before the first run and after the last
one of the day. It is an estimate, not a detection, and every place that shows it says so:
`estimated_kwh` next to `energy_kwh` in the report, the registry and the benchmark, "22 %
estimated" on the appliance's row of the day and "Of which estimated" in the review card.
The duty of the quiet hours is used as it is: a fridge opened all day runs more than at
night, and the estimate is then low.

**Report.** `cold`: per appliance `{id, on_w, off_w, power_w, on_s, on_modes_s, run_s,
pause_s, period_s, duty, learned_cycles, cycles: [{start, end, how}], counts, estimated,
energy_kwh, estimated_kwh, model?}` (`learned_cycles`: the quiet runs the day's model comes
from, 0 when the stored one was followed; `model`: the registry id it was given). Each one is
also a daily signature of kind `cold` (band `cold`, id `cold-<power to 10 W>w`, one use per
run), and takes its energy in the curve as the signatures do (`curve[].signatures`,
`energy_kwh.signatures`): what it explains leaves the unexplained share, the base load being
the level under it. `activations` and the ordinary signatures are untouched; `small_uses`
no longer has the pairs made of the steps of its detected and completed runs (§ 4.14).

**Persistence.** `registry.update` makes one signature of kind `cold` of the days'
appliances with the same steps (`cold.alike`): its model is the weighted median (age × quiet
runs learned) of the days that learned it, its count the runs, its energy the days' (with
`estimated_kwh`), its occurrences the runs. It keeps its id, label and review like the others
(matched by its steps; by its power for one declared before it was seen), is proposed after
5 runs on 3 days as any signature, and fades when no day has it. `registry.cold_models` gives
the models back to the next analyses (`service._run_day`):

- a model the quiet hours teach again takes the stored id and the day's values, unless its
  period is not the stored one within 25 % (a night that showed only the long runs): the
  stored model then stays;
- one they do not teach (a heater regulating all night) is followed with its stored values,
  and reported only when 15 % of the runs its period expects in the day are `detected`: an
  appliance that is gone still finds a few steps of its size from other loads, and would
  otherwise be estimated for ever (measured on the reference installation, where one of the
  two got a plug in the middle of the period: a few phantom runs and 0.4 kWh a day without
  the rule);
- one the user ignored is followed (its steps stay its own) and not reported: its energy is
  unexplained again.

**Decisions on the ticket's open questions.**

- *Two appliances that look alike: one group or two?* Two when either step differs by more
  than the tolerance (12 % or 8 W), whatever their periods: this is the case of the reference
  installation. One group at most when both steps are the same, because no edge can then be
  given to one or the other: their union is a signature only if it is itself regular (it
  usually is not, and nothing is proposed). Splitting them by period was not built: it would
  need each chain to stay in phase over hours, which two compressors do not.
- *Defrost and hard-start peaks.* Not modelled. A one-reading inrush is ignored by the
  detector's medians. A defrost heater (400–500 W for some minutes) is above the fixed
  thresholds: it is an ordinary use with its own signature, and the cold appliance simply
  has a hole there (filled or estimated).
- *How the day estimate is shown.* As energy only, never as runs, with its share next to the
  total wherever the total is shown.

**Not live.** The live view lists the low steps and opens no event for them, with or without
the option (`tests/test_cold.py` compares the feeds): naming a compressor's step as it
happens is left for later.

**Measured** (`tools/benchmark.py --adaptive --cold`, § 8.11, reference installation, 8 days,
150 W night threshold, the ~64 W cold appliance hidden, its plug covering 3 whole days and
one afternoon, 110 runs):

| | #88 (small uses) | Cold appliances |
|---|---|---|
| Runs found, registry-free score | 52 % | 76 % |
| Detections right, registry-free score | 82 % | 82 % |
| Runs found by the cold signature alone | – | 63 % (69 of 110) |
| Its runs that are right | – | 85 % (70 of 82) |
| … without solar production | – | 67 % found, 94 % right |
| … with solar production | – | 55 % found, 70 % right |
| Daily energy against the plug | 0 % | 107 % (worst day 109 %), 22 % of it estimated |
| House energy unexplained | 16 % | 12 % (cold: 3 %) |
| Ordinary signatures | 45 | 45 |

The appliance is learned without its plug, on the second night of the period (the first
one taught the other appliance only), and proposed: the same id on every day after, 170 runs
on 7 days. The 7 % above the plug are in the power: the curve shows 73 W during a run where
the plug reads 64 W, the same gap as on the steps (+82 / −73 W). The second cold appliance
(96 W during a run, no plug) is found on the 8 days. The other devices, the steps, the small
uses and the ordinary signatures are unchanged, and with either option off the result is the
one of before (compared key by key). The runs still missed are those of the busy hours
(cooking, a thermostat cycling), where neither edge is a low step: they are estimated. The
parameters are not sharp: the fill limit (1 to 4), the tolerances and the costs move the
runs found between 54 and 69 % and the energy between 106 and 113 %.

Tests (`tests/test_cold.py`, synthetic, `synth.Compressor` and `synth.cold_day`): a fridge
and a freezer with other steps and periods on a curve noisy under the sun and busy in the
evening are two signatures, each energy within 20 %, all their night runs found; the long run
of the freezer is the same compressor; a detection spanning two runs is split into two
completed runs at the real edges; a missed run is filled where it was; more than two missing
runs are an estimate of the right energy; irregular small loads, a load of constant length at
any time, pure noise (4 to 40 W, and a changing sky), four runs only, a large cycling heater
and two appliances with the same steps make no cold signature (never two for the last); with
either option off the report is the one of before, with both on it is that one plus the cold
appliances; the live feed is unchanged; the registry keeps one signature per appliance with a
stable id, proposes it after three days, keeps its label and review, gives the model back; a
night that teaches nothing is followed from the stored model; an appliance that is gone is
not reported; an ignored one is not either; the hourly energy goes to the registry id; the
settings; the benchmark's score.

### 4.14 Long small uses (`small.py`, #110)

A small appliance that is **not** cyclic and stays on for hours (a television, a set-top box,
a desktop computer: about 100 W for one to four hours) makes two low steps hours apart and
nothing in between. The pairing of § 4.2 fails on it in three ways: its on-step is the size
of a cold appliance's off-step a few minutes later (a fragment of 10 to 20 minutes instead of
a use of 2 hours); two unrelated low steps hours apart are easily the same size (a "use" of
3 to 6 hours that never was); by day a big load or the solar production hides one of the two
steps. So a long small use is not accepted on its steps: it is accepted on the **level** of
the curve. Everything here is behind `adaptive_threshold` and changes nothing without it.

**Order.** `analyze` first marks the low steps a sub-meter or a switched load explains
(`explain_low_steps_of`), then follows the cold appliances (§ 4.13, unchanged: they never
read the small uses), then makes the small uses from what is left. `cold.Track.edges` gives
the low steps each run of a cold appliance is made of: those of its detected and completed
runs (`SmallConfig.cold_steps`) are its own and are not paired again; the step of a run that
was only placed stays free.

**The level** (`Level`, `level_of`) is the curve the detector read, one median per minute,
minus what is already explained (`explained_power`): the uses of the fixed thresholds made of
two steps and the switched loads, each **from the size of its on-step to the size of its
off-step** (for a switched load, the steps it explains at the two ends of each run), and the
runs of the cold appliances the curve showed (detected or completed; a placed or
filled run is where the model expects it, and subtracting it would dig a hole). Some minutes
are **unknown** (`masks_of`): one minute around each step of those uses and loads, and the
whole of what cannot be subtracted (a cycling session, each burst of a burst series, a
multi-phase cycle), and the minutes where the level is **under zero** (#219, below). The
**floor** of a stretch is the 20th
percentile of its known minutes: the level once the short-lived loads on top are left out.

**Beside a load measured by its runs** (#115; an appliance followed by its state, § 4.3: a
dishwasher, a dryer). Its state lasts two to four hours, most of them at nothing: the drying
of a dishwasher, the pauses between two phases. The level was first unknown from the start of
the state to its end, which on a real installation hides a quarter of the waking hours and
loses a use that starts three minutes **after** a cycle (the half hour before its on-step,
where the floor is read, was all unknown). The rule now:

- the level is unknown in the minutes where the load **draws**: those whose median power
  above the run's baseline (its `profile`) is over `SmallConfig.idle_w`, 30 W, with a minute
  on each side (`active_spans`). 30 W is under the smallest step the adaptive threshold keeps
  (40 W): a phase of the load that can make a low step is always hidden, so the load's own
  consumption cannot come out as a long small use. The median of the minute, not each
  reading: by day the curve's noise would hide every other minute. The other minutes of the
  state are read like any other;
- **what the house draws above the baseline during the state is the load's** (it is its
  energy in the split, § 4.3). A small appliance that starts during the state raises that
  excess: those minutes are not idle ones, and no use is made from them. It is found when
  it starts once the state is over, or from the end of the state when it goes on for half
  an hour beyond it (#218, below);
- **no use is followed through a stretch where the load draws for more than a quarter of an
  hour** (`hidden_gap_s`, the tolerance on a hidden end; `Level.block`): what the level did
  for an hour under a dryer is not known, and a use that "spans" it on its two steps alone is
  two steps hours apart with nothing in between. On the reference installation this is what
  removes the one long use the narrower mask alone added (82 W over 5 h 26, across a
  dishwasher's cycle and a dryer's). What may still be read **around** such a stretch is
  below (#218).

`idle_w = None` gives the first rule back. Without such a load nothing changes.

**Around a stretch a connected appliance hides** (#218, add-on 0.63.0+). On a real house the
two connected appliances run on most days at the hours a television is on, and five of
twelve lost sessions were lost to them (#216, below). The stretch itself stays unread, for a
reason the curve gives: between its heatings a dishwasher's pump draws 50 to 100 W for a
quarter of an hour at a time, by steps of the size of a television's, and a heat-pump dryer
moves by 100 W from one minute to the next. A plateau of 90 W inside a run is the appliance
as often as it is anything else, and no learned cycle places its pump to the minute (the
length of a programme changes by an hour from one run to the next). So a use is read on
what is seen of it **outside** the stretch, in two ways:

- **Two steps, one on each side** (`across_ok`). The pair is tested as any other, with what
  the stretch may have covered measured and left out:
  - the two steps are the same size within **half** the usual tolerance (`across_tol`: 10 W
    or 12.5 %). The level says less, the steps must say more;
  - one stretch only, lying between the two steps, and the known minutes on its two sides
    are half of the use, the stretch counted (`min_cover`): a use is not mostly what nobody
    saw;
  - raised after the on-step and before the off-step against the outer floors, as for any
    pair, each floor read on its own side of the stretch;
  - **the level comes out of the stretch where it went in**: the floor of the half hour
    after it against the floor of the half hour before it (inside the use), within 40 % of
    the step (`back`). More than that, and the use itself may have stopped behind the load;
  - that measured change left out, the level never stays for 3 known minutes under the
    higher of the two outer floors plus 60 % of the step. It is the rule of any pair: only
    what the load that hides the stretch may have covered is forgiven.

  The last point is what the trial of #216 lacked. It held each side against the floor on
  its own side alone; an evening's level is above the night's floor for hours, and the
  off-step of a television at 23:24 was paired with an unrelated on-step at 17:29, a dryer's
  35 minutes in between (the 82 W use above, back). With the rule kept on both sides, that
  pair fails where the level is back at the afternoon's floor for a quarter of an hour at
  21:20.
- **One step, the other end behind the stretch** (`find_stop`, `_ends_hidden`). A use
  followed from one step reaches the stretch still raised. It is kept, **as far as it was
  seen** and that end `unknown`, when:
  - it was seen for 30 minutes at least (and half of those minutes are known), raised up
    to the stretch;
  - **beyond the stretch the house is back where it is on the other side of the step**: the
    floor of the half hour there within 40 % of the step of the floor beside the step. What
    raised the level started (or stopped) while the load drew. This is the check `open_end`
    never had, and why that option made half uses of anything: tried without it in #216,
    it added some 25 long uses in 29 days. With a floor that is still raised beyond the
    stretch, the use goes on past it, and only its other step can say how far (the pair
    above);
  - **the level is at that floor right beside the step** (the median of its first 5 known
    minutes there within 40 % of the step of the floor). The floor is the 20th percentile
    of half an hour: when a television stops a quarter of an hour after a 45 W load did,
    the floor "after" that load's off-step is the house without the television, and the
    walk back from it rides on the television's raised level as far as the stretch. One
    such use came out on the 29 days measured, with the television's own. Nothing else
    vouches for a use at its hidden end, so its step must be its own.

  The energy of the hidden part is not the use's: during the state, what the house draws
  above the run's baseline stays the load's.

`across_tol = None` and `hidden_end = False` give the rule of #115 back. The taught
appliances (§ 4.16) get the hidden end too (`find_stop` is theirs as well), not the pair.

Between its two sizes a subtracted load follows a **settling curve** (`_Runs.power`,
`SmallConfig.settle_s`, 25 minutes; a straight line for a run much shorter than that). A
heating element draws less as it warms up, fast at first: on the reference installation the
water heater's on-step is 25 to 200 W above its off-step on 10 days of 11 (about 1.85 kW
against 1.75 kW).
Taken out at one power it leaves a step of about 100 W at its end, which cuts any small use
that runs across it; along a straight line it leaves a hole of 30 W in the middle of its run.
What else changed during the load shows as a slope instead of a step: a small use whose
on-step is merged into the load's own is not seen from that side (missed, not invented).

**Edges** (`Edge`, `edges_of`). An edge is one free low step, or two of the same sign within
a minute (`merge_s`) with no other between them: an appliance that stops in two stages, 60 W
then 40 W half a minute later, has no off-step of the size of its on-step, and the two
together are one. Both readings are candidates; a pair of two single steps is taken before
one that needs a merged edge.

**Two steps** (`pair_long`, `pair_ok`). Every pair of an on-edge and an off-edge of the same
size (20 W or 25 %), 30 minutes to 8 hours apart, is tested:

- the floor of its first half hour is above the floor of the half hour before it by 60 % of
  the step, and the floor of its last half hour above the floor of the half hour after it as
  much. An on-step paired with the off-step of something else fails here: the level after
  that off-step is the level before it;
- in between, the level never stays for 3 known minutes in a row under the higher of the two
  outer floors plus 60 % of the step: followed from either step, the raised level reaches
  the other one. Two unrelated steps hours apart fail here;
- at least half of its minutes are known.

The pairs that pass are taken the shortest first, each step once; one that is the same raised
level as one already taken (each covers half of the other, powers within 30 %: the steps of a
compressor nothing follows, just before the on-step and just after the off-step) is dropped.

**One step hidden** (`complete`, `find_stop`). Each edge still free is followed on the
level: forwards from an on-step, backwards from an off-step, while the level stays above the
floor on the other side of the step plus 60 % of it. Once it has been back down for 3 known
minutes, the use has ended, and its end is the last minute it was seen raised. It is kept
only when all of this holds, else nothing is reported:

- it lasted 30 minutes to 8 hours, and half of its minutes are known;
- the stop is known within 15 minutes: the last raised minute and the first minute back down
  are no further apart (in between, the minutes are unknown: the load that hides the step).
  The end reported is the last raised minute, so the use is never longer than what was seen;
- past the stop, the floor is back within 40 % of the step of the floor before the use: the
  house returned to where it was.

Each end says how it was found, as the runs of the cold appliances do: `detected` (a step) or
`level`; the use is `detected` (two steps) or `completed` (one step and the level). Its power
is the mean of its two steps, or the size of the one that was seen.

**The other small uses.** `pair_steps` then pairs what is left as before (§ 4.2), and a pair
of 30 minutes or more must pass the same test of the level or it is dropped.

**The steps of a dropped small pair are paired again** (#231, add-on 0.66.0+;
`other_small_pairs`). The closest size wins (§ 4.5), and at that power an on-step whose
off-step was never seen is the closest to many: the low steps are all about the same
size, and one stays open for six hours. The case, on the reference installation: a television on its
test plug for 97 seconds (+102 W and −99 W, their reactive steps agreeing, neither taken by
anything else). An on-step of about 100 W of 16:23 was still open; the off-step went to it,
that pair of 5 h 06 failed the test of the level above and was dropped, which frees its
steps and pairs nothing again: the use was not reported at all. The analysis of the next
day, whose three hours of context start after 16:23, made the right pair. The pairing of
the fixed thresholds had lost uses the same way, and pairs again since #189 and #200
(§ 4.5); the small pairing now does the same, at most `PAIR_PASSES` (4) times, until a pass
makes nothing new:

- a pair is dropped by the validation on the load (§ 4.5, as any use) or, from 30 minutes,
  by the level (`pair_ok`): in both cases its off-step then only takes an on-step **more
  recent** than the one it was dropped with, and its on-step an off-step **earlier**
  (`refused` and `ended` of `pair_steps`). No pair is made longer than one that was
  refused; the steps that were in no dropped pair pair as in the first pass;
- all the pairs, those kept before and the new ones, are validated together each time.

Measured against add-on 0.65.0, on the 15 reference days and on 22 more recent days
(27/11 to 18/12), every flag set of § 4.5. It only adds: every small pair of before is
still made, none of the new ones lasts 30 minutes, and nothing else of the reports moves
(the uses of the fixed thresholds, the cold appliances' runs, the long small uses and
their signatures, the cycles, the breakdown; the plain thresholds, the first configuration
and nothing declared have no small use and are identical).

| | 15 reference days, before | after | 22 recent days, before | after |
|---|---|---|---|---|
| Small uses a day | 15.1 | 20.9 | 11.5 | 17.3 |
| Pairs added (under 1 min / 1 to 5 / 5 to 15 / 15 to 30) | | 95 (27 / 20 / 26 / 22), 1.8 kWh | | 154 (28 / 36 / 39 / 51), 3.1 kWh |
| Long small uses a day, their signatures | 4.1 | the same | 3.5 | the same |
| Television (never declared): sessions found / whole | 5 / 4 of 9 | **6** / 4 | 11 / 7 of 30 | **13 / 8** |
| Uses of its power: the television's / all | 5 / 24 | 6 / 26 | 154 / 1462 | 163 / 1515 |
| Its energy found inside its sessions | 48 % | 51 % | 49 % | 51 % |
| Energy of the uses of its power outside its sessions | 93 % | 96 % | 319 % | **340 %** |
| ... with `--variable --pulses` (inside / outside) | 65 % / 118 % | 67 % / 121 % | | |
| Of its reactive power too: the television's / all (inside / outside) | | | 10 / 57 (31 % / 81 %) | 15 / 94 (32 % / 95 %) |
| Freezer, its meter hidden: detections right, without the registry | | | 432 of 507 (85 %) | 434 of 500 (87 %) |
| Electrolyser (57 W), its meter hidden: detections right | 3 of 11 | 3 of 10 | | |
| Pump, plugs, dishwasher's cycles, cold appliances, signatures | | identical | | identical |
| The template a plug teaches, rehearsed every day (`--rehearse`, § 8.11) | | | 4 of 24 uses, 7 of 15 right, the service's on 17 of 20 days | identical |

The use of 97 seconds is found (21:27:37 to 21:29:14, 101 W) and its session counts as
found whole. **One figure goes the wrong way**: the energy of the uses of the television's
power outside its sessions (+0.05 kWh on the reference days, +1.04 kWh on the recent
ones, for +0.05 and +0.09 kWh inside). The new pairs are small uses as the others are:
among those of the television's power on the recent days, 9 of 53 are the television, for
154 of 1462 before,
and the house has other loads of that power (§ *The others at that power*). Against the
curve they are neither better nor worse than the pairs of before: the median of the
readings between the two steps is above the minutes before the on-step **and** after the
off-step by half the pair's power for 45 % of them on the reference days and 57 % on the
recent ones (48 % and 67 % of the pairs of before). The rehearsal of a taught template
reads the edges and the level before these pairs are made: it does not change.

Tried and not kept:

- **The level asked when the pair is chosen** (an on-step is not a candidate when the pair
  would last 30 minutes and fails `pair_ok`; the #184 way), alone or with the passes above.
  Alone, the same figures against the truths, to a point. But the off-step then tries
  every open on-step of its size against the level, and the pairs of before are no longer
  all made: 16 of them go on the reference days and 9 on the recent ones, and two new
  pairs last more than half an hour (65 W and −85 W 4 h 30 apart; 145 W and −119 W 55 minutes apart).
  A pair of hours accepted on the level for want of a closer one is what § 4.14 avoids.
- **`LoadLevel.absent`** (no pair across a whole minute under half its power above the
  base, § 4.5) on top of the passes: 6 more pairs and 7 fewer on the reference days, the
  about the same share of them held by the curve. Half of 100 W is within what the base is off by,
  as noted in § 4.5.

Limits. A pair under 30 minutes is only validated on the load (§ 4.5: the low readings
above the base plus 60 % of its power), which says little by day: about half of the small
pairs, new or not, do not show as a rise and a fall on the curve around them. That figure
says less than it seems: the runs of a freezer on its plug fail the same test as often
(below, #235). They are
listed apart and count in nothing (§ 4.2). An off-step whose wrong pair passes both tests
keeps it, as before.

**A check of the curve for the short small pairs: tried, not kept** (#235; no engine
change). The idea: refuse a small pair under 30 minutes when the curve does not show a
rise at its on-step and a fall at its off-step, and let its steps pair again (the passes
above). Measured against add-on 0.66.0 on three day sets that do not overlap: the 15
reference days (14 to 28/11), the 14 following days (29/11 to 12/12) and 9 later days
(13 to 21/12) that no earlier change was measured on.

*What the test is worth, pair by pair.* Two truths give pairs whose two steps are known:
the freezer with its meter hidden (the pairs at its power that the real analysis does not
have: 78 on the 23 days its plug reports, of which **51 are a run of the freezer to the
step**, both steps within 90 s of the plug's, and 27 are not), and the pairs at the
television's power that touch none of its sessions' ends (188 on the three sets, other
loads of that power or wrong pairs, nothing says which).

| Test | Freezer's own runs (51) | Other pairs at its power (27) | At the television's power, not its edges (188) |
|---|---|---|---|
| On the curve: median between the steps above the 5 minutes before and after by half the power (the figure of #231) | 29 pass (57 %) | 17 pass (63 %) | 110 pass (59 %) |
| On the level of § 4.14 (the cold appliances' runs, the uses of the fixed thresholds and the switched loads taken out, unknown where they switch): the same medians, 30 % of the power | 44 pass, 5 unknown, 2 fail | 8 pass, 12 unknown, 7 fail | 87 pass, 78 unknown, 23 fail |

On the curve itself the test tells nothing: a run of the freezer the plug vouches for
fails it as often as any pair. Another compressor of 95 W runs 4 minutes in every 20, and
at 60 to 100 W whatever else switches within five minutes moves the medians by the pair's
own power. On the level, where those runs are taken out, the freezer's runs pass (2 fail
of 51: a load of 100 W that starts during the run), but so do most of the others: a wrong
pair is an on-step and an off-step of the same size a few minutes apart, and between the
two the house **is** higher by that size, whatever switched. A rise and a fall is what a
pair of two steps already is. And the level is unknown around 4 in 10 of the pairs at the
television's power (a minute's median does not hold a pair of under two minutes; the
minutes around a switching load are masked).

*As a rule in the pairing* (`other_small_pairs`: the pair refused, its steps free for the
next pass; unknown: kept). Add-on configuration with the reactive power, the television
and the dishwasher as truths; reference / following / later days where three figures are
given:

| Variant | Small uses a day | TV sessions found | TV, following days: the television's / all uses of its power, energy outside | ... of its reactive power too | Freezer hidden, following days: runs found, right / all | ... later days |
|---|---|---|---|---|---|---|
| Add-on 0.65.0 (before #231) | 15.1 / 12.4 / 11.4 | 5 / 10 / 5 | 114 / 880, 280 % | 8 / 42 | 345, 306 / 368 | 158, 133 / 168 |
| **Add-on 0.66.0 (kept)** | 20.6 / 18.4 / 16.6 | 6 / 11 / 6 | 120 / 922, 301 % | 13 / 66 | 345, 307 / 357 | 168, 144 / 176 |
| On the curve, half the power | 11.9 / 13.4 / 11.4 | **5** / 11 / 6 | 118 / 900, 290 % | 11 / 46 | 345, 307 / 359 | **155, 133 / 165** |
| On the level, 30 %, both sides known | 17.7 / 16.9 / 14.7 | 6 / 11 / 6 | 119 / 912, 294 % | 12 / 57 | 345, 308 / 359 | **166, 142 / 174** |
| ... 50 % | 16.8 / 16.6 / 13.9 | 6 / 11 / **5** | 117 / 909, 292 % | 10 / 54 | 345, 308 / 359 | 166, 143 / 175 |
| ... 10 minutes before and after | 17.2 / 16.6 / 14.6 | 6 / 11 / 6 | 119 / 913, 295 % | 12 / 58 | 345, 308 / 359 | 164, 138 / 170 |
| ... a side alone when the other is unknown | 17.1 / 16.6 / 14.6 | 6 / 11 / 6 | 119 / 912, 294 % | 12 / 57 | 345, 308 / 359 | 166, 141 / 173 |
| On the level, every minute between the steps above both sides by 10 % | 17.3 / 16.5 / 14.3 | 6 / 11 / 6 | 117 / 907, 292 % | 10 / 53 | 345, 307 / 358 | 165, 141 / 173 |
| On the level, refused only when neither side shows it | 19.8 / 17.7 / 15.6 | 6 / 11 / 6 | 119 / 917, 298 % | 12 / 62 | 345, 307 / 358 | 167, 143 / 175 |
| On the level, 30 %, the pair taken back when its steps found no other | 20.5 / 18.4 / 16.4 | 6 / 11 / 6 | 120 / 922, 300 % | 13 / 66 | 345, 307 / 356 | 168, 144 / 176 |

The sessions found whole (4 / 7 / 5), the long small uses and their signatures, the pump,
the plugs, the dishwasher's cycles, the cold appliances, the number of signatures and the
breakdown are the same in every line, and so are the plain thresholds, the first
configuration and nothing declared (no small use: byte for byte). The use of 97 seconds
of #231 is kept by every variant (a rise and a fall of its whole power). The electrolyser
(57 W, its meter hidden, reference days: 3 right detections of 11) has 2 of 10 with the
test on the curve and 3 of 12 with the pair taken back; the same in the other lines.
The second variant was also run on every flag set of § 4.5: besides the lines above,
without the reactive power the freezer goes from 349 to 347 runs found on the following
days and from 164 to 163 on the later ones; with `--variable --pulses` 174 to 173; the
electrolyser and the template a plug teaches (`--rehearse`) do not move.

Why none is kept:

- **No variant takes the wrong pairs rather than the right ones.** The best one on the
  level takes 10 uses of the television's power on the following days, one of them the
  television's (it has 13 % of them before); on the later days the two uses of the
  freezer's power that go are both the freezer's (two runs of the 10 that #231 had gained
  there). What was lost each time is a run with another
  load switching during it or just after: *what the level cannot tell*, below.
- **The gain is a third of what was looked for, at best.** The energy outside the
  television's sessions goes from 301 % to 292–295 %, for 280 % before #231.
- **Refusing a pair only for another one** (the last line: no use is lost for nothing)
  changes nearly nothing: the steps of a refused pair seldom find another partner.
- **On the curve**, half of the small uses go, and with them a session of the television
  and 13 runs of the freezer.

*What the figure of the issue is made of.* The uses "of the television's power outside
its sessions" are those that last half its shortest run (§ 8.11). On the following days
the plug has a run of two minutes (the use of #231), so every use of a minute counts, the
runs of the cold appliance of 96 W among them; on the two other sets its shortest run is
37 and 51 minutes, and a short small pair hardly counts at all. Of the 301 %: **172 points
are the cold appliance's runs** (812 of the 922 uses), 93 the long small uses, and **35
the short small pairs** (81 uses, 12 of them the television's; 14 points, 39 uses and 6
before #231: the same share is the television's before and after). No check of the short
pairs moves that figure by much, and the 21 points #231 added are small uses of that
power, as often the television's as those of before. Since #236 the benchmark gives the
figure by kind, without the plug's shortest run (§ 8.11).

**What the level cannot tell.** It is one number per minute for the whole house: when another
load of about the same power **stops** while the use is on, the raised level ends there, and
the use is cut short (or missed, when what is left is under 30 minutes). A load that starts
during the use only raises the level, and does no harm. Missing a use was preferred to
inventing one throughout: a long small use ends up named and counted as an appliance.

Three things were tried against the sessions a real house still misses, and left out:

- **Taking the detected steps of other loads out of the level that is followed**, so that a
  lamp switched off does not end the use. A step is often two loads at once, or a load and a
  blip: one edge of another use is removed and the other kept, and the level followed is one
  that never existed (a use was carried three hours past its end). More long uses, none
  better.
- **The detector's own reading just after an off-step as the floor**, for an off-step
  followed within a minute by another load starting. An appliance that drops out for a minute
  then looks like the end of a use: by the level, the house did not go down.
- **An open end** (`SmallConfig.open_end`, kept as an option, off): when the walk reaches
  minutes that are unknown for longer than a quarter of an hour (a cooking session) and the
  level is down on their other side, the use is kept as far as it was seen, that end
  `unknown`. It is a real load, but half of a use, and nothing checks that the house came
  back to where it was. On the reference installation it changes nothing; synthetic test
  only.

**Report.** `small_uses` items of a long use add `long: true`, `how`, `on`, `off`. Nothing
else moves until the registry knows a signature for it.

**Signatures** (`registry.update`, `small_models`). The long small uses of the stored days
(the `long` items of `small_uses`, and the `small` activations) are clustered on their power
like the other uses, in a group of their own: kind `small`, band `small`, id
`small-<power to 10 W>w`. A cluster only becomes a signature once it **came back**:
4 uses on 3 different days (`RegistryConfig.small_min_uses`, `small_min_days`); a one-off
stays in its day's list. From then on the signature is an ordinary one (weight, decay, label,
review, occurrences, appliance source: `SOURCE_GROUPS` has the group), and
`registry.small_models` gives it back to the daily analysis (`AnalysisConfig.small_models`,
set by `service._run_day`): the long small uses within 12 % of its power are **activations**
of the day (`small: true`, with `how`, `on`, `off`), have a daily signature of kind `small`,
take their energy in the curve as the others do, and reach the hourly statistics through
`Matcher` (`activation_group` knows the flag). The days analysed before the signature existed
keep their report until they are analysed again.

**Measured, in the service's conditions** (#115; `tools/benchmark.py --from-report ...
--adaptive --cold --truth`, § 8.11; reference installation, 14 days, 150 W night threshold; a
~93 W television on a plug that is **not** declared to the analysis, 7 sessions of 37 minutes
to 4 h 35 over the last 6 days). The configuration is the one of the installation's add-on,
read from one of its reports: with its dishwasher and its dryer followed by their state, and
each day on the service's window. These are the figures to keep; the table further down was
measured without the two connected appliances and is too good.

| | #110 as merged | With the rule of #115 |
|---|---|---|
| Sessions found whole | 2 of 7 | 3 of 7 |
| Sessions half covered by uses of that power | 5 of 7 | 5 of 7 |
| Long small uses of that power while the plug reported: the appliance's / others | 2 / 4 | 3 / 4 |
| Energy of the uses of that power against the plug's: inside its sessions | 15 % | 37 % |
| ... outside them | 49 % | 50 % |
| Small uses a day (of which long) | 15.1 (2.6) | 15.4 (3.0) |
| Signatures of kind `small` | 5 | 6 |
| Cold appliances (2 signatures, 1 025 runs, energy), pump (71 % / 80 %), ordinary signatures (52) | | equal |

The add-on's own reports of the six days give the same 2 of 7 as the first column. The
session that comes back starts three minutes after a dishwasher's cycle. Still missed: one
session with a dryer's cycle inside it (during a run, what the house draws above the baseline
is the dryer's), and those the level cannot give in any conditions (below). Over the six
days with the plug, the only ones where both states are in the export, no long use overlaps
a run of the two connected appliances.

**Measured without the connected appliances** (the benchmark's first configuration: no
dishwasher nor dryer declared, half an hour of history after midnight; kept for the
comparison of the versions of the rule, not as what an installation gets). "First
version": pairs and one hidden step on a level where each load is taken out at one power;
"now": with the settling curve and the edges of two steps.

| | Before (#99) | First version | Now |
|---|---|---|---|
| Sessions found whole (one use, half of each other) | 2 of 7 | 3 of 7 | 4 of 7 |
| Sessions half covered by uses of that power, fragments included | 6 of 7 | 4 of 7 | 5 of 7 |
| Long small uses of that power while the plug reported: the appliance's / others | – | 3 / 8 | 4 / 8 |
| Uses of that power lasting at least half its shortest session | 59 | 22 | 23 |
| Their energy against the plug's | 586 % | 130 % | 152 % |
| ... of which inside its sessions: the share of the appliance's consumption found | 77 % | 37 % | 44 % |
| ... of which outside them: other loads of that power, or false uses | 423 % | 93 % | 104 % |
| Small uses a day (of which long) | 45 | 15.5 (3.6) | 15.4 (3.9) |
| Signatures of kind `small` | – | 6 | 6 |
| Cold appliances (2 signatures, 896 runs, energy; the hidden freezer: 64 % found, 83 % right, 109 %) | – | equal | equal |
| Hidden freezer without the registry (found / right) | 79 % / 83 % | 65 % / 80 % | 65 % / 80 % |
| Pump, through the registry and without it | 64 % / 79 %, 86 % / 100 % | equal | equal |
| Ordinary signatures; house energy unexplained, small | 48; 12 %, – | 48; 12 %, 1 % | 48; 12 %, 1 % |

The energy inside the sessions is the honest measure of what is found of the appliance: 44 %
of what its plug measured (a session found "whole" is only half covered or more, and one of
them at 71 W for 93 W). "Before" has 77 % only because its pairs of unrelated steps lasted
hours and covered whatever ran under them, with four times the appliance's consumption
outside its sessions.

The 4 found whole: two sessions of one afternoon (37 minutes and 3 h 34, each from its
on-step and the level), one that ran at half the usual power, and one evening session of
4 h 35 of which the last 2 h 35 are one use, at 71 W (its start is lost in a cooking session,
and the level it is read on is right only since the uses of the fixed thresholds around it
are taken out from one step size to the other). The 3 others, and why the level cannot give
them:

- one is cut after 34 minutes: a load of 90 W that was on **before** the session stops
  during it. The off-step is the appliance's size and the level comes down by it, to 40 W
  above where it was before the session: nothing tells this from the appliance stopping;
- one ends with its off followed within a minute by another load of about the same size that
  stays on (the same happens the evening before): the level is down for a minute, then as
  high as during the session. Its start is among the
  steps of a cooking session. A use of 30 minutes is still reported at its end, wrongly;
- one starts at midday while the water heater runs, on a day when that load's on-step is
  200 W above its off-step, twice the usual: something else started with it, and the level
  under it is 100 W off for an hour or more. A straight line between the two sizes finds the
  last hour of that session and loses the 3 h 34 one of the next day.

**The others at that power.** Of the 12 long small uses of the television's power found while
its plug reported, 4 are the television. The 8 others last 31 minutes to 5 h 26 and start at
any hour from 9 to 22; the television's last 43 minutes to 3 h 30 and start at 11, 15, 20 and
21 h. Neither the duration nor the time of day separates them, so the signature is not split:
the house has other loads of that power, and one signature holds them all. Six signatures of
kind `small` come out of the 14 days (45 to 220 W, 4 to 12 uses each). The registry-free
score of the hidden freezer falls from "before" because the pairs of unrelated steps that
lasted hours are gone: each one "found" every run it happened to cover (with the cold
appliances taking no step at all the score is the same 65 %). Its cold-appliance score, the
measure made for it, does not move.

**Measured again, two weeks later (#216).** The same television, still on its plug and still
not declared, over the ten following days with a session: 14 sessions of half an hour or more
(32 minutes to 4 h 40), analysed by add-on 0.62.0 in the service's conditions (§ 8.11:
`--from-report`, 150 W night threshold, adaptive threshold, cold appliances, power factor
read). The benchmark and the service agree on those days: on the day the service analysed
with 0.62.0 the steps, the small uses and the runs of the cold appliance are the same one by
one, and so are the long uses of the two days before (analysed by 0.54.0). What a report
lists as `detections` in its ground truth while the plug teaches is the **rehearsal** of the
taught template (§ 4.16), not the long uses of the report: its counterpart in the benchmark
is `--rehearse` (§ 8.11, #222; `--teach` for the first days only), not `--truth`.

Two sessions of 14 are found whole, both from their off-step and the level. Each of the 12
others, by the first thing that loses it:

| Sessions | What loses them | What the curve still shows |
|---|---|---|
| 5 | A **connected appliance followed by its state** (§ 4.3) draws during the session: three midday sessions lie in a dishwasher's or a dryer's run (in two of them the minutes "where the load draws" are the session itself, 45 to 100 W above the run's baseline); one starts during a dryer's run and the walk back from its off-step stops there; one has a dryer's 45 minutes in its middle, and its two steps (82 and 86 W) are refused as a pair | A clean off-step of the appliance's size in 4 of the 5 |
| 4 | **Another load switches within seconds of an end**: the on-step 11 s after a water heater's off-step and the stop with 110 W of something else; a stop in two steps of 110 and 140 W; both ends among other steps of 110 to 260 W; a load of the same power that had been on for 74 minutes stops as the session starts, so the level does not rise | An off-step of the right size and reactive power in one |
| 1 | The on-step is merged with another load's and the stop is under a hob | Nothing |
| 1 | The level dips by 60 W for ten minutes a quarter of an hour before the stop: followed back from a clean off-step, the use is 15 minutes long | The off-step, its reactive power agreeing |
| 1 | It runs **through midnight**: on the first day it has not ended, on the second its on-step is before the 3 hours of context (and that night another load started as it stopped) | The on-step, its reactive power agreeing |

Of the two found, one starts almost two and a half hours too early (its on-step is under a
hob, and the level was already raised before it). So the first cause on this house is the two connected appliances:
they run on most days, at the hours the television is on, and nothing is followed across
them. Three ways around it were tried on these days and on the 15 reference days, and left
out; none is a safe gain:

- **Two alike steps as one use across the hidden stretch**, the level held against the floor
  before the use up to the stretch and against the floor after it beyond (the house is 55 W
  lower after the dryer than before it in the one session concerned). It finds that session
  (ended 21 minutes early, on the free off-step of a placed run of a cold appliance of the
  same power) and gives back the 82 W use of 5 h 26 that #115 removed on the reference days:
  the television's energy outside its sessions goes from 59 % to 85 % there. With the usual
  test (the higher of the two floors) nothing changes on any day.
- **One step followed as far as the hidden stretch**, the use kept from there. Two more
  sessions come out, truncated, with some 25 more long uses over the 29 days (43 to 276 W,
  up to four ending at the same minute): real loads, but half uses, as `open_end`.
- **The level unknown where more is taken out than the house draws.** The 82 W use above
  has its "after" floor on minutes where the level is 200 to 300 W under zero (a load of the
  fixed thresholds subtracted while it is off). Making those minutes unknown lets other pairs
  through instead (outside energy 92 %).

What was left for later: a small use inside a connected appliance's state (#218, below); the
minutes under zero, at their source (#219); a use still on at midnight; the free steps of a
cold appliance's placed runs, of the size of the appliance looked for.

**Around the connected appliances (#218).** The five sessions of the table's first row, and
the three of the reference days that meet a run, minute by minute (the plug, the curve, the
level, what each run was measured as drawing):

| Sessions | What the curve shows | Now |
|---|---|---|
| 1 (3 h 32) | It starts during a dryer's run, 34 minutes before its end; a clean off-step of 93 W three hours later, and the house back to within 5 W of where it was before the dryer | **Found** from the end of the run (2 h 57 of it), start `unknown` |
| 1 (2 h 33) | A dryer's 45 minutes in its middle; steps of 82 and 86 W; the level 25 W lower coming out of the run than going in, and 40 W lower after the session than before it | **Found** from its on-step, ended 21 minutes early on the free off-step of a placed run of a cold appliance (that pair is shorter, and taken first) |
| 2 (39 and 32 min) | Wholly inside a dishwasher's washing: its pump at 50 to 170 W under them, a heating in the middle of one. 13 and 6 minutes of each are the television alone | Lost: nothing to read |
| 1 (1 h 42) | Inside a dryer's run from its third minute, then a dishwasher's | Lost |
| 3 (reference days) | One inside a dryer's run at 900 W; one inside a run that moves by 100 W every few minutes; one with a dryer in its middle whose on-step is in a cooking session and whose off is followed in the same minute by a load of its size | Lost, unchanged |

So the idea the issue started from, reading the minutes of a run that the appliance's cycle
does not explain, finds nothing on these days: where a session lies inside a run, the run
draws by steps of the session's own size. What could be read is what lies outside the run,
and that gives two sessions of five. In the service's conditions (`--from-report`, § 8.11):

| | Recent days (29/11 to 12/12, add-on 0.62.0 → 0.63.0) | Reference days (15) |
|---|---|---|
| Sessions of the plug, all lengths | 19 | 9 |
| Found whole | 2 → **4** | 3 → 3 |
| Half covered by uses of that power | 6 → 8 | 5 → 5 |
| Long small uses of that power while the plug reported: the appliance's / all | 7 / 20 → 9 / 22 | 3 / 7 → 3 / 7 |
| Energy of the uses of that power against the plug's: inside its sessions | 46 % → **55 %** | 33 % → 33 % |
| ... outside them | 266 % → 266 % | 39 % → 39 % |
| Long small uses a day | 3.4 → 3.6 | 3.1 → 3.1 |
| Long small uses that are new, all powers | 2, the two sessions | none |

On the reference days every report is the same, use by use, and so are the six
configurations of the benchmark (plain, first configuration, nothing declared,
`--adaptive --cold` with the plug and the dishwasher's state as truths, `--variable`,
`--variable --pulses`). Tried on the way, and left out:

- **each side of the stretch against its own outer floor** (the trial of #216 again): the
  same two sessions, the 82 W use on the reference days (5 h 55 this time), and a 46 W use
  of 2 h 35 made of two unrelated steps;
- **a step that shows on the level of the five minutes around it**, asked of every step of
  the two rules: the second session is lost (another load of 120 W started five minutes
  before the television, and its on-step is one of four in three minutes), and the 44 W
  use that rode on the first one is kept (a cold appliance stopped two minutes later).

Limits. The margins are those of a 90 W appliance in a house that moves by 40 W: the
session with the dryer in its middle passes the last test by 6 W (the level 256 W at its
lowest for a bar at 250 W), and the 82 W pair is refused on minutes 8 to 29 W under its bar,
after passing the test of the stretch by 1 W (32.5 W for 33). A use is found from where the load stops hiding it, never from its real start, and
its energy before that stays in the connected appliance's. A use wholly inside a run is not
found. One load that stops behind the stretch while another of its power starts there are
one use for the level, and are reported as one. A television that starts in the drying of
a dishwasher (the state lasts, the appliance draws nothing) makes the "stretch" itself: it
is found from the end of the state; reading its plateau from its on-step, when the run
drew nothing before it, was not tried, for want of a real session of that kind.

**The level under zero (#219, add-on 0.64.0+).** A house draws nothing under zero: where the
level is, more was taken out than the house drew. On the reference installation it was so in
622 of the 18 059 known minutes of the 15 reference days (13 of them), by 50 W to 3.4 kW,
and in 17 minutes of the 14 following days. What makes them, counted on the reference days
by what was being taken out in each:

| Minutes | What was taken out wrongly |
|---|---|
| 551 (89 %) | Uses of the fixed thresholds made of **two steps that were not one load's**, under the water heater's three hours at midday (a dip of the heater, the pulses of a hob crossed with one another, § 4.5) |
| 64 | The same elsewhere: under a water heater's run that was itself found as a pair that day, under a hob in the evening, beside a bathroom heater |
| 5 | A **relay closed on a load that is not drawing** for a minute or two: a bathroom heater of 920 W, a dip of the water heater |
| 2 | The curve itself under zero for a minute (what the sub-meters report exceeds the grid meter's reading) |

Not the sub-meters' alignment (§ 4.12), the estimated lights, the solar production nor the
appliances followed by their state (whose minutes are unknown while they draw). Those
minutes were read as they were, and a floor measured on them made anything "raised": on the
14 following days two long uses were accepted that way on one afternoon (122 W over 3 h 42,
its "after" floor at −233 W; 90 W over 4 h 15, its "before" floor at −236 W: the four
minutes between them are under a use of 600 W that the curve does not hold beside the
water heater), and the 82 W use of 5 h 26 above came back on such a floor as soon as #216
tried to pair across a hidden stretch.

- **At the source**, the validation refuses a pair under a switched load that the curve
  does not hold once that load is taken out (§ 4.5): the uses of the first row that are
  alone under the heater. 406 of the 622 minutes are left, on 12 days (several wrong pairs
  over the same hours, each of which passes alone; a heater whose on-period has a step at
  one end only; the other rows), and 13 of the 17.
- **Unknown** (`Level._hide_negative`, `SmallConfig.over_w`, 50 W): the minutes where the
  level is under −50 W, and the minutes under zero that follow one another up to them (the
  same over-subtraction, on its way down). 50 W and not zero: a residual that sub-meters
  empty is at zero within the noise. No floor is measured on them, and they are not the
  level "back down" either (a hole of ten minutes dug by a wrong pair no longer ends a use
  that runs across it).
- **Nothing across more than a quarter of an hour of them** (`_clusters`, `Level.block`):
  a group of such minutes, each within `hidden_gap_s` of the next, that holds more than
  `hidden_gap_s` of them is a stretch no use is followed or paired across. Unknown alone is not enough: `pair_ok` asks that half the minutes be
  known and skips the others, so hiding forty minutes where the level was (wrongly) down
  lets through the pairs that those minutes refused. Measured: with the minutes only
  unknown, the television's energy outside its sessions goes from 60 % to 93 % (0.56 kWh
  of uses of its power more on a day it was off, where 38 minutes were under zero); with
  the stretch blocked it stays at 60 %. Tried too, and worse: making unknown the whole span of
  every use under which the level is under zero (more hidden, more let through: 78 W over
  5 h 10, 192 W over 7 h 20).
- **Nor around them** (`Level.block(around=False)`, `Level.bars`): the two rules that read
  a use on the two sides of a connected appliance's stretch (#218, above: `across_ok`,
  `_ends_hidden`) do not apply to these. Behind a dryer the house is hidden by a load that
  is known; here what was taken out is wrong by an amount and over a span that nothing
  gives, at the hours where the pairs are the least sure. Measured with those rules applied
  to them: two more long uses on the reference days (110 W over 47 minutes, its end
  `unknown` at the midday stretch; 74 W over 2 h 21, its start `unknown`), nothing against
  a truth. A stretch that touches a connected appliance's is one stretch, and is not read
  around either.
- What an over-subtraction of less than the floor leaves (the level 100 W low but above
  zero) is not seen by this rule: only the source can be fixed there.

Measured (reference installation; `tools/benchmark.py --from-report … --adaptive --cold
--truth`, the television on its plug, never declared, the power factor read on the 14
following days only; against add-on 0.63.0, whose rules around a connected appliance's
stretch are in both columns):

| | 15 reference days, before | after | 14 following days, before | after |
|---|---|---|---|---|
| Known minutes of the level under −50 W | 622 (13 days) | 0 | 17 (9 days) | 0 |
| Long uses accepted on a floor under zero | 0 | 0 | 2 | 0 |
| Sessions found whole | 3 of 9 | 4 of 9 | 5 of 19 | 6 of 19 |
| Long uses of its power: the television's / all | 3 / 10 | 4 / 11 | 10 / 28 | 11 / 29 |
| Its energy found inside its sessions | 32 % | 48 % | 56 % | 58 % |
| Energy of the uses of its power outside them | 59 % | 60 % | 277 % | 280 % |
| Long small uses a day | 3.7 | 3.9 | 4.1 | 3.9 |

The session that comes back on the reference days is at midday beside the water heater
(of what the plug measured that day, 2 % was found inside its sessions before, 69 % now):
the level under it was dug by a wrong pair that is no longer made. On the following days
the two uses on a floor under zero become one of 96 W over 4 h 33 on sound floors; the
television was off that day, it is another load of that power. With `--variable --pulses`:
2 → 3 sessions whole of 9, inside 49 % → 65 %, outside 76 % → 77 %. The other truths
(pump, plugs, cold appliances, dishwasher's cycles) are in § 4.5.

**A level that other loads hold up (#230: tried, not kept).** A use made of one step and the
level is followed for as long as the level stays above the floor beside the step plus 60 %
of it, and anything keeps a level there. The case: with the dishwasher left in the curve
(the benchmark's `--cycle-truth`), an on-step of 71 W at 12:10 on a day the television is
off, beside a floor of 194 W. The level is at 255 to 300 W for half an hour, then at 390 W
or more under a lunch and the water heater, at 263 to 292 W for ten minutes at 14:40, at
300 to 550 W under the dishwasher, a bathroom heater and the evening's loads until 19:45,
at about 275 W for eight minutes, and at 186 W from 19:56. Every rule above holds: raised all
along, a stop known to the minute, the house back within 8 W of where it was. The use is
72 W from 12:10 to 19:54, 0.56 kWh, and what says it went on between 12:40 and 19:45 is
only that other loads were on. Until #226 a wrong pair put 38 minutes of that span under
zero and hid it (§ 4.5). With the add-on's own configuration the use is not made: the
dishwasher is followed by its state, the walk reaches its stretch and the house is not
back beyond it.

What was tried is to ask that the level **tell** of the use. A minute tells of it when the
level there is under the floor beside the step plus two steps: above, a load of the use's
size or more is on besides it, and the level would be as raised without the use. A use
followed from one step is refused when fewer than a quarter of its known minutes tell of
it (18 % for this one; the uses that are the television's have 36 % to 100 %, on the two
day sets). Measured against add-on 0.65.0, every flag set of § 4.5:

| | 15 reference days, before | with the rule | 14 following days, before | with the rule |
|---|---|---|---|---|
| Long uses refused (of which replaced by another from a step beside) | | 8 (2) | | 4 |
| ... on the days the plug reports: the television's | | 0 of 4 | | 0 of 4 |
| Television: energy of the uses of its power outside its sessions | 93 % | **58 %** | 280 % | 276 % |
| ... with `--variable --pulses` | 118 % | 83 % | | |
| Its energy found inside its sessions | 48 % | 48 % | 58 % | 58 % |
| Long uses of its power: the television's / all | 4 / 12 | 4 / 10 | 11 / 29 | 11 / 27 |
| **Sessions found whole** | 4 of 9 | **3 of 9** | 6 of 19 | 6 of 19 |
| Long small uses a day | 4.1 | 3.7 | 3.9 | 3.6 |
| **Pump with `--variable`, its meter hidden: runs found** (the same with `--pulses`, and one wrong detection more) | 14 of 15 | **13 of 15** | | |
| Electrolyser (57 W), its meter hidden: runs covered by uses of its power | 3 of 13 | 2 of 13 | | |
| Freezer, its meter hidden: runs covered by uses of its power | | | 345 of 426 | 342 of 426 |
| Pump by signature, dishwasher's runs and cycles, plugs, cold appliances, number of signatures; plain thresholds, first configuration, nothing declared | | identical | | identical |

The eight uses of the reference days that go are 45 to 123 W over 31 minutes to 7 h 45,
their level 2.6 to 7.5 steps above the floor at the median. On the days the plug reports
(four of them, and the four of the following days), none is the television: three ride on
a session of its own, found beside them at its power and kept. Two figures of the table
are losses, and both come from uses of the same kind as the one looked for:

- **The session no longer "found whole"** ran at half the usual power (50 W, 17:22 to
  20:08). What covered it is a use of 45 W from 16:39 to 20:59: a step among those of
  other loads 43 minutes before the television started, a level held 60 to 480 W above
  the floor by a bathroom heater's hour and the evening, and a stop 51 minutes after the
  television's. 10 % of its minutes tell of it. Nothing of the television's own is
  seen in it, and its energy was never in the "inside" figure (it is not of the usual
  power); but no rule of this kind refuses the 72 W use and keeps this one.
- **The pump's run** is lost by the blocks of variable power (§ 4.17), with the pump's
  meter hidden. A use of 112 W from 09:30 to 15:06 was read across the pump's run (10:21
  to 15:02), on the level the pump itself raised. It is of a known signature, so it was
  taken out of what the blocks read, and the block was the pump's, to the minute (888 W
  for 940 W). Without it the block starts at 09:31, on the small loads that were on before
  the pump, and reads 1 294 W. The use refused is wrong; the block was right because of
  it.

The two other rows are runs "found" because a use of hours of about their power lay over
them (a 29-minute run of the electrolyser under a 55 W use of 4 h 37).

Variants, none of which changes the outcome:

- **Other thresholds.** Under the floor plus 1.6 steps (where the level would exactly be
  raised without the use) for half of the minutes: four of the television's eleven uses go
  on the following days (inside 58 % → 46 %, sessions whole 6 → 4). Two steps and a fifth,
  or a third, or three steps and a half: the same two losses. Two steps and a half for a
  quarter: the 72 W use stays (27 %) and the session is lost all the same: of the uses the
  rule concerns, the one looked for is the best told.
- **The use kept as far as the level tells of it** (up to the first quarter of an hour
  that says nothing, that end `unknown`) instead of refused: no use is kept that way on
  either day set, and the pump's block is not given back.
- **No use across a stretch that says nothing**, as across a connected appliance's
  (#218): the longest such stretch of the 72 W use is 53 known minutes (the others are
  cut by unknown ones), that of one of the television's own uses 55.
- **The fall at the stop** (the level of the last minutes against the floor beyond, in
  steps): 1.25 for the 72 W use, since another load stopped ten minutes before it; 0.4
  to 5.8 for the television's.

So by the level alone this use is not told from those the benchmark counts for something:
each rule that refuses it refuses them first. What sets it apart is only its length. What
would vouch for such a use is not in the level: its second step (it is then a pair), its
reactive power at both ends (§ 4.15, read on the following days only), or the loads that
hold the level up being known (the dishwasher declared, here). Left as it is; the figure
to keep in mind is that 93 % of "outside" energy on the reference days holds 0.56 kWh of
this one use. Apart from it, the blocks of variable power start where what is left first
exceeds the threshold, whatever makes it (the 09:31 above): that is theirs to fix (§ 4.17).

Tests (`tests/test_negative_level.py`, synthetic): two unrelated steps two hours apart
under a water heater pass alone and are dropped with the heater taken out, their steps
freed; a load that is there is kept, and a pump under clouds that lower one reading in six;
readings that do not hold the relay's load say nothing, nor a short overlap; the heater's
dip is not the start of a use and the oven's two steps are paired again; a relay counts
only between two steps of its own; a whole day with a heater that drops out makes no use of
two hours. The minutes clearly under zero and those under zero beside them are unknown; a
pair that only a floor under zero supported is refused; a hole of ten minutes no longer
cuts a use; no use across forty minutes under zero, which the minutes merely unknown would
let through.

Tests (`tests/test_small_repairing.py`, synthetic, #231): a use of two minutes whose
off-step is closest in size to an on-step of five hours before (its load faded out, no
off-step) is lost with a single pass and found with the passes, on its own two steps, with
or without the cold appliances, beside a compressor of that power, and next to a long small
use that stays the same; the same with the older on-step 25 minutes before (the pair
dropped by the validation); an on-step and an off-step five hours apart, each alone, make
nothing in any pass, nor with a second on-step in between.

Tests (`tests/test_small_long_uses.py`, synthetic): a 100 W use of 2 hours beside a 95 W
compressor is found whole, with and without the cold appliances, and the cold track is the
one of the day without it; an on-step, then an off-step, hidden by a 2 kW load is found by
the level and marked so; a stop known to 40 minutes is not kept, nor a level that does not
come back; two unrelated low steps four hours apart are not paired; a use during another one
is told apart; one-offs and uses of a single day make no signature, uses on several days make
one, whose uses are then activations with their energy in the curve, the registry id and the
hourly energy; it can be an appliance's source and keeps its label; without the adaptive
threshold the report is the one of before; the benchmark's truth plug. An off (an on) in two
steps half a minute apart is one edge and the use is found whole; a 2 kW element that settles
from 2060 to 1940 W leaves the level flat under a use that crosses its start (cut short at one
power or along a straight line); two loads of the same power overlapping give the long use
and the hour both were on; an on-step lost in a 40-minute cooking session gives nothing by
default, the use from the end of the session with `open_end`, and an 8-minute session hides
nothing. Around a connected appliance (#218): a use with a dryer's 45 minutes in its middle
is one use, on two steps, and the dryer keeps its energy; not with steps of 100 and 80 W,
nor when the house is 50 W higher after the run; an off-step hours after the run is not the
end of what started before it once the level has been back down in between; a use that
starts (or stops) behind the run is kept from (up to) the run, that end `unknown`, not when
it was seen for 20 minutes only; a 45 W load of four minutes does not ride on it; a use
with a dishwasher's whole cycle inside it is not made of what the cycle hides.

**A long small use and midnight** (#220, add-on 0.67.0+; `late_uses`, `carried`). What a
day reads around its edges: 3 hours before it, and the 4 h 20 after it for the cycles and
the blocks of variable power only (§ 3). For a long small use that means:

- **on the day of its start** the curve stops at midnight. Its on-step has no off-step to
  pair with, and followed on the level it is still raised at the end of the curve: "not a
  use that ended", nothing is reported;
- **on the next day** it is found when its on-step is in the 3 hours of context (after
  about 21:06: the floor before it needs five known minutes), as a use of **that** day
  that starts before it. Its hours before midnight are then *other* on the day they were
  drawn. When it started earlier, the walk back from its off-step reaches the start of the
  curve still raised: nothing on that day either. A use from 19:00 to 01:00 was found by
  no day.

The rules are those of the cycles (§ 4.9, point 7) and of the blocks (§ 4.17), on the same
look-ahead:

- **The day of its start finds it whole.** With the hours after the day, `analyze` reads
  the curve going on through them as it reads the day (`_late_view`, on the view of the
  cycles, `_ahead_view`, whose detection now keeps the low steps): the reactive step of
  each step, the low steps a sub-meter or a switched load explains, the cold appliances
  followed up to the end of those hours, and the level of § *The level* above with what
  that view explains taken out. The search of the long small uses is then made a second
  time on that level (`late_uses`: the taught appliances, the pairs, one step and the
  level), among the low steps the day's own search left free and those of the hours after
  it, **for the uses that start before midnight and end after it only**. What the day
  found on its own curve is not searched again: its uses and their steps stay, and the
  short small pairs are made afterwards from the day's steps that are still free.
- **From its on-step.** A use on at midnight is the day's only when its on-step was seen
  (a pair, or an on-step followed forwards). One followed **back** from an off-step after
  midnight is the use of the day of that step, as before.
- **Its end must be within what was read**: by `ends_by`, the end of the hours read less
  the half hour in which the level must be seen back down and the minute left out around
  the off-step (03:49 with the whole look-ahead). A use that ends later is left to the
  next day.
- **The next day carries it.** A long small use that began before the day, whose on-step
  was seen and which ends by 03:49 is `carried` there (`small.carried`, `carried: true` in
  `small_uses` or in `activations`): the same two rules read from the other side, so that
  a use is the use of one day. The registry does not cluster it nor list its occurrence,
  and the hourly statistics do not count it in `uses` (both already skipped a `carried`
  block, § 4.17).
- **The energy is split at midnight, not moved**: a use of a known signature is an
  activation of both days, and each day's curve takes what it drew during its own hours
  (`overlap_energy_wh`). A use that is only listed has no energy in the curve, on either
  day.

Limits. A use that started before 21:00 is not found again by the next day (its start is
not in the context), so its hours after midnight stay *other* there, as for a cycle or a
block. The two days read the level with their own base, their own cold-appliance track and
their own pairs: when they disagree on a use around midnight it is a use of both or of
none. A day analysed before the hours after it are recorded does not find the use and is
analysed again (§ 3, `ahead_s`); if those hours are never recorded, the next day still
marks the use `carried`. A use still on at 03:49 is the next day's as before (found there
when it started after 21:00). A use that stops in the last minutes of the day (from about
23:54: fewer than five known minutes after its off-step) is still found by neither day;
reading those on the hours after the day was tried, below. The short small pairs are as
before: one that runs through midnight is the next day's.

Measured on the reference installation against add-on 0.66.0: the 15 reference days (14
to 28/11), the 14 following days (29/11 to 12/12) and 9 later days (13 to 21/12; the hours
after the last one end at 02:19, where the house's sensors went unavailable), every flag
set of § 4.5 and § 8.11.

*The real cases.* The television's plug has 45 sessions on those 38 days. **Two are on at
midnight** (20:10 to 00:50 on the following days, 21:14 to 01:25 on the later ones), and
**neither is found, before or after**, for reasons that are not midnight:

| Session | What loses it |
|---|---|
| 20:10 → 00:50 | Both steps are seen (83 and 82 W, the off-step 24 s after another load's on-step, their reactive steps disagreeing). Under the session the house goes down by 100 W: 320 W before it, 210 to 280 W two hours later with the television still on. The level is never "raised" from one step to the other |
| 21:14 → 01:25 | The on-step is under a cooking session (no step of its size is seen). Followed back from its off-step, the use reaches a connected appliance's 40 minutes (23:04 to 23:44) with the level still raised beyond them: it did not start there, and only its other step could say where (#218) |

So the gain on the truth this was looked for is nil. What changes in the reports, all
flag sets alike but the last line:

| Use | Before | After |
|---|---|---|
| 103 W, 21:37 → 00:12 (on-step and the level; the television's session of 22:17 to 23:34 is inside it) | A use of the next day only | A use of the day of its start; `carried` on the next |
| 52 W, 22:40 → 02:03 (on-step and the level) | A use of the next day only; on the day of its start its on-step made a small pair of two minutes | A use of the day of its start; `carried` on the next; the small pair is gone |
| 97 W, 16:15 → 00:03 (two steps, +92 and −102 W; not the television, which ran from 21:07 to 23:39 that evening) | Found by no day: it started before the next day's context | **New**: a use of the day of its start |
| 143 W, 20:01 → 00:35 (two steps), without the reactive power only: with it the two steps are not one load's | Found by no day | New |

| Add-on configuration (`--adaptive --cold`, the television and the dishwasher as truths) | 15 reference days | 14 following days | 9 later days |
|---|---|---|---|
| Daily reports that are the same | 15 of 15 | 11 of 14 | 5 of 9 (7 with the reactive power) |
| Long small uses, the carried ones left out | 61 → 61 | 52 → 52 (one moves to the day before) | 30 → 32 (31 with the reactive power) |
| ... carried | 0 | 1 | 1 |
| Television: sessions found / whole | 6 / 4 of 9 | 11 / 7 of 19 | 6 → **7** / 5 of 16 |
| Uses of its power: the television's / all | 6 / 26 | 120 / 924 → 120 / 925 | 7 / 15 → 7 / 16 |
| Its energy found inside its sessions | 51 % | 60 % → 61 % | 36 % → 44 % |
| **Energy of the uses of its power outside its sessions** | 96 % | 302 % → **305 %** | 44 % → **62 %** |
| ... with `--variable --pulses` (inside / outside) | 67 / 120 % | 64 / 306 % → 66 / 309 % | 31 / 40 % → 40 / 58 % |
| Of its reactive power too: the television's / all (inside / outside) | 4 / 12 (44 / 72 %) | 13 / 66 → 13 / 67 (39 / 108 % → 41 / 111 %) | 5 / 11 (35 / 33 %) |
| Freezer, its meter hidden, without the registry: runs found, detections right | | 349, 302 / 355 | 164, 137 / 175 → 137 / **176** |
| ... with the reactive power | | 345, 307 / 357 | 168, 144 / 176 → 144 / **177** |
| Pump, its meter hidden, without the registry, `--variable --pulses` | 14 of 15, 33 / 33 | 13 of 14, 19 / 20 → 19 / **21** | 9 of 9, 18 / 22 |
| Signatures of kind `small` | the same | `small-100w`: on 10 days for 9 | the same (without the reactive power, `small-140w`: 5 uses for 4) |
| Energy of the small signatures | 3.25 kWh | 3.86 → 4.13 kWh | 0.46 → 0.86 kWh |

The same on every flag set: the pump through the registry, the plugs, the electrolyser
(57 W, reference days: 3 right detections of 10 or 11), the dishwasher's cycles (8 of 10, 9 of
11 and 4 of 8 runs found), the cold appliances (runs and energy), the number of
signatures, and the template a plug teaches, rehearsed every day (`--rehearse`: the
detections of the rehearsal are the same one by one). The plain thresholds, the first
configuration and nothing declared have no small use: each of their reports is the same,
as every report of the 15 reference days in every flag set. Each day's split adds up to
the house's energy as before (within 0.03 kWh, the rounding of its lines), and analysing
the days twice gives the same reports.

**Three figures go the wrong way**, by one use each (and a block of variable power is
lost with `--variable --pulses`, below):

- the energy of the uses of the television's power **outside** its sessions. On the
  following days (+0.11 kWh, for +0.05 kWh inside) nothing new is found: the 103 W use
  was reported by the next day, where the benchmark does not count a use that starts
  before the day; it is now counted on the day of its start. On the later days
  (+0.51 kWh, for +0.25 kWh inside) it is the 97 W use, which covers the television's
  session of that evening (the session counts as found, not as found whole) and nearly
  five hours before it. Two steps of the same size 7 h 48 apart with the level raised all
  along: another load of that power, or the evening's loads holding the level up between
  two unrelated steps (#230). Nothing says which, and the same use is reported today when
  it ends before midnight;
- the same use is one more detection of the freezer's power that is not the freezer's
  (its meter hidden, without the registry), and the 103 W use one more of the pump's
  power with `--variable --pulses`. No right detection is lost anywhere.

The other reports that differ do so through the registry: a signature of kind `small`
that comes back a day earlier makes the uses of its power activations from that day on
(one day on the following days, 0.27 kWh from *other* to the signature; one on the later
days without the reactive power, 0.40 kWh). With `--variable --pulses` on the later
days, two short small pairs under the new 97 W use are paired otherwise, a signature of
120 W is known three days later, and its use of 39 minutes there (0.08 kWh) stands where
a block of variable power of 49 minutes was (470 W, 0.33 kWh, back to *other*; the
signature `var-450w` of two blocks is then `var-550w` of one). No truth covers either.

Tried and not kept:

- **A use followed back from an off-step after midnight** (no rule on the on-step). One
  more use on the later days: 102 W from 16:07 to 00:03, the same evening, from the last
  of five off-steps of a bedtime and the level of the whole evening; and on the reference
  days, without the reactive power, the signatures of 90 and 100 W exchange uses. The
  energy outside the television's sessions goes to 76 % on the later days. An off-step
  after midnight is the next day's to read, and a walk back from a bedtime's steps
  follows whatever the evening had on.
- **The uses that stop in the last half hour of the day too** (their half hour "after" is
  not all in the day), with the rule on the on-step. Two more uses on the later days (58 W
  for 39 minutes; 71 W from 16:15 to 23:59 instead of the 97 W one, the same raised
  level), none on the others; 57 % outside. The day already judges those on the minutes
  it has (five are enough), so this reopened what it had decided; what it truly cannot
  judge is a stop in its last six minutes, which no session of these days shows being
  lost for that reason alone.
- **Both together**: three more uses, 76 % outside.

Tests (`tests/test_small_midnight.py`, synthetic): a 100 W use from 22:30 to 01:30 beside
a compressor of 95 W is found whole by the day of its start, on two steps, and carried by
the next; not without the hours after the day, nor with one hour of them; its steps make
nothing else and the cold appliance is followed as without it. Once its signature is
known it is an activation of both days, each with its own hours (0.15 kWh each, the
split still the house's energy), one use in the registry and in the hourly statistics. A
use that stops before midnight, one that starts after it and a day without any are the
same with and without those hours; a use from 19:00 to 01:00 is found by the day of its
start and not by the next; one that ends at 04:30 is the next day's, not carried; for
ends from 03:24 to 04:12 exactly one of the two days counts the use; an off-step hidden
by a heater after midnight is given by the level; a use whose on-step is hidden is the
next day's, from its off-step; without the adaptive threshold the report is the same with
and without those hours.

### 4.15 The reactive power (`reactive.py`, #112)

The engine reads one number, the active power of the whole house, and two small loads of the
same power cannot be told apart on it: a television and a fridge both make a step of about
100 W. After #110 this is the main limit left (§ 4.14, *The others at that power*). Many
whole-house meters also report their **power factor**, or their reactive power, at the rate of
the active power. That is a second dimension, and it separates loads by their nature: a motor
draws reactive power, a heating element none, an electronic power supply gives some back.

`reactive_power` (off by default; it needs `adaptive_threshold`, and does nothing without it)
gives each step a **reactive step**, read wherever the active power is ambiguous. Nightly
only; the live view is unchanged. Without a sensor for it, or with the option off, the report
is the one of before, key for key.

**What was decided first.**

- *Which input.* The **reactive power** itself (var or kvar, signed, one sensor per phase
  summed), or the **power factor** of the grid meter, from which it is derived with the grid
  power of the same reading: `Q = |P| x sqrt(1 / pf^2 - 1)`, with the sign of the power
  factor. The reactive power wins when the meter has both. The **apparent power** is not an
  input: it gives the size of the reactive power only (see the sign below). A single power
  factor is not used with several grid meters (one per phase): it says nothing about their
  sum.
- *Which installations have it.* Meters built on an energy-metering chip compute it anyway
  and usually expose it: clamp meters and DIN-rail meters that report a power factor per
  channel, and the open-firmware ones that report the reactive power in var. The meters read
  through the utility's port (P1, pulse counters) mostly give the active power only, and
  some give the apparent power alone. So this is an option for the installations that have
  the figure, never a requirement.
- *The unit and the resolution are read from the values.* A power factor above 1.5 in
  absolute value is in percent. The resolution is one unit of the last decimal its values use
  (a power factor in whole percent is common; the smallest gap between two values would
  overstate it for a sensor that showed three values in a day).
- *The sign convention is not configured, and not even learned: it does not matter.* The
  engine only compares reactive steps with each other, so which sign is inductive is
  irrelevant. What must be learned is whether the sign tells the two apart **at all**: some
  meters give the power factor the sign of the active power (negative when exporting), or
  none. Such a sign has **one relation to the sign of the active power, always** (the same,
  or the opposite with a clamp the wrong way round). The reactive power's has both: the house
  is inductive at times and capacitive at others while it imports, or it keeps its side
  whether it imports or exports. So the sign is the reactive power's when **both relations
  are seen** (`sign_is_reactive`), among the readings whose sign says something
  (`sign_evidence`). A reading does not count when the power factor is within two steps of
  its rounding of 1 (next to a big load it reads 99 or 100 % and its sign is noise), when the
  active power is under 50 W, or when the active power changes sign, or is that small, at the
  reading before or after (around a zero crossing the two sensors may be from different
  instants, and a meter whose sign is the active power's would show a wrong one at each
  crossing). The rarer relation must be seen on **20 readings and 0.2 %** of those that
  count. A meter whose sign is the active power's then shows none, even with every power
  factor taken from the reading before. On the reference installation 6 300 to 9 500 readings
  a day count, and the rarer relation is 3.4 to 18.5 % of them on the twelve days with some
  export (the house stays capacitive while it exports), and 0.43 % and 0.46 % (29 and 34
  readings, a motor that makes the house inductive for a few minutes) on the two days
  without: the share is set at half of that. Otherwise only the size of the reactive power
  is known, its step changes sign whenever the house goes from inductive to capacitive, and
  the sensor is **not used** (`quality.reactive.usable` false, `reason: "unsigned"`): no
  reactive step is better than a wrong one. `quality.reactive` gives the two counts
  (`sign_readings`, `sign_against`). The rule is applied to the readings of each analysis
  (the day and the three hours before it); a house that never exports and stays on one side
  a whole day cannot be told from a meter without a sign, and is not read on that day.
- *What the rounding leaves, and the smallest usable step.* Each reactive power comes with an
  **uncertainty**: half of what one step of the rounding moves it by. For a power factor in
  whole percent it is about 5 var per reading while the house draws under 500 W, about 30 var
  at 1 kW and above 100 var at 2 kW: next to a big load nothing can be read. A reactive step
  is the difference of two medians, so its uncertainty is the sum of both sides', plus how
  well the readings of each window give their median. It is **not measured** above 30 var
  (or a quarter of the active step). Two reactive powers are **the same** within 20 var, the
  sum of their uncertainties, or 15 % of the larger (`agree`). So what can be told apart is
  not a size of step but a difference of reactive power: two loads 40 var apart are separated
  whatever their active power, down to the smallest low step (40 W); two loads less than
  20 var apart are not. On the reference installation a compressor of 75 W (+88 var) is
  unmistakable, a television of 93 W (about -35 var, from -12 to -45) and a fridge of 100 W
  (+20 var) are separated with little margin, and the television is not separated from a
  resistive load of its power.
- *The solar hours: night only at first.* The reactive power of the inverter is in the
  grid's and moves with the production. With a solar meter, a reactive step is measured only
  where the panels produce nothing (the rule of the night threshold, § 4.2). Reading the solar
  hours too was tried (`ReactiveConfig.solar_hours`, kept off): under a steady production
  (it moves by at most 50 W in the minute before and after the step) 7 % of the measured
  reactive steps of a compressor are not its own, against 3 % at night, and 40 % when the
  production moved by 100 W or more; and the hidden freezer of the benchmark, which the
  night-only reading improves, loses a quarter of its runs of the solar hours (recall there
  51 % to 39 %). A reactive power derived from the power factor also holds the distortion of
  the current, which does not add up like a reactive power when what runs beside the load
  changes, as it does all day with an inverter. The reactive power the inverter reports is
  not read: where it exists it is in kvar, too coarse to be subtracted.

**The sensor** (`energy_config.reactive_for`). It is found on the **device** of the grid
power sensor, like the power sensor itself: a sensor of device class `reactive_power` (or in
var), else one of device class `power_factor`. A two-channel meter has one per channel: the
one whose unique id, then whose name, is the closest to the power sensor's; when two are as
close, none is taken (the wrong channel's would be worse than none). `reactive_entity` names
it by hand. Only with a single grid meter. What was found is shown by the settings
(`automatic.reactive_entity`) whether the option is on or not.

**A reactive step per step** (`Reactive.change`, `Step.reactive` and `.reactive_u`). For each
detected step, low or not: the median of the reactive power in the detector's window after
it, minus the median before, exactly as the active step. A reading of the sensor up to one
second after a grid reading is that reading's (two sensors of one meter are recorded a few
milliseconds apart). `quality.reactive` gives the source, the resolution and how many steps
were measured (on the reference installation about 100 of the 180 low steps of a day).

**Where it is read.** Everywhere the rule is the same: the reactive power only ever says *no*
to two steps the active power would have put together, and a step that was not measured is
read as before.

- *Pairing of the small uses* (`pair_steps(same=)`, `small.pair_long`): an on-step and an
  off-step whose reactive steps disagree are not one load's. The off-step of a compressor
  that is the size of a television's on-step no longer closes the television. A use keeps
  the reactive power of its edges that were measured (`reactive_var`).
- *Cold appliances* (§ 4.13): the two steps of a run agree on it, a group is dense in it
  too, and the model keeps the reactive power of its runs. A step of the model's size whose
  reactive step says another load is not one of its edges; two appliances with the same
  steps and another reactive power are two appliances (`alike`), where they were one, the
  runs of the second left as small uses.
- *Signatures* (§ 4.8): among the long small uses, a cluster of one power whose uses have two
  reactive powers is two signatures (`_by_reactive`), each matched from day to day to the
  previous signature of its power *and* its reactive power; the daily analysis gets it back
  (`small_models`) and gives each use of the day to its own signature. The uses that were
  not measured go with the larger part. The other signatures only record the reactive power
  of their uses (`reactive_var`), and are clustered on their power as before.

**What was left out.** Splitting the signatures of the fixed thresholds on it: next to the
loads they are made of, a power factor in whole percent measures nothing, and the 48
signatures of the reference installation must not move for a figure that is rarely there.
The end of a long small use that the level gave (§ 4.14) has no step, so no reactive step:
such a use has the reactive power of its other end only. Remembering from one day to the next
that the sign of a power factor is the reactive power's. The panel does not show the reactive
power yet.

**On the reference installation, in the service's conditions** (#115: the configuration of
the installation's add-on, with its two appliances followed by their state; 14 days, a power
factor in whole percent every 15 s; the truth is a plug on a 93 W television, 7 sessions,
never declared to the analysis). These are the figures to keep:

| | without | with the reactive power |
|---|---|---|
| Television: sessions found whole | 3 of 7 | 3 of 7 |
| Uses of its power: energy inside its sessions / outside them | 37 % / 50 % | 37 % / 49 % |
| Uses of its power **and of its reactive power**: detections, of which true | 17, 4 | 4, 2 |
| ... energy inside its sessions / outside them | | 29 % / 14 % |
| Pump (recall, precision), ordinary signatures | 71 %, 80 %; 52 | 71 %, 80 %; 52 |

Before the rule of #115 (§ 4.14) the same run gave 2 of 7 sessions, 15 % inside and 49 %
outside, and with the reactive power 6 % inside and 14 % outside. The reactive power does
what it did: the energy given to the television outside its sessions falls from 50 % to
14 %, at the price of a fifth of what is found inside them. The freezer is no longer hidden
in these conditions (its plug is not read by the add-on), so its cold score is not measured
here.

**Without the connected appliances** (the benchmark's first configuration, too good: no
dishwasher nor dryer declared):

| | without | with the reactive power |
|---|---|---|
| Television: sessions found whole | 4 of 7 | 4 of 7 |
| Uses of its power: energy inside its sessions | 44 % | 54 % |
| ... outside them | 104 % | 103 % |
| Uses of its power **and of its reactive power**: detections, of which true | 23, 5 | 9, 3 |
| ... energy inside its sessions | | 40 % |
| ... outside them | | 66 % |
| Hidden freezer, cold score: recall, precision | 64 %, 83 % | 66 %, 84 % |
| ... without solar | 70 %, 94 % | 74 %, 96 % |
| ... during the solar hours | 51 %, 63 % | 49 %, 60 % |
| Pump (recall, precision), ordinary signatures | 64 %, 79 %; 48 | 64 %, 79 %; 48 |

Energies are against the plug's own. The uses of the television's power still hold other
loads; the reactive power takes out those that are a fridge's (+20 var) or a motor's, and the
energy given to the television outside its sessions falls by a third. What stays outside is
what was not measured (a use found by day, or completed by the level) and loads of about its
reactive power. The sessions it misses are missed on the level (§ 4.14), which the reactive
power does not change. With the solar hours read too the energy outside falls to 47 %, at the
price given above. The tolerance (15 to 30 var) does not change these figures; measuring only
under 20 var of uncertainty loses the gain.

Tests (`tests/test_reactive.py`, synthetic: `synth.power_factor_history` gives the grid meter
the power factor of loads that each have a reactive power): the unit, the resolution and the
sign are read from the values, a power factor without the reactive power's sign is not used;
a power factor that takes the sign of the active power is not used even when each of its
readings comes from the reading before (a wrong sign at every zero crossing), nor are sign
flips at about 100 % or near zero power, nor a handful of readings in a day, nor a house that
never changes side;
a step next to a 3 kW load is not measured; a capacitive use that starts during a run of a
compressor of its power and stops after it is paired with the compressor's steps on the active
power, and told apart with the reactive power; two compressors with the same steps are one
cold appliance without it and two with it, kept apart by the registry and followed the next
day; a television on where the compressor skipped a run is no longer that run; a television
and a fan of the same power on six days are one signature without it and two with it, and the
uses of the day go to their own; night only by default, a steady sun when asked, never while
the production moves; the report is the same without a sensor, with one that has no reading
or no sign, and without the adaptive threshold; the sensor is found on the meter's device,
by its identifier on a two-channel meter, not at all when nothing tells which; the benchmark.

### 4.16 Taught small appliances (`taught.py`, #80)

Blind, a long small use is "about 100 W for hours" (§ 4.14), and a house has several loads
like that: on the reference installation the signature of 90 W holds the television and
whatever else draws 90 W, and nothing in the curve says which use is whose. A plug on the
appliance for a few days does. It gives the times and the truth; what is learned is what the
**whole-house meter** shows at those times, because that is what is searched once the plug is
gone (a freezer's plug says 65 W where the house curve has +87 W and -72 W).

**The observation** of one run of the plug (`observe`), made by the daily analysis on its own
steps and on the level of § 4.14:

- its **on-edge** and its **off-edge**: an edge of the house curve (one step, or two of the
  same sign within a minute) between the plug's last reading before its own edge and the
  reading that shows it (a plug is read every 40 s or so and Home Assistant records a reading
  only when it changes: 5 minutes before at most, 20 s after), of about what the plug's power
  changed by there (within 50 %); the nearest in time of those within 25 %, else of the
  others. Their sizes, which may differ, and their reactive power when it is read (§ 4.15).
  An appliance that stops in stages minutes apart (the plug loses half its power, then the
  rest a quarter of an hour later) has no off-edge of its full power: the edge of a stage is
  not kept. A reading of the plug taken in the middle of a change (92 W, 26 W half a minute
  later, then nothing: less than a minute before the next, under 70 % of the one before) is
  not a stage: the change is one edge, from the reading before it (#120). A step something
  measured explains is not an edge;
- its **stop as the house has it** (`stop`, #120): every low step down between the plug's
  last reading before its off-edge and a minute after the reading that shows it, each with
  its time from the plug's edge, its size and the reactive power of what stopped when it is
  read; and what the plug lost there when that is not its power (`stop_plug_w`: the last
  stage of a stop in stages). The plug measures its own appliance; the house meter sees what
  stops with it;
- what the **level** does there (`rise_w`, `fall_w`: kept for the reader, not used).

An edge that is not there (a cooking session hides it) is simply missing.

**The template** (`learn`), from the runs of the plug's usual power (within 30 %; a run at
half the power is another mode), once the curve showed an edge of **3** of them: the median
on-edge and off-edge, the power between the two, the tolerance on an edge (twice the robust
spread of the edges seen, at least 12 % of the power and 10 W, at most 30 %), the reactive
power (the median of the edges that were measured, 2 at least; none otherwise), and the
durations searched (from 0.75 of the shortest run to 1.5 of the longest: short uses are where
the other loads are, and a longer evening than those seen is likely).

**Its other stops** (`stops`, #120). The edges the search would have at each stop observed
(each step of `stop`, and each two within a minute, as § 4.14 makes its edges), of at least
half of what the plug lost there, that the usual off-edge does not take, are grouped by size.
A group that **2** runs showed is a stop of its own: its size, its tolerance (as above), and
its reactive power, which is that of everything that stops there together, when 2 of them
were measured. That is the appliance that stops with what shares its remote control or its
power strip, and the last stage of a stop in stages. A stop seen once is not learned.

**The targeted search** (`find`), in `small_uses` on the edges and the level of § 4.14,
**before** the blind search (what it takes is no longer free; a blind use that is the same
raised level is not reported again):

- an edge is the template's when its size is within the tolerance of the template's own
  on-edge or off-edge and its reactive power, when both are known, agrees with the template's
  (§ 4.15). One whose reactive power is measured and is another one is never the template's.
  An edge whose reactive power agrees is **confirmed**;
- a use lasts what the template lasts;
- **with a confirmed edge the search is more tolerant than the blind one**, because the edge
  itself says which appliance it is. A pair needs the level to show the use at one of its ends
  only (another load that starts within a minute of the off-step hides that end). A pair of
  two confirmed edges comes before any other, the shortest first, and what the level does
  between them is not asked: another load of that power that was on before the use and stops
  during it brings the level down to where it was before the on-edge, and the level alone
  would end the use there. A single confirmed edge is followed (`find_stop`) from the lower of
  the floor on its other side and of the level on its own side minus the power;
- **without one it is as strict as the blind search** (`pair_ok` on both ends), and a single
  edge is not followed at all when the template has a reactive power: nothing then tells the
  appliance from another load of its power. A template without a reactive power follows a
  single edge as the blind search does;
- an off-edge that is not the usual one may be **one of the other stops** (#120), on its own
  size, tolerance and reactive power. More accepted stops is more wrong pairs, so when the
  template has a reactive power such a stop must be **confirmed by its own**: one that was
  learned without a reactive power, or an edge whose reactive step is not measured, is never
  it. The use then has the power and the reactive power of its on-edge (the template's power
  when the on-edge is hidden): what stopped is more than the appliance. The usual stop comes
  first where both make a pair;
- **a stop in stages ends at the last stage**, where the plug's run ends: when that stage
  is one of the template's stops, the level only has to stay raised by what the house loses
  there (the appliance draws less during the tail), and the use is counted at the template's
  power over its whole length (on the reference installation the tail is 4 to 17 minutes at
  half the power: 12 Wh too many on a use of 330). Without it, the level ends the use at the
  first stage, as before.

A use both edges of which are hidden is not searched. The search only reads the low steps, so
it is for appliances under the smallest step tracked (the night threshold when there is one):
one between the two thresholds is learned as before (§ 8.6), and tracked at night only.

**In the report and the registry.** A use the template found is an activation with `small`
and `taught` (the registry id of its signature), with its energy in the curve. The registry
keeps the signature apart (`is_taught`: kind `small` with `taught.template`): its uses are
those that carry its id, whatever their power, never clustered with the other long small
uses; a blind use is never matched to it (`Matcher`, `small.model_of`, `nearest_signature`);
it keeps `taught` and `appliance` through the updates, is carried when it has no use, and is
kept while an appliance names it (it fades out like any other once none does). A
blind signature of the same power lives next to it with the uses the template did not take.
While the plug teaches, the appliance's uses are blind long small uses like the others, and
may have made a blind signature of their own: it fades once the taught one takes them.

**While the plug teaches** (`AnalysisConfig.taught_watch`, § 8.6) the analysis observes each
run and **rehearses** the template learned from the days before: the search is run on the
day's edges, its uses are listed (`taught` in the report, stored with the ground truth) and
its steps given back (`release`). The report is otherwise the one without the plug.

**Measured, held out** (reference installation, the add-on's conditions: `--from-report`,
night threshold 150 W, adaptive threshold, cold appliances; § 8.11 `--teach`). The
television's plug reported on 7 days: 9 sessions, 8 at about 93 W and one at 50 W. It teaches
on its first 3 days (5 sessions) and is then removed; the 4 following days (4 sessions:
4 h 35, 1 h 29, 38 min and 1 h 35) only score. Teaching one day more changes nothing (no
session on the fourth day). The template: +93 W / -87 W within 19 W, -15 var with the power
factor read (none without), 28 minutes to 5 h 21; the curve showed an edge of each of the 4
sessions at the usual power, both edges of one.

| The 4 days after the teaching, 4 sessions | Blind: every use of its power (§ 4.14) | Taught, active power only | Taught, power factor read |
|---|---|---|---|
| Sessions found whole | 0 | 0 | 0 |
| Detections (those that are the television) | 12 (1) | 4 (1) | 2 (2) |
| Their energy inside its sessions, against the plug's | 11 % | 9 % | 23 % |
| Their energy outside its sessions | 70 % | 34 % | 4 % |
| Cold appliances, hidden devices, 50 ordinary signatures, shares of the house energy | – | equal | equal |

Without a taught signature the 14 daily reports and the registry are those of the engine
before, byte for byte.

**What it says.** The taught signature is the television's: with the reactive power, what it
holds is the television and nothing else (2 detections, both inside the one evening session
it finds a part of, 41 % of it), where the blind signature of that power is 1 right use in
12. It does **not** find more of the television than the blind search: no session whole
either way. Four sessions are a small sample, but each one is missed for a reason the
template cannot repair:

- all four **start under other loads**: three in the evening while a hob switches 1.3 to
  1.7 kW every half minute, one at midday among steps of 500 to 1000 W. There is no on-edge
  of 90 W in the curve, and next to such loads the reactive power derived from a power factor
  is known to 100 var or worse (§ 4.15);
- two **stop with something else**: the house loses 114 W (two steps 41 s apart) and 133 W
  (86 W then 47 W) where the plug loses 93 W, more than the tolerance of an off-edge learned
  from sessions where the television stopped alone; and in the second the reactive power of
  the larger step is another one;
- two have a clean off-edge (79 W by day, in the solar hours, and 100 W in the evening) whose
  reactive step is **not measured**: a single edge nothing confirms is not followed, and
  behind it the level is that of the loads the session started under.

**The stop as the house has it, measured (#120).** The same installation two days later:
the plug reported on 9 days (12 runs, 11 at about 93 W; it went unavailable during the
last one, whose end is therefore not known), main at add-on 0.27.0. What the house loses at
the 10 stops the plug shows:

| Stop | The plug loses | The house loses (low steps down, with the reactive power of what stopped) |
|---|---|---|
| Day 1, evening | 93 W | 80 W (-17 var), alone |
| Day 2, afternoon | 93 W | 93 W, then 97 W 57 s later |
| Day 3, afternoon | 43 W, then 49 W 17 min later | 45 W at the last stage |
| Day 3, afternoon | 94 W | nothing low (a step of 220 W 100 s before) |
| Day 5, evening | 94 W | 62 W (-26 var), then 52 W 40 s later |
| Day 6, evening | 92 W | 81 W (+50 var: a motor), then 78 W 25 s later |
| Day 7, afternoon | 94 W | 58 W, then 79 W two minutes later |
| Day 7, evening | 93 W (read at 26 W on the way) | 92 W (+10 var), then 101 W two minutes later |
| Day 8, afternoon | 94 W | 135 W, then 97 W 21 s later |
| Day 8, evening | 43 W, then 49 W some minutes later | 97 W, then 86 W (-22 var) 6 min 30 later |

The television stops alone once. Seven times something else goes off within two minutes
of it, but **not the same thing**: 52 to 135 W, with a motor's reactive power one evening,
so the house loses 114 to 232 W in all. It is somebody leaving the room (the lights, another
device), not a power strip: there is no second stop to learn, only the television's own step
(78 to 101 W, inside the tolerance of the usual off-edge already) with company. And in
company its reactive step is not measured (6 of the 8 whole stops: by day, or because the
other step falls in the seconds the reactive power is read on), so nothing confirms it.

Held out, as above (`--teach`, the plug then removed; before = main, after = with #120):

| | 3 days of teaching, 7 sessions after | 6 days of teaching, 5 sessions after |
|---|---|---|
| Other stops learned | none (none seen twice) | 52 W and 175 W, each seen twice, no reactive power |
| Sessions found whole, before / after | 1 / 1 | 1 / 1 |
| Detections (right), before / after | 7 (4) / 7 (4) | 3 (2) / 3 (2) |
| Energy inside its sessions, before / after | 34 % / 34 % | 22 % / 22 % |
| Energy outside its sessions, before / after | 55 % / 55 % | 38 % / 38 % |
| Without the power factor: found whole, detections (right), inside, outside | 0, 9 (2), 9 %, 52 % both | 0, 7 (1), 6 %, 84 % both |

Each session's line is the same before and after, and so is everything else in the result
(the measured devices, the cold appliances, the 50 signatures, the shares of the energy);
without a taught signature the 17 daily reports are those of main, byte for byte. (The
figures of main are not those of the table above: three more days, and the engine changed
since, § 4.9 and § 4.17. The session found whole is the last one, whose end the plug did not
give.)

With 6 days, two groups are seen twice, both made of unrelated stops (the second step of day
5 with the last stage of day 3; the sums of days 2 and 6), neither with a reactive power.
Accepted on their size alone they added one wrong detection on the days after (a confirmed
on-edge paired with a step of 50 W: energy outside 38 % to 46 %) and found nothing more:
hence the rule that another stop needs its own reactive power.

**The decision.** The stop is observed as the house has it and kept with each run; a second
stop is learned when it comes back and searched when its reactive power confirms it (the
power strip, the box that stays on: synthetic tests); a stop in stages ends at the last
stage. On the reference installation it changes nothing, and it could not: what stops with
this television changes every evening, and the sessions are missed before their stop is
looked at (they start under the hob, the level is unknown for most of four of the seven,
and twice the television's own off-step is taken as the stop of a cold appliance of that
power).

So on this house the answer for the television is the plug: its learning stays `learning`
(the template exists after the third day, and five rehearsed uses are needed), and had it
gone on it would have ended `unreliable`. What would change it is in the data: a meter that
reports the reactive power itself (not a power factor, whose uncertainty grows with the
active power) could show a small electronic load under a resistive one; an off-edge learned
with what switches off together with the appliance; nothing in the active power alone.

Tests (`tests/test_taught.py`, synthetic): the template (not before three runs seen; the
curve's power, not the plug's; the tolerance from the edges seen; the durations; the reactive
power from two measured edges; a run at half the power; the edge between the plug's two
readings, nearest in time; a stage's edge and an explained step are not edges); the stop
(#120: a reading in the middle of a change; every low step down at the plug's off-edge; the
last stage; a stop with other loads learned once seen twice, its reactive power that of all
that stops, two steps more than a minute apart, much less than the plug lost; a speaker on
the television's power strip; another reactive power; a stop in stages; another stop without
its own reactive power); the search in
a day with a compressor of the same power (the use names its signature; a fan of the same
power and another reactive power is left to the blind search, and is taken without a
reactive power; a duration never seen and another power are not the appliance; an on-edge
hidden by a 2 kW load; a load that starts within a minute of the off-step; a lamp of the
same power that stops during the use; an unconfirmed single edge); the blind search is
unchanged (a template that finds nothing, the other uses, a blind signature of the same
power, the adaptive threshold off, watching); 180 W under a 300 W threshold beside a
compressor of that power, without and with panels; the teaching, the score, the registry,
the self-test, the add-on's nights and the benchmark (§ 8.6, § 8.7, § 8.11).

### 4.17 Blocks of variable power (`variable.py`, #109)

An inverter heat pump runs in blocks of one to two hours: it starts with a **ramp** of 30 s
to a few minutes, its power **modulates** while it runs (0.6 to 1.6 kW on the installation
of the issue), and it ends with a step, in stages or with a ramp down. The step detector
(§ 4.2) misses most ramps, and the pairing (§ 4.5) needs an off-step of the on-step's size:
such a block is hardly ever a use, and its energy stays *other* (about 1 kWh an hour on a
winter night there). Finding the ramps as steps was tried first (issue #109): the starts
were found, but nothing of their size closes them, and the steps of the modulation cut the
blocks that were uses. The limit is the on/off model, not the detector.

So with `variable_blocks` (off by default) the analysis ends with a pass on **what is
left** (`find_blocks`), after the pairing, the bursts, the cycles and, with the adaptive
threshold, the cold appliances and the small uses:

1. **What is left**, minute by minute (`left_over`): the residual load minus the switched
   loads (a run-mode one by its profile, § 4.3), the activations (each by its own
   `overlap_energy_wh`: a cycling use by its on-periods, a recognised cycle by its profile),
   the cold appliances' runs and estimates and the long small uses of a known signature.
   Never under the base load (`base_est`, the report's rule): a relay that is on while its
   thermostat is open is counted at its power and draws nothing; without the floor, the end
   of its on-period would be a rise of its whole power (the first run on the reference
   installation found "blocks" of 3.8 kW for ten hours that way). So what is left above the
   base is the *other* of the curve.
2. **Start**: the level before is the 25th percentile of what is left over the 10 minutes
   before (`before_s`, at least 5 known minutes). A block starts at a minute at least half
   the step threshold above that level when the median of three minutes reaches the step
   threshold above it within **5 minutes** (`rise_s`): one step, or a ramp. At this
   resolution a 30 to 70 s ramp is one or two minutes, a 4-minute ramp four.
3. **Run**: it lasts while what is left, as a median of three minutes, stays at least half
   the threshold above the level before (`hold_share`); a dip of up to 2 minutes
   (`max_dip_s`) does not end it, nor (add-on 0.38.0+, #133) a **stop** of up to 5 minutes
   (`max_stop_s`) when what is left is then above the level again for 5 minutes at least
   (`resume_s`): a heat pump stops three or four minutes to defrost or to go from heating to
   hot water, and each stop used to end the block and start another one, with its own level
   before and often its own signature. The 5 minutes after the stop keep a kettle switched
   on after the end of a block from carrying it on. The power may do anything meanwhile; the
   end may be one step, stages or a ramp down. A run that is not kept is passed over as a
   whole.
4. **Kept** when it lasts 15 minutes to 12 hours (`min_s`, `max_s`) and its mean excess is
   at least the step threshold (`mean_share`).
5. **One use**: a `VariableActivation`, whose `profile` is its excess over the level
   before, minute by minute: the curve (§ 4.7), the peaks and the hourly statistics take
   its real energy. `power_w` is its **high level** (the 90th percentile of the profile)
   and `duty` its mean over the high level, so `power × duty × duration` is its energy
   wherever a mean power is used (the registry, `Activation.mean_power_w`). The report gives
   it `variable: true`, `level_w` (what was left before it) and `max_w` (its highest minute).
6. **Signatures** of kind `variable`, band `variable`, id `var-<high level>w`, clustered
   on the high level within **50 %** (`VariableConfig.power_tol`; `RegistryConfig.variable_tol`
   in the registry, stored as `variable_tol`, which the `Matcher` uses for this group): a
   heat pump's blocks modulate, and at 12 % each night would make several signatures. It was
   30 % until add-on 0.38.0 (#133): the high level follows the weather and the hot water
   (0.45 to 2.1 kW over nine days on the installation of the issue), and one heat pump made
   five signatures in the registry, two at 50 %. Once named, the signatures of one appliance
   are one range (#181, below). The clusters are still centred (the nearest
   centre within the tolerance), so a range wider than 1 to 2 makes two signatures. The
   registry, the review and the appliances treat them like any other group (an appliance can
   name one, `SOURCE_GROUPS`); the panel calls one "up to 1.3 kW, varying, ~1 h 30, at night".

The pass is **additive**: the activations it runs after are taken out before a block is
measured, so no use, signature or score of the step engine changes, and only *other*
shrinks; without the option the report is byte-identical (tested). The steps a variable
appliance's modulation makes can still be paired into short uses next to its block
(they are taken out of the block, so nothing is counted twice), until the user names it:

**A named variable appliance** (#16). The `variable` signatures an appliance names
(`label`) or the review validated, not ignored, are `AnalysisConfig.variable_models`
(`registry.variable_models`: `{id, power_w}`, the rule of the validated cycle templates,
§ 4.9: nothing moves before the user agreed). With any, the blocks are looked for even
without `variable_blocks` (then only those of a named power, `of_model`: the nearest
within the tolerance of the signatures). A block of a named power **absorbs** the activations within
it (5 minutes on each side, `absorb_margin_s`) that are simple uses or cycling ones (not a
recognised cycle, a small use nor a block) and not above 1.25 × the highest of the named
power and of the block's highest minute (`absorb_share`: a kettle during a heat pump's block
stays a kettle): the steps its modulation paired. They leave the activations and the daily
signatures (so the review stops asking about them), and the blocks are found again without
them, so the block's energy is the appliance's whole (a block is kept where a named one was,
although its high level moved with what it took back). Limits: an appliance of the block's
power that runs during it (an oven during a heat pump's block) is absorbed too, until the
registry knows it as an appliance of its own (below); the modulation of a named appliance
outside any block of its power (a block under 15 minutes) stays paired.

**The appliances of their own** (#133, add-on 0.49.0+). What a block absorbed was everything
of its size inside it: on the installation of #133 (below), most of the uses lying in the
heat pump's blocks over six days are no step of the heat pump on its sub-meter (a 2.2 kW load
of a few minutes 19 times, a 500 W one 82 times). The steps of a modulation are paired into uses of whatever size
the modulation had, which only exist inside the appliance's blocks; a signature that comes
back **away from them** is another appliance. `registry.variable_others` gives the analysis
(`AnalysisConfig.variable_others`, `{id, kind, band, power_w}`) the signatures of simple and
cycling uses that an appliance names, that the review validated, or of which `own_uses` (3)
occurrences of the window (60 days) are not inside a block of a named variable signature (the
occurrences of both, with the margin of the absorption; a use that starts before a block or
ends after it is not inside). A use of one of them (`of_other`: same kind and duration band,
power within `own_tol`, 12 %, the registry's rule) is never taken back, by a block nor by a
claim. Nothing is listed while no variable signature is named. The uses absorbed are no
occurrences, so a signature does not become "its own" by what was already taken from it; one
that the registry had seen before the appliance was named is counted from those days.

**A named appliance claims first** (#133, add-on 0.49.0+; `variable.claim`,
`VariableConfig.claim_first`). The pairing runs before the blocks, so a run it could pair is
gone when the blocks look: a hot-water run on top of the heating (2 to 4 kW with the backup
heater, modulating by steps) is dozens of pairs of every size, some of them an hour long, and
what is left is a piece of block here and there; a block absorbs only what lies inside it, so
the pairs that outlast the pieces stayed. Looking for the blocks before any pairing would hand
the appliance every use near it. So:

1. the **runs** are the blocks found with the uses the appliance may take back left in the
   curve (simple and cycling ones, not those of an appliance of its own);
2. a run is the appliance's when one of its **blocks** (found after the pairing, of a named
   power) lies in it: its own power does not tell, a hot-water run is two or three times the
   heating's;
3. a use within it (the margin and the power rule of the absorption, on the run's high level)
   is claimed when the run is there around it **without it** (that use taken out, the others
   left in). A use that makes the run or carries it on is left: a water heater switched on
   ten minutes before the heat pump starts, the two of them one run; and the whole of a run
   paired as one use, which nothing but its power tells from a heater's;
4. and when the block found once the claimed uses are back does not go **beyond** what they
   and the blocks it replaces covered (5 minutes on each side). A pair that happened to end a
   block where the evening's own load rises would, taken back, let the block run on through
   the evening on nothing: the claims of such a block are dropped, and it is looked for again.

The claimed uses leave the activations and the daily signatures as the absorbed ones do, and
the blocks are found without them (kept where a named block or a claimed use was). The cost is
one search of the blocks for each use inside a run of the appliance (about 10 ms each).

**One appliance, one range** (#181, add-on 0.52.0+; `registry.VariableRanges`). The clusters
of point 6 are centred, and made again from scratch each night. For an appliance whose high
level goes from 0.4 to 3 kW that gave, once its signatures were named (the named replay of
#133 below ended with 4 to 5 for one heat pump): a second cluster within the tolerance of a
named signature, which takes only one cluster, became a new signature to review; a named
signature is never dropped, so one whose centre had moved to its neighbour's stayed behind
with its old uses and no new one; and a block between two named centres, in the tolerance of
neither, was a signature of its own. A variable appliance has no power, it has a range:

1. **The range.** The named `variable` signatures (those of `variable_models`) are grouped by
   appliance (`_variable_owner`: the `appliance` key, or the one the review validated it for,
   else the `label`). An appliance's range goes from the lowest of its signatures less the
   tolerance to the highest plus the tolerance (the hull: no hole between two of them), widened
   to `seen_w`, the lowest and highest high level of each signature's uses **since it is
   named**. A centre is a median and goes to the more frequent of two levels; without `seen_w`
   the range would follow it and leave out the other level, which would come back as a new
   signature (tested).
2. **In `registry.update`**, the blocks of the `variable` group that fall in a range are taken
   out before the clustering and given to the nearest signature of that appliance, without
   tolerance (`VariableRanges.of`); where two appliances' ranges overlap, to the nearest
   signature of either. The named signatures are made from those blocks (`_stats`, `seen_w`
   widened) or carried when they have none; the other blocks are clustered and matched to the
   signatures that are not named, as before. A signature that is not named, has no cluster any
   more and whose power lies in a range is merged into the named signature its power maps to
   (its occurrences follow), instead of fading for 200 days in the review. A signature the user
   **ignored** keeps the blocks within its own tolerance that are nearer to it than to the
   appliance's signatures: both are the user's decisions.
3. **`Matcher.match`** follows the same rule, so the `registry_id` of a block in a report is
   the signature `update` counts it for.
4. **The daily analysis**: `variable_models` gives each model the range of its appliance
   (`range_w`), and `variable.of_model` takes the nearest model among those whose range holds
   the block's high level (a model without `range_w` keeps the tolerance around its power).
   So "a block of a named power" (the absorption, the claim) is a block in the appliance's
   range.
5. **A new signature next to the range is offered to the appliance** (`variable_offer`,
   `review.offer_parts`). A `variable` signature that is not named and whose own range (its
   power and the tolerance) touches or overlaps an appliance's is probably another level of it:
   `GET /api/review` adds `part_of: {key, name, via: "variable", range_w}` to it when it is
   `proposed` or `waiting` and the appliance is a declared one (the nearest range when several
   touch). With a tolerance of 50 % that is a power between a third of the lowest named
   signature and three times the highest; an EV charge at 7 kW next to a heat pump named up to
   2 kW is not offered. The panel (§ 8.3) opens the card on the merge; nothing moves before the
   user validates, and once merged (`merge_signature`, § 8.4) the signature is named for the
   appliance and widens its range.

Nothing changes while no variable signature is named (`VariableRanges` is empty: the registry
and the reports are identical, tested). Limits: the range only widens while the signatures are
named (`seen_w` is not forgotten; un-naming them drops it); two variable appliances whose
ranges overlap share the blocks by the nearest centre, which nothing else tells apart; the
signatures of one appliance stay several records in the registry (one per level the user
accepted), they are not merged into one.

Measured on the installation of #133 (same replay, add-on 0.51.0 → 0.52.0; the blocks, their
energy and the energy the sub-meter confirms are the same in every configuration):

| `var-` signatures in the registry after nine days | before | after |
|---|---|---|
| not named, with and without `pulse_trains` | 2 | 2 (identical registry) |
| every one named as soon as it appears | 5, two of them without a use since | 3 |
| the same with `pulse_trains` | 4, ids whose power moved to a neighbour's | 4, each with its own uses |
| named when the review proposes it (5 uses on 3 days) | 3 (2 named, 1 immature) | 3 (2 named, 1 immature) |
| the same with `pulse_trains` | 4 (3 named, 1 immature) | 3 (2 named, 1 immature) |

"Named as soon as it appears" accepts every new signature at once, so each one widens the
range: 0.8 and 1.2 kW the first day, 2.9 kW the next (1.9 and 3.1 kW with `pulse_trains`),
nothing after. The signature left immature in the last two rows is the hot-water run with the
backup heater (2.2 to 3.1 kW, two or three uses); it will be offered to the heat pump when it
is mature.

**A whole run offered to the appliance** (#190, add-on 0.54.0+; `review.run_offer`,
`review.seen_ranges`). A heat pump's run is sometimes steady enough for the step pairing to make
one long use of it (§ "What was tried and left out" below: 30/11 01:09 → 02:35, 600 W), which
then has a steady signature of its own (`long-600w`) instead of being one of the appliance's
blocks. Claiming such uses automatically also takes every long use of that power that touches a
block (a 700 W load of two hours, a 1.5 kW load of 21 minutes each evening), so the review
offers the signature and the user decides. `offer_parts` gives a signature `part_of: {key,
name, via: "run", range_w}` when, besides being `proposed` or `waiting` and not a `var-` one
offered as another level:

1. it is `steady` (not cycling, small, multiphase or cold), and the median of its uses lasts
   **an hour or more** (`RUN_MIN_S`; a steady signature of the `long` band, whose every use is
   an hour or more). That is what keeps the short appliances out: a kettle or a toaster lasts
   minutes, an oven's preheat, a hob or a dishwasher's or washing machine's heating 10 to 40
   minutes. On the days of #133 (every `var-` signature named), the long steady uses in the
   heat pump's range lasted 70 minutes to 3 h 40, and the medium ones there were the oven and
   the hob with the evening's load (`medium-500w`, 40 minutes, 350 W of the 480 on their
   sub-meters), the 21-minute load (`medium-1500w`) and short ones; at 30 minutes the first of
   them would be offered;
2. its power lies where the appliance **was seen**: from the lowest to the highest of its
   named signatures' powers and of their `seen_w`, the range of the blocks (`range_w`, § 4.17
   "One appliance, one range") without the tolerance around each signature. A run paired as one
   use measures one of the appliance's high levels; the tolerance (50 %) would also take a
   350 W load for a heat pump named at 800 W. `range_w` of the offer is that range, and the
   nearest named signature decides between two appliances.

Measured (read-only replays, the review run on the registry after the last day):

| | offered as a run |
|---|---|
| #133's nine days, every `var-` signature named for the heat pump (seen 412 W to 3.1 kW) | none: the three long signatures in that range (`long-450w`, `long-600w`, `long-800w`, 1 to 3 uses) are not mature yet |
| the same, every signature counted mature | those three; `long-600w` is a whole run (the sub-meter reads 810 W under its 600 W step), `long-800w` holds one (02/12, 510 W of its 710 W) and the two-hour 700 W load of 27/11 (180 W of heat pump): the user sees both in its examples |
| the reference installation (§ 8.11), nothing named (the benchmark) | none (no named variable appliance) |
| the same, every `var-` signature named for one appliance (seen 464 W to 3.2 kW) | none with the review's criteria; counted mature, six long signatures of 1 to 3 uses (495 W to 1.9 kW, 1 h to 2 h 10) |

With the range of the blocks instead (the tolerance around the signatures), the reference
installation's mature `long-350w` (a 350 W load of 1 h 40, seven uses) was offered under the
last row. The analysis, the registry and the reports do not change (the reference benchmark
is identical by construction: nothing in `nilm_core` changed). Limits: another long steady
appliance at that power (a resistive water heater) is offered too, and a signature whose
uses are partly the appliance's runs and partly another load is offered whole; the panel
shows its examples, and the user decides.

**Measured.** Synthetic days (`tests/test_variable.py`): blocks with ramps of 60 s, 2 min
and 4 min (the step engine finds nothing of them) are one use each, within 2 minutes of
their bounds and 5 % of their energy; the three ends (step, stages, ramp down) too; a night
of five blocks of 0.6 to 1.5 kW gives at most three signatures; a 2 kW water heater and a
kettle during a block keep their pairs and the block its own energy within 7 %; a 7 kW EV
charge that ramps up, steps down to 4 kW and back is one block, its energy accounted once
next to the pair the step engine makes of two of its steps; a cloudy solar day, short uses
and a 200 W load for hours make no block. On the reference installation (§ 8.11, 15 days,
no heat pump), the step engine's figures are equal with the option and without; 18 blocks
are found (19 to 107 minutes, 0.5 to 2.4 kW: cooking sessions, a dishwasher's heating left
unpaired), and *other* goes from 9.9 % to 7.3 % of the house energy (2.6 % in three `var-`
signatures). The pass costs about 10 ms a day.

Limits: nightly only (the live view does not show blocks); two variable appliances at once
are one block, and a load that starts while a block runs is part of it unless the step
engine paired it; a block whose level before is itself unexplained load (another block that
just ended, a load on since before the context) is measured from that level; an unpaired
steady load of a quarter of an hour or more is a block too, so on an installation without a
variable appliance the `var-` signatures are cooking sessions and the like, which the review
lets the user ignore.

**A block and midnight** (#163, add-on 0.46.0+). A day was analysed on its curve up to
midnight, so a heat pump's night block was a stub on the day of its start (23:10 → 00:00, or
nothing when it started in the last quarter of an hour) and a second block on the next day,
which finds it whole in its 3 hours of context: two uses, two occurrences in the registry and
often two signatures, the stub's high level being that of the first hour. The rules are those
of the cycles (§ 4.9, point 7), on the same look-ahead:

- **The day of its start finds it whole.** `find_blocks(..., ahead=(points, uses, loads))`
  reads the curve going on after the day (the view of the cycles, `_ahead_view`, as far as
  the hours after the day are recorded: 4 h 20 at most). What explains those hours is taken
  out as it is during the day: the uses that view pairs and that end after midnight
  (`_Stepwise.beyond`; a recognised cycle is already an activation of the day), and its
  switched loads from midnight on (`left_over(later=...)`; before midnight the day's own
  stay). Without them a water heater switched on at 00:12, two minutes after the end of a
  block, would carry the block on at 3 kW. A named appliance's block absorbs the pairs of
  its modulation after midnight too. The blocks that **start** after midnight are still the
  next day's.
- **The next day carries it.** A block that began before the day is `carried`
  (`VariableActivation.carried`, `carried: true` in the report): it stays an activation of
  that day, so that the curve, the hourly statistics and the named appliance's absorption
  have it, but it is no use of that day: the registry does not cluster it nor list its
  occurrence (`registry.update`), and the hourly statistics do not count it in `uses`.
- **The energy is split at midnight, not moved**, as for a cycle: each day's curve takes
  what the block drew during its own hours (`overlap_energy_wh`).

A steady use that runs through midnight (a heater from 23:30 to 00:30) is still a pair of
the next day only; the day of its start, which now sees it paired in the hours after it, no
longer makes a block of its first half hour (that stub was a use of a `var-` signature; its
energy before midnight is *other* again, as without the option). Away from midnight a report
is the same with and without the hours after the day (tested).

Limits: a block still running at the end of the look-ahead is reported as far as it was read
(a night block that ends at 04:30 is reported to 04:20; the next day's curve has the rest); a
block that started more than 3 hours before midnight is not found again by the next day (its
level before is not in the context), so its hours after midnight stay *other* there, as
before; the two days measure the block with their own base load and their own uses, and when
they disagree on its start around midnight it is a use of both days or of none; a day
analysed before the hours after it are recorded reports the stub, and is analysed again
(§ 3, `ahead_s`).

Measured on the installation of #133 below (same replay, add-on 0.41.0 → 0.46.0): the three
night blocks that run through midnight were a stub and a block each and are one block, of
the day of their start (23:20 → 03:36, 3.15 kWh; 23:10 → 04:20, 4.5 kWh; 22:32 → 04:20,
4.2 kWh), and the block running at the end of the data is whole. 48 → 45 blocks (47 → 44
with `pulse_trains`, 47 → 44 named, 45 → 42 named with `pulse_trains`); the runs found, the
energy in the blocks and the energy the sub-meter confirms are equal in the
four configurations (each day's curve had those hours already), and the registry keeps its 2
signatures (4 named) with 66 uses instead of 71. On the reference installation (15 days, no
heat pump) no block touches midnight and the benchmark is identical with `--variable` and
with `--variable --pulses`.

**Against a heat pump's own sub-meter** (#133, add-on 0.38.0). A contributor's house meter
replayed day by day as the service does (the registry carried from day to day; the heat pump's
sub-meters are not declared, they are only the truth): 6 days, 41 runs of the outdoor unit
(above 150 W, stops under 5 minutes merged, 10 minutes or more), 57.4 kWh with the hot-water
backup heater. Per day, the blocks' energy that the sub-meter confirms minute by minute (the
lower of the two) and the blocks' whole energy:

| | Runs found (half covered) | … by one block (80 %) | Blocks | Confirmed / blocks' energy | Registry signatures |
|---|---|---|---|---|---|
| add-on 0.37.0 | 36 / 41 | 26 | 60 | 42.3 / 50.9 kWh | 5 |
| short stops, 50 % | 38 / 41 | 32 | 48 | 43.7 / 53.5 kWh | 2 |
| the same with `pulse_trains` (§ 4.18), before → after | 37 → 37 | 29 → 33 | 52 → 47 | 43.3 / 50.7 → 44.8 / 52.9 kWh | 5 → 2 |
| the `var-` signatures named (#16), before → after | 37 → 38 | 29 → 33 | 54 → 47 | 44.7 / 57.4 → 46.0 / 59.9 kWh | 5 → 4 |

A night's run cut by two stops of three minutes (23:10 → 04:31, 4.1 kWh) was three blocks
of two signatures and is one. On the reference installation (15 days, no heat pump) the same
change gives 27 blocks before and after, 13.9 kWh in them instead of 11.9 (cooking sessions
that a pause of three or four minutes cut in two), and the scores of the hidden devices
through the registry are equal (benchmark with `--variable`, and with `--variable --pulses`).

**The hot-water run and the appliances of their own** (#133, add-on 0.49.0). Same replay
(add-on 0.48.0 → 0.49.0), the `var-` signatures named after each day, the registry carried.
Nothing moves while none is named (the two unnamed configurations are identical):

| named | Runs found | … by one block | Blocks | Confirmed / blocks' energy | Paired uses left |
|---|---|---|---|---|---|
| before | 38 / 41 | 33 | 44 | 46.0 / 59.9 kWh | 14.4 kWh |
| after | 38 / 41 | 33 | 45 | 48.1 / 61.8 kWh | 12.4 kWh |
| with `pulse_trains`, before | 37 / 41 | 35 | 42 | 46.3 / 56.1 kWh | 16.3 kWh |
| with `pulse_trains`, after | 38 / 41 | 34 | 43 | 48.4 / 58.3 kWh | 14.3 kWh |

The gain is the hot-water run of 29/11 (20:16 → 23:28, 5.60 kWh with the backup heater): two
blocks of 1.9 kWh before, one of 5.9 kWh (20:51 → 23:31) after (1.3 → 4.9 kWh with
`pulse_trains`, which makes a use of the backup heater's pulses). The energy in blocks that
the sub-meter does not confirm is the same (13.8 → 13.7 kWh; 9.8 → 9.9 kWh): what the claim
adds is the heat pump's, and the appliances of their own give back what they had lost (the
other days lose 0.1 to 0.2 kWh of confirmed energy each, uses of the heat pump's size that
come back away from its blocks). The parts measured apart: the appliances of their own alone,
45.0 / 56.0 kWh (3.9 kWh leave the blocks, 1.1 of them the heat pump's); the claim without
the two conditions, 51.2 / 67.4 kWh (3.1 kWh more of heat pump for 5.6 kWh more of blocks:
loads that start a run, whole runs of something else, evenings). With `own_uses` from 3 to 8
the confirmed energy is 48.1 to 48.3 kWh; at 2 it is 46.3 kWh (uses of the heat pump's own
seen twice away from a block are left out of it). Limit of the measure: these six days hold
one hot-water run with the backup heater.

On the reference installation (15 days, no heat pump) nothing is named and the benchmark is
identical (`--variable`, `--variable --pulses`, both configurations). Named all the same (every
`var-` signature after each day, which no user of that house would do: they are cooking
sessions), the blocks do not grow: 17.6 → 17.3 kWh (16.6 → 16.0 with `pulse_trains`, 14.6 →
14.4 with the adaptive threshold), and 25 to 63 more uses stay themselves. Without the fourth
condition one evening was a block of 4 h 30 (two blocks of 0.6 kWh became one of 1.6 kWh).

**What was tried and left out** (same data), so that it is not tried again blind:

- **The low stage.** This heat pump idles at about 280 W, under the step threshold, for 5
  to 100 minutes at a time (6.3 kWh of the 57.4). Most of it is followed already: on a quiet
  house it is 245 to 330 W above the level before, over the half threshold that keeps a block
  alive, and 4 kWh of it are inside the blocks. About 2.1 kWh are not: half of them under a
  long use the pairing made of the step down from the high stage (below, the whole runs), the
  other half where the low stage is only 110 to 150 W above the level before, because the
  house's own load fell by a fridge's worth while the heat pump ran (300 W before the run,
  155 W of house under the low stage later in the same run), or because the block started from a
  level that already held the low stage. What was tried:
  - *Keeping the block at a lower level* (`hold_share`). At a quarter of the threshold (a
    margin "from the noise") the block follows the low stage, and as well every evening whose
    own load is above the afternoon's: on the reference installation the blocks went from
    11.9 to 20.8 kWh, with blocks of five hours that are an evening and no appliance. Nothing
    in the house curve tells the two apart: a low stage and an evening's base are both flat to
    a few watts (median absolute deviation of 1 to 18 W for the former, 1 to 25 W for nearly
    all of the latter). Restricted to a named appliance, or to a low stage the block comes back
    from by the whole threshold, the blocks grew by 1.4 to 3.4 kWh for each kWh of heat pump
    gained, mostly by joining two runs across a pause and keeping the first one's level
    through the evening.
  - *How low, exactly* (add-on 0.52.0, the `var-` signatures named; confirmed / blocks'
    energy): 150 W, the rule, 48.1 / 61.8 kWh; 144 W, 48.2 / 61.9; from 142 down to 120 W,
    49.2 / 63.2 to 63.5 (one more run found, nothing more outside the heat pump's runs); 114 W,
    44.9 / 57.1; 75 W, 44.7 / 57.0 (38 blocks instead of 45: they join, and the joined one
    keeps the first one's level). So everything there is
    to gain, 1.1 kWh (2 % of the heat pump), lies in a window of 22 W, 3 kWh are lost just
    under it, and on the reference installation the blocks grow as soon as the level goes
    down (14.6 kWh at 150 W, 15.1 at 135 W, 16.5 at 120 W, 18.9 at 75 W).
  - *A low level learned from the appliance's own blocks.* It can be learned: a stretch of 10
    minutes or more flat within 25 W, under 1.2 x the threshold, is found in 28 of this heat
    pump's 66 blocks, around 285 W (the sub-meter reads 270 to 320 W under most of them); on the reference
    installation in 4 blocks of 26 (an evening's base at 196 and 268 W), which a count over
    several days tells from an appliance's stage. But it gives nothing to decide with: the
    missed stretches are not at that level above the block's level (110 to 150 W, not 285),
    so the learned level can only lower the level a block is kept at, and "half the lowest
    stage" is 142 W, inside the window above by 2 W: a level learned 3 % higher gains nothing
    and one 20 % lower loses 3 kWh. Nor does the low stage end in a way to look for: none of
    the missed ones ends with a drop of its size back to the level (the heat pump ramps up
    again over a quarter of an hour, or another load is on top by then).
  - *The appliance's own state* is what tells, and it exists (§ 4.3, a switched load declared
    `variable`, #16): with a state made from the outdoor unit's sub-meter (on above 150 W,
    stops under 5 minutes merged) and no `variable_blocks`, the load is measured at 67.4 kWh,
    54.5 of the 57.4 kWh confirmed minute by minute (95 %, the low stage included); the 12.9
    kWh above are the other appliances used during its runs, which are counted in it (the
    rule of a variable load).

  The low stage is not followed on the curve alone.
  (These figures are those of add-on 0.52.0. With the pairs no longer made across a minute
  where the load is off, #184, add-on 0.53.0, the same replay gives 45.4 / 55.3 kWh not named
  and 50.7 / 64.3 kWh named, 39 runs found of 41; the low stage was not measured again on it.)
- **A lower mean** to keep a block (¾ of the threshold): one more run found of 41, three
  more blocks on the reference installation.
- **A named appliance claiming before the pairing**: left out in add-on 0.38.0 (what a named
  block absorbs already counts the appliances that run with it, and claiming first would add
  to it), done in add-on 0.49.0 with a way to leave the other appliances' pairs alone (above).
  Still out: the **whole of a run paired as one use** (a night's run steady enough for the
  pairing: 30/11 01:09 → 02:35, 600 W, and two more, 4.3 kWh in all). Taking them back takes
  as well every long use of the named power that touches a block (a 700 W load of two hours
  that outlasts the low stage, 1.5 kWh on 27/11; a 1.5 kW load of 21 minutes at 22:17 each
  day, just before the night's run). Their signatures (`long-600w`…) can be named for the
  appliance by hand.
  A resistive load is flat and a heat pump modulates, but that does not tell them either:
  of the 12 uses of a quarter of an hour or more left paired in these six days, the heaters
  alone are flat (the 5-minute medians of the curve under them stay within 0 to 0.4 x their
  power; 0.7 to 7 x under the heat pump's), and the two that are a low stage with the
  evening's load on top are not (1.3 to 1.5 x): taken back, 1.8 kWh for 0.4 of heat pump.
- **Claiming first without a name** (every block of `variable_blocks` claims as a named one
  does, the appliances of their own counted against every `var-` signature). On the
  installation of #133 it gives what naming gives (43.7 / 53.5 kWh → 48.1 / 61.3; with
  `pulse_trains` 44.8 / 52.9 → 48.4 / 58.2: the hot-water run of 29/11 is one block of
  5.9 kWh). On the reference installation, where the blocks are cooking sessions, they take
  uses of real appliances: the benchmark with `--variable` finds four of a hidden pump's
  eight uses through the registry instead of six, with the adaptive threshold three of a
  hidden plug's five instead of five and thirteen of another pump's fifteen instead of
  fourteen, and the signatures go from 15 % to
  12 % of the house. The claim stays with the name, which is the user saying that the blocks
  are an appliance: named when the review proposes it (5 uses on 3 days), the same replay
  gives 48.1 / 61.3 kWh and the hot-water run is whole.

### 4.18 Pulse trains (`pulses.py`, #134)

An oven holding its temperature switches its full power on for 10 to 60 s, at irregular
intervals (30 s to a few minutes), for the length of the bake. The step engine sees each
pulse, but as a pair of its own: a pulse of one or two readings is read anywhere between
half and all of its power (the meter reports a mean), its on-step and off-step often differ,
and the pairing (§ 4.5, closest size, up to 6 h) then closes an on-step with the off-step of
another pulse, or of another appliance hours later. Measured on a contributor's bakes
(issue #134, oven on a plug that was never declared): a clean bake of 1.4 kWh gave 17 uses
in 13 signatures, none of the oven's power, a "candidate cycle" of 2 kWh, and phantom long
uses of 350 to 700 W made of two unrelated pulse steps. The bursts (§ 4.6) do not help: they
group uses already paired, of one size and regular.

The irregular train cannot be recognised from the steps, so with `pulse_trains` (off by
default) the analysis starts with a pass on **the curve** (`find_trains`), before the
steps:

1. **The floor** (`floor`): the morphological opening of the readings over `max_on_s`
   (300 s; a rolling minimum, then a rolling maximum of it). Everything shorter than the
   window is removed, longer loads keep their exact edges: a load that starts during a bake
   moves the floor, not the pulses.
2. **Excursions**: the runs of readings at least the step threshold above the floor. A
   **plateau** of an excursion is three consecutive readings within `flat_tol` (10 %): the
   only place where the meter shows the true power of a pulse.
3. **Trains, by power, from the top.** The highest plateau left gives a power (the median of
   the plateaus within `size_tol`, 20 %, of it). Its pulses are the free excursions whose
   plateaus are all at that power, and those with no plateau whose highest reading is
   between `min_share` (40 %: a pulse caught halfway) and 120 % of it; they are chained
   while the gap is at most `gap_s` (120 s). A chain is a train when it has `min_pulses` (6),
   a power of `min_w` (600 W) at least, a plateau of its own, and when the 90th percentile
   of its peaks reaches 80 % of the power (else the power was that of a neighbour). What is
   left is tried again at the next power down; last, the excursions with no plateau at all
   (pulses shorter than three readings), with the 90th percentile of their peaks as power.
   No power is a constant of the code: it is read in each train.
4. **The heating-up** (`_heating_up`): when the floor comes down by about the train's power
   within `gap_s` before its first pulse, after less than `max_heat_s` (30 min) at that
   level, that stretch is the first on-period of the train.
5. **One activation** (`Train.activation`): `cycling`, `pulses`, its on-periods as `blocks`,
   no steps; its energy is the area of its pulses above the floor, each reading capped at
   the power. It clusters with the cycling uses of its power (`cyc-…`), so the registry, the
   review and the panel need nothing new.
6. **What the step engine already understands stays its own** (`unresolved`): the engine
   runs first as without the option; a train is dropped when half of its pulses
   (`resolved_share`) are uses of its power there (a pair inside the excursion, or an
   on-period of a cycling use: a radiator's bursts, a hob session whose pulses pair), or
   when it lies in a recognised multi-phase cycle (§ 4.9).
7. **Second pass**: the accepted trains are subtracted from the readings (`cleaned`) and the
   step engine runs again on that curve. The pairs of the first pass that have no step
   within a train (± the detection window) are made first (`same_pairs`), so the day is the
   same away from the trains; without it, the steps a train no longer takes pair across the
   day and move uses hours away. Trains are looked for in the readings the engine reads
   (the solar doubt of § 4.2 held), and an excursion around a step the sub-meters or the
   known loads explain is not a pulse. When the hours after the day are read for the cycles
   (§ 4.9, point 7), that view is the same curve without the trains, with the same pairs
   kept.

Measured on the contributor's days (house meter, 300 W, the EV charger as only sub-meter):
the clean bake is 2 uses of one signature (1.21 kWh of the 1.40 kWh of its plug, of which
about 0.2 kWh is its fan and lamp, on all along), instead of 17 uses in 13 signatures;
0.56 of 0.60 kWh and 0.44 of 0.64 kWh on two shorter bakes; the candidate cycle of that
evening no longer holds the pulses (0.72 kWh instead of 2.07: what is left is a 2.2 kW load
before the bake and small uses around it). On the reference installation (15 days, adaptive threshold and cold appliances)
the reports are identical without the option; with it, 216 steps a day are left to pair
instead of 263, the pool pump is found 11 times of 15 instead of 10 and the precision of
the declared plugs does not fall, but the television left in the curve is found whole
2 times of 9 instead of 3: the option stays off by default.

Limits: nightly only; a pause longer than `gap_s` cuts a train (one bake, two uses of the
same signature); fewer than `min_pulses` pulses are left to the steps; a pulse read while
another short load is on is capped at the power, and a short load without a plateau that
falls between the pulses, under 120 % of the power, is counted as one; two appliances
pulsing at one power at once are one train; what the appliance draws continuously (fan,
lamp) is not seen; a second, lower element of the same oven is another power, left to the
steps or a train of its own; the cost is one more run of the step engine on the days that
have a train (a third to a half more time).

## 5. Using the Energy dashboard

`energy_config.derive()` turns `energy/get_prefs`, `get_states` and
`config/entity_registry/list` into the engine's `AnalysisConfig`. It is read live before each
analysis, so a change in the Energy dashboard applies to the next night.

**Energy → power sensor.** The dashboard lists energy sensors (kWh); the engine needs power
sensors (W). For each energy sensor, in order: a power sensor with the same `source_entity`
(estimation integrations such as powercalc); a power sensor of the same device with the most
shared name tokens (multi-channel meters have one power sensor per channel; power factor and
similar sensors are ignored); `sensor.<name>_power`.

**Sources.** Grid: the import sensors, several summed (one per phase), with the export sensor
when there is one grid meter; a grid source whose energy is 0 is ignored (and reported).
Solar: several inverters summed. Battery: the first battery source (with a "check the sign"
finding). Both the flat (`stat_energy_from`) and the older `flow_from`/`flow_to` formats are
read.

**Roles of the tracked devices** (`device_consumption`):

| Role | When | Use |
|---|---|---|
| `submeter` | Measured device with a power sensor | Subtracted before the analysis |
| `estimated` | Estimated device (has a `source_entity`) not driven by a switch, with a power sensor (lights…) | Subtracted like a sub-meter |
| `switched` | Estimated from a `switch` or `input_boolean` | A switched load: measured from the steps at its transitions |
| `estimated` (excluded) | Estimated from a switch listed in `excluded_switched_loads` | Subtracted like any estimate (§ 8.2) |
| `excluded` | Sub-meter or estimate whose power sensor is listed in `excluded_submeters` | Not subtracted: its power stays in the residual (§ 9) |
| `marked` | Its energy sensor is one the user marked as an estimate (`estimate_marks`, pushed with the appliances, #164, #175), not driven by a switch nor nested | Not subtracted: a template computing a fixed power is no measurement; its load stays in the residual, to be found (never kept to be subtracted on a past day either, #104) |
| `nested` | `included_in_stat` points to another tracked device | Not subtracted (never twice) |
| `teacher` | Its power sensor teaches an appliance (§ 8.6) | Not subtracted, read for the ground truth |
| `energy_only` | No power sensor found; or (#79) its power sensor stayed flat all day while its energy counter increased | Not used; finding `no_power_sensor`, or `flat_power_sensor` for that day |
| `unavailable` | Energy sensor unavailable | Not used; finding `unavailable`. On a past day it measured, a sub-meter again (below, #104) |
| `energy_mapper` | One of Energy Mapper's own statistics (`energy_mapper:…`, § 8.1), e.g. an estimate replaced by the appliance's statistic | Never subtracted, never `unavailable`. A switched load's statistic keeps its relay measured as a switched load, with its learned polarity; a labelled signature's needs nothing. An id the add-on cannot map: finding `unknown_statistic`, not used |

**Energy Mapper's own statistics** (`statistic_ids.py`): once an appliance is published, users
may replace its estimate in the Energy dashboard by its statistic; the relay then disappears
from the dashboard (no more `source_entity`). The add-on maps the statistic back with
`statistic_ids.json`: `statistic id → {kind, source_id, name, on_states}`, rebuilt before
each analysis from the registry with the integration's rule (every learned switched load,
every labelled signature) and never forgetting an entry, so a relay idle for months keeps its
learned polarity. A load id missing from it is matched against the current entities
(`statistic_id(load, entity_id)`; default polarity, which the engine's automatic polarity
corrects). Both sides build ids with the same function (`energy_mapper:<load|signature>_<slug>_energy`,
Home Assistant's `slugify`), checked by the integration tests. A device whose
`included_in_stat` is such a statistic is `nested`; a statistic nested in another device too.
The appliances declared by the integration (§ 8.2) are applied last and win: their statistic
keeps its id across renames, re-links and merges, so its entry names the appliance and its
current relay or signature, and is never `unknown_statistic`. A relay listed in
`excluded_switched_loads` is not measured, even from its statistic.
When the same relay is behind both an estimate and a statistic, it is measured once, with the
learned polarity.

**Findings** (shown as *Things to check*): `grid_ignored`, `no_power_sensor`, `unavailable`,
`battery_sign`, `invert_ignored` (§ 4.1), `no_grid`, `unknown_statistic`, `flat_power_sensor` (below), `slow_solar_meter` (below) and `tracking_gap`: after the analysis, `tracking_gaps()` compares,
for each switch-driven device, the energy declared by its sensor over the day with the energy
measured for its switched load; a ratio of 2 or more (with at least 0.5 kWh on one side) is
reported, typically an estimate configured at a few watts for a 2 kW water heater.

**A past day of a device unavailable now** (#104, `DerivedConfig.dormant`, `covered_s`,
`with_history`). `derive()` reads the current state of Home Assistant, which is right for the
live view, but the same configuration analyses past days again (`POST /api/analyze?day=`, the
backfill, a change of settings): a plug that dropped off this morning would be left out of the
days it measured perfectly, those days would change although nothing happened on them, and its
appliance would be found again by the engine (a signature, a cold appliance) while it is
measured. So an unavailable device that would otherwise be a sub-meter (not nested, not driven
by a switch, not a teacher nor excluded, no exact `submeters` list) is kept as **dormant**:
its power sensor comes from the registry and the attributes Home Assistant keeps for an
unavailable entity, and is read with the day's history. `with_history()` makes each dormant
sub-meter a sub-meter of the day when it has a numeric reading in it (`covered_s` > 0: each
reading holds until the next state), on a copy (the pass shares the original).
*Partial days* (a plug added, or dropped, in the middle of the day) use it **over the hours it
has**, not "all or nothing": the engine already counts a sub-meter as 0 W where it has no
reading (after the 300 s hold of `held_value`), exactly as it does for a sub-meter available
now with a gap, so a partial day is analysed like any day with a gap. Leaving the whole day out
would put the appliance in the residual for all of it, the very signature to avoid; using the
hours it has leaves it there only for the hours nobody measured. The drop itself is the
sub-meter's own report (its value falls while the house does not move): the echo pass (§ 4.12)
marks it, so it makes no use. The `unavailable` finding stays, with `history` (used that day or
not) and `coverage` (the share of the day), and `config.tracked` gives the device's role that
day (`submeter`/`estimated` or `unavailable`). The current day is never analysed, and the live
view uses `derive()` alone: today's rule is unchanged there.

**Flat power sensors** (#79, `constant_power`, `flat_power_sensors`, `without_flat`). Some
connected appliances expose a power sensor that stays at 0 W while they run, next to an energy
counter that does count. `derive()` pairs them like any device, so the device would be a
sub-meter that subtracts nothing, a truth for the self-test that never runs, and a plug that
could be picked to teach. The derivation only sees the current states, so the check runs on
each day's histories (`Analyzer._without_flat`): the measured devices (`submeter`,
`estimated`, `teacher`) whose power did not move all day (within 1 W, the value at midnight
included) are the candidates; only their energy counters are then read (one request, rarely).
A counter that counted at least `max(0.05 kWh, 2 × constant power × day)` (a constant standby
that explains the counter is not flat) makes the device `energy_only` for that day, in a copy
of the configuration (`config.submeters` without it, so the self-test skips it), with the
finding `flat_power_sensor`. The panel marks such a sensor in the plug picker (it cannot
teach) and in the connected-appliance form, and the finding points to learning the appliance
from its state.

**Slow solar meter** (#86, `slow_solar_meter`, `report.solar_interval`). The solar doubt
(§ 4.2) waits 60 s for a late solar reading. `quality.solar_interval_s` says how long the
meter takes to tell that the production moved: the time since its previous reading, for the
readings of the day that moved by half the step threshold or more while producing, their
lower quartile (Home Assistant records a value when it changes, so the plain interval
between readings measures the sky as much as the meter: 40 s for a 10 s meter with a 10 W
resolution under a clear sky; the lower quartile leaves out the changes that follow a
stable production). None under 20 such readings (a clear or a dull day). Above 60 s, a
passing cloud cannot be told from an appliance in the daytime: finding `slow_solar_meter`
on the PV power sensor, each day it is measured.

Each finding has a stable `kind`, the `entity_id` it is about, an English `detail` and, since
add-on 0.11.0 (#34), the `params` the panel builds its own sentence from (EN/FR,
`frontend/src/findings.ts`, unit tested):

| Kind | Entity | `params` |
|---|---|---|
| `grid_ignored` | Grid energy meter | `{}` |
| `no_power_sensor` | Energy sensor | `{source: grid\|solar}`, or `{source: device, name}` |
| `battery_sign` | Battery power sensor | `{}` |
| `unavailable` | Energy sensor | `{name}`; on a past day (#104) also `{history, coverage}` |
| `unknown_statistic` | Statistic id | `{name}` |
| `no_grid` | – | `{}` |
| `tracking_gap` | Energy sensor | `{name, declared_kwh, measured_kwh}` |
| `flat_power_sensor` | Energy sensor | `{name, power_entity, power_w, energy_kwh}` (#79) |
| `slow_solar_meter` | PV power sensor | `{interval_s, limit_s}` (#86, add-on 0.16.0+) |
| `invert_ignored` | Declared grid or battery power sensor | `{option: grid_invert\|battery_invert}` (add-on 0.18.3+) |

The panel names the device with `params.name` (the Energy dashboard's name), else the entity's
friendly name in Home Assistant, else the entity id, formats energies with the profile's
number format, and adds the entity id in parentheses. A kind it does not know (a newer add-on)
or a finding without the parameters it needs (an older add-on) shows `detail`.

**Manual settings always win**: grid sensor (then no extra grid meters are summed), export,
PV, battery, signs, sub-meters (replace the derived list), switched loads (added, or
replacing the one with the same entity), thresholds. Then the **user's appliances** (§ 8.2)
apply: their switched-load sources are switched loads named after the appliance, their
sub-meter sources are added to the sub-meters. Without an Energy dashboard and without a
grid setting, the analysis fails with `no_grid`.

## 6. Storage and retention

Everything is under the add-on's `/data` (included in Home Assistant backups):

| Path | Content | Retention | Order of size |
|---|---|---|---|
| `reports/YYYY-MM-DD.json.gz` | Full daily report, with the per-minute curve and the power of each sub-meter | `report_retention_days` (90) | ~2 MB in all (see below) |
| `summaries/YYYY-MM-DD.json.gz` | The report without its curve, nor the power of each sub-meter (their energy is kept) | Until its activations' weight is below 1 % (~200 days with a 30-day half-life); never while the full report is kept | ~1–2 MB in all |
| `registry.json` | Signature registry, with the review decisions (§ 8.3) | While a signature's weight is above 1 %; forever once labelled; the 100 most recently ignored after they fade out | tens of KB |
| `settings.json` | Settings pushed by the integration | Until replaced (`PUT {}` deletes it) | < 64 KB |
| `statistic_ids.json` | Energy Mapper statistic id → appliance (§ 5) | Forever (one line per appliance ever published) | KB |
| `appliances.json` | The user's appliances pushed by the integration (§ 8.2) | Until replaced | KB |
| `changes/YYYY-MM-DD.json.gz` | State changes of the candidate entities and attributes on one day, with their state at midnight (version 2, § 8.4) | 31 days, and never without the day's summary | ~10–100 KB per day |
| `suggestions.json` | Entity suggestions of the signatures to review (§ 8.4), and the candidate list | Replaced each night | a few KB to tens of KB |
| `self_test.json` | Nightly self-test: one entry per device tested per night, with its runs and evaluation (§ 8.7) | 60 days | a few KB |
| `state.json` | `last_run`, `last_maintenance` | – | bytes |
| `options.json` | Add-on options (written by the Supervisor) | – | bytes |

Writes are atomic (temporary file + rename). Pruning runs after each analysis pass, then the
registry is updated; if it is missing or unreadable it is rebuilt from the summaries (a full
rebuild of 200 days × 80 activations takes about 0.2 s). Plain JSON reports of 0.1 are
compressed on start. When a full report has been pruned, `GET /api/report/DAY` serves the
summary with `curve: []` and `curve_pruned: true`.

**Size of the per-device detail** (#64). The changes of power of each sub-meter are bounded
to 288 per device and day (§ 4.7). On a synthetic installation with 30 measured devices
(always-on noisy ones, fridge-like cycles, a few uses a day, standbys, estimated lights;
`tests/test_submeter_detail.py`), the day's report goes from 17.7 to 24.7 KB (gzip): about
7 KB a day, 0.6 MB over the 90 days kept. The bound, every device at its 288 changes with
powers that do not compress, is 37 KB a day (3.3 MB over 90 days). A summary keeps about
90 bytes per device (0.4 KB a day for 30, gzip).

### Report fields

| Field | Content |
|---|---|
| `version` | Report format (1) |
| `day`, `start`, `end`, `time_zone` | The analysed local day (unix times) |
| `generated_at`, `addon_version` | When and by which add-on version |
| `energy_kwh` | `house`, `grid_import`, `grid_export`, `pv`, `submetered`, `estimated` (the part of `submetered` from estimated devices, add-on 0.8.1+), `base`, `other`, `known` (`{name: kWh}`), `signatures` (`{daily id: kWh}`), and `base_w` (base load power, W) |
| `max_house_w`, `peak_threshold_w` | Highest house power of the day and the notable threshold |
| `curve` | Per-minute rows `{t, house, grid, pv, submetered, estimated, base, known: {name: W}, signatures: {daily id: W}, other}` |
| `curve_step_s` | Width of a bucket of the curve, s (add-on 0.28.0+; 60) |
| `submeters` | The measured and estimated devices one by one (add-on 0.28.0+, § 4.7): `[{entity_id, name, estimated, energy_kwh, power: [[bucket, W]], running_w, on_s}]`, in the order of the configuration, without those that drew nothing; `power` are the changes of the per-minute power, the bucket counted from `start` in `curve_step_s`; a summary has no `power` but keeps `running_w` (power while it runs, null when it drew nothing) and `on_s` (time above standby), the compact profile of add-on 0.44.0+ (§ 4.7, #162). `energy_kwh.submetered` and `.estimated` stay their sums |
| `peaks` | `{start, end, max_ts, house_w, grid_w, pv_w, parts: [{kind: submetered\|estimated\|known\|signature, name, power_w, scaled_from_w?, since?, registry_id?, devices?}], unexplained_w, notable}`; a `submetered` or `estimated` part has `devices` (add-on 0.28.0+): `[{entity_id, name, power_w}]`, its devices drawing 5 % of it or more, the 5 largest; the parts are capped like the curve (#107: sub-meters as measured, then known loads, then signatures, scaled to what is left; `scaled_from_w` the power before; a part with nothing left is not listed), so `unexplained_w` ≥ 0 |
| `known_loads` | Switched loads: `{name, entity_id, power_w, transitions, matched, on_states, inverted, on_s}`; an operation-state load (add-on 0.14.0+) adds `mode: "run"` and `runs`, a variable load (add-on 0.26.0+, § 4.3) `mode: "variable"` and `runs`; both add `intervals` (add-on 0.60.0+, #210: `[[start, end]]` of the runs, what tells later whether a signature of its power is its own) |
| `activations` | `{start, end, power_w, cycling, duty, on_s, period_s, signature, registry_id}`; a burst series (add-on 0.16.0+, § 4.5) is `cycling` and adds `blocks` (`[[start, end]]`: when it was on, bursts less than 2 minutes apart as one); a recognised multi-phase cycle (add-on 0.10.0+) adds `multiphase: true` and `phases`, its `power_w` is its mean power and its `signature` the registry id of its template; a block of variable power (add-on 0.25.0+, § 4.17) adds `variable: true`, `level_w` and `max_w`, its `power_w` is its high level and `duty` its mean over it, and (add-on 0.46.0+) `carried: true` when it began the day before, which reports it: here it is the energy of its hours after midnight, not a use; a long small use of a known signature (add-on 0.19.0+, § 4.14) adds `small: true`, `how`, `on`, `off` A long small use found by the template of a taught appliance (add-on 0.22.0+, § 4.16) also has `taught`, the registry id of that signature; (add-on 0.67.0+, § 4.14) `carried: true` when it began the day before, which reports it: here it is the energy of its hours after midnight, not a use. |
| `small_uses` | Only with the noise-adaptive threshold (add-on 0.17.0+, § 4.2): the uses under the fixed thresholds, `{start, end, power_w, on_w, off_w}` (`on_w` / `off_w`: the size of its two steps). Kept apart: never in `activations`, `signatures`, the curve's breakdown nor the registry. A long one (add-on 0.19.0+, § 4.14) adds `long: true`, `how: detected\|completed`, `on` and `off` (`detected\|level`); the registry reads those, and once they are a signature of kind `small` its uses are activations instead; (add-on 0.67.0+) a long one that began the day before, which lists it, has `carried: true` and the registry does not read it again |
| `cold` | Only with the cold appliances (add-on 0.18.0+, § 4.13): per appliance `{id, on_w, off_w, power_w, on_s, on_modes_s, run_s, pause_s, period_s, duty, learned_cycles, cycles: [{start, end, how: detected\|completed\|placed\|filled}], counts, estimated: [{start, end, power_w}], energy_kwh, estimated_kwh, model?, registry_id}`; `estimated_kwh` is the part of `energy_kwh` estimated from the duty where the appliance was not followed |
| `reactive_var` | Only with the reactive power (add-on 0.20.0+, § 4.15), on a small use, an activation made of two steps, a cold appliance, where it was measured: the reactive power of the load, var. `quality.reactive`: `{source: power_factor\|reactive_power, usable, reason?, resolution, sign_readings?, sign_against?, steps, low_steps}` |
| `cycles` | Candidate multi-phase cycles (add-on 0.10.0+): `{start, end, power_w (heating), energy_kwh, phases: [{kind: heat\|motor, offset_s, duration_s, power_w}], members, template, distance}`; a cycle a validated template found from its heatings alone (add-on 0.27.0+, § 4.9) adds `skeleton: true` |
| `signatures` | Daily signatures: `{id, kind, band, power_w, count, duration_s, energy_kwh, hours, on_s, period_s, duty, examples, registry_id}`, and `phases` for kind `multiphase`; a cold appliance (add-on 0.18.0+) is one of kind `cold` with `estimated_kwh`; the long small uses of a known signature (add-on 0.19.0+) make one of kind `small`; the blocks of variable power (add-on 0.25.0+) make some of kind and band `variable`, with `duty` |
| `quality` | `{samples, steps, submeters, pv_unknown_s, max_gap_s, compute_s}`; `steps` leaves out those the sub-meters' reports made, and `submeters` (add-on 0.16.0+, § 4.12) lists, per sub-meter that measures and has something to say, `{entity_id, name, explained_steps, changes, located, lag_s, lag_min_s, lag_max_s}`; with a PV meter (add-on 0.16.0+, § 4.2) `solar_held` (samples set aside by the solar doubt) and `solar_interval_s` (how long the solar meter takes to tell a change, `null` when not measured); `meters` (add-on 0.17.0+, § 4.2 and 8.11): `{grid: {median_s, p90_s}, solar: {median_s, p90_s} \| null, window_s, noise_w: {no_solar, solar}, visible_w}`, the meters' reporting intervals, the detector's window, the noise of the residual load apart from and during the solar hours, and the smallest step the curve can show; with the noise-adaptive threshold, `low_steps` (the steps kept under the fixed thresholds) |
| `ground_truth` | Only while an appliance learns from a sensor (add-on 0.11.0+, § 8.6): `[{key, entity_id, runs: [{start, end, energy_kwh, power_w, max_w, kind, duty, on_s?, period_s?, phases?}], covered: [[start, end]], covered_s, energy_kwh}]`; from a connected appliance (0.14.0+) also `mode: "state"`, `program_recorded?`, `until?` (0.39.0+: runs measured whole up to there, § 8.6) and per run `cut?`, `source: "state"`, `baseline_w`, `program?`, `counter_kwh?`, `named_phases?` For a small appliance (add-on 0.22.0+, § 4.16), each run also has `house` (`{start, end, plug_w, on_w?, off_w?, on_var?, off_var?, rise_w?, fall_w?}`: what the house curve showed of it), and the entry has `detections` (`[{start, end, power_w, on_w, off_w, how, on, off, reactive_var?}]`) once a template learned from the days before was rehearsed on that day. |
| `config` | Sensors used: `grid_entity`, `extra_grid_entities`, `grid_export_entity`, `pv_entity`, `extra_pv_entities`, `battery_entity`, `tracked` (`{name, energy_entity, power_entity, role, source_entity}`), `findings`, `submeters` (add-on 0.40.0+, § 8.12: `[{entity_id, name, estimated, coverage}]`, the sub-meters subtracted that day and the share of the day each one had a reading) |
| `findings` | `{kind, entity_id, detail, params}` (derive findings and tracking gaps); `params` (add-on 0.11.0+) per kind in § 5 *Findings*, `detail` the English fallback |

## 7. Add-on HTTP API

Port 8099 on the internal Supervisor network (not exposed on the host). No authentication:
only Home Assistant and other add-ons can reach it. Standard library `ThreadingHTTPServer`,
JSON in and out; request bodies are limited to 64 KB (413 above).

| Request | Answer |
|---|---|
| `GET /api/health` | `200 {"status": "ok", "version": "0.12.0", "last_run": <unix time \| null>, "days": <full reports>, "signatures": <registry size>, "storage_bytes": <int>}` |
| `GET /api/days` | `200 {"days": [...], "summary_days": [...], "generated": {day: <unix time>}}`: days with a full report, and older days with only a summary, ascending; `generated`: when each full report was made (`generated_at`) |
| `GET /api/report/YYYY-MM-DD` | `200` the report with registry ids; `400 {"error": "invalid_day"}`; `404 {"error": "not_found"}` |
| `GET /api/hourly/YYYY-MM-DD` | `200` the hourly breakdown of the day (`nilm_core/hourly.py`, § 8.1); `400 invalid_day`; `404 not_found` when the day has no per-minute curve |
| `GET /api/signatures` | `200` the registry: `{version, updated_at, half_life_days, power_tol, days, first_day, last_day, signatures: [...], switched_loads: [...], peak: {window_days, relative, reference_w, threshold_w, days} \| null}` |
| `POST /api/analyze?day=YYYY-MM-DD` | `200 {"day", "ok": true}`, else `{"day", "ok": false, "error", "message"}` with `invalid_day` 400 (not a date, or not over), `no_grid` / `no_data` / `partial_day` 422, `ha_error` 502, `internal` 500 |
| `GET /api/settings` | `200 {"settings", "options", "defaults", "automatic"}` (§ 9) |
| `PUT /api/settings` | Replaces the settings: `200 {"settings": <as stored>}`; `400 {"error": "invalid_settings" \| "invalid_json", "message"}` |
| `GET /api/appliances` | `200 {"appliances": [...], "estimate_marks": [...]}`: the user's appliances (§ 8.2) and estimate marks (§ 8.5, #175) |
| `PUT /api/appliances` | Replaces them: `{"appliances", "estimate_marks"?}` (absent: none) → `200 {"appliances": <as stored>, "estimate_marks": [...]}`; `400 {"error": "invalid_appliances" \| "invalid_json", "message"}` |
| `GET /api/review` | `200 {"criteria": {min_uses, min_days, wait_days, wait_factor}, "now", "counts": {proposed, waiting, ignored, validated, measured (0.40.0+, § 8.12)}, "signatures": [...], "suggest": {computed_at, days, candidates, attribute_candidates, min_score, unrecorded_domains, unrecorded_entities}}`: the registry signatures `proposed` (most weighted energy first), `waiting` and `ignored`, each with its `review_state` (§ 8.3), when some entity matches, its `suggestions` (§ 8.4), and for a `var-` signature that is probably another level of a variable appliance already named (0.52.0+, § 4.17) `part_of: {key, name, via: "variable", range_w}`, or a long steady one that is probably a whole run of it (0.54.0+) `part_of: {key, name, via: "run", range_w}`; on the candidate of a held expected signature (0.61.0+, #212, § 8.6) `held_by: {key, name, reason: unproven\|shared, uses, correct, false, found}` |
| `POST /api/review` | `{"id", "action": "validate" \| "wait" \| "ignore" \| "restore" \| "reopen" (0.29.0+, back to review, § 8.3), "appliance"?}`: `200 {"signature"}` with its `review_state`; `404 not_found`; `400 invalid_review` (`validate` needs `appliance`) |
| `POST /api/signatures` | `{"kind", "band", "power_w", "label"}`: the signature of an appliance not seen yet: `200 {"signature", "created"}` (an existing unnamed signature at that power is returned, `created: false`); `409 {"error": "conflict", "message", "id"}` when that signature belongs to another appliance; `400 invalid_signature` |
| `GET /api/teaching` | `200 {"teachers": [...]}`: per appliance with a teacher, `{key, name, entity_id, since, days, first_day, last_day, uses, energy_kwh, learned, signature: {id, kind, band, power_w, label, in_registry, linked}, conflict: {id, appliance} \| null, evaluation, per_day}` (§ 8.6) A small appliance (add-on 0.22.0+, § 8.6) adds `small`: `{state: learning / ready / unreliable / unseen, template, observed, seen, evaluated_days, evaluation, bar: {min_uses, recall, precision}}`, and its `evaluation` (also `covered`, `inside_kwh`, `outside_kwh`, `inside_ratio`, `outside_ratio`) is that of the rehearsals. |
| `POST /api/teaching` | `{"appliance": <key>}`: `200 {"signature", "created", "learned", "programs"}` (`programs`, 0.14.0+: the other programmes' signatures of a connected appliance, `[{signature, created}]`); `404 not_found` (no appliance with a teacher), `422 not_learned` / `not_recognisable`, `409 conflict` (`id`), `400 invalid_teaching` `422 not_validated` (0.22.0+): a small appliance whose rehearsals do not pass the bar. |
| `GET /api/self_test` | `200 {"enabled", "devices_per_night", "window_days", "min_uses", "last_day", "devices": [...]}`: per tested device `{entity_id, name, appliance, state, tests, nights, first_day, last_day, uses, found, detections, correct, recall, precision, truth_kwh, detected_kwh, energy_ratio, rate, trend, learned, signature, history}` (§ 8.7) |
| `GET /api/live?since=<seq>&wait=<s>` | The live view's long-poll (§ 8.8): `200 {"seq", "session", "available": true, "reset", "history_s", "threshold_w", "night_threshold_w", "time_zone", "curve", "events", "now"}`, or `200 {"seq", "available": false, "reason", "error"?, "retry_at"?}`; `400 invalid_query` |
| `GET /api/live/stats` | `200` the live view's state, counters and timings (§ 8.8); does not start it |
| `POST /api/live/guided` | The guided mode tells what the user did (§ 8.8, add-on 0.31.0+): body `{"action": "arm" \| "on" \| "reject" \| "off" \| "stop" \| "end", "session", "event_id"?, "name"?, "t_off"?, "outcome"?}`; `200 {"session", "guided": <the use> \| null}`; `400 invalid_guided` / `invalid_json`, `404 not_found` (not a switch-on the session holds), `409 session_ended`, `422 invalid_stop`. Does not start the view |
| `GET /api/live/event?id=<id>&session=<session>` | `200 {"session", "event"}`: one event of the running live session, to label it (§ 8.9); `404 not_found` (cancelled, or pruned 15 min after it ended), `409 session_ended` (another session, or none running), `400 invalid_query`. Does not start the view |
| `GET /api/examples` | `200 {"last_day", "appliances": [...]}`: per appliance with labelled examples, what the analysed days found of them: `{key, name, measured, total, found, other, pending, signature, link, replace, conflict, disagreement, examples}` (§ 8.9) |

Other paths answer `404 {"error": "not_found"}`, other methods on known paths
`405 {"error": "method_not_allowed"}`. The registry signature fields are documented in the
[add-on documentation](../energy_mapper/DOCS.md#signature-registry).

**Discovery**: under the Supervisor the add-on posts
`{"service": "energy_mapper", "config": {"host": <container hostname>, "port": 8099}}` to
`http://supervisor/discovery` (retried after 10 s, 30 s, 1 min, 5 min); the integration's
`async_step_hassio` receives it.

## 8. Integration: websocket API, appliances and statistics

Registered once in `async_setup`. Every command needs an authenticated user; `analyze` needs an
administrator. Except `status`, `day_stats`, `appliances`, `tracking`, `take_over`, `undo_take_over`, `teaching`, `teach`,
`stop_teaching`, `connected_devices`, `self_test`, `back_to_review`, `live/subscribe` and `live/label`, each command relays one add-on request and returns its JSON unchanged (`live/guided` is such a relay).

| Command | Parameters | Result |
|---|---|---|
| `energy_mapper/status` | – | `{"configured": bool, "state": <config entry state> \| null, "url": str \| null, "available": bool, "health": <GET /api/health> \| null, "error": str \| null, "settings": <entry settings> \| null}`. Never an error; `health` is fetched live when the entry is loaded. |
| `energy_mapper/days` | – | `GET /api/days` |
| `energy_mapper/report` | `day`: `YYYY-MM-DD` | `GET /api/report/<day>` |
| `energy_mapper/analyze` | `day` | `POST /api/analyze?day=<day>` (timeout 600 s; admin only) |
| `energy_mapper/day_stats` | `days`: list of at most 62 days | `{"days": {"YYYY-MM-DD": {"house_kwh", "max_house_w", "notable_peaks", "last_notable"}}}`; days without a report are left out. The integration reads the reports (4 at a time) and caches the totals (up to 400 days; an analysis invalidates its day). |
| `energy_mapper/signatures` | – | `GET /api/signatures` |
| `energy_mapper/appliances` | – | `{"entry_id", "appliances": [{"key", "name", "subentry_id", "statistic_id", "power_w", "sources", "teacher", "examples", "examples_status", "measured_by"}]}`: the appliance subentries, sorted by name, for every user (the panel's *Appliances* tab, #54). Answered by the integration alone; `statistic_id` is null for an appliance without a statistic of its own (power sensor only). `examples`: its labelled examples; `examples_status`: the last `GET /api/examples` item of the appliance, or null (§ 8.9, integration 0.10.0+). Integration 0.7.0+. |
| `energy_mapper/settings` | – | `GET /api/settings` (settings are changed in the options flow) |
| `energy_mapper/review` | – | `GET /api/review`, `"repair"` (the notice is on) and `"appliances"` (`[{key, name}]` of the subentries, sorted by name: what a signature can be merged into); admin only |
| `energy_mapper/validate` | `signature_id`, `name`, `entity_id`?, `on_states`? (at most 20) | Creates the appliance (§ 8.3, § 8.4): `{"appliance": {"key", "name", "sources"}}`; admin only |
| `energy_mapper/merge_signature` | `signature_id`, `appliance` (its key) | Adds the signature as a source of that appliance (§ 8.4): `{"appliance": {"key", "name", "sources"}}`; admin only |
| `energy_mapper/wait`, `energy_mapper/ignore`, `energy_mapper/restore` | `signature_id` | `POST /api/review`: `{"signature"}`; admin only |
| `energy_mapper/merge_measured` | `appliance` (its key) | An appliance a real sensor measures while a signature tracks it (§ 8.12, `measured_by` in `energy_mapper/appliances`): one appliance of the two. `{"key", "name", "entity_id", "merged_into"}`; `not_found` when it is not such a duplicate, `partly_measured` when only one of its signatures is (`measured_by.partial`, integration 0.40.0+, #195: send that one back to review instead); admin only. Integration 0.32.0+ |
| `energy_mapper/delete_duplicate` | `appliance` (its key) | The same appliance: its signature is ignored and leaves it, the appliance is removed when it has nothing else. `{"key", "name", "signature_id", "removed"}`; admin only. Integration 0.32.0+ |
| `energy_mapper/back_to_review` | `appliance` (its key), `signature_id`? (needed when it has several signatures) | Un-names that signature and proposes it again (§ 8.3, *Back to review*): `{"signature_id", "key", "name", "removed"}`; `not_found` (no such appliance or signature source); admin only |
| `energy_mapper/tracking` | – | `{"devices": [{"stat_consumption", "name", "included_in_stat"}], "appliances": [{"key", "statistic_id", "in_dashboard", "taken_over": {"stat_consumption", "name"} \| null, "suggested": [{"stat_consumption", "reason"}], "addable", "added"}]}` (§ 8.5; `addable`/`added` integration 0.21.0+); answered by the integration alone; admin only. Integration 0.8.0+ |
| `energy_mapper/take_over` | `appliance` (key), `stat_consumption` | Replaces that individual device of the Energy dashboard by the appliance's statistic (§ 8.5): `{"key", "statistic_id", "replaced"}`; admin only |
| `energy_mapper/undo_take_over` | `appliance` (key) | Puts the replaced device back: `{"key", "restored"}`; admin only |
| `energy_mapper/add_to_dashboard` | `appliance` (key), `included_in_stat`? | Appends the appliance's statistic as a new individual device (§ 8.5, #108): `{"key", "statistic_id", "included_in_stat"}`; errors `already_tracked`, `no_statistic`, `not_found`; admin only. Integration 0.21.0+ |
| `energy_mapper/remove_from_dashboard` | `appliance` (key) | Removes the entry the panel added: `{"key", "removed"}`; `not_found` for an entry it did not add; admin only |
| `energy_mapper/teaching` | – | `GET /api/teaching` and `"supported"` (false for an add-on before 0.11.0: `{"supported": false, "teachers": []}`), for every user (§ 8.6). Integration 0.9.0+ |
| `energy_mapper/teach` | `appliance` (key) or `name` (a new appliance, #79), `entity_id`, `mode` (`power` default: a power sensor; `state`: a connected appliance's operation state, #79), and for `state`: `on_states`, `phase_entity`?, `energy_entity`?, `program_entity`?, `track` (a new appliance also tracked by its state) | Starts learning: `{"key", "name", "sources", "teacher"}`; admin only |
| `energy_mapper/stop_teaching` | `appliance` (key), `use` (bool, default false) | Ends the learning; with `use`, links the learned signature: `{"key", "sources", "signature", "created", "programs"}`; admin only |
| `energy_mapper/connected_devices` | – | The devices that can teach from their state (#79): `{"supported", "devices": [{"device_id", "name", "appliance", "entities": [{"entity_id", "name", "role", "options", "unit", "recorded", "appliance"}], "proposal": {"entity_id", "on_states", "phase_entity", "energy_entity", "program_entity", "power_entity"}}]}`; answered by the integration alone; admin only. Integration 0.12.0+ |
| `energy_mapper/self_test` | – | `GET /api/self_test` and `"supported"` (false for an add-on before 0.11.0: `{"supported": false, "enabled": false, "devices": []}`), for every user (§ 8.7). Integration 0.9.0+ |
| `energy_mapper/live/subscribe` | – | A **subscription** (§ 8.8), for every user, read-only: the result, then `snapshot`, `update` and `status` event messages until `unsubscribe_events`. Integration 0.10.0+ |
| `energy_mapper/live/guided` | `action` (`arm`, `on`, `reject`, `off`, `stop`, `end`), `session`, `event_id`?, `name`?, `t_off`?, `outcome`? | Relays `POST /api/live/guided` (§ 8.8): `{"session", "guided"}`; admin only. `addon_too_old` before add-on 0.31.0 (from the health's version, or the add-on's bare 404), else the add-on's codes (`not_found`, `session_ended`, `invalid_stop`). Integration 0.26.0+ |
| `energy_mapper/live/label` | `target`, the use (`event_id` + `session`, and/or `t_on`, `t_off`, `power_w`), `source`, and per target `signature_id`, `appliance`, `name`, `track`, `entity_id`, `on_states` | Labels a live event (§ 8.9): `{"effect", "appliance", "signature", "example", "open", "confirmed", "other_appliance"}`; admin only. Integration 0.10.0+ |

The review commands take `signature_id` (`id` is the websocket message's own id).
Errors (`{"code", "message"}`): `invalid_format` (bad parameters), `unauthorized`,
`not_loaded` (no entry, or not set up), `addon_unavailable` (unreachable or timeout, 30 s by
default), or the add-on's own code and message (`invalid_day`, `not_found`, `no_grid`,
`no_data`, `partial_day`, `ha_error`, `internal`), else `http_<status>` / `invalid_response`;
`validate` and `merge_signature` also answer `already_linked` (the signature or the entity is
already a source of an appliance) and `not_found` (no such signature or appliance);
`teach` answers `invalid_format` (not a power sensor), `not_found`, `already_linked` (the sensor is a
source or the teacher of another appliance) and `not_supported` (add-on before 0.11.0);
`stop_teaching` answers `not_found` (not learning) or the add-on's `not_learned`,
`not_recognisable` and `conflict`;
`take_over` and `undo_take_over` answer `not_found` (no such appliance, device or record),
`already_tracked` (the appliance's statistic is already in the Energy dashboard),
`no_statistic` (an appliance without a statistic of its own, or not imported yet) and
`invalid_format` (the device is an Energy Mapper statistic).

Other parts of the integration:

- **Config flow**: `async_step_hassio` (discovery, then a confirmation) or `async_step_user`
  (manual URL), both validated by
  `GET /api/health`. Single instance (unique id `energy_mapper`). On rediscovery an entry
  created by discovery follows the new URL; a manual URL is kept. The manual step proposes the
  address of the installed add-on when the Supervisor is there (`addons.list()`, slug
  `energy_mapper` or `<repository>_energy_mapper`, host name the slug with dashes, port 8099),
  else an empty field whose hint gives the standalone form `http://<host>:8099` (#32).
- **Coordinator**: polls `/api/health` every 5 minutes; setup raises `ConfigEntryNotReady`
  while the add-on does not answer. `energy_mapper/status` updates the health the entities
  show without rescheduling the poll (`async_set_updated_data` would: the panel asks for the
  status when it opens, which postponed the next synchronisation each time, #167).
- **Panel**: `panel_custom` registration (`/energy-mapper`, element `energy-mapper-panel`,
  icon `mdi:home-lightning-bolt-outline`, not admin-only), bundle served from
  `/energy_mapper_frontend/` with a content hash in the URL.
- **Diagnostics**: entry data and options, last health, availability, sync state, appliances
  and imported days, signatures to review.

### 8.1 Appliances, sensors and hourly statistics

The analysis is nightly, so a day's values are only known the next morning. A
`total_increasing` sensor updated once a day would put the whole day into the hour of the
analysis in the Energy dashboard. The hourly energy of each appliance is therefore imported
into the recorder's **long-term statistics** as **external statistics**, with the timestamp of
each hour, the way utility integrations publish delayed meter data; the sensors only show the
last analysed day.

**Appliances** are the config subentries of the entry (§ 8.2). Each has one or more
sources; its hourly energy is the sum of its switched-load and signature sources (a sub-meter
source is measured by its own sensor and gets nothing here). Identity, given at creation from
the first source and never changed afterwards (renames, link changes and merges keep it):

| Created from | Key: device identifier, subentry unique id, unique id base | Statistic id |
|---|---|---|
| Switched load | `load:<entity_id>` | `energy_mapper:load_<slug of entity_id>_energy` |
| Signature | `signature:<registry id>` | `energy_mapper:signature_<slug of registry id>_energy` |

A key already taken (an appliance re-linked away from that source) gets a suffix (`-2`). The
statistic id is stored in the subentry: after a link change it no longer follows the rule.

**Where the hourly series are computed: in the add-on** (`GET /api/hourly/DAY`,
`nilm_core/hourly.py`), because it owns the report format and the registry matcher, and the
answer is a few KB instead of the 200 KB per-minute curve (a 90-day backfill would otherwise
move about 20 MB to Home Assistant). For each curve row (one minute), switched-load watts are
keyed by entity id (the curve keys them by name, mapped with `known_loads`), and the watts of
each *daily* signature are shared among its activations running in that minute in proportion
of their energy, each share going to the **registry id** of its activation
(`registry.Matcher`, the rule of `annotate_report`); unmatched activations go to `?`. Rows are
summed per **UTC hour** (`floor(t / 3600)`), so a DST day has 23 or 25 hours and needs no
special case; in a time zone with a half-hour offset the first and last hours are shared with
the neighbouring days, and the integration adds both days' parts. The registry ids are those
of the registry at the time of the import: past days are not re-attributed when the registry
moves on.

**Synchronisation** (`coordinator.py`), in a background task after each successful health
poll (every 5 minutes), after `energy_mapper/analyze`, and once more when Home Assistant has
started if the entry was set up during the boot (`async_at_started`, integration 0.33.0+, #167:
the entities of other integrations, such as the operation states appliances learn from, may
not exist at the first one):

1. `GET /api/days` and `GET /api/signatures`. A day is *changed* when it was never imported or
   its `generated` time differs from the one imported (new day, or `POST /api/analyze`).
2. `GET /api/hourly/DAY` for the changed days (4 at a time), and the last day for the sensors.
3. The appliances are updated (§ 8.2: adoption, discovery); the recorder metadata of source
   `energy_mapper` tells which already have statistics. An appliance without statistics is
   new: it is **backfilled** with every stored day that has a curve (up to
   `report_retention_days`), oldest first, in one import.
4. Each appliance imports the hours of its days (zeros included, so a re-import overwrites an
   hour that became empty).
5. Statistics of source `energy_mapper` that no appliance owns are cleared
   (`async_clear_statistics`), and devices of no appliance removed. The registry never removes
   an appliance: only the user does (§ 8.2).
6. The appliances are pushed to the add-on when they changed (`PUT /api/appliances`).
7. The imported days, the learned powers, the last day's values and each appliance's last use
   are kept in `.storage/energy_mapper.<entry id>`, so the sensors have their values after a
   restart and nothing is imported twice.

**Monotonic sums** (`statistics.py`): importing hours `H` of a statistic reads the stored
rows from one week before `min(H)` (further back only if that week is empty) and takes the
sum of the last row before `min(H)`. The rows at or after `min(H)` keep their hourly value
(`state` holds the hour's kWh) unless they are in `H`, and the cumulative sums are recomputed
from there; only the hours of `H` and the later rows whose sum moved are written. So a
re-analysed day replaces its hours instead of adding to them, the days after it shift by the
difference, and the sums never decrease (hourly values are never negative).

Metadata: `has_sum`, `mean_type` none, `unit_class` `energy` (on the Home Assistant versions that have it; required from 2026.11),
kWh, `source` `energy_mapper`, `name` the appliance name.

**Devices and sensors** (`sensor.py`): a service device *Energy Mapper* (the entry) and one
device per appliance linked to it (`via_device`), in the appliance's subentry; an appliance
measured only by a sub-meter keeps its device without sensors. All sensors use `has_entity_name` with
translated names (English, French), so their entity ids follow the appliance name; they are
unavailable while the add-on is unreachable and keep their values otherwise.

| Sensor | Device | Value |
|---|---|---|
| `sensor.<appliance>_energy_yesterday` | appliance | kWh of the last analysed day (attribute `day`) |
| `sensor.<appliance>_uses_yesterday` | appliance | Activations (signature) or on-periods (switched load) that day |
| `sensor.<appliance>_last_seen` | appliance | Timestamp: end of the last minute with energy, over the imported days |
| `sensor.<appliance>_typical_power` | appliance | Learned power, W (diagnostic) |
| `sensor.energy_mapper_unexplained_energy_yesterday` | service | The day's `other`, kWh |
| `sensor.energy_mapper_base_load` | service | The day's base load, W |
| `sensor.energy_mapper_last_analysis` | service | Timestamp of the add-on's last analysis |

The sensors have no `state_class`: they create no statistics of their own, the hourly
statistics are the energy history. The house total is already in Home Assistant (the grid
meter) and is not duplicated. Live power and on/off entities come with real-time detection
(#17).

### 8.2 Appliances: one config subentry each

**Source of truth: Home Assistant.** Each appliance is a config subentry (type `appliance`)
of the Energy Mapper entry: `title` = name, `unique_id` = key, `data` =
`{key, statistic_id, sources, teacher?, examples?}` (`examples`: the labelled examples, § 8.9). Its device and entities belong to the subentry
(`config_subentry_id`), so the integration page lists the appliances, and Home Assistant
removes the device and entities with the subentry. The add-on owns what is *learned*
(signatures, powers, polarities); the user's *decisions* (names, links, merges, deletions,
exclusions) live in Home Assistant, in its backups, and are pushed to the add-on, which only
applies them. Sources:

| Source | Data | Hourly energy | In the add-on |
|---|---|---|---|
| `switched_load` | `entity_id`, `on_states` only when forced | `known[entity_id]` | A switched load named after the appliance |
| `signature` | registry `id`, its `kind`, `band`, `power_w` | `signatures[id]` | `label` = name, `appliance` = key; recreated from group and power if missing |
| `submeter` | `entity_id` (a power sensor) | none: the sensor has it | Added to the sub-meters |

**Sync, add-on → Home Assistant** (`coordinator.py`, each synchronisation):

1. *Adoption*, once per entry (until the first successful push): the appliances the add-on
   holds (`GET /api/appliances`) that no subentry covers become subentries, so a reinstalled
   integration keeps the user's appliances.
2. *Discovery*: every learned switched load not excluded and every labelled signature without
   `appliance` (a label set before #11 or by another client) that no subentry covers gets a
   subentry, named after the switched load or the label. A label with `appliance` belongs to
   one of our appliances: when none has that key, it was deleted and the next push clears it.
   The review in the panel (§ 8.3) creates its appliances through the same helper
   (`EnergyMapperCoordinator.async_add_appliance`).

**Sync, Home Assistant → add-on**: the list of appliances, sorted, is pushed with
`PUT /api/appliances` after each synchronisation when it differs from the last push (so after
every change of a subentry, which schedules one). The add-on stores it in
`appliances.json`, applies the labels to the registry at once and after each nightly update
(the update matches labelled signatures first), and uses the switched loads and sub-meters
from the next analysis. An add-on older than 0.5.0 answers 404/405: nothing is pushed, the
appliances still work in Home Assistant.

**Changes**, from the integration page (subentry flows, `config_flow.py`) and handled by the
entry's update listener (`async_subentries_changed`):

| Action | Flow | Effect |
|---|---|---|
| Add | *Add appliance*: a switch (`add_relay`), or not seen yet (`add_expected`: name, power, typical use) | New subentry. Not seen yet: `POST /api/signatures` creates an *expected* signature (weight 0, named, never forgotten) that the first cluster of its group within 12 % takes; an unnamed signature already at that power is used instead; one of another appliance is refused. A source already used by another appliance is refused (merge instead) |
| Rename | *Reconfigure → Rename* | Title; device name, statistic metadata name (empty import), add-on label or switched-load name follow. Entity ids (registry), unique ids, key and statistic id do not change |
| Change the link | *Reconfigure → Link to a switch / a power sensor* | Sources replaced. Same statistic: the past hours stay, new hours come from the new source (a re-analysed past day uses the new source). A relay no appliance uses any more is excluded; a signature loses its label at the push. A sub-meter-only appliance keeps its device and statistic history; its sensors are removed and no hours are imported |
| Merge | *Reconfigure → Merge another appliance into this one* | Under the synchronisation lock: every hour of the other appliance's statistic is added to this one's (read from the recorder, so the whole history, not only the retained days; sums recomputed), its sources join this one's, then its subentry is removed (device, entities, statistic). Merging is a union of sources, not a merge of registry clusters: two clusters at different powers would split again at the next nightly re-clustering |
| Back to review (#128) | *Reconfigure → Back to review* (offered when the appliance has a signature source; a picker when it has several), or *Back to review* on the appliance's card of the panel | The signature was named by mistake: it is un-named and `proposed` again, never `ignored` (§ 8.3, *Back to review*). A signature-only appliance is removed, **its statistic kept** for the signature's next validation; an appliance with other sources only loses that one |
| Delete | Home Assistant's own *Delete* on the subentry | "Not interested". Home Assistant removes the device and entities; the listener clears the statistic, excludes the relays no appliance uses any more (`excluded_switched_loads`, removed from the manual `switched_loads`), the push clears the labels and its signatures become `ignored`. No comeback: discovery skips excluded relays and labels with `appliance` |

**Exclusions** (`excluded_switched_loads`, a setting, #33): the add-on does not
measure an Energy dashboard estimate driven by an excluded switch as a switched load (it is
subtracted like any estimate); a manual or appliance switched load is still measured. The
options flow shows the list; removing a switch from it lets it be found again. Removing an
automatic switched load from the options' list of switched loads excludes it. Adding an
appliance on an excluded switch removes the exclusion.

**Migration** (entry 1.1 → 1.2, `async_migrate_entry`): each device of the entry with an
appliance key (and each appliance of the 0.2 store without a device) becomes a subentry with
that key, name and the statistic id of the rule; the device moves into it
(`new_config_subentry_id`), its entities too (`config_subentry_id`). Entity ids, unique ids and
statistic ids do not change, nothing is re-imported. The add-on gets the appliances at the
first push; until then it keeps working from its settings.

### 8.3 Review of the signatures in the panel

The user decides which recurring signatures become appliances in the panel, where the curve
is visible, not in Repairs: a Repair per signature would be a red badge for every new
signature, and a Repair only offers "fix" or "ignore", with no "wait" and no curve.

**Who decides what.** The add-on owns the review state of each signature, computed when it is
asked (`review.py`), from the registry and the keys of the appliances the integration pushed:

| `review_state` | Rule |
|---|---|
| `validated` | The signature has a `label`/`appliance` (signature source of an appliance), or its decision is `validated` for an appliance key the add-on currently holds |
| `ignored` | Decision `ignored`, or `validated` for an appliance that no longer exists (deleting an appliance means "not interested"; restoring brings it back) |
| `waiting` | Decision `waiting` and neither `count ≥ until_count` (`ceil(count × wait_factor)`, at least one more) nor `now ≥ until` (`wait_days` later) |
| `proposed` | Decision `proposed` (sent **back to review**, #128, whatever its counts, until another decision), or no decision in force and mature: `count ≥ min_uses` and `days_seen ≥ min_days` (raw counts over the stored summaries) |
| `immature` | Otherwise |

The rules are tried in this order: a label wins over any decision, then `validated`,
`ignored`, `proposed`, `waiting`, and maturity last.

The thresholds are settings (`review_min_uses` 5, `review_min_days` 3, `review_wait_days` 14,
`review_wait_factor` 2, § 9); a wait stores its own `until_count` and `until`, so changing the
settings does not move the waits already decided.

**Storage: in the registry signature** (`review`: `{"state", "at", …}`), because the
decision is about a registry identity and must follow it: `registry.update` copies it to the
cluster that takes the id each night, like the label. Ignored signatures are exempt from the
1 % forgetting (a carried one is kept when nothing absorbed its activations), so that the same
appliance seen again months later takes the ignored id and stays ignored; at most
`MAX_FADED_IGNORED` (100) faded ignored signatures are kept, the most recently ignored first,
which bounds the registry. Waiting decisions go with their signature. Decisions are written
under the registry lock; the nightly update, which reads the registry before re-clustering
(about 0.2 s), copies the decisions stored meanwhile before saving, so none is lost. The
registry is in `/data`, so decisions survive restarts and are in the backups; a registry
rebuilt from scratch (corrupt file) loses them (the appliances themselves are in Home
Assistant).

**Validation** (`energy_mapper/validate`, `EnergyMapperCoordinator.async_validate`): the
integration reads the registry signature, builds the source and creates the subentry with the
same helper as discovery, so the device, sensors, statistics and backfill follow at the next
synchronisation exactly as for any appliance:

| Choice in the panel | Source of the new appliance | Key |
|---|---|---|
| New appliance (a name) | `signature` (id, group, power) | `signature:<id>` |
| Linked to a switch or an entity whose state tells when it runs (`switch`, `input_boolean`, `light`, `fan`, `binary_sensor`, `climate`, `humidifier`, `water_heater`, `media_player`, or a `sensor` of the `enum` device class) | `switched_load`: the entity is the ground truth, the engine measures its power; the signature fades out as its steps are explained. `on_states`: those learned by the suggestion (§ 8.4) when the entity was suggested and they are not just `on`, else none (the add-on's automatic polarity) | `load:<entity_id>` |
| Linked to a power sensor (any other `sensor`) | `submeter`: subtracted before the analysis, its steps disappear | `submeter:<entity_id>` |
| A part of an existing appliance (`energy_mapper/merge_signature`, #43) | `signature` added to that appliance's sources (§ 8.4, *Merge*) | the appliance's, unchanged |

A signature or an entity already used by an appliance is refused (`already_linked`; merging is
done from the appliance's own flow). The integration then pushes the appliances at once
(`PUT /api/appliances`) and records `validate` with the new key (`POST /api/review`), so the
add-on knows the appliance before the decision names it.

**Back to review** (#128; `energy_mapper/back_to_review`, the subentry flow's
*Back to review*, both `EnergyMapperCoordinator.async_back_to_review`). The user named a
signature, then sees it is not that appliance, without knowing yet what it is. Renaming would
need an invented name and keeps the signature out of the review; deleting means "not
interested" (statistic cleared, signature `ignored`). This action only takes the name back:

1. *The signature* stops being a source of the appliance; the push clears its
   `label`/`appliance`, and the decision `reopen` (`POST /api/review`, add-on 0.29.0+) stores
   `review: {"state": "proposed", "at"}`: it is listed in *To review* again with its
   suggestions and uses, **even when it is not mature** (an expected signature, a signature
   named from one live use), until another decision. An older add-on gets `restore` instead
   (proposed once mature). An add-on that cannot be reached is told at the next
   synchronisation (`reopen` pending in the record below).
2. *The appliance*, decided by what else it has:

   | Appliance | Effect |
   |---|---|
   | Nothing else (that signature only, no teacher) | The subentry is removed, so its device and entities too. **Its statistic is kept**: not cleared, renamed to a provisional `~<power> W (<signature id>)` so that it no longer carries the wrong name in the statistic pickers |
   | Other sources (a relay, a sub-meter, other signatures) or a teacher | Only that source is removed. Name, key, device and statistic stay; the stored days are imported again (`_reimport`, as after a merge, § 8.4) so that the statistic no longer counts the signature for them. Older hours keep what was imported |

3. *What is kept for the next validation* ("parked", in the integration's store, so in Home
   Assistant's backups): `parked`: signature id → `{key, name, removed, statistic_id?,
   examples, at, reopen?}`. `examples` are the labelled examples (§ 8.9) of a removed
   appliance, or, for an appliance that stays, those made for that signature (`signature_id`);
   the others stay with the appliance. A parked statistic is exempt from the two places that
   clear the statistics of appliances that no longer exist (the update listener and the
   synchronisation).
4. *Validated again* (the same registry id):
   - as a new appliance from the signature (`async_validate`): the appliance gets the parked
     **key and statistic id** back when they are free (else new ones), and the parked
     examples; its statistic is the kept one, renamed to the new name, and the stored days are
     imported again, which fills the days analysed meanwhile. Same key: the take-over or
     addition records of the Energy dashboard (§ 8.5) apply again and their Repairs issues are
     deleted;
   - as a part of an existing appliance (`async_merge_signature`): the parked examples join
     that appliance's, and the kept history is added hour by hour to its statistic
     (`statistics.async_merge`, as a merge of appliances) before the kept statistic is
     cleared; the stored days are then imported again as for any merged signature;
   - linked to a switch or a power sensor: the examples follow; the kept statistic is cleared
     (the new appliance is measured, its energy is not the signature's).
5. *Dropped*, statistic cleared: when the user ignores the signature in the review, when the
   signature is no longer in the registry (it faded out: an unnamed signature is forgotten
   under 1 % of weight, § 5), or when an appliance took it as a source by another way. A
   parked signature is never linked again automatically by the labelled examples of an
   appliance (§ 8.9, `link`): only the user names it again.
6. *Energy dashboard* (§ 8.5): a removed appliance that had taken over a device, or that the
   panel had added, raises the same fixable Repairs issue as a deletion
   (`takeover_removed_<key>`, `added_removed_<key>`): its entry would no longer be fed.
   Nothing is changed without the user's confirmation; an appliance that stays keeps its
   entry.
7. *Panel*: *Back to review* in the actions of an appliance card that has a signature source
   (administrators; `frontend/src/back-to-review.ts`, unit tested). The confirmation in the
   card says what will happen (removed with its history kept, or detached) and how it differs
   from a deletion; with several signatures it asks which one. Then a notice with **Undo**
   for the session (`validate` with the former name, or `merge_signature` into the appliance
   that stayed: the paths of point 4, so the history, key and examples come back), *Open To
   review* and *Close*.

Why the statistic is kept under its own id rather than copied or exported: the id of a
signature appliance already derives from the signature id, so the next appliance named from
the same signature is the same series for the Energy dashboard and the statistic graphs, and
nothing has to be moved twice. What is not undone: the entity ids of a removed appliance are
new ones made from the new name.

**Repairs: one notice only.** After each synchronisation (every 5 minutes) and after each
decision, the integration reads `GET /api/review` and keeps a single non-fixable issue
`signatures_to_review` (warning, "to review: N") whose description and *Learn more* link open
the panel at `/energy-mapper?review=1`; the panel opens its *To review* tab. It is
deleted when nothing is proposed, when the option *Notify in Repairs* is off, or when the entry
is removed. An add-on before 0.6.0 answers 404: no notice, no section.

**Panel** (`frontend/src/review.ts`, unit tested, #51): administrators only, one signature
at a time.

- **Progress card**: named (`counts.validated`) / to review / waiting / ignored, and a bar:
  the share of the signatures' energy already explained (`reviewProgress`: `energy_kwh` of the
  registry signatures with a label or an appliance, over that plus the energy of the
  signatures still in the review; the immature ones are left out), or, without the registry,
  the share of the signatures handled (named or ignored). Filter chips: *Most energy first*
  (the default: the proposals), *With a suggestion*, *Waiting*, *Ignored*, with their counts.
- **Queue** (left, 340 px): per signature its provisional name, a short detail (uses per week,
  "suggestion" or "known appliance?", when a waiting one comes back) and its energy; sorted by
  `energy_kwh` (the value shown), then `weighted_energy_kwh`, then id (`reviewQueue`). The first
  12 rows, then *Show the N others* (the current one is always shown). A checkbox per row
  selects it for a **bulk action** in the queue header: *Wait* / *Ignore* for the proposals,
  *Restore* / *Ignore* for the waiting, *Restore* for the ignored (one websocket call per
  signature, then one reload).
- **Detail** (right): "Signature 3 of 29", the provisional name as title (`h2`, focusable),
  previous / next (no wrap); facts (power, cycle for a cycling signature, usual duration, energy
  per cycle for a multi-phase one, runs per week, energy observed, first seen, and for a
  multi-phase one its phases on a full-width line: "motor 92 W 8 min → heating 2.1 kW 20 min →
  …", `phasesSummary` in `names.ts`); the **day raster** (#65, `raster.ts`): one row per
  local day from the day before today (or a later occurrence) back to `first_seen`, at most 60,
  empty days included, the most recent on top; each occurrence of the registry (`occurrences`,
  add-on 0.9.0+) is a block in `--primary-color`, as wide as its duration (at least 3 px) with
  an opacity from 0.45 to 1 by its power between the signature's lowest and highest, split at
  midnight (`rasterRows`; a 23- or 25-hour day is scaled to the row); weekend rows tinted; about
  ten rows visible, the older ones by scrolling inside the card; a thin 24-cell strip of the
  usual hours (`hours`) and an axis every 3 h (6 h under 760 px, where the rows are 10 px high
  instead of 14) above. Each block is a button (title and label: day, times, duration, power):
  a click or Enter opens *Today* on its day zoomed on it, like the examples (disabled when the
  day has no report); one block is in the tab order (roving tabindex), the arrows move between
  blocks (`moveBlock`: left/right in time, up/down to the nearest block of the next non-empty
  row, Home/End) without stepping through the queue. Without `occurrences` (add-on before
  0.9.0) the former 24-hour histogram of the usual hours is shown instead. Then up to three
  examples **drawn on the
  house curve** (`exampleDrawing`: the curve of the example's day around it, at least 20 min
  or its duration on each side, the use shaded): the curves come from `energy_mapper/report`
  (the day already loaded is reused), loaded 300 ms after a signature is shown so that stepping
  through the queue loads nothing, and only the `t`/`house` points of at most 12 days are kept;
  a click opens *Today* on that day, zoomed on the use; a day kept as a summary only says "no
  curve". Then the best **entity suggestion** (#41, #43) with *Use* (`formForUse`: linked as a
  switch when its state drives the load, else a new appliance named after it) and, when it
  belongs to an appliance, *Merge* (`formForMerge`).
- **Validate form, inline**: the appliance name (or the appliance, to merge), *How to track
  it* as a segmented control (*Curve only* / *With a switch* / *With a power sensor* /
  *Merge into an appliance*, the last one when appliances exist) with its explanation, the
  entity picker (`ha-entity-picker` when loaded, a native input with a list of the matching
  entities otherwise), the other suggested entities as chips; *Validate and next*, *Wait*,
  *Ignore* (*Restore* for a waiting or ignored signature). After an action the next signature
  of the queue is shown (`nextAfter`: the next one still listed, else the previous one).
- **Keyboard shortcuts** (`shortcutFor`, shown under the buttons): **V** validate, **W** wait
  (shown as **A**, *attendre*, in French; both letters work in every language), **I** ignore,
  **←** / **→** previous / next, when the focus is inside the review but not in a text field,
  a select, a picker or the tab list (`typingTarget`); Ctrl, Alt and Meta combinations are left
  alone. A handled key stops there, so Home Assistant's own one-letter shortcuts (such as
  *a* for Assist) do not fire. W rather than A in English: "wait", and no clash with Assist.
- **Phones**: under 760 px of width (a container query) the queue, the previous / next of the
  title and the shortcut legend are hidden; a "1 of 34" stepper with previous / next stands
  above the detail and the segmented control stacks.

Not in this version: "probable sub-meter" (a power sensor whose steps coincide with the
whole-house steps). "Replace <device> in the Energy dashboard" (#13) is on the appliance cards (§ 8.5).

### 8.4 Entity suggestions (#41, #43)

The review asks the user what a signature is; often Home Assistant already knows: a fan, a
heater on a smart relay, a washing machine reporting its programme state turn on and off
exactly when the signature starts and stops. The add-on compares them every night and the
panel shows the best match: "Probably: Attic fan (92 %)". When that entity already belongs to
an appliance, the signature is probably a part of it: "Probably part of Radiator: Living room
(heating)", with a *Merge into Radiator* button.

**Candidates** (`suggest.py`): entities of the domains `light`, `switch`, `input_boolean`,
`fan`, `climate`, `humidifier`, `water_heater`, `media_player`, `binary_sensor`, and `sensor`
with the `enum` device class (an operation state); not the diagnostic or configuration entities
(`entity_category`), not Energy Mapper's own entities, not the meters and sub-meters the
analysis uses, nor the excluded switched loads (`excluded_switched_loads`). Since 0.8.0 the
switched loads and the entities linked to an appliance **are** candidates: a signature matching
one of them is a part of that appliance (a radiator cycling on its own thermostat while its
pilot-wire relay allows heating), which the panel proposes to merge. At most 500, sorted.
Nothing is specific to a vendor or a name.

**Attribute candidates** (#43): a `climate` entity's state is its HVAC *mode* (`heat` all
winter); whether it is actually heating is the attribute `hvac_action`. A small fixed list of
"what is it doing" attributes is read as if they were states, for the entities of their domain
only (`ATTRIBUTE_CANDIDATES`, at most 50 entities):

| Domain | Attribute | Why |
|---|---|---|
| `climate` | `hvac_action` (`heating`, `cooling`, `idle`, `off`…) | The mode stays the same for months; the action follows the regulation |
| `humidifier` | `action` (`humidifying`, `drying`, `idle`, `off`) | Same, for a humidifier or dehumidifier |

Left out: a fan's `percentage` (a speed setting; the fan's on/off state already tells when it
runs) and the water heater's `operation_mode` (it is the state already; no standard attribute
says when a water heater heats). The series key is `<entity_id>::<attribute>`; a suggestion
gives `entity_id` and `attribute`, and the panel shows it as "<friendly name> (heating)", the
on states of the match in parentheses. Attributes need the full history rows (with
attributes, not minimal: an attribute change keeps `last_changed`, `last_updated` is its
time), so they are read in a separate request limited to those entities.

**Changes** (one history request per day, split so that the entity list of a request stays
under 3,000 characters, plus one with attributes): for each candidate, the changes of state
within the day (the first known state is not a change; `unavailable`/`unknown` are skipped),
and the state at midnight (`initial`, needed by containment). An entity changing more than 100
times that day (300 for an attribute: a thermostat's `hvac_action` may follow a short
regulation cycle) is only counted (`chatty`: that day is not compared for it); an entity
without any recorded state is `missing`. The changes of a day are read right after the day is
analysed, and kept in `changes/DAY.json.gz` (`version` 2) for 31 days; days of the window
without that file, or with a file written before 0.8.0 (no version: no attributes, no initial
states), are read (again) once at the next nightly run. If the recorder purged such a day
meanwhile, the old file is kept; it is still compared, the time before each entity's first
change being unknown. A day whose history is empty for every candidate (purged by the
recorder) is kept but not compared.

**Edge scoring** (`nilm_core/correlation.py`, pure): the signatures in the `proposed` and
`waiting` states (at most 50) and their activations of the stored summaries of the last 30
days (registry ids by the clustering's rule). Each activation gives an *on* step (its start)
and an *off* step (its end); steps closer to midnight than the window are left out. The
**window** is twice the day's mean sampling interval (`(end − start) / quality.samples`),
between 60 and 300 s. For one entity and one signature:

1. For each step, the nearest change of the entity within ± window, and the state it entered.
2. **On states**: the states entered at more on steps than off steps (`on` for a light,
   `off` for a pilot-wire relay, `running` for an operation state…). None: no candidate.
3. A step is **matched** when the state entered is an on state for an on step, or any other
   state for an off step.
4. `score` = matched / steps compared (days without stored changes, or chatty, are not
   compared); `on_share` and `off_share` the same per kind of step; `explained` (reverse
   share) = the entity's changes within the window of some step / all its changes on the
   compared days, steps or not.

An entity is suggested on edges when `score ≥ review_suggest_score` (80 % by default), at
least 5 steps are matched on at least 3 different days, and `explained ≥ 0.3`: an entity that
changes all the time matches every step by chance but explains few of its own changes. A
random entity changing *r* times a day hits a step with a probability of about *r × 2 ×
window / 1 day* (7 % for 50 changes a day and a 60 s window), far from 80 %.

**Containment scoring** (#43). Edge coincidence is the wrong test for an entity that stays in
a state for long periods while the load cycles inside them: a thermostat stays `heating` for an
hour while its radiator switches on and off on its own; most of the radiator's steps are far
from any change of the thermostat, and most of the thermostat's changes are far from a step.
What matters is that the signature **only runs while** the entity is in that state. From the
entity's known periods of each compared day (`segments`: from midnight with the initial state,
or from its first change) and the signature's activations (`signature_uses`; for a burst
series, § 4.5, each of its `blocks`: a radiator bursting for two hours is off most of that
time, and a relay that opens every 10 minutes is off between two blocks; the edge test takes
the on and off steps of the blocks in the same way, so both tests see what they saw when each
block was an activation):

1. **On states**: the states holding a larger share of the signature's on-time than of the
   entity's time (a lift above 1). None, or covering all the time: no candidate.
2. `contained` (shown as the score): the share of the signature's on-time spent in an on state.
3. `time_share`: the share of the entity's time in an on state.
4. **Sessions**: the activations of a day grouped when less than 30 minutes apart (uses close
   together are not independent evidence); a session is *inside* when at least half of its
   on-time is in an on state. `matches` = sessions inside, `sessions` = all of them.
5. `lift` = `contained / time_share` (#82): how much more often the signature runs in those
   states than the entity is in them.
6. `chance` = P(X ≥ matches) for X ~ Binomial(sessions, time_share): the probability that so
   many sessions fall inside by chance if they ignored the entity.
7. `shifted_chance` (#82): the same if the sessions **followed the clock** but ignored the
   entity. Each session is moved to the same clock times of every other compared day (by the
   difference of the days' starts, so a DST change keeps the local hours); `p_i` = the share
   of those days on which it would be inside, smoothed as `(hits + 1) / (days + 2)` (never
   inside on 27 other days is rare, not impossible). `shifted_chance` = P(X ≥ matches) for X
   the sum of independent Bernoulli(`p_i`) (Poisson-binomial, exact by dynamic programming);
   `baseline` = the mean `p_i`.
8. `used`: the share of the entity's on periods (consecutive on segments) during which the
   signature runs at least once (the entity's on-time actually used).

An entity is suggested on containment when `contained ≥ review_suggest_score` (the same
setting), at least 5 sessions are inside on at least 3 different days, `lift ≥ 2`,
`used ≥ 0.1`, `chance ≤ 10⁻⁴` and `shifted_chance ≤ 10⁻⁴`. The threshold allows for the
multiple comparisons (up to 550 series per signature): a random entity reaches it about once
in 10,000 comparisons.

**Why inclusion is not enough** (#82). Up to 0.14.0 the test was `contained`, `used ≥ 0.3`
and `chance` only. In winter, on the reference installation, it suggested mostly
coincidences: thermostats of water radiators (`heat`, or `hvac_action` `heating` + `idle`) for
a cycling ~900 W signature, a heating "comfort" sensor, a pool pump's filtration and a cover
for 300–900 W signatures. Two causes:

- `chance` gets small with enough sessions even for an entity on most of the day: 27 / 29
  sessions inside an entity on 60 % of the time is 7 × 10⁻⁵. `lift ≥ 2` requires the load to
  be much more often inside than the entity's own share; an entity on half of the day or more
  can never reach it.
- Most loads, heating schedules, pool filtration and covers follow the clock: they run in the
  daytime. A daytime signature falls inside any daytime entity more often than its 24-hour
  share says, so the binomial, which assumes the uses ignore the clock, is far too optimistic.
  `shifted_chance` compares with the same hours of the other days instead: an entity whose
  periods come back at the same hours contains the moved sessions as well (`baseline` near 1),
  one whose periods follow the regulation (a thermostat's `hvac_action`, a relay) does not.

Offline check on the reference installation's 28 days (300 W threshold), all signatures
against all 255 candidate series:

| Signature → entity | `contained` | `time_share` | `lift` | inside / sessions | `chance` | `baseline` | `shifted_chance` | 0.14.0 | 0.15.0 |
|---|---|---|---|---|---|---|---|---|---|
| cycling ~900 W → a water-radiator thermostat (×7) | 0.955 | 0.60 | 1.6 | 27 / 29 | 7 × 10⁻⁵ | 0.59 | 5 × 10⁻⁵ | suggested | rejected (`lift`) |
| long ~350 W → the boiler thermostat | 0.973 | 0.24 | 4.0 | 9 / 9 | 3 × 10⁻⁶ | 0.96 | 0.72 | suggested | rejected (`shifted_chance`) |
| medium ~300 W → the pool pump | 0.949 | 0.21 | 4.6 | 10 / 10 | 10⁻⁷ | 0.96 | 0.70 | suggested | rejected |
| medium ~350 W → a heating comfort sensor | 1.0 | 0.20 | 5.1 | 6 / 6 | 5 × 10⁻⁵ | 0.27 | 4 × 10⁻⁴ | suggested | rejected |
| short ~800 W → a cover | 0.809 | 0.47 | 1.7 | 40 / 51 | 4 × 10⁻⁶ | 0.69 | 0.07 | suggested | rejected |
| cycling ~900 W → the electric radiator's pilot-wire relay (`off`) | 0.834 | 0.06 | 14 | 23 / 29 | 2 × 10⁻²³ | 0.32 | 2 × 10⁻⁹ | rejected (`used` 0.18) | **suggested, first** |
| cycling ~900 W → that radiator's thermostat `hvac_action` | 0.873 | 0.09 | 9.5 | 23 / 27 | 2 × 10⁻²⁰ | 0.54 | 1.5 × 10⁻⁵ | rejected (`used` 0.18) | **suggested** |

The radiator's `used` is low because its relay is a switched load: the engine explains most of
its cycles, and the signature holds the rest. Its relay belongs to the radiator's appliance,
so the panel proposes the right merge.

**Known limit.** An entity whose on periods come back at the same hours every day cannot be
told from a coincidence by containment, even when it really drives the load (a load that only
runs inside a fixed filtration schedule): `shifted_chance` stays high. The edge test still
finds an entity that switches with the load.

Synthetic results (`tests/test_containment.py`, 20 days):

| Case | `contained` | `time_share` | `lift` | `shifted_chance` | Result |
|---|---|---|---|---|---|
| A ~900 W load cycling inside four of five "heating" periods a day (at times set by the regulation) | 1.0 | 0.29 | 3.4 | ≪ 10⁻⁶ | suggested (containment) |
| Same, 40 % of the uses moved outside heating | 0.61 | 0.29 | – | – | rejected (`contained` < 0.8) |
| 30 random entities, 4 changes a day | at most `time_share` + 0.1 | 0.1–0.9 | – | – | rejected (`chance`) |
| An entity on except two short breaks a day | 0.95 | 0.95 | 1.0 | 0.008 | rejected (`lift`, `chance`) |
| Daytime house: the radiator's thermostat and pilot-wire relay | 1.0 | 0.22 / 0.28 | 4.5 / 3.6 | 10⁻²¹ / 10⁻¹⁴ | suggested, thermostat first |
| Daytime house: three water-radiator thermostats on 06:00–21:00 (state, `hvac_action`) | 0.9–1.0 | 0.58–0.64 | 1.6 | 0.02 | rejected (`lift`) |
| Daytime house: an afternoon load inside a 10:00–19:00 pool filtration | 1.0 | 0.38 | 2.7 | 0.38 | rejected (`shifted_chance`) |
| The same heating periods at fixed hours every day | 1.0 | 0.29 | – | > 10⁻⁴ | rejected (known limit) |

An entity accepted on both tests is an edge match. The best 3 are kept: edge matches first,
by score, then containment matches by `lift` (the entity whose periods fit the load most
tightly first), then matches. Cost:
entities × signatures × days of lookups, binary searches and overlaps; containment is computed
only when the edge test fails and stops at `contained` when it is too low: a few seconds at
the bounds (550 series, 50 signatures, 30 days), once a night.

**Storage and API.** `suggestions.json` (`version` 2): `{version, day, computed_at, days,
candidates, attribute_candidates, min_score, unrecorded: {entities, domains}, entities: [the
candidates and attribute keys], devices: {entity_id: device_id}, signatures: {id: [candidate]}}`
where an edge candidate is `{entity_id, attribute?, match: "edge", score, on_share, off_share,
explained, matches, steps, days, days_compared, on_states, inverted}` and a containment
candidate `{entity_id, attribute?, match: "containment", score, contained, time_share, lift,
baseline, used, matches, sessions, days, days_compared, chance, shifted_chance, on_states,
inverted}`. It is replaced each
night; separate from the registry so that the nightly re-clustering never has to carry it.
`GET /api/review` adds `suggestions` to each listed signature that has some and `suggest` to
the listing. A suggested entity that belongs to an appliance gets `appliance: {key, name,
via}`: `via: "entity"` when it is a source of the appliance (switched load, sub-meter), `via:
"device"` when it shares a Home Assistant device with one (`devices`, from the entity registry
of the nightly run: a thermostat and its relay in one device). `unrecorded.domains`: the
candidate domains none of whose entities has any recorded state on the days that have some
history (recorder exclusions); the panel names them under the section's hint, without
blocking anything. The integration relays the listing, and adds `appliances`.

**Linking.** What a suggestion can become depends on how it matched:

| Suggestion | The form after *Use* / *Merge* (#51) | Why |
|---|---|---|
| Belongs to an appliance (`appliance`) | *Merge*: *Merge into an appliance*, that appliance selected (*Use* as for the other kinds) | The signature is probably a part of it |
| Edge match of an entity state | *With a switch*, the entity picked and named after it | Its changes are the appliance's steps: a ground truth |
| Containment match, or an attribute | *Curve only*, named after the entity | A hint for the name only (below) |

The form starts blank; the other suggested entities are chips in it, and another entity or mode can still be chosen.

**A `var-` signature offered to a variable appliance** (#181, integration 0.38.0+, add-on
0.52.0+; `partOf`, `openingForm` in `review.ts`). A signature the add-on marked `part_of`
(§ 4.17: its range touches that of a variable appliance already named) is the one case where
the form does **not** start blank: it opens on *Merge into an appliance* with that appliance
selected, so *Validate and next* (or `V`) sends `energy_mapper/merge_signature`. Above the
form, a box in the style of the entity suggestion says why: "Probably another power level of
Heat pump. Heat pump varies from 400 W to 2 kW so far; this one runs at about 2.9 kW.
Validating adds it to Heat pump. Choose another way to track it below if it is a different
appliance"; after another choice in the form the box offers *Merge* to come back to it. The
queue row says "known appliance?". The offer is dropped when the listing's `appliances` no
longer hold the key, and for an ignored signature. The integration relays `part_of` as it is
(no Python change). A long steady signature offered as a whole run (`via: "run"`, § 4.17,
integration 0.39.0+, add-on 0.54.0+; `partOfKeys`) opens the same way, with its own words:
"Probably a whole run of Heat pump. Heat pump was seen from 600 W to 2.4 kW so far; this one
draws about 800 W for 1 h 40 at a time, as long as one of its runs."

**The candidate of a held signature** (#212, integration 0.42.0+, add-on 0.61.0+; `heldBy`,
`heldText` in `review.ts`). A signature the add-on marked `held_by` (§ 8.6 *A held expected
signature*: the cluster of the power a taught appliance learned, not shown to be its own)
shows a box in the warning colours above the form: "At the power Tumble dryer learned, but
not shown to be that appliance", and why: `shared`, "8 of its uses were outside the measured
runs of Tumble dryer, 2 inside: mostly other appliances of the same power, which the
whole-house curve does not tell apart"; `unproven`, "None of its uses happened while the runs
of Tumble dryer were measured (its plug while it learned, or its state)" (no use in the
periods its runs are known, the usual case once the plug is gone) or "3 of its uses happened
while the runs of Tumble dryer were measured, none of them during a run". It is **not an
offer**: the form starts blank (those uses are more likely other appliances'); when the
appliance is in the listing's `appliances` the box ends "If it is Tumble dryer anyway, merge
it" and offers *Merge*. Nothing for an ignored signature. The integration relays `held_by` as
it is.
`energy_mapper/validate` accepts `on_states`, sent when the entity is one of the edge state
suggestions and its on states are not just `on`. Any linked entity becomes a **switched load**
(§ 4.3): the engine handles any state values once the on states are known (and still tries the
opposite polarity), so every candidate domain is usable as a ground truth, an operation-state
sensor included. The derivation from the Energy dashboard (§ 5) keeps `switch` and
`input_boolean` only, for estimates driven by a switch: a light with an estimate stays an
estimate (subtracted), since a light below the step threshold could never be measured as a
switched load.

**Attributes and containment are not ground truths** (decision #43): a switched load measures
the power step at the entity's transitions (§ 4.3). A containment match says the opposite: the
load switches *inside* the entity's periods, not at its transitions, so a switched load keyed on
it would measure nothing useful. An attribute edge match (a humidifier's `action`) could be
one, but it would need a new kind of source (entity + attribute) in the subentries, the
settings, the analysis's history read and the hourly keys, for little gain: such entities
usually have an on/off state that is already a candidate. So an attribute or containment
suggestion only names the new appliance (a `signature` source) or points to the appliance to
merge into.

**Merge** (`energy_mapper/merge_signature`, `EnergyMapperCoordinator.async_merge_signature`):
under the synchronisation lock, the signature (with its group and power) is added to the
sources of the appliance with that key, like a merge of #38 (§ 8.2): the appliance keeps its
name, key and statistic; its energy is the sum of its sources from now on. The appliance is
marked for a **re-import**: at the next synchronisation (scheduled by the subentry change)
every stored day is imported again into its hourly statistic, so the stored days include the
signature's energy too (hours older than the report retention keep their values). The mark is
kept in the integration's storage until that synchronisation succeeds. The integration then
pushes the appliances and records `validate` with the appliance's key (`POST /api/review`), so
the signature is `validated` and labelled with the appliance's name. A signature already used
by an appliance is refused (`already_linked`).

### 8.5 Replace a device of the Energy dashboard (#13, #140, #164)

Many users already track a device in the Energy dashboard with an estimate (a powercalc sensor
driven by its relay, a fixed-power template). Once Energy Mapper measures the appliance, its
hourly statistic (§ 8.1) can replace that entry. Two sources for one device would count it
twice, so the replacement is a single update of `device_consumption`.

**Pure rules** (`custom_components/energy_mapper/takeover.py`, unit tested on plain prefs):

- *Candidates* (`pickable`, #140): the individual devices that are **estimates**
  (`is_estimate`), never a real measurement nor an Energy Mapper statistic. An estimate is an
  energy sensor with a `source_entity` attribute (powercalc and the estimation integrations
  that follow its convention), one of an estimating integration (`powercalc`), or a Riemann
  sum / utility meter (`integration`, `utility_meter`) whose `source` is one, or a computed
  sensor the user marked as an estimate (below, #164). Anything else
  is a real measurement (a smart plug, a CT clamp, a template not marked, which may well add up real
  meters): replacing it would lose the measurement in the dashboard, and since the analysis
  reads the dashboard to know what to subtract (§ 5), the device would no longer be
  subtracted and would come back as a signature that the replacement partly measures itself.
  *Suggested* for an appliance (`suggestion`, among the candidates only): its energy sensor's
  `source_entity` is one of the appliance's relays (`estimate`), or the sensor, or its
  `source_entity`, belongs to the Home Assistant device of one of its relays (`device`: an
  estimate attached to the relay's device; a smart plug's own energy sensor is a real
  measurement, never suggested). Only appliances with a statistic of their own (a relay, an
  operation state or a signature source) are listed; one measured by a power sensor only is
  not. One that also has a sub-meter source (merged with a plug) is listed with `blocked:
  "measured"`: nothing to estimate, so no suggestion and not `addable`.
- *Computed devices* (`is_computed`, #164): a template (`COMPUTED_PLATFORMS`), or a Riemann
  sum / utility meter whose `source` chain ends at one. It may compute a fixed power while a
  relay is on (an estimate) or add up real meters (a measurement), which only the user can
  tell, so the user may **mark** it as an estimate; `is_estimate(..., marked)` honours a mark
  only while the sensor is computed (a mark on a smart plug, a CT clamp's Riemann sum, an
  external statistic or a sensor whose integration is unknown is ignored). A YAML template
  without `unique_id` is not in the entity registry: the integration that loaded it
  (`entity_platform.async_get_platforms` of the estimating, wrapping and computing
  integrations) gives its platform; any other unregistered sensor has none and is never
  computed (a YAML Modbus meter without `unique_id` is a real meter).
- *Take over* (`take_over`): the entry is replaced **in place** by
  `{"stat_consumption": <statistic>}`, keeping its `included_in_stat`; no `name` (the
  statistic's metadata name is the appliance's and follows renames), no `stat_rate` (it was
  the estimate's power). Devices nested in the old entry (`included_in_stat`) are nested in
  the statistic. Refused when the statistic is already in the dashboard (`already_tracked`),
  the device is gone (`not_found`, the prefs changed since the panel loaded), is one of
  ours, or is a real measurement (`measured`, #140: `take_over` is given the estimates). The
  record `{statistic_id, replaced, children}` is returned.
- *Undo* (`restore`): the old entry takes the statistic's place (with the statistic's current
  `included_in_stat`); if the old entry is already back (re-added by hand) the statistic just
  leaves; if the statistic is gone too, the old entry is appended. Devices nested in the
  statistic are nested in the old entry again. The statistic always leaves.

**Integration** (`coordinator.py`): the prefs are read and written through Home Assistant's
energy manager (`energy.data.async_get_manager`, `async_update({"device_consumption": …})`),
so the other entries and the sources are untouched, under a lock. A take-over also needs the
statistic to be imported already (`no_statistic` otherwise: the dashboard would show
nothing). Take-over and *Add* are refused for an appliance a sensor of its own measures
(`measured`, `dashboard_blocker`; the duplicates of a real measurement, #141, will add their
own reason there), and a take-over of a device that is not an estimate is refused
(`measured`): the websocket enforces what the panel hides. *Mark as an estimate*
(`energy_mapper/mark_estimate`, `{stat_consumption, estimate}`, administrators, #164) adds or
removes the device in the store's `estimate_marks` (statistic ids, in Home Assistant's
backups); marking is refused for a device that is not in the dashboard (`not_found`), one of
ours (`invalid_format`) or one that is not computed (`measured`); removing a mark is always
accepted. The mark changes nothing in the dashboard; `energy_mapper/tracking` lists each
device with `estimate` (marks included), `computed` and `marked`. The marks the integration
honours (those of computed devices of the dashboard) go to the add-on with the appliances
(`PUT /api/appliances`, `estimate_marks`, #175), at once after a mark and at each
synchronisation (`_pushed` holds the appliances and the marks): the add-on's `derive()` gives
the device the role `marked` (§ 5), not subtracted, so its load stays to be found until an
appliance replaces it. The key is sent only when there are marks and to an add-on 0.48.0+
(`ESTIMATE_MARKS_MIN_ADDON`; an older one refuses unknown keys); if the add-on still refuses
them (`invalid_appliances`, its version unknown), the appliances are sent again without them. The records live in the integration's store (`takeovers`: appliance key →
`{statistic_id, replaced, children, name, at}`), in Home Assistant's backups. A new take-over
overwrites a stale record of the same appliance.

**Deleted appliance**: deleting (or merging away) an appliance clears its statistic; sending
its only signature back to review (§ 8.3) removes it too, its statistic kept but no longer
fed. When it had taken over a device, a fixable Repairs issue `takeover_removed_<key>` (warning; recreated
at start-up, issues not being persistent) explains it; its fix flow (`repairs.py`) confirms,
then runs the undo. Ignoring it leaves the dashboard as it is.

**Panel** (Appliances tab, administrators; `frontend/src/takeover.ts`, unit tested): under
each card with a statistic, a line *Energy dashboard*: "replaces *Boiler*" with *Undo*; "In
the Energy dashboard" (added by hand: nothing to do); "*Boiler* is probably this appliance"
with *Replace Boiler in the Energy dashboard* (only when an estimate is suggested, #140); "Not
in the Energy dashboard" with *Add to the Energy dashboard*. The action opens a confirmation
inside the card: the suggested estimate (a picker when there are several, the first
preselected; never the other devices), a text naming both sides and saying that past days
change too, *Replace* / *Cancel*. *Undo* has its own confirmation (*Put back*). Nothing
changes before the confirmation. *Undo* and *Remove* stay offered whatever happened since
(a plug merged in later included).

*Computed devices* (#164, `computedList`): when the dashboard has computed devices, a
collapsed section *Computed devices of the Energy dashboard (n)* after the appliance cards
(open when one is marked) explains why they count as measurements and lists each with its
state (*Counted as a measurement* / *Marked as an estimate*) and *Mark as an estimate* /
*Count as a measurement*. A marked template is never suggested (nothing ties it to a relay;
one attached to a relay's device is, by the `device` rule), so the Replace form lists
`replaceList`: the suggested estimates first, then every other estimate of the dashboard by
name; a card with no suggestion that is `addable` offers *Replace a device of the Energy
dashboard* next to *Add* when there is any estimate (`available` with `others`). Its form has
the picker with nothing preselected, and a device that was not suggested for the appliance
comes with a reminder to replace it only if it estimates this appliance.

**Add to the Energy dashboard** (#108). An appliance found from its signature alone (a
fridge's cold cycles, a pump) is often tracked by nothing in the dashboard: there is nothing
to take over, and taking over a really measured device would lose its tracking. So the
statistic can also be **appended** as a new individual device:

- *Rules* (`add`, `remove` in `takeover.py`): `add` appends `{"stat_consumption":
  <statistic>}`, every other entry untouched, no `name`, no `stat_rate`, and an optional
  `included_in_stat` (a device of the dashboard whose meter already counts the appliance, a
  sub-meter of its circuit; never one of ours). Refused when the statistic is already there
  (`already_tracked`) or the parent is not a device of the dashboard (`not_found`). `remove`
  takes out that entry only; the devices nested in it are nested in its own parent (top
  level without one), like `restore`. An entry already removed by hand leaves the list as it
  is.
- *Double counting*: `addable` in `energy_mapper/tracking` is true only when the statistic is
  imported, not in the dashboard, not `blocked` (#140) and **no device is suggested** for the
  appliance (an estimate driven by its relay or attached to its relay's device: the same
  appliance estimated already, so *Replace* stays the action). Anything else the integration
  cannot know (a plug on another device, a sub-meter of the appliance's own line), so the
  confirmation says it: add only if no plug or sub-meter of the dashboard already measures
  this appliance on its own.
- *Integration*: under the same lock as take-over, through the energy manager, also refused
  without an imported hour (`no_statistic`). The additions live in the store (`added`:
  appliance key → `{statistic_id, included_in_stat, name, at}`); *Remove* is offered only for
  these (`added` in the listing), never for an entry added by hand. A take-over of the same
  appliance clears its record, and the other way round.
- *Deleted appliance* (or removed by *Back to review*, § 8.3): a fixable Repairs issue
  `added_removed_<key>` (recreated at start-up); its fix runs `remove` (the entry would point
  to a cleared statistic, or to one that is no longer fed).
- *Panel*: for an appliance with no suggestion, "Not in the Energy dashboard" with *Add to the
  Energy dashboard* (primary; no generic device picker since #140, only the estimates since #164). The
  confirmation in the card has the optional parent picker (none by default) and the
  double-counting warning; once added, "In the Energy dashboard" with *Remove* (its own
  confirmation).

**The actions of a card** (#140, `frontend/src/card-actions.ts`, unit tested; those of an
appliance a real sensor duplicates, #141, are in § 8.12). Labels say
what the user gets, and an action that makes no sense for the appliance is not offered:

| Action | Offered when | Help line (also the button's tooltip) |
|---|---|---|
| *Add to the Energy dashboard* | `addable` (above) | a new device; never when a plug of the dashboard measures it |
| *Replace <device> in the Energy dashboard* | an estimate is suggested | in place of that estimate; Undo puts it back; a real measurement is never replaced |
| *Replace a device of the Energy dashboard* | `addable` and the dashboard has an estimate (#164) | in place of an estimate the user picks, a marked template included; Undo puts it back |
| *Undo* / *Remove* | it took over a device / the panel added it | puts the device back / removes only that entry |
| *Learn to recognise it from its running state* | an operation-state source (#79), nothing teaching it | each run is measured on the curve and learned |
| *Teach it with a temporary plug* | no relay (its relay measures it already), nothing teaching it; with a sub-meter of its own, only that sensor may teach it (the #14 flow: the plug teaches, then goes) | a few days on a smart plug, then recognised in the curve |
| *Back to review* | a signature source (#128) | the signature loses the name, its history is kept |
| *Settings* | always | rename, change its sources, or delete: "not interested", signature ignored, history cleared |

A help icon next to *Settings* opens the list of the card's actions with their help line, so
the difference between *Delete* and *Back to review* is written down. The integration refuses
a plug teacher for an appliance with a relay, or a plug other than its own sub-meter
(`measured`). The card's description says how it is tracked: "Recognised in the curve ·
estimated", "Switch · measured", "Running state · measured over each run" (a switched load
whose entity is a `sensor`: an operation state), "Measured by its sensor", "Being taught by a
plug" / "by its running state" (the teaching plug is not listed as a source), "Merged: … ·
estimated / measured".

**Add-on side**: nothing new. An added statistic is ours, never an input of the analysis. The
prefs are read live before each analysis (§ 5), so the
replaced sensor is no longer an input: a subtracted estimate stops being subtracted (no
feedback with the appliance's own estimate, and the signature it hid is in the curve again),
a relay's estimate gives way to the statistic, which keeps the relay measured with its
learned polarity, and the nested devices stay `nested`. Covered by `tests/test_energy_config.py`.

### 8.6 Learning an appliance from a measured device (#14)

A smart plug moved from appliance to appliance can teach each one its signature for good: while
it measures an appliance its power series is the ground truth of that appliance; once it is
gone, the appliance keeps being tracked from the whole-house curve with the learned signature.

**Who owns what.** The decision (which sensor teaches which appliance, since when) is the
user's, in the appliance's config subentry: `teacher: {entity_id, since}`, pushed with the
appliances (§ 8.2); a sensor teaches one appliance only. What is learned is the add-on's,
computed when asked from the stored days (`teaching.py`), so nothing new has to be kept in
sync: the ground truth of a day lives in its report (`ground_truth`) and follows the
retention of the summaries.

**Analysis** (`service.py`, `energy_config.derive`). A teaching sensor is **never
subtracted** while it teaches, whatever declares it (a sub-meter source of the appliance, a
device of the Energy dashboard, which gets the role `teacher`, or the settings): the
appliance stays in the residual exactly as it will be once the plug is gone, so what is
measured is what the user will get. The sensor is read with the other histories (its unit
scaled to W); after the analysis, each taught appliance's runs of the day (§ 4.10) are stored
in the report. A day analysed again (`POST /api/analyze`) while the sensor teaches gets a
ground truth too, from whatever history the recorder still holds.

**Status** (`GET /api/teaching`, `teaching.status`). The days whose ground truth has that
appliance and that sensor (and some covered time) are the learning days. From their runs,
`groundtruth.learn` gives the signature; `teaching.resolve` finds the registry signature it is
(steady or cycling: `nearest_signature`, the clustering's rule; multi-phase: the nearest
template within `cycle_distance`, an expected one without a template by its power). When the
registry has none yet, it is evaluated as the expected signature it would be, added to a copy
of the registry. A signature that belongs to another appliance (`appliance` set to another
key, or a label without appliance) is reported as `conflict`. The evaluation runs
`groundtruth.detections` and `evaluate` on each learning day, then merges them.

**Its own signature** (#207, add-on 0.59.0, integration 0.41.0). `nearest_signature` gives
the signature of the group nearest the learned power, whoever made it: for an appliance of
676 W, a cluster of short uses of 710 W that other appliances make every day. Linked on
*Finish*, it gave the appliance all their uses and their energy, and took their signature
out of the review. A registry signature is now the appliance's only when the learning days
show it (`teaching.judge`, on the evaluation above, where the plug says when the appliance
ran):

- `unproven`: the curve found none of the appliance's uses with it (`OWN_MIN_FOUND`, 1: a
  use of that signature while the plug says the appliance runs is the appliance; a state
  teacher still needs `STATE_MIN_FOUND`);
- `shared`: at least two of its uses are outside the appliance's runs (`OWN_MIN_OTHERS`) and
  they outnumber those inside: it is mostly other appliances', and nothing stored tells
  their uses from the appliance's (#205, § 4.8);
- not judged: a signature already the appliance's (`appliance`, or among its sources), an
  expected one nobody used yet (nothing to take from anyone), a multi-phase template (a
  shape, not a power), a small appliance (§ 4.16, its own bar).

The status gives `blocked: {reason, id}` (null otherwise); `apply` refuses with `shared`
(422, the signature's id) or `not_validated`, except with `force` (the benchmark). The
registry is not touched: the signature stays unnamed in the review, for the appliances that
make it. The appliance keeps its sensor: a plug goes back to being a sub-meter (*Stop
learning*), which measures it exactly; a connected appliance stays measured by its state.
The panel (`teachState`: blockers `shared` and `unproven`, after `conflict`) disables
*Finish* and says so under the figures (`teach_shared`, `teach_shared_state`,
`teach_unproven`). No Repairs issue and no review state change: nothing was decided for the
user. Limits: between one and two foreign uses, or as many foreign uses as its own, the
signature is linked.

**A held expected signature** (#210, add-on 0.60.0). With no registry signature near its
power, *Finish* creates an expected signature (below). An expected signature was taken by
the first cluster of its group within 12 % of its power (labelled signatures first, § 4.8),
whoever made it: the theft #207 stopped, deferred to the first night a cluster of that power
formed. That case is the common one of this path: the registry had no signature of that
power because the curve showed none of the appliance's uses on the learning days, so the
cluster that comes later is more likely the neighbours'. The signature `apply` creates is
now **held** (`held: {since}`, next to `expected`; not a multi-phase one, recognised by its
template, nor with `force`):

- **no use is matched to it** (`registry.Matcher` leaves the held signatures out,
  `registry.is_held`): the day reports, the live candidates and the appliance's energy do
  not get the uses of that power through it. The learning status and the self-test evaluate
  an expected signature in a copy of the registry, which is not held: their figures are
  unchanged;
- **a cluster takes its id only on proof** (`registry.update`, `_Hold`): the uses of the
  cluster are evaluated against the runs of the appliance the stored days know
  (`registry.known_runs`), inside the periods in which they are known, with the rule of the
  learning (`groundtruth.evaluate`, then `groundtruth.own_verdict`, the test of
  `teaching.judge`): `unproven` when none of the appliance's runs is found among them,
  `shared` when at least two are outside its runs and they outnumber those inside. A proven
  cluster takes the id, the name and the appliance as before (the signature is then an
  ordinary one: no `expected`, no `held`). Otherwise the cluster gets an id of its own
  (`short-700w-2`), **unnamed, in the review**, where the user can still give it to an
  appliance; the expected signature stays expected (kept while an appliance declares it,
  count 0) and says what was looked at: `held.candidate: {id, reason, uses, correct, false,
  found}` (the nearest cluster of its power; absent when there is none). The next nights the
  cluster keeps its own id, and the test is made again: a cluster shown later to be the
  appliance's takes the expected id, and the unnamed signature is merged into it.

**What is known of its runs, and for how long** (`known_runs(summaries, appliance,
entity_id)`). Nothing new is stored for a plug: the `ground_truth` of the learning days is in
the day summaries, under the appliance's key, and stays there after the teacher is removed,
as long as the summaries are kept (the registry clusters the uses of those same days, so a
use that can be in a cluster is on a day whose truth is still there). For an appliance
followed by its **operation state**, the runs go on being known after *Finish* (the state
stays a source of the appliance): each day's report now keeps them
(`known_loads[].intervals`, *Report fields*), and they count over the whole day, on the days the state
did not teach. `taught.entity_id` of the signature is the entity looked for. The cases:

- *plug, then removed*: only the learning days can show anything. A cluster of that power
  that forms afterwards has no use at a time the plug reported: `unproven`, for good. The
  appliance is then not tracked by that signature: the user names the cluster in the review
  if it is the appliance's, or keeps the plug as a sub-meter. A cluster that holds the
  learning days (Finish before the nightly update, days analysed late) is judged on them;
- *plug kept as a sub-meter*: the appliance is subtracted, whatever is left at that power is
  other appliances': `unproven`, never linked;
- *operation state*: its uses inside its runs are its own already (`own_uses`, #130), not
  activations, so a cluster of that power is made of uses outside its runs: `shared` from
  the second one.

An expected signature that is not marked `held` but belongs to an appliance whose runs the
stored days know (declared by hand before the appliance learned; recreated from the
appliance's sources in a registry rebuilt from scratch, `appliances.apply_to_registry`) is
treated the same way and marked on the first update. One declared by hand for an appliance
that never learned is still taken by the first cluster of its power: nothing is known of
when the appliance runs, and the user asked for it.

Limits: once bound, the signature is an ordinary one, and the uses of that power that come
later are its own (#205: the curve does not tell two appliances of one power apart); a
cluster with one use of the appliance and one foreign use, or as many of each, is bound
(the bars of #207); days stored before 0.60.0 have no `known_loads[].intervals` (an
operation state says nothing on them); once the learning days have left the summaries a held
signature can only be bound through an operation state.

**In the panel** (#212, add-on 0.61.0, integration 0.42.0). `GET /api/review` marks a
listed signature (proposed or waiting) that is the `held.candidate` of a held signature with
`held_by: {key, name, reason, uses, correct, false, found}` (`review.mark_held`: the
appliance of the held signature, its name from the declared appliances, else the label; the
night's verdict). The review card says so (§ 8.4 *The candidate of a held signature*). On the
learning card, a **caution** (`teachState(...).caution = "unbindable"`, `teach_unbindable`,
and `teach_finish_unbindable` in the *Finish* confirmation) when *Finish* would create a held
signature nothing can ever bind: learned from a plug (not an operation state, whose runs stay
known and whose *Finish* already needs its uses found, #142), not small nor multi-phase, no
registry signature near its power (`signature.in_registry` false) and none of its uses found
by the curve (`evaluation.found` 0). The learning days are then the only ones that can prove
a cluster, and they hold no use of it. It advises learning a few more days, or keeping the
plug as a sub-meter (*Stop learning*). A caution, not a blocker like `unproven` (§ above):
`unproven` blocks because linking would take a signature other appliances made; here *Finish*
takes nothing from anyone (no use is matched to a held signature) and leaves the user free to
name the cluster in the review, where it now says what it is.

**Finishing** (`POST /api/teaching`, `teaching.apply`; `energy_mapper/stop_teaching` with
`use`). The add-on returns the registry signature, or creates an **expected signature** from
the learned one (§ 8.2): labelled with the appliance and its key, the learned duration, on-time,
period and duty, and for a multi-phase one the learned template and cycle energy, plus
`taught: {entity_id, at}` and, for a steady or cycling one, `held` (above). A multi-phase one is then in `cycle_templates` at once (labelled),
so the next analyses recognise its cycles without waiting for three candidates; the nightly
update replaces the template by the cluster's when one forms. Refused when nothing was learned
(`not_learned`), below the step threshold (`not_recognisable`) or owned by another appliance
(`conflict`). The integration then, under the synchronisation lock, adds the signature source
(refused if another appliance has it), removes the teaching sensor's sub-meter source (the
plug goes away), clears the teacher and marks the appliance for a re-import, so the stored
days (analysed with the plug not subtracted) give its hourly statistic the signature's energy;
it pushes the appliances and records `validate` with the appliance's key. *Stop learning*
(without `use`) only clears the teacher: the sensor is subtracted again if it is still a
source.

**A small appliance** (#80, add-on 0.22.0+; `teaching.is_small`). An appliance under the
smallest step tracked was refused (`not_recognisable`). With the adaptive threshold on, one
that the curve can still show (`visible`, the floor being the measured noise of the curve,
§ 4.2: no fixed power) is learned as a small appliance (§ 4.16), experimentally:

- **each night** (`service._taught_watch`, `teaching.watch_of`), for a plug whose runs of the
  day are under the smallest step tracked, the analysis gets the runs with what the plug's
  readings say of their edges, and the template learned from the stored days **before** that
  day (none until the curve showed three runs). It gives back what the house curve showed of
  each run and what that template found (`report["taught"]`), which `teaching.attach` stores
  in the day's ground truth (`house` in each run, `detections`). The analysis itself is
  unchanged: the appliance's uses stay long small uses like the others;
- **the status** (`teaching.small_status`) learns the template from all the days and scores
  the rehearsals against the plug (`evaluate_small`, `merge_small`): every day is judged with
  a template that had not seen it. The uses counted are the runs of the usual power. A use is
  `found` when one detection is that use, each covering half of the other (a string of
  fragments, or a detection three times too long, does not find it; `covered` counts the
  uses half covered); a detection, inside the periods the plug reported, is `correct` when
  the plug's runs cover half of it; the detections' energy is split in what lies inside the
  plug's runs and outside them, against the plug's energy (`inside_ratio`, `outside_ratio`).
  `state`: `learning` (no template yet, or fewer rehearsed uses than the bar asks for),
  `unseen` (the curve showed fewer than half of at least six runs), `ready`, `unreliable`;
- **the bar** (`SMALL_BAR`): at least **5** rehearsed uses, **70 %** of them found and
  **80 %** of the detections right, the figures the issue proposed. Precision first: a wrong
  use puts another load's energy on the appliance, a missed one only leaves some of its own
  in the rest; and under five uses a rate says nothing (the self-test's `min_uses`). With one
  use a day the template exists after three days and the bar can be passed after eight;
- **Finish** (`teaching._apply_small`) is refused until the state is `ready`
  (`not_validated`). It then adds a signature of kind `small` of its own, `taught-<power>w`,
  labelled with the appliance, with `taught: {entity_id, at, template}` and the template's
  reactive power, searched for from the next analysis (§ 4.16). The stored days hold no use
  of it (they were rehearsals): its statistic starts with the next analysed day. Finishing
  again replaces the template. Under the bar, the card says to keep the plug as a sub-meter:
  *Stop learning*, and the plug is subtracted again.

Without the adaptive threshold nothing changes: the appliance is refused as before.

**Panel** (Appliances tab, `frontend/src/teaching.ts`, unit tested). Administrators get *Learn
from a plug* next to *Settings* on a card that is not learning (an add-on before 0.11.0: not
offered): a picker of the power sensors (`device_class: power` or a W/kW unit) not used by
another appliance, the appliance's own sub-meter sensors first and preselected, and a text
saying that the sensor stops being subtracted, *Start learning* / *Cancel*. A learning card
shows to every user "Learning from *sensor* · since *day*", the days and uses seen, the
learned signature (its provisional name, § 3, and the phases of a multi-phase one), what keeps
it from being finished (too low for the curve, owned by another appliance) and "Found from the
curve: 4 of 5 uses (recall 80 %), precision 100 %". Administrators get *Stop learning* and
*Finish* (disabled until a recognisable signature without conflict is learned), each with its
confirmation inside the card. Nothing changes before the confirmation. For a small
appliance (#80, `smallLines`) the card says that it is experimental, what the curve shows of
it (its on-step and off-step to the watt, how many uses were seen, its reactive power or that
none is read), what the searches of the days after found (uses, right detections, energy
found and energy that is not its own) and what to do: how many searched uses are still
needed, that it can be finished, or that the plug is better kept as a sub-meter (*Finish* is
disabled until the state is `ready`).

**Connected appliances** (#79). A connected appliance teaches from its operation state:
`teacher: {entity_id, since, mode: "state", on_states, phase_entity?, energy_entity?,
program_entity?}` (`appliances._teacher` checks it: the on-states are required, the counter is a
`sensor`). Nothing is hidden from the analysis (the appliance is already in the curve), so it
is not in the `teachers` option; `teacher_entities` adds its entities to the day's history
read, and `Context.energy_scales` the counter's unit (kWh, Wh, MWh). After the analysis,
`teaching.day_state_truth` keeps the runs of § 4.10 measured on the day's curve
(`residual_curve`: the other switched loads taken out, its own kept) in `ground_truth`, with
`mode: "state"` and, with a programme entity, `program_recorded` (whether the recorder held
any state of it that day: a `select` is often excluded). The status adds `mode`, the entities
and `program_recorded` (any learning day). Evaluation and resolution are those of a plug: the
appliance's state-driven switched load, if any, is transparent (§ 4.3), so its activations and
cycle candidates are still there to be found. `teaching.program_signatures` gives, on
*Finish*, the signatures of the other programmes of a multi-phase appliance (used at least
twice, with heating, template farther than the cycle distance from the learned one; resolved
in the registry, or expected signatures labelled with the appliance); the integration adds
them as sources too and validates them. A connected appliance's *Finish* keeps its sources
(its state stays its switched load; only a plug's sub-meter source is removed).

**Learning without a button** (#142, add-on 0.39.0, integration 0.31.0). An appliance followed
by an operation state has everything a state teacher needs, and nothing changes in what is
measured while it learns: asking for a press on *Learn from its state* only delayed the
signature. `Appliance.learns_from_state` gives the source to learn from: a non-variable
`sensor` switched load, of an appliance without a teacher, a sub-meter or a signature source,
whose `auto_learn` is not off. A **relay** is left alone: in step mode it claims its steps,
its power is its measured level, and a signature of it would only compete with its own source.
`coordinator._async_auto_learn` (each synchronisation, after the discovery) sets the teacher
`connected.state_teacher` proposes: the source's entity and on-states (else the running
options of the state), and the phase, counter (a `sensor`) and programme of its device that no
other appliance uses (never a run / pause / stop control, #169). A state teacher stored with
such a control as its programme (integration 0.31.0 to 0.33.0) forgets it at the next
synchronisation (`coordinator._async_drop_control_programs`): the learning goes on with its
`since`, on-states, phase and counter; a programme entity that is gone or has no options is
kept. No `since`: every stored day counts. It waits for an add-on that
measures whole runs (`AUTO_LEARN_MIN_ADDON`) and for the state to exist (a state created
later in the boot is found by the synchronisation at Home Assistant's start, #167), and does nothing for
a state the recorder does not keep (`learning_off: "not_recorded"` in `energy_mapper/appliances`,
which the card shows). `auto_learn: false` is written in the subentry when the user stops or
finishes a state teacher (never sent to the add-on): the learning is not started again behind
their back; *Learn from its state* still starts it.

*The stored days.* A teacher's ground truth is written when a day is analysed, so a teacher
that starts today would wait weeks. `service._backfill_state_truth` (first catch-up after a
state teacher appears, once per `key|entity`, remembered in the store's
`state_truth_backfilled`) reads the teacher's entities over each stored day (newest first,
within `backfill_days`, one history request a day, up to the lookahead), measures the runs on
the stored curve and on the next stored day's for the hours after midnight
(`teaching.ahead_curve` / `residual_curve`), and writes `ground_truth` in the stored report
without touching `generated_at`. It stops at the first day the recorder holds no state for.
The analysis itself is not run again.

*Whole runs.* While a state teacher exists the day's analysis keeps the residual curve of the
hours it read after the day (`AnalysisConfig.keep_ahead`, the report's transient `ahead` rows,
popped before the report is stored), and `day_state_truth(after=, until=)` measures the runs
of § 4.10 that end after midnight on it. `ground_truth[].until` says the truth was built that
way: `evaluate_days` then leaves out the detections that started before the day (they belong
to the run of the day before) and the `cut` runs.

*Finish.* A plug's teacher is validated by the state machine of § 4.16; a state's had no such
gate, and an automatic teacher would offer a signature nobody checked. `teaching.apply`
refuses (`not_validated`) a state teacher whose learned signature the curve found fewer than
`STATE_MIN_FOUND` (2) times; the status gives `min_found`, and the panel's `state_unfound`
blocker says the appliance stays measured by its state meanwhile. `force` passes, as for a
plug.

*What it gives on recorded days* (`tools/benchmark.py --learn-state`, two weeks of a real
installation). A dishwasher started in the evening: with the runs cut at midnight, 14 "uses"
of which half were tails and heads, 5 found; whole, 10 runs, all multi-phase with their two
2 kW heatings, a template learned from 6 of them (1.3 kWh a use), found 5 times out of 10 with
no false detection: *Finish* is offered. A heat-pump dryer (a slow 500 W): 7 runs of mixed
kinds (the house's other loads are in them), nothing recognisable, 0 found: it stays measured
by its state, which is the right answer. What was left for #130 (a run-mode load took
everything above the baseline during the run, another appliance's use included; two run-mode
loads that overlap each held the other's draw; an appliance finished this way has a state
source and a signature source whose energies must not be added) is settled since add-on
0.41.0 (§ 4.3, *Counted once*).

**Integration** (`connected.py`, pure, unit tested). `energy_mapper/connected_devices` lists
the devices having a `sensor` of the `enum` device class, from the entity registry (not
disabled, not diagnostic, not Energy Mapper's) and the states: per device the `enum` sensors
(*state* role; one whose options are all door words, `open` / `closed` / `locked`, is never
listed), its `select` entities (*program*), its energy counters and power sensors. The
proposal: the operation state is the `enum` already used by an appliance (with its on-states),
else the one whose options include a running word (`run`, `running`, `on`, `active`,
`working`, `in_progress`, `busy`), generic words of the entity id breaking ties; the phase
state another `enum` (most options; not one named like a programme); the programme a
`select` (or an `enum` named like one), the active or current one before the one selected for
the next start; an alert or event `enum` (all its options among `off`, `on`, `present`,
`confirmed`, `none`, `true`, `false`) is never proposed as the phase nor the programme, only
listed; nor is a run / pause / stop control (`is_operation`, integration 0.34.0+, #169): a
`select` or `enum` whose options are all among the operation words (`stop`, `stopped`, `run`,
`running`, `pause`, `paused`, `on`, `off`, `idle`, `standby`, `start`, `end`, `finished`,
case-insensitive) or among the operation state's own options, which leaves the programme empty
(a dryer whose control `select` repeats its state's `stop` / `run` / `pause`); the counter a
`total_increasing` energy sensor.
`recorded` comes from the recorder's entity filter (`get_instance(hass).entity_filter`; None
without a recorder). `energy_mapper/teach` with `mode: "state"` checks the entities exist,
the on-states and the counter's domain, refuses an add-on older than 0.14.0 (`not_supported`,
from the last health answer) and an entity used by another appliance (`already_linked`), and
with `name` instead of `appliance` creates the appliance (with `track`, its operation state as
a switched-load source with the on-states).

**Panel** (`frontend/src/connected.ts`, unit tested). *Learn from a connected appliance* at the
top of the *Appliances* card (administrators, add-on with teaching), and *Learn to recognise it
from its running state* on the card of an appliance tracked by a `sensor` switched load: a form inside the card with
the device (the appliance's own first), the name (a new appliance), the operation state and
its running states as check boxes (from the `enum` options), the phase state, energy counter
and programme (all optional, preselected from the proposal), *Also track it by its state*
(a new appliance), notes for the chosen entities the recorder does not keep ("one signature
for all programmes" for the programme) and for a flat power sensor of the device (from the
day's `flat_power_sensor` findings), a sentence saying what starts, *Start learning* /
*Cancel*. A learning card adds the energy of a use (by its counter, with the ratio, once it
counted enough), the phases with their power, the programmes seen, and the unrecorded
programme note; *Finish* and *Stop learning* have their own confirmation texts.

**For the nightly self-test (#15).** A connected appliance is not hidden by the self-test:
nothing subtracts it, so its learning status is already that evaluation (same functions,
every night over its learning days). It can reuse, unchanged: `groundtruth.runs_of` (the
truth of a hidden measured device), `detections` (what a day's analysis recognised as a
signature), `evaluate` / `merge_evaluations` (per day and over the window), `learn` (the
signature to look for), and from the add-on `teaching.day_truth` (the stored form, with the
key of the appliance), `truth_days`, `resolve` and `evaluate_days` (the evaluation of one
signature over stored days). It does (§ 8.7).

### 8.7 Nightly self-test (#15)

How well does the curve find an appliance it cannot see? A sub-meter answers it every night:
its device is measured exactly, and the analysis subtracts it. Hiding it in a copy of the
analysis puts its power back in the curve, as if it had no meter, while its readings still
tell when it really ran.

**When and what** (`service.py`, `selftest.py`, pure). After a pass, the newest day it analysed
(`catch_up`: the first day it stores, normally yesterday) is analysed again, in memory, for up
to `self_test_devices` devices (setting and add-on option, 0–10, default 1; 0 disables it).
`POST /api/analyze` does not run it. The candidates are the subtracted sub-meters that measure
(`SubmeterConfig.estimated` false: an estimate is not a truth), whatever declares them (Energy
dashboard, settings, an appliance's sub-meter source); a teaching sensor (§ 8.6) is not
subtracted, so it is already measured by its learning status. **Rotation**: the device whose
last test is the oldest first, never tested first, ties by entity id; a device already tested
on that day is not tested again. Deterministic, so one device per night visits every sub-meter
in turn.

**One test** (`selftest.hide_and_find`), reusing § 4.10 and § 8.6 unchanged:

1. The device's readings (scaled to W), from the histories already read for the day (no extra
   Home Assistant request), give its runs (`groundtruth.runs_of`) and the covered periods.
2. The signature to look for is `groundtruth.learn` on its runs of the day plus those of its
   previous tests (at most 200), so a device that did not run that day can still be looked
   for (its detections then count as false), and one day's odd use does not decide.
3. Nothing to look for: no run yet (`no_use`), or below the step threshold
   (`not_recognisable`). No hidden analysis is run then: the slot costs nothing.
4. Otherwise `analyze` runs on the same histories with `selftest.hidden_config` (a deep copy of
   the day's `AnalysisConfig` without that sub-meter; the peak reference and the cycle
   templates are those of the real analysis). The signature is **the one its own runs make**
   (#207, add-on 0.59.0+): a subtracted device never reaches the registry, so a signature the
   registry holds near its power was made by other appliances. `teaching.own_signature` builds
   the expected signature of what was learned (`new_signature`) in a **copy** of the registry
   where it stands for its neighbours (`teaching.neighbours`: the signatures of its group the
   clustering would merge it with, within 12 % of the smaller power), so a use of that power
   is matched to it as it would be in a house where the device has no meter. Only a signature
   of the device's own appliance (a plug kept after *Finish*), a multi-phase template
   (`teaching.resolve`) or a taught small one is taken from the registry.
5. `teaching.evaluate_days(real=)` compares the hidden day with **the real one**. What the
   real analysis gives that signature too is there with the device subtracted: other
   appliances of the same power. Those uses are counted apart (`others`, § 4.10), not as
   wrong detections of the device nor in its detected energy. The precision is then the
   share of right detections among the uses that hiding the device adds; recall and the
   uses found are unchanged.

**Never changes the real analysis.** The real report is stored before the self-test starts,
the hidden report is never stored, the registry is only read (copied when a signature is
added), and the statistics come from the stored reports only. Any failure is logged and costs
the test only (`_self_test_safely`). Cost: one more `analyze` of the day per tested device (as long
as the day's own analysis), nothing for a device that cannot be seen.

**Storage** (`self_test.json`, `{version: 1, tests: [...]}`): per test `{day, entity_id, name,
appliance (the key of an appliance with this sub-meter source), at, status (tested | no_use |
not_recognisable), runs, covered_s, learned, signature: {id, kind, band, power_w, label,
in_registry, neighbours? (the registry signatures of that power: `[{id, label, power_w}]`)},
evaluation (with `others` and `others_kwh` since add-on 0.59.0)}`. A test of the same device and day replaces the old one; tests
older than 60 days are dropped when the next one is stored, and `GET /api/self_test` only
reads the window.

**Summary** (`selftest.summary`, `GET /api/self_test`): per device, the merged evaluation of
its `tested` nights. `rate` is its recall, "found again X % of the time", once it has at least
5 true uses (`min_uses`); before that the `state` is `not_enough_data` and `rate` is null,
never a misleading 0 %. `trend`: the recall of the newer half of the tests against the older
half, `up` / `down` from 10 points, else `stable`; null while either half has fewer than 3
uses. Devices are sorted by name. `others` (#207): the uses of the device's power that are
other appliances', over its tested nights, and `own_share` = right detections / (detections
+ others), null without any: of the uses of that power, the share that is the device's, that
is what a signature of that power would be worth if the device had no meter (the figure the
precision used to be). Tests stored before add-on 0.59.0 have no `others`: their detections
count as before until they leave the window.

**Integration**: `energy_mapper/self_test` relays it for every user, with `supported: false`
for an add-on before 0.11.0. The options flow has the setting in *Analysis and storage*
(*Self-test: measured devices per night*; stored only when it differs from the add-on's
default, so an older add-on that does not know it never receives it unless the user sets it).

**Panel** (Appliances tab, every user; `frontend/src/selftest.ts`, unit tested): a *Self-test*
card between the appliance cards and *All signatures*, shown once a device was tested. A hint
says what the test does and over how many days (and that it is switched off, when it is). One
line per device, by friendly name: the rate on the right (green from 80 %, orange from 50 %,
red below), "Found again 83 % of the time" with the trend (↗ Improving, → Stable, ↘ Getting
worse), then "6 tests · 10 of 12 uses · precision 90 % · energy 97 %", and since integration
0.41.0, when other appliances draw the same power (`others`), "· 18 other uses of the same
power (other appliances)", also on a device without a rate yet. A device without enough
uses shows "Not enough data yet (2 of 5 uses)" and no rate; one below the step threshold "Too
low for the whole-house curve (90 W)"; one that never ran "No use seen yet".

**A taught small appliance** (#80, add-on 0.22.0+). A device under the step threshold is
`not_recognisable` and is not hidden, unless it is the plug that taught a small appliance
(the registry has a signature whose `taught.entity_id` is that sensor, or whose appliance is
the device's): the hidden day is then analysed with the template like any other day, and the
uses it found are scored against the plug as those of any signature. Keeping the plug as a
sub-meter after *Finish* is how the taught signature stays checked: once the plug is
unplugged nothing tells the truth any more.

**Left for later**: a self-test for the switched loads (hide the relay, look for its steps),
several nights' hidden reports to measure the signatures the registry would learn for the
device (today the signature comes from its own runs), and a test of the teaching sensors with
the same card.

### 8.8 Live view service (#17)

The engine side is § 4.11. This is what runs it, only while someone watches (phase 1 of #17,
the proposal's option A: in the add-on, not in the panel, so that what the user labels is what
the night sees).

```mermaid
sequenceDiagram
  participant P as Panel (Live tab)
  participant I as Integration (LiveHub)
  participant A as Add-on (LiveService)
  participant H as Home Assistant
  P->>I: energy_mapper/live/subscribe
  I->>A: GET /api/live (no since)
  A->>H: snapshot (config), subscribe_entities, history (15 min)
  A-->>I: snapshot (reset)
  I-->>P: snapshot
  loop while a panel is subscribed
    H-->>A: state changes
    I->>A: GET /api/live?since=seq (answers when something is new, 25 s at most)
    A-->>I: new samples, changed events, now
    I-->>P: update
  end
  P->>I: unsubscribe (last panel)
  Note over A: no request for 2 min: unsubscribe, free the buffers
```

**Add-on** (`live_service.py`). `LiveService.poll` is `GET /api/live`; every call is also the
"someone watches" signal. The first one starts the `live` thread (`_Session`):

1. `Analyzer.live_config()`: one Home Assistant snapshot (Energy dashboard, states, entity
   registry), `derive()` with the effective options, the learned power of the switched loads:
   the `AnalysisConfig` of the night, without the candidate lists. A `LiveDetector` with the
   stored registry and the local hour of Home Assistant's time zone.
2. `HAClient.subscribe_states(det.entities)`: `subscribe_entities` filtered on the meters,
   sub-meters and switched loads, on its own websocket connection (`ws_client.WebSocket`,
   whose `recv_text(timeout)` returns None without losing a frame received in part). Only
   state changes count (`"s"` with `"lc"`, `ha_client.entity_changes`), as in the recorder
   history the night reads.
3. The recorder history of the last 15 minutes (`history`, the night's request), pushed in
   time order. A reading is pushed once: one not newer than the last pushed for its entity is
   dropped (the subscription's first message and the history overlap).
4. Then a loop: the next message (with a timeout up to the next round), pushed; about once a
   second a round `advance(now − 5 s)` (PV and grid are not reported together), published;
   every 10 s `rerank(now)` and a check of the configuration; a ping every 30 s.

**Publishing.** Each round that has new samples, changed events or a changed "now" summary
takes a new **sequence number**. `seq` starts at the add-on's start time in milliseconds and
only increases, so a `since` from another process or session is older than the running
session (`session`: the seq it started at) and gets a snapshot (`reset: true`), as does a
`since` above the current seq. The service keeps the curve of the last 15 minutes (each
sample with its seq: `[ts, house W, residual W]`), the events the detector still holds (each
`LiveEvent.to_dict()` plus its last `seq` and `steps`; event ids continue across sessions,
`LiveDetector(first_event_id)`), and the "now" summary (last sample, sub-meters with their
appliance key, switched loads and their state, running event ids, unexplained power). A
snapshot gives all of it but the cancelled events; an answer to `since` the samples and the
events with a larger seq. A long-poll answers at once when the seq is past `since`, else
waits on a condition until the next publication or `wait` (25 s at most): the same seq and
empty lists. Events leave the detector (and the service) 15 minutes after they ended
(`pairer.prune`); the panel keeps its own feed.

**Lifecycle.**

| Situation | Behaviour |
|---|---|
| No request for 2 min (`IDLE_S`) | Unsubscribes, frees curve, events and readings: `state: idle`. The next request starts a new session (snapshot) |
| Home Assistant connection lost, or silent for 75 s despite the pings | Reconnects (1, 2, 5, 10, 30 s), then reads the history from the last reading (at most 15 min) and pushes what is newer |
| Registry written (nightly update, review decision, expected signature, teaching) | `ReportStore.registry_version` changed: `set_registry`, then every running event ranked again |
| Settings or appliances' sources changed (`Analyzer.live_options()`) | A new session (the meters may have changed): snapshot with `reset` |
| Processing lags > 30 s | `overloaded`: logged, the thread stops, no restart for 5 min (`retry_at`). The lag is the delay of the freshest reading of a round (state time to handling, minus the smallest delay seen: the clock offset with Home Assistant), or the round's own duration |
| Start fails (Home Assistant down, no grid meter) | `error` (`ha_error`, `no_grid`, `internal`), retried by the next request after 30 s |
| `live_view: false` | `disabled`: nothing starts |

**Guided requests** (`LiveService.guided`, `POST /api/live/guided`, #129, add-on 0.31.0+).
The panel's guided mode (§ 8.10) tells what the user did; the engine side is § 4.11, 6.
`arm` (about to switch `name` on), `on` (`event_id` is the appliance: `LiveDetector.guide`),
`reject`, `off` (the user says it is off: `guided_off` at the service's clock), `stop` (the
stop is `t_off`: `guided_stop`), `end` (`outcome`). `off` and `stop` imply `on`. The answer
is the use: `{"event_id", "baseline_w", "said_off", "until", "stopped", "how", "stop",
"settled", "best", "level_w", "wait_s"}`. `wait_s` is what is left of `until` + the delay of
the samples (5 s) + a margin (5 s): the panel asks `off` again then, and gets the verdict
even if the meter has gone silent (`guided_verdict`: the service's clock decides). A request
runs on the HTTP thread: it takes the detector's lock (`_det_lock`, which the live thread
holds for each reading pushed and each round) and publishes the events it changed under a
new seq, so a stop found or given reaches every subscriber as any event update. The search
itself runs in the live thread's rounds (`LiveDetector._process`), only while a use is
followed. A guided request is not a "someone watches" signal and never starts the view; the
use dies with the session. **Log**: every line of `guided_log` is written at INFO level as
`guided mode «name»: …` (the name and the outcome are free text from the panel: capped at
100 characters and put on one line by the endpoint), so the add-on's log explains a stop
that was not seen: the event taken and its baseline, the confirmation, the user's word, the
stop found and by which rule (with the levels), or the readings looked at and the largest
drop when none was.

The thread never takes the analysis lock: the nightly analysis is never affected. Cost: zero
without a viewer; one snapshot and a 15-minute history request per session; then a fraction of a
millisecond per round (a 2 s meter on a desktop: median 0.2 ms, 99th percentile 0.6 ms) (`GET /api/live/stats`:
`process_ms` median and 99th percentile, `readings_per_s`, `lag_s`, buffer sizes).

**Integration** (`live.py`). One `LiveHub` per entry (`runtime_data.live`). The websocket
command `energy_mapper/live/subscribe` (every user, read-only) adds a subscriber; the hub
long-polls the add-on (timeout 40 s) only while it has one, keeps a merged copy (curve trimmed
to `history_s`, events by id without the cancelled ones and those ended before the curve, the
last "now") and sends:

| Message | When |
|---|---|
| `{"type": "snapshot", "available": true, "seq", "session", "history_s", "threshold_w", "night_threshold_w", "time_zone", "curve", "events", "now"}` | To a new subscriber at once (the merged copy), and to all when the add-on answers `reset` |
| `{"type": "update", "seq", "curve", "events", "now"}` | New samples, events that appeared or changed (whole), the "now" summary; not sent when nothing changed |
| `{"type": "status", "available": false, "reason", ...}` | `disabled`, `starting`, `overloaded` (`retry_at`), `error` (`error`, `retry_at`), `addon_unavailable` (`message`), `addon_too_old` (`min_version`: 0.12.0, `addon_version`: from the add-on's 404 on `/api/live`), `not_loaded` (the entry unloads); sent once per change |

After a status the hub polls again without `since` (`starting` at once, `addon_unavailable`
after 2, 5, 10, 30 s, `error` 30 s, `overloaded` and `disabled` 60 s, `addon_too_old` 5 min).
When the last subscriber leaves, the poll is cancelled; the add-on stops 2 minutes later.

**Tests.** Add-on (`tests/test_live_service.py`, a fake subscription feeding states with a
fake clock): the first request starts and replays 15 minutes (an appliance already on is an
event); long-poll seq semantics (waits, answers once, an updated event comes back whole with
a new seq, an old `since` gets a diff, a future one a snapshot); idle stop frees everything
and a new session gives a snapshot; an add-on restart replays the history; reconnection
fills the gap without duplicates; the kill switch; self-protection and its pause; a failed
start; a new registry ranks again; a configuration change starts a new session; the frame
kept across a `recv_text` timeout; the guided requests (a stop in stages found, published
and logged, its half steps opening no line; no clear stop, the wait, the verdict by the
service's clock, a stop given by hand and its refusal; reject and end logged; the endpoint's
validation and errors; no session). Integration (`tests_integration/test_live.py`, a fake
long-polling add-on): snapshot then updates, a non-admin subscriber joining gets the merged
snapshot, a cancelled event leaves it, a reset, unsubscribing stops the poll, every status
reason, an add-on too old, not loaded, unload. `tests_integration/test_live_guided.py`: the
relay of each action, the schema, the admin check, the add-on's errors, an add-on too old
(by its version, or by its bare 404).

### 8.9 Labelled examples (#17)

Phase 1 of #17, part 3: what a label in the live view (§ 8.8) does. A **labelled example** is
one use of an appliance the user pointed at: `{"t_on", "t_off" (null until the stop is known),
"power_w", "source": "live" | "guided", "created", "signature_id"? (the signature named at the
time), "live"? ({"id", "session"} of the live event while it is open)}`. It is a tiny ground
truth, like the runs of a teaching plug (§ 8.6), and it is used with the same tools.

**Storage.** In the appliance's subentry (`data.examples`), so in every Home Assistant backup,
deleted with the appliance (kept with the signature when it is sent back to review, § 8.3); at most 20 per appliance (`appliances.add_example`: the same use
labelled again, within a second, replaces it; over 20 the oldest `live` one goes first, the
`guided` ones last); a merge keeps the examples of both appliances. Pushed with the appliance
(`PUT /api/appliances`; the add-on validates them, `appliances._example`). They are not part of
the analysis options (`derive_options`), so a label never restarts the live session.

**Websocket `energy_mapper/live/label`** (admin only, `labels.py`). The use comes from the live
event (`event_id` and `session`: `GET /api/live/event`, the add-on's `LiveService.event`
accessor, under its lock) and/or explicit `t_on`, `t_off` (null: open), `power_w` (the guided
mode); explicit fields win, and are enough when the event is gone (`not_found`,
`session_ended`). An event's stop counts once it stopped (`running` false); its power is
`power_w` (a session's median step); a session (`event.session`) makes a cycling signature. An
event whose switch-on was not seen (`delta_w` < 0) or a cancelled one is refused
(`invalid_event`). The target reuses the paths of the review and of the appliances:

| `target` | Parameters | Effect | `effect` |
|---|---|---|---|
| `signature` | `signature_id`, `name`, `entity_id`?, `on_states`? | An unnamed registry signature is named: the review's *validate*, creating the appliance with the example (`async_validate`) | `signature_named` (`signature.past_uses`: its `count`) |
| | | The signature already belongs to an appliance: the example is added to that one | `example_added`, `confirmed: true` |
| `appliance` | `appliance` (key), `signature_id`? | Adds the example. With an unnamed signature: it joins the appliance's sources (`async_merge_signature`, #43, the review's *validate*; its stored days are imported again). One of the appliance's own: a confirmation. One of another appliance ("No, it is..."): only the example; `other_appliance` | `signature_merged` / `example_added` |
| `new` | `name`, `track`: `curve` (default) | Whole use (start and stop) of at least 50 W: `POST /api/signatures` (`signature_group`: steady in the use's duration band, or cycling for a session) gives an unnamed signature at that power or a new expected one, then *validate* with the example. Open use: an appliance without source (key `appliance:<slug of the name>`) and the open example; its signature follows when the stop arrives or at night. A signature of another appliance at that power: `conflict` | `appliance_created` (`signature.created: true`, or no signature yet) / `signature_named` (an existing one) |
| | `track`: `switch` / `sensor`, `entity_id`, `on_states`? | An appliance with that entity source (`entity_source`: a switch, an `enum` sensor, or a power sensor as a sub-meter) and the example; `already_linked` when another appliance has it | `appliance_created` |
| | `track`: `teacher`, `entity_id` | An appliance taught by that power sensor (§ 8.6), without source yet | `appliance_created` |
| `ignore` | `signature_id` | "Never propose this again": the review's *ignore* decision, no example | `signature_ignored` |

The answer: `{"effect", "appliance": {"key", "name", "sources", "teacher", "examples": <count>}
| null, "signature": {"id", "kind", "band", "power_w", "past_uses", "created"} | null,
"example": <as stored> | null, "open": <stop not known yet>, "confirmed", "other_appliance":
{"key", "name"} | null}`. Errors: `invalid_format`, `invalid_event`, `not_found` (signature,
appliance or event), `session_ended`, `already_linked`, `conflict`, `addon_unavailable`.

**Completion when the stop arrives.** `LiveHub` tells the coordinator the events of each answer
(`on_events` → `async_live_events`). An open example whose `live` reference is an event that
stopped is completed (`t_off`, `power_w`; `live` removed); a cancelled one is dropped. An
appliance created without a source (`awaits_signature`) then gets the signature of the whole use
(`async_track_in_curve`: `POST /api/signatures`, then `async_merge_signature`). Without a panel
open (no live poll), the night completes it.

**At night** (`examples.py` in the add-on, `GET /api/examples`, computed from the stored day
summaries, so after each nightly analysis):

1. *Find*: the activation of the example's day that overlaps it by at least half of the shorter
   (`groundtruth.matches`, the evaluation rule of § 4.10), the largest overlap first; an open
   example: the activation that starts within 30 s of `t_on`. Its registry signature:
   `Matcher.match`.
2. *Link*: an appliance with no signature the analysis has seen (none, or only expected ones,
   `count` 0) and not measured by a switch or a sensor gets `link`: the signature most examples
   were found as (ties: the most recent), with `replace` = its expected signature sources; one
   that belongs to another appliance is a `conflict` instead (`teaching.owner_of`).
3. *Refine*: the integration, after each synchronisation (`_async_apply_examples`, outside the
   synchronisation lock), applies `link` through `async_merge_signature` (dropping `replace`,
   completing the open examples with the activation's end and power), so the review records
   *validate* and the push gives the signature the appliance's label (`apply_to_registry`): the
   registry matches it first from then on.
4. *Measure*: each example is `found` (one of the appliance's signatures, the linked one
   included), `other` (another signature: `owner`, and `disagreement` lists them: contradicting
   examples) or `pending` with a `reason` (`day_not_analysed`, `day_missing`, `no_activation`,
   `small_untracked`, `too_small`, `not_in_registry`, `measured`). `found` of `total` is the
   recognition shown on the appliance's card (`examples_status` in `energy_mapper/appliances`).

**Under the step threshold** (#100, add-on 0.18.2). An example with no activation and a power
under `smallest_step_w()` is not tracked; what the curve can show of it is said from the
measured noise, as for teaching and the self-test (§ 4.2, "Too low for the whole-house
curve"). `examples.resolve` / `status` take `visible_w` (`Analyzer.visible_w`, the median
`quality.meters.visible_w` of the last 14 summaries): at or above it the reason is
`small_untracked`, under it `too_small`, and `too_small` too while it is None (no report has
the figure yet: the former verdict). With the adaptive threshold, the day's `small_uses` are
searched with the rule of *Find* (`find_activation(..., field="small_uses")`): a small use that
is the example is the curve showing it, so the reason is `small_untracked` whatever
`visible_w` says (a median of other days), and the item carries it in `small_use`
(`{day, start, end, power_w}`). The example stays `pending` and takes no part in the votes:
small uses do not reach the registry. Not done: finding an example again in the runs of a
`cold` signature (§ 4.13), which would make it `found` and link the appliance; it needs the
votes and the link to know the kind, and is left for a follow-up.

**Panel** (`frontend/src/examples.ts`, unit tested). `exampleLines` gives the appliance card
(Appliances tab, every user) one line for its pending examples `small_untracked` ("Labelled
example at 70 W: the whole-house curve shows it, but appliances this small are not tracked
yet.") and one for those `too_small` ("… too low for the whole-house curve, it cannot be
tracked from it."), each with the median power of its examples, singular or plural, in the
words of the teaching lines (§ 8.6). A reason the panel does not know (an older add-on never
sends `small_untracked`) gives no line.

**Tests.** Add-on (`tests/test_examples.py`): validation; find by overlap and by start;
found, linked, an expected signature replaced, a conflict, contradicting examples, the majority,
every pending reason, under the threshold the three cases of the noise (at or above it, under
it, not measured yet) and the small use of the day that is the example, the endpoint reading the
noise from the stored reports, a measured appliance; end to end on synthetic days (examples a few seconds
off, one open: all found, the toaster's signature linked with all its past uses, labelled after
`apply_to_registry`, kept by the next night); the endpoints; the live event accessor
(`tests/test_live_service.py`). Integration (`tests_integration/test_live_label.py`): every
target and effect, the guided mode's explicit times, an open new appliance completed by its stop
through `async_live_events` (and through `LiveHub`), a cancelled event, entity tracks and their
refusals, errors and the admin check, the night's link applied from `GET /api/examples`, merges
keeping the examples, the bound of 20.

### 8.10 The Live tab (#17)

Phase 1 of #17, part 4: the panel side of the live view (§ 8.8) and of the labels (§ 8.9).
The tab is its own element (`frontend/src/live-view.ts`, `energy-mapper-live`), rendered by
the panel only while the tab is shown: it subscribes to `energy_mapper/live/subscribe`
(`hass.connection.subscribeMessage`) when it is connected and the page is visible, and
unsubscribes when it is removed (another tab, the panel closed) or the page is hidden
(`visibilitychange`). The tab label carries a pulsing dot while the stream is up
(`live-state` event; no animation with `prefers-reduced-motion`). Every user sees the tab;
labelling and the guided mode are for administrators (`live/label` is admin only).

**The stream in the panel** (`frontend/src/live.ts`, unit tested). `applyMessage` folds the
messages into a store: a `snapshot` replaces the curve and the "now" summary and adds its
events, each tagged with the live session it came from (`stream`, sent back when labelling);
events that ran or were provisional and are missing from a new snapshot are dropped. An
`update` appends its samples (the curve is trimmed to `history_s`) and replaces each event it
carries unless the panel holds a newer `seq`; a `cancelled` event disappears. A `status` keeps
the feed (it can still be labelled by its times) but forgets the curve and what runs. Ended
events stay in the feed for an hour (`FEED_KEEP_S`), longer than the integration keeps them
(15 min). The panel's clock follows the stream's (`clockOffset`: the newest sample is "now"),
so relative times and the guided mode do not depend on the browser's clock.

**Screens** (as the validated mock-ups, top to bottom; on a phone the cards stack, *Now* and
the guided mode above the feed, *Good to know* last):

| Card | Content |
|---|---|
| Curve | The house power of the last 15 minutes (ECharts, `live-chart.ts`: the house as a step line with its area, the unidentified power, `residual_w`, as a grey area) and a marker on each switch-on: "?" to label (warning colour), "✓" known or labelled (success colour). A click on a marker opens the labelling of its event (or focuses its line). Legend under the chart |
| Now | `now.house_w` in large type; the running events (newest first) with their best candidate, "Looks like…" or "Unknown, +850 W" (dashed dot until named), the sub-meters drawing power, the switches that are on, and "Background and not identified" (`unidentified_w`); a split bar of those powers |
| What just happened | One line per event, newest first: the step, a title (the best candidate's name, "Looks like “2 kW appliance, ~15 min”" for an unnamed signature, "Unknown"; "X: stopped" for an off-step whose switch-on was not seen), a tag (*new*, *seen before*, *known*, *labelled by you*), when ("20 s ago", the clock time after an hour), then *running for* / *ran for* / *switches on and off (8 times in 6 min)*, the recognition score, *provisional* (greyed) and *the solar output moved*. Chips *All* / *To label (n)*. Administrators get **It's…**, **Ignore** (hides the line in this panel only) and, when the best candidate is an unnamed signature, a "⋯" menu **Never propose this again** (`target: "ignore"`) |
| I'm switching an appliance on | The guided mode (below), administrators |
| Good to know | The limits: cycles seen by their first phase, two appliances in the same second, below the threshold, only while the panel is open |

Steps below `threshold_w` are not in the stream (the add-on's pairer opens no event for a
`small` provisional step), so the feed has no greyed "below the threshold" lines; the footer
and *Good to know* say it instead.

**Lines and words** (`frontend/src/live-feed.ts`, unit tested). The best candidate is the first
one of confidence *maybe* or better. A candidate is *named* when it has an appliance or a label
(from the event or from the registry); its name is the appliance's, the label, the switch's
friendly name, or the provisional name of the registry signature (§ 3, `names.ts`). Its
structured `reason` is put in words: *Appliance already named* / *Seen 23 times, without a
name* (the registry's `count`), *not recognised at night yet* (`expected`), *same power
(2.1 kW)* (`distance` ≤ 0.5) or *usually 1.1 kW*, *usually at this time* (`usual_hour`), *3.5
times a week* (`per_week`), *the solar output moved at the same time*; a switch: *Water heater
relay changed 4 s before/after*.

**Inline labelling** (under the line, one at a time): a mini zoom of the house curve around the
event (a step path, the event's span shaded), what is known about it, the candidates as toggle
buttons with their reason and a score bar, a name field (with the existing appliances as
suggestions) and quick picks of frequent names for that power (`appliance-names.ts`: a small
static English and French list per power band, without the names already taken), *How to track
it* (curve, switch, power sensor, with Home Assistant's entity picker when needed), a sentence
saying what saving will do, then **Save** and the errors. The plan (`labelPlan`): a picked
candidate that belongs to an appliance → `target: "appliance"` (with its `signature_id`); a
picked unnamed signature → `target: "signature"` with the name typed (an existing appliance's
name instead: merged into it); a switch without appliance → `new` tracked by it; nothing picked
→ the typed name is an existing appliance (`appliance`) or a `new` one with its track. The
message carries `event_id`, `session` and the event's `t_on`, `power_w` (and `t_off` once it
stopped), so a label still works after the live session ended. After saving, the line becomes
*labelled by you* and shows the sentence built from the answer's `effect` (`resultEffect`), and
the panel reloads the appliances, the registry and the review.

**Guided mode** (`frontend/src/guided.ts`, a pure state machine, unit tested): *Which
appliance?* (a name; an existing appliance's name adds to it) → **I'm switching it on** (the
stream's time is noted) → *Switch it on now*, waiting up to 2 minutes for a switch-on dated
after the click (3 s of slack) → *Detected: +850 W at 14:32:05, is it?* **Yes** / **Not it,
keep waiting** (that event is not proposed again, a minute more at least) → *Switch it off
whenever you like*, until the event stops, **It is off** or **Finish without the stop** (after
30 minutes the switch-on alone is kept) → saved: `live/label` with `source: "guided"`, `target: "new"`
(tracked in the curve) or `"appliance"`, the event and its explicit times → the sentence of the
`effect`, **Learn another appliance**. Two switch-ons within 10 s are both offered (*Two steps at
once*: pick one, or *Neither*); a proposed step that is cancelled goes back to waiting. With no
step, a rise of the house curve between 30 % and 100 % of the threshold that applies now (the
night threshold when `night_threshold_w` is set and `now.pv_quiet`; median of the samples
after the click against the 15 s before) shows **Too weak** after 30 s, with the advice of a
measuring plug (#14); otherwise **Nothing detected** after 2 minutes; both offer *Try again*.
If the panel closes while the appliance runs, its switch-on is saved (open example).

**The stop in the guided mode** (#129, integration 0.26.0+ with add-on 0.31.0+). The panel
tells the add-on each thing the user does (`energy_mapper/live/guided`: `arm` on *I'm
switching it on*, `on` on *Yes*, `reject`, `end` with the outcome; failures are ignored: with
an older add-on the mode works on what the stream shows). From `on`, the add-on also closes
the event when the house level is back to its baseline (§ 4.11, 6), and the stream brings
that stop as any other. **It is off** (`guidedSaidOff`) goes to *Looking for the stop*: `off`
is sent, the answer's `wait_s` (10 to 300 s; 45 s without an answer) sets the deadline shown
as a countdown. A stop found arrives with the stream and saves. At the deadline
(`guidedTick`), or as soon as the add-on answers `settled`, the mode never waits on: *No
clear stop seen*, with `off` asked once more for the verdict (`guidedVerdict`), the house
curve from a minute before the switch-on to now (`zoomDrawing`, the use shaded up to the
drop proposed) and four ways out: **Yes, it stopped at 14:41:10** when the add-on proposes a
drop (*Use the power drop at 14:41:10 (310 W)?*), a time field and **Use this time**
(`stopTimeFromInput`: a wall-clock time in Home Assistant's time zone, the first one after
the switch-on, not in the future), **Finish without the stop**, **Cancel**. A stop given
(`guidedStopAt`) is sent as `stop` (the add-on closes the event there) and saved with its
explicit `t_off` in `live/label`, which is enough when the add-on could not be told. The
question stays as long as the user does not answer; a stop that still arrives (a slow meter)
saves. Unit tests (`frontend/test/guided.test.ts`): the bounded wait and the add-on's
`wait_s`, answers that change nothing (none, another event's, already stopped), the stop
arriving with the stream, the deadline, the verdict and its drop, taking it, refusing a time
before the switch-on or in the future, finishing without, a cancelled event, typed times
(time zones, seconds or not, over midnight, not a time).

Every status reason of the stream has its message (`statusView`): *connecting*, *disabled*
(the `live_view` option), *starting*, *overloaded* (with `retry_at`), *error*,
*addon_unavailable*, *addon_too_old* (with `min_version` and the installed version) and
*not_loaded*; with nothing to show, the tab holds only that message and *Good to know*.

**Dev harness.** `frontend/dev/index.html` simulates the stream with invented data: a snapshot
of 15 minutes (an unnamed appliance running, a named one that ran, a hob in cycles, a fresh
+850 W switch-on), then an update every 2 seconds with appliances starting at random (a
spike that is cancelled among them); the dev bar picks the status (`live=`), turns the random
appliances off (`random=0`) and adds a +850 W switch-on, its stop, a +180 W rise (too weak) or
two switch-ons at once, to try the guided mode. `live/label` answers in memory, and
`live/guided` fakes the add-on's search: the first *It is off* asks to wait 12 s, the next
answer is `settled` with a drop to propose, and a stop given closes the event.

### 8.11 Benchmark on real history (`tools/benchmark.py`, #84)

The figures of § 4 come from synthetic households. On a real installation, the sub-meters are
a ground truth: `tools/benchmark.py` (standard library, outside the add-on image) replays an
export of raw history through `nilm_core` and runs the self-test of § 8.7 for **every**
measured device on **every** day, so that a change of the engine can be measured before and
after.

- **Input**: the CSV export of `tools/replay_csv.py`, or a folder of `.json` / `.json.gz`
  files `{entity_id: [[timestamp, state], ...]}`; the meters, sub-meters, estimates, switched
  loads, unit factors and thresholds are options. Such exports stay **outside the
  repository**. Days are the whole local days of the export (`--tz`).
- **Real analysis**: each day is analysed with every sub-meter subtracted, on **the window the
  service analyses it on** (`service._run_day`): its 3 hours of context before the day and
  nothing after its end (#115), but the 4 h 20 the cycles and the blocks of variable power
  alone read (#131, § 4.9, and #163, § 4.17: `ahead`,
  as the service gives it; a recognised cycle that runs through midnight is in the
  activations of its two days and is counted once). The tool used to add half an hour on each side; a load that
  runs across midnight was then closed in the benchmark and not in the service, which on one
  day of the reference installation changed the pairing of the whole evening. The benchmark
  moved, not the service: giving the service a margin after midnight would change every
  report of every installation, for a gain that was not measured. A registry is built from
  those days.
- **The installation's configuration** (#115). The figures mean something for an installation
  only with the configuration its add-on has, in particular the switched loads **followed by
  a state** (`--switch sensor.<state>=run`): the level of the long small uses is unknown
  while they draw (§ 4.14). `--from-report FILE` takes the meters, the measured and estimated
  devices (the `tracked` of its `config` block whose role is `submeter` or `estimated`) and
  the switched loads (its `known_loads`, with the state in which each consumes) from a daily
  report of the service (`GET /api/report/<day>`); a meter given on the command line wins,
  devices and loads given there are added. The thresholds and the options are still given by
  hand: the report does not carry them. A device the add-on no longer reads (role
  `unavailable`) is not a sub-meter, as in the service.
- **Hide and find**: for each measured device (`selftest.candidates`: not the estimates), its
  runs of each day (`groundtruth.runs_of`), then `selftest.hide_and_find` with the runs of the
  **other** days as the previous ones: the signature looked for is the one a perfect teacher
  would give. Per device, the merged evaluation of its days (`merge_evaluations`): uses,
  found, detections, precision, recall, energy ratio. A device with no use on a day still
  counts that day's detections as false. The day's real report is given as `real` (#207):
  the uses of the device's signature that are there with its meter subtracted are the
  `others` column, not detections. On the reference installation (15 days, add-on
  configuration; before → after): a 676 W plug with five runs, 4 right detections of 23
  (17 %) → 4 of 5 (80 %) and 18 others; a 676 W plug with one run the curve does not show,
  0 of 18 and "661 %" of its energy → no detection, 18 others; a 936 W pump, 13 of 14 → 13
  of 13 and 1 other. Uses, uses found and the registry-free score are the same.
- **Below the threshold**: a device the analysis does not track (`learned.recognisable`
  false) is `below_threshold`: its uses and energy are counted, none found, so that a lower
  threshold (`--threshold`, `--night-threshold`) or a later detector shows its gain.
- **Without the registry** (`free`, #88). The score above goes through the signature
  registry: it compares with the power read on the device's own meter and depends on the
  one-use signatures that happen to be near it (on the reference installation a pump went
  from 88 % to 50 % when another appliance of about its power got a signature of its own,
  while 7 of its 8 runs were still detected). So each device also gets a score that needs
  no signature (`free_score`): a use is **found** when the uses of the hidden analysis of
  similar power (within 30 % of the use's own) cover at least half of it, whatever their
  signature, the small uses of the adaptive threshold (`--adaptive`) among them. The
  **detections** are the hidden analysis' uses of the device's power that the real analysis
  (the device subtracted) does not have, those being other appliances; one is right when
  the device's runs cover half of it. Recall and precision are given overall and apart for
  the uses that start without and with solar production (above 20 W in the report's curve).
  It is given for every device that ran, `below_threshold` or not.
- **Meters** (`nilm_core.quality.meter_quality`, read from each day's report,
  `quality.meters`): the reporting interval of the grid meter and of the solar
  meter while it produces (median, 90th percentile), and the **noise of the residual load**:
  the detector's own statistic (the difference between the medians of the readings before and
  after an instant, same windows) taken every minute, summarised by its robust spread
  (1.4826 x the median absolute value, so that the appliances that switch do not count),
  apart from the solar hours and during them. It is what a step must exceed to be seen.
- **Product figures**: the share of the house energy in each category (sub-metered, switched,
  signatures, base, unexplained), the number of signatures of the registry, the steps and
  the small uses per day.
- **Cold appliances** (`--cold`, with `--adaptive`; #89, § 4.13). The days are then analysed
  **in order**, each one with the cold models the days before it taught
  (`registry.update` after each day, as the add-on does), the real analysis and each hidden
  one apart: a hidden device is learned from the curve only. The result gains the cold
  signatures of the real analysis (`cold`), their share of the house energy (apart from the
  ordinary signatures, whose count leaves them out), and per hidden device the score of the
  cold appliance its absence adds (`devices[].cold`, `cold_score`): among the cold appliances
  of the hidden analysis that the real one does not have (other steps, or runs that do not
  cover the device's), the one whose runs cover the device's the most. Its runs against the
  device's (found, right, apart from and during the solar hours, counted where the device's
  meter reported), its daily energy against the meter over the days the meter covers
  (`energy_ratio`, `worst_day_ratio`, `estimated_share`), and the signature the registry of
  the hidden analyses holds for it. The runs of the cold appliances also count as uses in
  the registry-free score.
- **A plug that is only the truth** (`--truth ENTITY[=NAME]`, with `--adaptive`; #110,
  § 4.14). The appliance is **not** declared to the analysis: it stays in the curve, as for
  anyone without that plug, and nothing is hidden; the real analysis of each day is scored
  against the plug's runs (`truth_score`, `truths[]` in the result). A run is **found** when
  the uses of similar power cover half of it, and found **whole** when a single one does and
  the run covers half of that one (not a string of fragments). The **detections** are the
  uses of similar power that last at least half the appliance's shortest run, while the plug
  reported (`long_detections`, `long_true`: the long small uses among them); one is true when
  the plug's runs cover half of it. Their energy is compared with the plug's
  (`energy_ratio`) and split in two: what lies inside the plug's runs (`inside_ratio`: the
  share of the appliance's own consumption that is found; two detections at the same time
  count once, the larger) and what lies outside them (`outside_ratio`: other appliances of
  that power, or false uses; **not comparable between day sets**, next point). The signature of kind `small` of that power is given. With `--adaptive` the days are analysed
  in order, as with `--cold`: a long small use that came back is a signature, and its uses
  are activations from the next day (`small`, `long_small_uses_per_day`, the `small` share).
- **What lies outside the plug's runs, by kind** (`outside` of `truths[]`, the line `outside,
  by kind` of the table; #236). `outside_ratio` counts the uses that last half the plug's
  **shortest** run over the export (`shortest_s` in the result): one run of two minutes brings
  in every use of a minute, the runs of a cold appliance of that power first. It keeps its
  meaning, so that the figures quoted from #224 to #237 can be read, but it only compares two
  engines on the **same** days (as do `detections`, `precision`, `energy_ratio` and
  `inside_ratio`, which have the same minimum). `outside` counts **every** use of similar
  power that starts while the plug reported, with no minimum length: a use weighs what it
  consumed, and the plug's runs do not choose what counts. For each kind it gives the uses,
  those that are the appliance's (`true`) and the energy outside the plug's runs:
  - `long`: the long small uses, listed or of a signature of kind `small`;
  - `short`: the other small uses (the short pairs of § 4.14);
  - `fixed`: every other activation (the fixed thresholds, the blocks of variable power, the
    pulse trains);
  - `cold`: the runs of the cold appliances, given **apart** and not in the total: the analysis
    already follows them under a name of their own.

  The energy is given in kWh, against the plug's (`ratio`) and per day the plug reported
  (`kwh_per_day`, over `reported_days`): the plug's energy changes with the use made of the
  appliance, what the other appliances consume does not. An activation made of blocks counts
  while it was on. `outside` of `reactive` is the same without the uses of another reactive
  power. On the reference installation (add-on 0.66.0, add-on configuration with the reactive
  power; the plug reported on 6.1, 13 and 9 days):

  | | 15 reference days | 14 following days | 9 later days |
  |---|---|---|---|
  | The plug's shortest run | 37 min | 2 min | 51 min |
  | `outside_ratio` (before) | 95 % | **301 %** | 44 % |
  | **`outside`, without the cold appliances** | **101 %** | **129 %** | **65 %** |
  | ... kWh a day | 0.29 | 0.36 | 0.20 |
  | ... `long` | 71 % | 94 % | 44 % |
  | ... `short` | 30 % | 35 % | 21 % |
  | ... `fixed` | 0 % | 0 % | 0 % |
  | Apart: `cold` | 242 % | 173 % | 131 % |
  | `outside` of its reactive power (`outside_ratio` before) | 84 % (72 %) | 108 % (108 %) | 44 % (33 %) |

  The runs of the cold appliance were there on the three day sets and were counted on one. A
  compressor the analysis does not follow (yet) still counts, as short or long small uses.
- **An appliance learning from its state** (`--learn-state ENTITY[=STATE]`, state `run` by
  default; #142, § 8.6). The appliance stays declared as the installation has it, and its
  state teaches as in the add-on: each day's runs measured whole (the hours after midnight
  from the next day's curve, as the add-on reads its stored days again), then the add-on's own
  status over the days (`state_learning[]` in the result: the runs, what was learned, its
  registry signature, how many runs the curve found with it, and whether *Finish* would be
  offered). The days are analysed in order (`_in_order`), each one with the envelope the state
  taught on the days before (#130, § 4.3): the uses found during the runs that agree with it
  are the appliance's own. Without the option the appliance has no envelope, as on its first
  runs: only the uses that look like its run are its own (#166).
- **A multi-phase appliance's state as the truth** (`--cycle-truth ENTITY[=STATE]`, state `run`
  by default; #26, § 4.9). A connected washing machine, dryer or dishwasher whose operation
  state says when it runs is **not** declared to the analysis (it is removed from the switched
  loads `--from-report` gives): it stays in the curve, as for anyone without it, and its
  runs (at least 10 minutes in that state) are only the truth (`cycle_score`, `cycles[]` in the
  result). The result gives the runs that a candidate cycle overlaps by half of the shorter,
  then for each `multiphase` signature of the registry the days analysed **again** with it as
  a validated template: its recognised cycles where the state was known (right when one
  overlaps a run by half of the shorter; `from_heatings`: those found from their heatings
  alone), those where it was not (`unverified`), the runs found, those missed, and the energy
  of the cycles found against what the curve drew above its baseline during their runs (the
  run mode of § 4.10).
- **A plug that teaches, then goes away** (`--teach ENTITY[=NAME]`, `--teach-days N`, with
  `--adaptive`; #80, #120, § 4.16): the held-out replay of what a user does. For the first `N`
  days its plug reported (4 by default) the days are analysed as the add-on analyses them
  while a plug teaches (observation, rehearsal of the template of the days before, the same
  functions: `teaching.watch_of`, `attach`, `status`); after the last of them the learning
  is finished whatever its score (`apply(force=True)`: the result says the state, so whether
  the add-on would have offered *Finish*) and the plug is removed. `taught[]` gives the
  template, the score of the rehearsals, and for the days after the teaching (`held_out`)
  the add-on's own score of the taught signature's uses against the plug, each of the plug's
  runs (`sessions`: found, share covered) and the detections that are not the appliance
  (`false_uses`). The hidden analyses of the measured devices are made with the taught
  signature too, so what it takes from them shows. Give the same plug to `--truth` for every
  use of its power (`truths[]` now lists `sessions` and `per_day`, to sum over some days).
- **A plug that teaches on every day, as in the service** (`--rehearse ENTITY[=NAME]`, with
  `--adaptive`; #222). `--teach` stops teaching after `N` days; in the service a plug teaches
  until the user finishes, and what a report lists as the `detections` of the plug's
  `ground_truth` is each day's **rehearsal** of the template the days before taught (§ 4.16).
  With `--rehearse` the plug teaches on every day and never finishes: `rehearsed[]` gives per
  day the plug's runs, the template of that day and its rehearsal, its score
  (`teaching.evaluate_small`) and the learning status the add-on would show at the end
  (`teaching.small_status`). As in the service (`_taught_watch`), a day without a run of the
  plug under the smallest step is not rehearsed (`--teach` now does the same; it rehearsed
  those days and counted their detections as false). The template of a day comes from the
  days before it, and in the service those are the **stored** days: what the house curve
  showed of each run was observed by the add-on of that night, whatever its version.
  `--service-reports DIR` (the add-on's daily reports, `GET /api/report/<day>`) learns each
  day's template from the days they store, as the service does, and compares each day with
  the service's own rehearsal (`service`, `service_same`: the same uses, their ends within a
  minute).

  On the reference installation (23 days, 27/11 to 18/12, the test plug on a television,
  the configuration of § 4.14's measure, with the engine of add-on 0.64.0): the same
  rehearsal as the service on **17 of 20** days, among them the eight days 05/12 to 12/12
  that add-ons 0.54.0 and 0.62.0 analysed. Of the three others, two were analysed by older
  add-ons (0.31.0, 0.41.0), and on 13/12 the input differs (the service's analysis read 670
  fewer readings of the power factor and found one more low step). With the templates
  learned from its own days instead, 11 of 20: the stored observations of the early days
  were made by older add-ons. Read day by day, it also showed a use of the television of two
  minutes on 11/12, both steps clean (+102 / −99 W, the reactive steps agreeing), that no
  report has: its off-step goes to an older on-step of its size, that pair is dropped, and
  its steps are not paired again (#231).
- **Blocks of variable power** (`--variable`; #109, § 4.17): the analysis makes them, the
  result gains their share of the house energy (`variable`, apart from the other
  signatures, whose count leaves them out) and their signatures (`variable`).
- **The reactive power** (`--power-factor ENTITY` or `--reactive ENTITY`, with `--adaptive`;
  #112, § 4.15): the analysis reads it, and a truth plug also gets its score with it
  (`reactive` of `truths[]`, a second line of the table). The reactive power of the appliance
  is the median change of the grid's at the edges of its plug's runs (compared well before
  and well after each edge: the plug reports later than the meter), and the detections that
  have another one are left out, as they are another signature for the registry; those that
  were not measured stay. Run the benchmark without and with the sensor and compare.
- **Output**: a table (the registry-free score below it), and `--json` a result that
  `--compare` sets against a later run (recall, precision, energy ratio, registry-free recall
  and precision of each device, signatures, shares, the cold score). With the options off the
  result is the one of before #88, plus the new figures.

Tests (`tests/test_benchmark.py`, synthetic): a water heater is found again on each day, a
100 W fridge is `below_threshold` with its 96 uses and found again with a 60 W threshold, a
plug with nothing on it is `no_use`; the meters' figures; the command line; an eco dishwasher
left in the curve whose state is the truth (its programme learned, 4 or more of its 5 runs
found, every detection right, the run of a day without state unverified). The energy outside
a truth plug's runs by kind, which a short run of the plug does not change, is in
`tests/test_small_long_uses.py`.

### 8.12 Appliances a real measurement duplicates (#141)

**The problem.** An appliance measured by a plug or a sub-meter has nothing to estimate or
recognise: its power is subtracted before the analysis. When the plug is missing for a while
(unavailable for a week; bought after the appliance was recognised; a past day analysed
again, § 5, #104), the appliance is in the curve, the engine finds it (a cold appliance,
§ 4.13, within two nights), and the user may name it. When the plug measures again the
signature is no longer found, but its appliance stays, with its device, sensors and
statistic, and its card offered *Add to the Energy dashboard*, which would count the
appliance twice.

**Detection** (add-on, `energy_mapper/app/duplicates.py`, pure; called by
`service._maintain` after the registry update, under the registry lock). Inputs: the day
summaries, the registry, a loader of the full reports, the marks of the night before and the
sub-meters each signature's own appliance declares.

1. *The sub-meters* (`meters`): the measured ones (never an estimate), with how much of each
   day they measured: `FULL`, `PARTIAL` or nothing. A report says it since add-on 0.40.0
   (`config.submeters[].coverage`, computed in `service._run_day` with
   `energy_config.covered_s` on the day's histories; full from 90 %, nothing under 10 %).
   Older reports: full when the sub-meter is in the day's `submeters` (it drew something) or
   has the role `submeter` in `config.tracked`.
2. *The days each signature was found on* (`found`): the daily signatures of each summary
   with their registry id (`registry.annotate_report`, one `Matcher` for all the days) and
   their energy.
3. *Alternation* (`_match`): from the first day the signature was found, the days without
   the sub-meter, of which those with the signature (at least `min_found_days`, 3); the days
   the sub-meter measured whole (at least `min_measured_days`, 3), of which those with the
   signature (at most `max_found_share`, 10 %). A measured day with the signature next to a
   day not measured whole, or the last analysed day, is left out: the sub-meter may have
   measured a part of it only (the reports before the coverage cannot tell). With *p* the
   share of the days without the sub-meter on which the signature was found, (1 − *p*)ⁿ over
   the *n* measured days must be at most `chance` (5 %): not finding in three days an
   appliance used twice a week proves nothing.
4. *Size*: the median energy of a day of the sub-meter (measured days, from the summaries)
   over that of the signature (days without the sub-meter) within `energy_ratio` (2); the
   sub-meter's power while it runs (the level at which it uses half of its energy among its
   per-minute levels above a tenth of the highest; the median over at most 7 recent measured
   days) within `power_tol` (30 %) of the signature's `power_w`. A day's value is the
   `running_w` of its summary (the compact profile of add-on 0.44.0+, #162, kept as long as
   the summaries, exact for a device that switches every minute); for a day summarised
   before, `profile` computes it with the same rule (`running_power`) from
   `submeters[].power` of its full report, while it is kept (7 days). Without either, the
   energies within `blind_energy_ratio` (1.5). The full reports are read only for the pairs
   that alternate, and only for the days without a profile.
5. Of several sub-meters, the nearest in power. A pair found the night before is kept while
   the signature stays away from the days the sub-meter measures and the sub-meter is still
   in the stored days (the days the signature was found on are pruned after ~200 days, the
   named signature never is). Ignored signatures are skipped, and a signature whose own
   appliance has the sub-meter as a source is not a duplicate (`own_meters`).

The result is stored in the registry signature, `measured_by`: `{entity_id, name, state,
since, found_days, measured_days, power_w, energy_ratio}`; `state` is `measured` when the
sub-meter measured (even in part) the last analysed day, else `unavailable`, `since` the
first day of that state. `registry.update` does not carry it: it is computed again each
night from the stored one. `Analyzer.set_appliances` removes it at once when the pushed
appliances merge the two (`forget_own`). A failure of the detection is logged and keeps the
marks of the night before.

**Why these rules.** The alternation alone would flag any appliance that stopped being used
when an unrelated plug arrived; the size alone, any appliance of the power of something on a
plug. The third signal of the ticket (the sub-meter's runs coincide with the signature's
uses on the days both exist) has no data: when the sub-meter measures, the signature is not
found, by construction, except on the partial days, which are too few to score. Nothing is
decided from names.

**Review** (`review.state`): a signature with `measured_by.state == "measured"` that is
neither named, validated nor ignored is `measured`: not listed by `GET /api/review`, counted
in `counts.measured`. With `unavailable` the ordinary rules apply and the listing carries
`measured_by`: the panel says "<sensor> measured this appliance and has not reported since
<day>" on its review card.

**Integration** (`custom_components/energy_mapper/duplicates.py`, pure, and
`coordinator.py`). At each synchronisation `duplicates()` maps the appliances to the marks
of the registry: appliance key → `{signature_id, entity_id, name, state, since, target,
partial}` for an appliance with such a signature that does not have the sensor itself;
`target` is the key of the appliance that has the sensor as a sub-meter source, if any.
`partial` (integration 0.40.0+, #195): the appliance also has sources that no such sensor
measures (another signature, a relay, a sub-meter): only that signature is a duplicate, see
below. Kept in `.storage` (`duplicates`) for the restarts, served as `measured_by` by
`energy_mapper/appliances`.

**Only one signature measured** (`partial`, #195). A signature found while a sensor was
missing can be merged by mistake into another appliance of about the same power (a
microwave's 1.3 kW signature that was mostly the induction hob, before the hob had its
clamp). Merging the whole appliance with the sensor would fold the real microwave and its
history into the hob; deleting it would lose it. So for a `partial` duplicate:
`dashboard_blocker` does not block (the appliance is still estimated, from its other
sources), `merge_measured` refuses with `partly_measured`, and the card and the Repairs issue
offer to send **that signature** back to review (`async_back_to_review(key, signature_id)`,
§ 8.10: the appliance keeps its name, key, other sources and statistic, whose stored days are
imported again without the signature); in *To review* it can then be ignored. The duplicate
record is dropped at once (the signature left the appliance) together with its issue.
`delete_duplicate` still works on it (the signature is ignored and leaves the appliance) but
the panel does not offer it. An appliance whose sources are all measured signatures (by one
sensor or several) is a duplicate as before; the first measured signature is named.

- `dashboard_blocker` returns `duplicate` for these appliances, `partial` ones apart (after `measured`, § 8.5):
  `energy_mapper/tracking` says `blocked: "duplicate"`, no suggestion, not addable, and
  `take_over` / `add_to_dashboard` refuse with that code. Whatever is already in the
  dashboard can still be undone or removed.
- **Merge** (`energy_mapper/merge_measured`, `async_merge_measured`). With a `target`: the
  existing `async_merge` (§ 8.2) of this appliance into the one that has the sensor (its
  signature becomes a source there, its hourly history is added to that appliance's
  statistic, it is removed). Without: the sensor becomes a sub-meter source of this
  appliance, which keeps its name, key, statistic and history. Either way the result is
  `measured` (§ 8.5): the sensor counts it, the signature only the days the sensor is
  missing (it is not found while the sensor measures, so nothing is counted twice in the
  statistic), and it is no longer offered to the Energy dashboard, where the sensor's own
  energy entity belongs.
- **Delete** (`energy_mapper/delete_duplicate`, `async_delete_duplicate`). The add-on is
  told first (`POST /api/review` `ignore`; nothing changes if it refuses), then the
  signature leaves the appliance, which is removed when it has nothing else (statistic
  cleared, Repairs issues of §§ 8.5 as for any deleted appliance) or has its stored days
  imported again without it. The days the sensor is missing are then not estimated: the
  confirmation says so.

**Repairs** (#162, integration 0.35.0+; `coordinator._async_update_duplicate_issues`). One
non-fixable warning per duplicate appliance, `measured_duplicate_<key>` (translation key
`measured_duplicate`, placeholders `name`, `sensor`, `url`), whose description and *learn
more* link open the *Appliances* tab (`PANEL_APPLIANCES_PATH`, `/energy-mapper?tab=appliances`)
where Merge and Delete are. The set of issues is made equal to `duplicates` (created or
updated for each, the other `measured_duplicate_*` issues deleted) whenever it changes: at
each synchronisation, after *Merge* and *Delete*, and at load from `.storage`. So an issue
goes away when the appliance is merged or deleted, when the add-on removes the mark (the
signature found again on the measured days, the two merged by hand), and with the config
entry; it follows a rename. Both states (`measured`, `unavailable`) raise it: the appliance
is a duplicate either way, kept out of the Energy dashboard. Not persistent: rebuilt at
start from the stored duplicates. A single issue per appliance rather than one for all,
because each has its own sensor and resolution. For a `partial` duplicate (#195,
integration 0.40.0+) the same issue id is a **fixable** warning, translation key
`measured_signature`, placeholders `name`, `sensor`, `url` and `signature` (its id and
learned power, "short-1200w (~1288 W)"), data `{entry_id, key, kind: "detach",
signature_id}`: its fix flow (`repairs.DetachSignatureFlow`) confirms, then sends that
signature back to review, and aborts with `nothing_to_detach` when the signature is no
longer a source of the appliance.

**Panel** (`frontend/src/measured.ts`, `card-actions.ts`, unit tested). The card of such an
appliance has a line for every user, "Now measured by <sensor> (since <day>): nothing left
to estimate" or "Measured by <sensor>, which has not reported since <day>: recognised in
the curve meanwhile", and for administrators *Merge with <sensor>* and *Delete this
duplicate*, each with a confirmation that says what happens to the name, the history and
the days without the sensor (`mergeEffect`: attach or join; `deleteEffect`: removed or
detached). `cardActions` puts them first and offers neither *Add*, *Replace* nor *Learn
from a plug*; *Back to review* and *Settings* stay. A `partial` duplicate (#195) has instead
"Its signature <signature> is measured by <sensor> (since <day>): it is mostly the appliance
of <sensor>, merged into this one by mistake" and *Send <signature> back to review*
(`detach_measured`, first), which opens the confirmation of *Back to review* with that
signature chosen; its ordinary actions (the Energy dashboard's, *Learn from a plug*) stay.

**Measured** on the reference installation (15 days of raw history replayed as the service
does, the freezer's plug missing on the first 4 days, measuring 4 whole days, then missing
again; `cold_appliances` on): the freezer is found in the curve on the days without its
plug (`cold-70w`, 73 W), and marked as measured by the plug on the third whole day the plug
measures (plug 64 W while running, daily energy ratio 0.88), `unavailable` from the first
day without it; with the reports written without the coverage, the same days. None of the
6 other measured sub-meters is paired with any of the registry's signatures, in particular
not the other cold appliance, which has no plug. The reference benchmark (§ 8.11) is
unchanged: the analysis does not read the mark.

Tests: `tests/test_duplicates.py` (alternation in both orders, too few days, a signature
still found, a rare appliance, another power, another energy, no power detail, estimated
devices, the plug unavailable again, partial days with and without the coverage, a plug
that draws nothing, ignored signatures, a merged appliance, the nearest of two sub-meters,
the mark kept after the days are forgotten and dropped when contradicted, the profile; the
review states; the nightly run, the API, a decision, a merge pushed by the integration, a
failure; the coverage written by `_run_day`; a synthetic fridge through the engine: found
without its plug for four days, marked on the third day the plug measures),
`tests_integration/test_duplicates.py` (the listing, the Energy dashboard refusals, admin
only, restart, merge by attaching and by joining with the history, delete removing and
detaching, the add-on refusing; one measured signature of two: kept in the Energy dashboard,
merge refused, the fixable issue sending it back to review, the flow aborting when the
signature is gone), `frontend/test/measured.test.ts`.

## 9. Settings and precedence

The settings have three possible sources, resolved **key by key**:

```mermaid
flowchart LR
  S["Integration settings<br/>(config entry options, pushed to /data/settings.json)"] --> O["Add-on options<br/>(Configuration tab)"] --> D["Defaults, or for the sensors the Energy dashboard"]
```

1. **Integration settings** win. The options flow stores only the values that differ from
   what the add-on would use without them (the `automatic` and `defaults` answers of
   `GET /api/settings`), so untouched fields keep following the Energy dashboard. They are
   pushed with `PUT /api/settings` on save and on the first successful poll after Home
   Assistant starts (retried while the push fails). An entry that never saved settings adopts
   those the add-on holds (a reinstalled integration keeps the user's settings). If the add-on
   is down or refuses them, nothing is saved.
2. **Add-on options** (`/data/options.json`), the same keys plus `log_level`.
3. **Defaults** (`analysis_time` 04:30, `backfill_days` 30, `half_life_days` 30,
   `report_retention_days` 90, `peak_window_days` 30, `step_threshold_w` 300,
   `self_test_devices` 1, signs not inverted, relative peak threshold) and, for the sensors, the Energy dashboard.

Accepted keys and ranges: `grid_entity`, `grid_export_entity`, `pv_entity`, `battery_entity`
(`sensor.*`), `grid_invert`, `battery_invert` (bool), `submeters_mode` (`automatic` or
`manual`), `submeters` (`sensor.*` list), `excluded_submeters` (`sensor.*` list),
`switched_loads` (`{entity_id, name?, on_states?, variable?}` list; `variable`: a load whose
power varies while it runs, § 4.3), `excluded_switched_loads` (entity id
list, § 8.2), `step_threshold_w` 50–10000, `night_step_threshold_w` 50 to the step threshold
(that of the settings, else of the add-on options, else 300; § 4.2), `adaptive_threshold`
(bool, off by default: the noise-adaptive threshold, § 4.2), `cold_appliances` (bool, off by
default: the cold appliances, § 4.13; acts only with `adaptive_threshold`), `reactive_power`
(bool, off by default: the reactive power of the grid meter, § 4.15; acts only with
`adaptive_threshold`), `variable_blocks` (bool, off by default: the blocks of variable
power, § 4.17), `pulse_trains` (bool, off by default: the pulse trains, § 4.18),
`reactive_entity` (`sensor.*`: its reactive power or power factor
sensor, when the one of the grid meter's device is not the right one),
`peak_threshold_w` 100–100000, `analysis_time` `HH:MM`, `backfill_days` 0–365,
`half_life_days` and `peak_window_days` 1–365, `report_retention_days` 7–3650,
`review_min_uses` 2–1000, `review_min_days` and `review_wait_days` 1–365, `review_wait_factor`
1.2–10, `review_suggest_score` 50–100 (%, § 8.4), `self_test_devices` 0–10 (§ 8.7). `null`, `""`
and `[]` mean absent; unknown keys refuse the whole request.

**Lists** (#33). Sub-meters: `submeters_mode: manual` makes `submeters` the exact list,
possibly empty ("no sub-meters", which also overrides the add-on option); a `submeters` list
alone means the same (older settings; stored with the mode). Otherwise they are automatic
(Energy dashboard, or the add-on option) minus `excluded_submeters`; the two are exclusive.
Switched loads: automatic minus `excluded_switched_loads`, plus or changed by
`switched_loads`. The options flow shows a mode (*Automatic* / *Only the sensors of the list* /
*None*) above the sub-meter list, which shows what is used: in automatic mode, an automatic
sub-meter removed from it is excluded (new ones of the Energy dashboard still come) and a
sensor the Energy dashboard does not list turns it into the user's own list. The list of
switched loads shows the automatic ones not excluded plus the user's; removing an automatic one
excludes it. The step description lists what is automatic (`automatic` of `GET /api/settings`)
and the user's changes (exclusions, own entries). When Home Assistant cannot be read
(`automatic: null`), the stored exclusions are kept. A new `analysis_time` applies
after the next pass; everything else applies to the next analysis.

`GET /api/settings` answers `settings` (as stored), `options` (add-on options among these
keys), `defaults` (value of each scalar key without settings) and `automatic` (sensors and
switched loads the analysis uses without settings, read live; `null` when Home Assistant
cannot be read).

## 10. Design choices

- **Add-on + integration** rather than everything in the integration: the analysis reads a
  day of history at full resolution and runs CPU-bound code; in a separate container it can
  never slow down or crash Home Assistant, and it can later run as a standalone image for
  Container/Core users (#19). The integration stays thin and keeps the Home Assistant-specific
  parts (flows, translations, panel, later entities and repairs).
- **Configuration from the Energy dashboard**: most users already described their meters
  there. Deriving instead of asking means zero configuration for them, and the same model
  will let v1 write back to the Energy dashboard after confirmation.
- **Standard library only** (engine and add-on): small image, no native wheels to build for
  aarch64, nothing to audit or update, fast enough (a real day in about one second on amd64).
  The add-on includes a minimal RFC 6455 websocket client for the same reason.
- **No machine learning for now**: the events that matter in a home (resistive loads switching)
  are well described by steps, sizes, durations and hours; explicit rules are explainable in
  the panel ("2.6 kW for 51 min, evenings"), need no training data that the repository may not
  contain, and run on a Raspberry Pi. Learned models may come with labelled signatures and the
  public-dataset benchmark (#28) to measure whether they help.
- **No LLM**: nothing in the analysis needs one, and sending consumption data to a remote
  service would break the privacy constraint.
- **Progressive forgetting instead of a fixed window**: rare appliances stay known, replaced
  ones fade out, and storage stays bounded without a hard cut-off.
- **Stable signature ids**: clustering from scratch every night keeps the results
  reproducible; matching clusters to the previous ids keeps the identity that user labels will
  attach to (v1).
- **Home Assistant design system** for the panel: same libraries (Lit, ECharts), only theme
  variables, Home Assistant's own elements (date picker, buttons, alerts) when defined, with
  plain fallbacks; nothing of Home Assistant is bundled.
- **Read-only v0**: building trust in the results before anything is written to the user's
  configuration.
- **Review in the panel, decisions in the registry** (§ 8.3): the curve is needed to judge a
  signature, and only the panel shows it; Repairs only notifies. Appliances are Home
  Assistant's (subentries), but "wait" and "ignore" are about a registry identity that changes
  every night, so they live next to it and follow it.

## 11. Known limits

- Estimation from one meter: during heavy simultaneous use (several kitchen appliances), some
  pairings remain wrong and peak breakdowns are approximate.
- Peaks are explained at the instant of their maximum; a load starting on that very sample is
  not counted yet.
- Loads below `step_threshold_w` (below `night_step_threshold_w` while PV produces nothing),
  continuously variable loads (without `variable_blocks`, § 4.17, which has its own limits),
  irregular trains of short pulses (an oven; without `pulse_trains`, § 4.18, which has its own)
  and uses shorter than two meter
  readings are not recognised. With the noise-adaptive threshold (§ 4.2) the smaller uses are
  found where the curve is quiet (about half of a freezer's cycles on the reference
  installation) and only listed in the report (`small_uses`): they are not named, tracked nor
  counted in the breakdown, except the regular ones the cold appliances (§ 4.13) make
  signatures of, the appliances a plug taught (§ 4.16: found when one of their edges shows
  and its reactive power is read; a use that starts under a cooking session and stops with
  other loads is not) and the long ones that came back (§ 4.14: a small appliance on for hours is
  found when the level of the curve shows it from start to end; it is cut short or missed
  when another load of its power stops while it is on, when both its steps are hidden, or
  when its off comes in several steps; a step followed on a level that other loads hold up for
  hours is one use as far as where they stop, #230; two appliances of the same power are one
  signature; one still on at midnight is the use of the day it started when its on-step was
  seen and it ends in the hours read after that day, and the next day only gives it its
  hours after midnight when it started after 21:00, #220). A short small use is two steps of the same size, whatever switched: the
  curve around it does not tell a wrong pair from a right one (§ 4.14, #235). Its
  noise is that of the last 30 minutes: when the curve gets noisy at once, the threshold
  takes a quarter of an hour to follow. A changeover (§ 4.2) is only split where both levels are
steady and a reading falls in the dip: under a load that modulates (a car charging, a heat
pump ramping), or when a sub-meter's late report left an odd reading in the window, the net
step stays. Multi-phase appliances (§ 4.9): two appliances back to
  back can make one candidate, the low phases of a template learned among other loads hold
  some of them (its recognised cycles are capped by it), a cycle that starts more than
  3 hours before midnight and ends after it is only counted up to midnight, one appliance can give one signature per programme, a
  heat-pump dryer (no heating phase) is no multi-phase cycle, and recognised cycles only
  absorb their activations once the user validated the signature.
- Cold appliances (§ 4.13): nightly only (nothing in the live view); two appliances with the
  same on-step and off-step (within 12 %) are one group at most, and usually none; a compressor
  above the fixed thresholds is an ordinary signature, one whose period exceeds 2 hours or with
  fewer than 5 runs in the quiet hours of its first day is not learned; a defrost is not
  attached to its appliance; where the appliance is not followed its energy is an estimate
  from the duty of the quiet hours, low on a day the door is opened a lot; the power is the
  one the whole-house curve shows, which a plug may read differently (64 W against 73 W on
  the reference installation); a model is learned from one house's 8 days, and the parameters
  were only checked there and on synthetic days.
- Activations longer than 6 hours are not paired.
- Burst series (§ 4.5): a thermostat seen for fewer than 4 blocks, or whose rhythm is broken
  twice in a row, stays short uses (on the reference installation half of the single bursts
  of a radiator and three quarters of its short sessions are grouped: the others come by
  twos and threes at the end of a heating period, or lost their off-step to the pairing,
  see the first limit); bursts under 600 W
  and periods above 15 minutes (a fridge) are not grouped; a train of bursts longer than
  15 minutes cannot be followed (the period is counted from its start), so a heating period
  that begins with a long train is a session, then a series; a series crossing midnight is
  two; a thermostat and a hob of the same power share a `cyc-…` signature. Days analysed
  before 0.16.0 keep their short activations until they leave the registry's memory, so the
  "short" signature of a thermostat fades instead of disappearing at once. In the Live tab,
  labelling one burst before its series exists names a short steady use, not the cycling
  signature; and the live series are those of the night only as far as the live pairs are
  (§ 4.11: no validation, switched loads not taken out, sessions made on the fly): on real
  days the same heating periods are found, often with other bounds.
- Silences of the meter (§ 4.2, #149): what changed during a silence of more than 5 minutes
  makes no step; a use that ends in a shorter one is counted up to the end of the silence.
- Solar (§ 4.2): clouds still make false steps in the daytime with a solar meter that takes
  more than 60 s to tell a change (finding `slow_solar_meter`), whose values are themselves
  late by more than a few seconds, or with a grid meter slower than the solar meter. In
  production, the steps of the live view wait for the next solar value (a minute at most).
- Sub-meters off the grid meter's clock (§ 4.12): the steps they leave are explained, not
  avoided, so a real step of another appliance inside a lag or a modulation is still measured
  on a disturbed load; a lone step of the house whose echo the medians hid (a change under
  twice the threshold, on an unlucky reading) stays; a sub-meter that modulates is explained
  only where its plug reports often enough for the house to be seen not following it; a step
  of the house dated late by the solar doubt (§ 4.2) can be out of its echo's reach; the
  measured lag only uses isolated changes of at least the step threshold.
- Three-phase installations are analysed on the sum of the phases.
- The analysis depends on the recorder history; the backfill is limited by `purge_keep_days`.
- The first backfill analyses newest first, so its days do not benefit from the peak window.
- Finding details are produced in English by the add-on.
- Appliance statistics are attributed with the registry of the night they are imported;
  a past day is re-attributed only when it is analysed again (with the appliance's current
  sources, after a link change).
- An appliance linked to a power sensor gets no statistics or sensors from Energy Mapper: its
  energy is the sensor's own.
- Review decisions live in the registry: a registry rebuilt from scratch (unreadable file)
  proposes the ignored and waiting signatures again (appliances are not affected).
- The review does not propose "probable sub-meter" yet.
- Back to review (#128): a signature that was never seen (an expected one) fades out of the
  registry at the next nightly update once un-named, and what was kept for it is dropped
  with it. The review does not say yet that a proposed signature came back from an
  appliance, nor the name it had. With an add-on before 0.29.0 an immature signature is not
  listed until it is mature.
- Replace (#13) suggests estimates from relays only (estimate source or Home Assistant
  device); a signature appliance gets no suggestion and is added instead. A device is an
  estimate only when Home Assistant says so (`source_entity`, powercalc, or a Riemann sum /
  utility meter of one, #140): a template sensor computing a fixed power is a real measurement
  for the integration until the user marks it as an estimate (#164); the add-on then stops
  subtracting it (#175, add-on 0.48.0+; an older add-on still subtracts it until it is
  replaced), from the next analysis: the past days keep their reports until analysed again.
  A marked template is suggested for an appliance only when it is attached to a relay's
  device; the relay its formula reads is not looked for. A YAML sensor of another computing integration (`group`, `min_max`,
  `statistics`) cannot be marked. Merging away a
  taken-over appliance raises the same Repairs issue as a deletion; restoring then counts
  the former device next to the target appliance if the target's statistic is in the
  dashboard too (the target now includes the merged part): the user decides. The Energy
  dashboard shows the statistic for past days as well, so the days before the statistic's
  first hour (retention) show nothing for that device until *Undo*.
- Entity suggestions compare the state of the candidates and two attributes only
  (`climate.hvac_action`, `humidifier.action`), start after the first nightly run following
  the update, and cannot see entities the recorder excludes. Two entities that always change
  together (a relay and a binary sensor mirroring it) are both suggested; the user picks one.
- Containment finds what only runs while an entity is in some state, causal or not: an entity
  that follows the same daily schedule as a load (a daytime or tariff sensor and a pool pump)
  can be suggested; the user ignores it. An attribute or containment match is never used as a
  switched-load ground truth (§ 8.4).
- A merge suggestion needs the entity to be a source of the appliance or to share its Home
  Assistant device with one; otherwise the user picks *A part of an existing appliance* and the
  appliance by hand.
- The options flow cannot express "no sub-meters": an empty field falls back to the automatic
  value (#33). Excluding a switch is possible.

- Connected appliances (§ 4.3, § 4.10): a run is measured against the load around it, so an
  appliance running at the same time (a kettle, an oven) is counted in it, and a constant
  load that starts or stops exactly at the run's bounds shifts its baseline; runs longer than
  8 hours are not measured; a run crossing midnight is two runs, one per day. The proposal of
  the connected entities is a guess from device classes, option values and generic words: the
  user confirms it. A programme state the recorder excludes cannot give one signature per
  programme. Flat power sensors are found day by day: the day a flat sensor reports anything
  else, it is a sub-meter again.
- Learning from a measured device (§ 8.6) learns one signature per appliance: the most frequent
  kind, duration band or programme. An appliance whose uses split into several signatures (two
  programmes, short and long uses) keeps the others to review or merge. Days analysed before
  the learning started (with the plug subtracted) are not used until they are analysed again.
  A sensor that keeps measuring the appliance after *Finish* and is still a device of the
  Energy dashboard is subtracted again, and the signature then disappears from the curve.

## 12. Roadmap pointers

| Milestone | Issues |
|---|---|
| [v1 – Validate & track](https://github.com/sylvaing/ha-energy-mapper/milestone/2) | Review of the signatures in the panel (#10, done), entity suggestions (#41, #43, done), one config subentry per appliance (#11, done), per-appliance entities (#12, done), take over tracking in the Energy dashboard (#13, done), learn from measured devices (#14, done), nightly self-test (#15, done), variable loads (#16), public-dataset benchmark with NILMTK metrics (#28) |
| [v2 – Live](https://github.com/sylvaing/ha-energy-mapper/milestone/3) | Real-time detection (#17), per-phase analysis (#18), multi-phase appliance cycles (#26) |
| [v3 – Publish](https://github.com/sylvaing/ha-energy-mapper/milestone/4) | Standalone Docker image for Container/Core (#19), release process and store listings (#20) |
