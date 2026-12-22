# Changelog

## 0.67.0

- **A small appliance still on at midnight is found by the day it started**
  (#220). With the adaptive threshold, a small appliance on for hours (a
  television at about 100 W) is found on the level of the curve: it goes up
  at the start, stays up, comes down at the end. A day was read up to
  midnight, so a use still on then had no end on the day it started; the
  next day found it only when it had started after 21:00, counted it as its
  own use, and the hours before midnight stayed unexplained.
  - The day of its start now reads it **whole** in the hours after the day
    (up to 4 h 20, the hours already read for a dishwasher's cycle and a
    heat pump's block), from its switch-on. What that day finds on its own
    curve does not change.
  - The next day finds it again and gives it the energy of its own hours,
    without counting a second use (`carried: true` in the report): one use,
    of the day it started, and each day's breakdown has its own hours.
  - Not found that way: a use whose switch-on was not seen (it is still
    the use of the day of its switch-off, as before), one that ends less
    than 31 minutes before the end of the hours read (it stays the next
    day's), and one that started before 21:00 is not seen again by the
    next day (its hours after midnight stay unexplained).
  - On the reference installation (38 days) it changes three uses: two
    that the next day alone reported are now uses of the day they started,
    and one evening use that stopped four minutes after midnight is new.
    The two sessions of the television that run through midnight on those
    days are still missed, for other reasons (another appliance's cycle,
    another load stopping with it). Nothing else of the reports moves
    (design § 4.14).

## 0.66.0

- **A short small use is no longer lost to an older switch-on of the same
  size** (#231). With the adaptive threshold, a switch-off is paired with
  the open switch-on closest in size. At about 100 W many are that close,
  and one whose switch-off was never seen stays open for six hours: a
  switch-off went to a switch-on of five hours before rather than to its
  own, 97 seconds before. That pair was refused (the curve had been back
  down in between), its two steps were left alone, and the use of two
  minutes was not reported at all.
  - The steps of a small pair that is dropped are now **paired again**, as
    those of the fixed thresholds are since 0.55.0 and 0.57.0: the
    switch-off only with a switch-on more recent than the one it was
    dropped with, the switch-on only with an earlier switch-off. No pair
    is made longer than one that was refused.
  - Only the small uses listed apart in the daily report change, and only
    by additions: about 6 more a day on the reference installation (15 to
    21, and 12 to 17 on more recent days), all under half an hour. The
    uses of the fixed thresholds, the cold appliances, the long small
    uses, the cycles, the signatures and the breakdown are the same.
  - Asking the level when the pair is chosen instead (as the fixed
    thresholds do) was measured and not kept: it unmakes pairs of before
    and accepts pairs of hours (design § 4.14).

## 0.65.0

- **The pairs of steps are judged together** (#226). A switch-on and a
  switch-off of two different appliances still passed as one use where
  something else held the curve up and each test looked at one pair at a
  time: under a water heater that is itself found as a pair (no relay
  declared, or its state missing that day), or several such pairs over the
  same two hours of a lunch, each one within what the curve holds, their
  sum far above it. Those uses were never there; they counted in the
  signatures and the breakdown.
  - Each pair must now show once the switched loads **and every other
    pair** are taken out of the curve: the median of what is left over it
    stays above 40 % of its power, or a pair is dropped and its steps are
    paired again. The pair the curve holds least on its own goes first,
    then the one with the least left; a pair dropped only because of
    others that went after it is kept after all. A long load that is there
    (a pump running four hours) keeps its run: the wrong pairs made over
    it go before it.
  - **A relay whose on-period has a step at one end only** (the other one
    fell in the same reading as another appliance's) now counts too, from
    that step for as long as the curve holds its load without a break, up
    to the first whole minute that does not (where a thermostat may have
    cut). Between two steps of its own it counts as before.
  - The small uses of the adaptive threshold are not concerned.
  - With fewer wrong uses taken out of the curve, the level the long small
    uses are read on is known in more minutes, and a long small use that a
    wrong pair hid can be found.

## 0.64.0

- **No use is read on a level under zero any more** (#219). With the
  adaptive threshold, the long small uses are accepted on the level of the
  curve once what is already explained is taken out of it. Where more was
  taken out than the house drew, that level was under zero, sometimes by
  hundreds of watts, and still read as a floor: anything is "raised" above
  it.
  - The level is now **unknown** in the minutes where it is more than 50 W
    under zero (`SmallConfig.over_w`), and in the minutes under zero next
    to them. A floor is no longer measured on them, and they no longer
    count as the level "back down".
  - **No use is followed or paired across** a stretch with more than a
    quarter of an hour of such minutes, and none is read around it as one
    is around a connected appliance's cycle (0.63.0): what was taken out
    there is wrong by an amount nothing gives.
- **A pair of steps made while a switched load runs must show once that
  load is taken out** (#219): the main source of those minutes. A water
  heater on its relay keeps the curve far above the base for hours, so the
  validation let through any on-step paired with any off-step of its size
  during that time (a half-minute dip of the heater itself, the pulses of
  a hob crossed with one another): uses of one to two hours that were
  never there, subtracted from the level and counted in the signatures.
  - For each pair, the readings where a relay's load draws and the curve
    holds it are read with that load taken out; their median must stay
    above the base plus 40 % of the pair's power, or the pair is dropped
    and its steps are paired again.
  - A relay only counts between two steps of its own (an on-period that
    starts and ends with a step it explains): a closed relay whose heater
    the thermostat has cut says nothing.
  - Nothing changes without a switched load in step mode.

## 0.63.0

- A small appliance on for hours is **found around a connected appliance's
  cycle** (#218; adaptive threshold). While an appliance followed by its
  state (a dishwasher, a dryer) draws for more than a quarter of an hour,
  the level of the curve is not read, and until now no use was followed
  nor paired across such a stretch: on a real house, where those
  appliances run on most days, this is the first cause of the television
  sessions that are not found (five of twelve).
  - **The cycle in the middle of the use**: its two steps are one use when
    they are alike (half the usual tolerance), the level is raised before
    the cycle and after it, comes out of the cycle where it went in (within
    40 % of the step) and, that change left out, never comes back down to
    the floors outside the use. The cycle may hide half of the use at most.
  - **One end behind the cycle**: a use followed from its step as far as the
    cycle is kept, as far as it was seen (30 minutes at least) and that end
    `unknown`, when beyond the cycle the house is back where it is on the
    other side of the step, and the level is at that floor right beside the
    step.
  - Inside the cycle nothing is read: a dishwasher's pump draws what a
    television does, and a use that lies wholly inside is not found. The
    energy of the hidden part stays the connected appliance's.
  - `SmallConfig.across_tol = None` and `hidden_end = False` give the
    former rule back.

## 0.62.0

- A switched load is **no longer turned over, or held on, by a single
  step** (#214).
  - The state a switch is in where the day's history starts is not a change
    of it (nor is the first state known after an unavailability the history
    starts in): an on-period that begins there is kept only when it ends
    with a confirmed step, and it no longer counts in `transitions`. A
    switch that does not change in the day, or whose only edges are
    `unavailable` blips, learns no power and has no on-period.
  - The automatic polarity finds a load inverted only on real evidence: at
    least two of the switch's changes confirmed by a step of the house, and
    at least half of all its changes of the day.
  - Before, a switch that stayed `off` all day was found inverted when some
    appliance started within 30 s of the start of the history
    (`transitions: 1, matched: 1`): on for 24 h at that appliance's power,
    it took the day's `other` energy and the cold appliances', and the
    registry learned a power for it, which made the integration create an
    appliance.
  - The registry no longer counts a day that found a load inverted on
    fewer than two confirmed transitions (the day summaries an older
    version wrote), and forgets at the next night what such days alone
    taught. An appliance the integration already created from such a
    memory is not removed: delete it in the panel.

## 0.61.0

- The panel **shows held signatures** (#212, integration 0.42.0).
  - `GET /api/review` marks a signature to review that is the candidate of
    a held expected signature (#210, `held.candidate`) with `held_by`:
    `{"key", "name", "reason", "uses", "correct", "false", "found"}`. Its
    review card says it is at the power the appliance learned but was not
    shown to be it, and why: `shared` (so many of its uses outside the
    appliance's measured runs, so many inside) or `unproven` (none of its
    uses while the runs were measured, or none in a run). Not an offer:
    the form starts blank; *Merge* is there if the user knows better.
  - The learning card **warns before *Finish*** when a plug taught a steady
    or cycling appliance, no registry signature is near its power and the
    curve found none of its uses: the held signature *Finish* creates could
    never be bound once the plug is gone. It advises learning a few more
    days or keeping the plug as a sub-meter. A warning, not a block:
    *Finish* takes nothing from other appliances (unlike `unproven`, #207),
    and the user can still name the cluster in the review.

## 0.60.0

- The expected signature of a taught appliance is **no longer taken by the
  first cluster of its power** (#210). With no registry signature near its
  power, *Finish* creates an expected signature; the first cluster that
  formed at that power later took its id, its name and its appliance,
  whoever made it: the theft #207 stopped for existing signatures, one
  night later.
  - That signature is now **held** (`held` in the registry, next to
    `expected`; not a multi-phase one, recognised by its template). No use
    is matched to it, and a cluster takes its id only when its uses are
    shown to be the appliance's, with the test of the learning (#207): one
    of the appliance's runs is found among them, and those outside its runs
    do not outnumber those inside (from two of them).
  - The runs are those the stored days know: the plug's or the state's runs
    of the learning days (`ground_truth` of the day summaries, kept after
    the plug is gone), and for an appliance followed by its operation
    state the runs of every day since, which the day reports now keep
    (`known_loads[].intervals`).
  - Otherwise the cluster is a signature of its own, unnamed, in the
    review, and the expected one stays expected: `held.candidate` (`GET
    /api/registry`) gives the cluster looked at and why (`unproven`,
    `shared`). After the plug is removed nothing can show that a new
    cluster is the appliance's: name it in the review, or keep the plug as
    a sub-meter.
  - An expected signature of an appliance whose learning days are still
    stored is held too, even without the mark (declared before the
    appliance learned, or recreated in a rebuilt registry). One declared by
    hand for an appliance that never learned is unchanged.
  - Reference benchmark: identical on the six flag sets (no *Finish*
    without a signature in them; the self-test and the learning status
    evaluate an expected signature in a copy of the registry, not held).

## 0.59.0

- A measured device is **no longer given a signature other appliances
  made** (#207). The signature of a measured device was the registry
  signature of its group within 12 % of its power, whoever made it. On the
  reference installation two plugs of 676 W were given a cluster of short
  uses of about 710 W that the other appliances of the house make (the
  plugs are subtracted from the analysis): every such use counted as a
  detection of the plug, most of them wrong.
  - **Self-test**: a device whose meter is subtracted never reached the
    registry, so it is looked for as the signature its own runs make,
    standing for the registry signatures of that power in a copy of the
    registry (only a signature of the device's own appliance, or a
    multi-phase template, is taken from the registry). The hidden day is
    compared with the real one: the uses the real analysis gives that
    signature too are there without the device, so they are **other
    appliances of the same power**. They are counted apart (`others`,
    `others_kwh`) and no longer as wrong detections, nor in the detected
    energy. `GET /api/self_test` gives per device `others` and `own_share`
    (of the uses of that power on the tested nights, the share that is the
    device's: what a signature of that power would be worth without its
    meter), and the registry signatures of that power
    (`signature.neighbours`). **The precision changes meaning**: it is now
    the share of right detections among the uses that hiding the device
    adds. Tests stored by an older version keep their figures.
  - **Learning from a plug or from an operation state**: the registry
    signature nearest the learned power is the appliance's only when the
    learning days show it: the curve found a use of the appliance with it,
    and its uses outside the appliance's runs do not outnumber those inside
    (from two of them). Otherwise `GET /api/teaching` says why (`blocked`:
    `shared` or `unproven`) and *Finish* is refused (`shared`, or
    `not_validated`): the signature stays unnamed in the review, where it
    can still be given to the appliances that make it, and the appliance
    keeps its sensor. A signature already linked to the appliance, an
    expected one nobody used yet and a multi-phase template are not
    concerned.
  - `tools/benchmark.py` passes the real day to the self-test and shows
    `others`. On the reference installation (15 days, add-on
    configuration): the plug with five runs has 4 right detections of 5
    (80 %) and 18 other uses of its power (17 % by the signature before);
    the plug with one run has no detection and 18 other uses (0 of 18
    before, "661 %" of its energy); the pump 13 right of 13 and 1 other use
    (13 of 14). Uses, uses found and every figure that does not go through
    a signature are unchanged, in every configuration.

## 0.58.0

- Multi-phase cycles: a candidate is a cycle of a named programme only when
  **the steps hold its heatings** (#204). A candidate's phases are read on
  the curve minute by minute, where the loads of a busy hour add up: on the
  reference installation, with the pulse trains, a Sunday lunch was counted
  as a run of the dishwasher. Its first "heating" was twelve minutes of
  several loads that average 2.2 kW, the programme's heating power, while
  the uses the steps had found under it were of 1.6 kW.
  - Under each heating phase that matches a heating of the template, the
    uses of heating power the steps found (those of the candidate) must
    amount to at least 77 % of the phase's power: a heating element has one
    power, and its phase is that power and a pump (the steps of the true
    cycles read 82 to 97 % of their phase; that lunch, 73 %).
  - A heating the steps did not find at all is recognised from the curve as
    before, and so is one that draws the template's heating in the minutes
    where no such use is on (the steps paired a smaller load that ran over
    it).
  - On the reference installation (15 days) that false cycle goes (9 right
    of 10 with the pulse trains, from 9 of 11); nothing else changes, in any
    configuration.

## 0.57.0

- Steps: a switch-on freed from a pair the curve does not support **no
  longer takes a switch-off later** than the one it was dropped with
  (#200). Paired again (0.55.0), such a switch-on could go to a switch-off
  hours later, across a busy hour whose other uses held the curve up: on
  the reference installation a switch-on of 417 W, dropped with a
  switch-off seven minutes later, made a use of 449 W lasting 2 h 35 over
  a lunch, and a use of 1 h 25 whose two steps had the same size was
  dropped for it.
  - The rule is the one a freed switch-off already follows, mirrored: its
    load was not there up to that switch-off, so it is not up to a later
    one. A step that was in no dropped pair pairs as before.
  - On the reference installation (15 days): that use goes and the one it
    had displaced is back; the devices compared with their plug are found
    as before.

## 0.56.0

- Steps: a pair whose switch-on and switch-off are **far apart in size** is
  now checked against what the surer uses leave (#198). A use is measured
  on the whole house's curve: while another appliance runs, the lowest
  readings never come near the base, and the switch-on of one appliance
  and the switch-off of another passed as one use although the curve was
  back to its level in between (+606 W and −464 W seventeen minutes apart,
  over a use of 290 W).
  - Such a pair (its two steps differ by three quarters of the pairing
    tolerance or more) must show once the uses whose steps agree are taken
    out of the curve while they run: 40 % of its power, at least. A pair
    whose steps agree is never doubted that way, and its steps, once
    freed, are paired again (0.55.0).
  - On the reference installation (15 days): 8 such uses go and 3 are
    paired differently; two small uses of hours, hidden under them, are
    found again (five hours at 137 W, three and a half at 86 W). The
    devices compared with their plug are found as before.

## 0.55.0

- Steps: the switch-on and the switch-off of a pair the curve does not
  support are **paired again** (#189). The validation dropped such a pair
  and left its two steps alone, although each could still have its own
  match: a short use whose switch-off was first given to an older
  switch-on of about that size (a load long gone) was lost with it.
  - The steps left are paired again, and all the pairs validated together,
    until nothing new comes (four passes at most). A switch-off of a
    dropped pair only takes a switch-on **more recent** than the one it was
    dropped with: the load was not there from that one, so it was not from
    an earlier one either (a longer span only hides the same minutes).
  - On the reference installation (15 days): about two more uses a day,
    most of them bursts of seconds to a few minutes whose two steps are a
    minute apart and of the same size; a pump hidden from the analysis is
    found on one more of its 15 runs.
- Cycles: whether a use is on the curve all along (the use of a wrong pair
  is not taken out of a cycle's heating, 0.51.0) is read on the points the
  step detector read, a late solar reading set aside, as the pairing does
  since 0.53.0: half a minute of a solar production not yet reported is no
  longer an absence. No change on the reference days.
- Live view: the feed no longer closes a switch-on with a switch-off of the
  same size across a whole minute where the house draws less than half the
  pair's power above its base (the night's rule since 0.53.0). The base is
  that of the last analysed day, or the lowest minute the view has seen
  since it started when that is lower; before the first analysed day the
  feed pairs as before. Replayed over the same 15 days, a quarter of the
  feed's uses crossed such a minute (274 of 1100); 3 still do. The
  switch-off then closes the right line, or is a line of its own, and a
  switch-on whose load is gone stays "running" until it expires, as any
  switch-on whose switch-off was not seen.

## 0.54.0

- The review offers a **whole run** of a named variable appliance to it
  (#190). A heat pump's hot-water run is sometimes steady enough for the
  step pairing to make one long use of it (600 W for an hour and a half,
  ~1 to 3 kWh), which then has a steady signature of its own (`long-…`)
  instead of being one of the appliance's blocks. Taking such uses back
  automatically would also take other long loads of that power, so you
  decide: a steady signature to review whose uses last **an hour or more**
  (the median) and whose power lies where the appliance was seen (from the
  lowest to the highest of its named `var-…` signatures and of their uses
  since they are named, without the tolerance of the blocks) gets the same
  `part_of` as another power level (#181), with `"via": "run"`. With
  integration 0.39.0 its card says "Probably a whole run of Heat pump" and
  opens on *Merge into an appliance* with the appliance chosen; nothing is
  merged before you validate.
  - The duration test is what keeps short appliances out: a kettle or a
    toaster lasts minutes, an oven, a hob or a dishwasher's heating 10 to
    40 minutes; on a contributor's days the long uses in the heat pump's
    range lasted 70 minutes to 4 hours, and the uses of 20 to 60 minutes
    there were the oven, the hob or a load of 21 minutes each evening.
  - Another long steady appliance at that power (a water heater) is offered
    too: choose another way to track it in the form.
- Nothing changes in the analysis, the registry or the reports, nor while
  no variable signature is named.

## 0.53.0

- Steps: a switch-on is no longer paired with a switch-off of the same size
  when the load was off in between (#184). An appliance of 770 W that ran
  four minutes was reported as a use of an hour: its own switch-off had been
  given to an older switch-on of about that size (a pair the validation then
  dropped, without pairing again), and its switch-on was closed an hour
  later by another appliance's switch-off. The validation let it through
  (an hour with one minute off).
  - A switch-off is now given the closest switch-on **the curve allows**:
    not one with a whole minute, between the two, where the house draws less
    than half the pair's power above its base. It takes the next closest
    one, or stays alone.
  - The level is read on the points the step detector read (a late solar
    reading set aside), and nothing is taken out of it: other appliances
    running at that time only hold the curve up, so a wrong pair can still
    be missed, and a use that is there is not refused.
  - The uses of a day change wherever such pairs were made: fewer uses of
    hours made of two unrelated steps, more short uses where the curve shows
    them (a thermostat's bursts are grouped into one cycling use more
    often). The small uses of the adaptive threshold and the live view's
    feed pair as before.

## 0.52.0

- A named variable appliance is one **range** of power, not several centres
  (#181). A heat pump's high level follows the weather and the hot water, so
  one appliance ended with several `var-…` signatures: each night's blocks
  were clustered again around their centres, a second cluster next to a
  named signature became a new signature to review, and a named signature
  whose centre had moved stayed behind without a use.
  - **In the registry**, the `var-…` signatures named for one appliance
    cover one range, from the lowest of them less the tolerance (50 %) to
    the highest plus the tolerance, and what their uses covered since they
    are named (`seen_w`). A block anywhere in that range is a use of the
    appliance, of the nearest of its signatures, and makes no new signature;
    a signature that was not named and lies in the range joins it. A
    signature you ignored keeps the blocks nearer to it. The daily analysis
    follows the same range for what a named block takes back (`range_w` of
    the models).
  - **In the review**, a new `var-…` signature whose range touches the
    appliance's (a hot-water run at 2.9 kW for a heat pump named up to
    2 kW) is offered to that appliance: `GET /api/review` gives it
    `part_of` (`{key, name, via: "variable", range_w}`), and with
    integration 0.38.0 its card says "Probably another power level of Heat
    pump" and opens on *Merge into an appliance* with the appliance chosen;
    you can still name a new appliance instead. One far from the range (an
    EV charge at 7 kW) is proposed as before.
  On a contributor's six days (heat pump with its own sub-meter, 57.4 kWh),
  every `var-…` signature named as soon as it appears: 5 signatures, two of
  them left without a use, become 3 that share all the blocks (4 → 4 with
  `pulse_trains`, none left behind); named when the review proposes them,
  3 → 3 (4 → 3 with `pulse_trains`). The blocks and their energy are the
  same (48.1 kWh confirmed of 61.8; 48.4 of 58.3 with `pulse_trains`).
- Nothing changes while no variable signature is named: the reports and the
  reference benchmark are identical with `variable_blocks`, with and without
  `pulse_trains`.

## 0.51.0

- Multi-phase cycles: a use the steps paired wrongly over a cycle's heating
  is no longer taken out of it (#182). On a busy morning the steps may pair
  the switch-on of a use with a switch-off of the same size an hour later
  that was not its own: the "use" then runs across whatever happened in
  between. When that was the last heating of a dishwasher's run, 770 W were
  taken out of it, the heating read 1.3 kW instead of 2 kW, and the run did
  not count for its programme. Such a use is told from the curve (in a
  whole minute of its span the load holds less than half its power), and
  while a heating of the cycle runs it claims at most what the load holds
  besides the heating and the other uses. A use that does run during the
  heating is on the curve above it and is taken out whole, as before.
  Engine only: the day's uses, their energy and the report are unchanged
  but for the candidate cycles and the cycles recognised.

## 0.50.0

- Multi-phase cycles: fewer false candidate cycles, and two runs back to
  back are both learned from (#177).
  - **One heating and the house's loads after it is no candidate.** A kettle
    or an oven at 20:40, then the television and the lights until bedtime,
    was a candidate cycle every evening ("a heating, then 300 W for an hour
    and a half", cut 100 minutes after the heating). A candidate of a single
    heating is now dropped when the house still draws that low power after
    its end **and** it weighs more energy than the heating. A washing
    machine is unchanged: its activity ends, or weighs less than its
    heating. Candidates with two heatings apart are not concerned.
  - **A heating the steps did not pair whole is no cycle.** With an
    undeclared water heater, the steps sometimes make a use of 50 minutes of
    a heating of three hours; the two hours left in the curve counted as the
    "low activity" of a cycle, and the water heater was proposed as a cycle
    of one 160-minute heating. The low activity is now what the candidate
    draws **under** the heating power, and a candidate with a heating phase
    longer than 2 h 30 is dropped.
  - **A chain of heatings longer than a cycle is cut where its two pieces
    are the shortest**, not at the heating that made it too long: two runs
    back to back are two candidates of two heatings (they were three
    heatings, then one), also with a kettle of that power before the first
    run or an unrelated heating two hours after the last.
  - **The programmes that recur adopt first** in the registry. A cluster of
    two candidates could take a third one's heatings, then lose its own two
    to a programme seen three times: a "cluster" made of a part alone, and a
    true run not counted for its programme.
  - Reports: `cycles` lists fewer candidates; nothing else changes without a
    validated cycle signature.

## 0.49.0

- A named variable appliance (a heat pump whose `var-…` signature an
  appliance names) and the uses around its blocks (#133):
  - **It claims its runs before the pairing.** A run the pairing took first
    (a hot-water run on top of the heating, paired into dozens of uses of
    every size) left pieces of a block, and a block only took back the uses
    lying inside it. The run is now looked for with those uses left in the
    curve; where a block of the named power lies in it, a use of the run is
    the appliance's when the run is there without it (a load that starts or
    carries on the run stays itself) and when the block does not then go
    beyond what the uses and the blocks it replaces covered (no evening
    taken along).
  - **It leaves the appliances of their own alone.** The registry tells the
    analysis the signatures of simple and cycling uses that an appliance
    names, that the review validated, or that were seen three times not
    inside a block of a named variable signature: a kettle, a hob, a water
    heater are no longer absorbed when they run during a block.
  On a contributor's six days against the heat pump's own sub-meter
  (57.4 kWh), with its signatures named: 46.0 → 48.1 kWh of the blocks
  confirmed minute by minute (46.3 → 48.4 with `pulse_trains`), the
  hot-water run of 5.6 kWh from 1.9 to 5.9 kWh in blocks, and no more energy
  in blocks that the sub-meter does not confirm (13.8 → 13.7 kWh; 9.8 → 9.9).
- Nothing changes while no variable signature is named: the reports and the
  reference benchmark are identical with `variable_blocks`, with and without
  `pulse_trains`.

## 0.48.0

- A template the user marked as an estimate is no longer subtracted as a
  sub-meter (#175). Home Assistant cannot tell a template computing a fixed
  power while a relay is on from a sum of real meters, so the integration
  (0.36.0+) lets the user mark it as an estimate in the panel; integration
  0.37.0 now sends the marks with the appliances (`estimate_marks` in
  `PUT /api/appliances`), and the add-on gives such a device the role
  `marked`: not subtracted, its load stays in the house curve, to be found
  as a signature or measured from its appliance's relay, as before an
  appliance replaces it in the Energy dashboard. Unmarking makes it a
  sub-meter again. Both apply from the next analysis.
- Without marks (an older integration, or none) nothing changes; the
  integration sends the key only to this add-on or a newer one.

## 0.47.0

- Multi-phase cycles: a programme is learned from the days where its cycle
  is not alone too (#161).
  - **A heating joins the chain closest in power** (it joined the latest one
    within 15 %): a 1.7 kW use of an hour between a dishwasher's heatings of
    2.1 and 2.0 kW took the second one, and the cycle was two candidates,
    neither of them the programme.
  - **A chain of heatings never spans more than a cycle** (4 hours). Two
    runs back to back, or a heater cycling all morning, were one chain too
    long for a cycle, and nothing was kept of it: the next heating now
    starts another chain, and each is a candidate. A candidate too long
    because of what runs before its first heating is cut there (as it
    already was after its last one).
  - **The programmes that recur are looked for inside the candidates that
    recur nowhere.** A candidate may hold more than a cycle: an unrelated
    use of the cycle's own power between its heatings, two runs, the
    heatings of a whole morning. When a programme seen whole at least twice
    has its heatings among those of such a candidate (same powers and
    lengths, same delays), that part of the candidate counts as one more
    cycle of it: the programme is proposed sooner, and its count, days and
    hours include those runs. Its template (phases, energy per cycle) is
    still learned from the whole cycles only.
  - **A single heating seen only between the heatings of a programme is no
    signature**: a towel rail or an oven switched on during the dishwasher
    every evening, with the dishwasher's pump around it, looked like a
    cycle of its own and was proposed as one. It needs three cycles that
    are not inside another programme's.
- Nothing changes in the cycles recognised once a programme is validated,
  nor in the rest of the analysis; `cycles` (the candidates) of a day can
  differ.

## 0.46.0

- Blocks of variable power (`variable_blocks`, or a named variable
  appliance): a block running at midnight is one use, of the day it started
  (#163). A heat pump's night block was a stub on the first day (up to
  midnight, or nothing when it started in the last quarter of an hour) and a
  second block on the next day: two uses, two occurrences in the registry,
  often two signatures. As for the multi-phase cycles (#131):
  - the day of its start reads it whole in the hours after the day (the
    4 h 20 already read for the cycles, as far as they are recorded), what
    explains those hours taken out (the uses paired there, the switched
    loads);
  - the next day finds it again as a `carried` block (`carried: true` in the
    report's activations): the energy of its own hours, no use of its own
    (not counted by the registry nor in the hourly statistics' uses);
  - the energy is split at midnight, not moved.
  A steady use running through midnight no longer leaves a stub block on
  the day of its start. Limits: a block is read as far as the look-ahead
  goes, and one that started more than 3 hours before midnight is still
  only counted up to midnight on the next day's side.

## 0.45.0

- An appliance followed by an operation state of which nothing is known yet
  (its first runs, or an appliance whose runs never agree, such as a
  heat-pump dryer) no longer takes every use found during its run (#166).
  Only the uses that look like the run itself are its own:
  - a use of a power that **makes up the run**: the uses of that power
    (within 15 %) hold at least a quarter of what the run drew above the
    usual level of the house. A dishwasher's heatings, a few minutes at 2 kW
    each, are most of its run; so is the single use that is a steady
    appliance's whole run;
  - a use that draws no more than the **level of the run** (25 % allowed):
    what the run holds at least half of its time besides the uses found in
    it. A dryer's own steps are under its level.

  Every other use is another appliance's, as with a known appliance: it
  stays a use (an activation, a signature) and the run is measured without
  it. An appliance on a plug, a kettle or a hob used during the run of a
  dishwasher that has not learned its cycle yet is found again. Nothing is
  counted twice. A use inside the runs of two such appliances goes to the
  one it weighs the most in.
- Nothing changes once the appliance is known (its linked signatures, or
  what its state taught after two runs that agree).
- Limits: a long use that weighs a quarter of the run (an oven for a
  quarter of an hour during a dishwasher's run) is still counted in it, as
  is a use of the power of its heatings; in a run of which the appliance
  itself is a small part (a short programme at a busy hour), its heatings
  can be left as uses, counted once all the same.

## 0.44.0

- Reports: each sub-meter of `submeters` has a compact profile of its day
  (#162): `running_w`, its power while it runs (the level at which it uses
  half of its energy, standby apart), and `on_s`, how long it ran. Unlike
  its per-minute `power`, the day summaries keep it. It is computed from the
  full per-minute power, so a device that switches more than 288 times a
  day (whose `power` is averaged to fit) has it exact.
- Duplicates of a real measurement (#141): the sub-meter's power is now
  read from the summaries' profile, so the detection no longer depends on
  the 7 days of full reports; the days summarised before this version still
  use their full report while it is kept.
- With integration 0.35.0, an appliance a real sensor duplicates also gets
  a notice in **Settings → Repairs**, linking to the *Appliances* tab where
  *Merge* and *Delete* are; it goes away once the appliance is merged or
  deleted, or the mark removed.
- The analysis itself is unchanged.

## 0.41.0

- What the curve shows during the run of an appliance followed by an
  operation state (a `sensor`, `run` / `stop`) is counted once (#130). Such
  an appliance is measured as everything the house draws above its usual
  level around the run, and the uses found meanwhile (its own heatings, a
  kettle, an oven) were also uses and signatures of their own: counted
  twice in the day's uses and in the registry, and its heatings were
  proposed in the review as an appliance to name. Once the day's uses are
  known, each run is now settled:
  - a use inside the run (one that starts before it or ends after it is
    never half-claimed) that agrees with what the appliance is known to draw
    is **its own**: it is no longer an activation nor a signature, and is
    listed in the report's new `own_uses` (with its `load`). What is known:
    the signatures linked to the appliance, and what its state taught so far
    (#142) once two of its runs agree, the heatings of its cycle or its
    level. Before anything is known, every use inside the run is its own:
    the energy is where it was, without the duplicate;
  - every other use is **another appliance's** and stays a use: the run is
    measured again on the load without it, its baseline too, so a neighbour
    that runs just before or after no longer raises it;
  - runs of two such appliances that overlap no longer hold each other's
    power: the one that started last is measured first and taken out of the
    load the other is measured on.
- A day without a run of such an appliance gives the same report as before.
  Relays and variable loads are unchanged.
- Limits: a use of the same power as one of the appliance's heatings (a
  2 kW kettle during a dishwasher's run) is counted in it, for at most twice
  its cycle's heating time; what the curve did not find as a use (a slow
  ramp) stays in the run.
- `tools/benchmark.py --learn-state` analyses each day with what the state
  taught on the days before, as the add-on does.

## 0.40.0

- An appliance found in the curve that a real plug or sub-meter measures is
  detected (#141). When a plug is missing for a while (unavailable for a
  week, or bought after the appliance was recognised) the appliance is in
  the whole-house curve and gets a signature, which may have been named;
  once the plug measures again, that signature is a duplicate of it. After
  each night's registry update the add-on now compares the signatures with
  the measured (not estimated) sub-meters over the stored days: a signature
  found on at least 3 days the sub-meter did not measure, no longer found on
  the days it measures (at least 3, and enough of them for its absence to
  mean something for an appliance that is not used every day), of the
  sub-meter's power (within 30 %) and daily energy (within a factor 2), is
  marked `measured_by` in the registry (`entity_id`, `name`, `state`,
  `since`, and what was compared). The mark stays while nothing contradicts
  it, also after the days it was found on are forgotten.
- Review: a signature a sub-meter measures is no longer proposed
  (`review_state` `measured`, counted in `counts.measured`). When the
  sub-meter stops measuring (`measured_by.state` `unavailable`) it is
  proposed again, with `measured_by` telling since when.
- Reports: `config.submeters` lists the sub-meters used on the day with the
  share of the day each one had a reading (`coverage`), so that a day a plug
  measured only in part is not read as a day it measured.
- With integration 0.32.0, the appliance's card says "Now measured by …"
  and offers *Merge with …* or *Delete this duplicate* instead of *Add to
  the Energy dashboard* and *Replace*.
- The analysis itself is unchanged.

## 0.39.0

- An appliance followed by its operation state learns its signature by
  itself (#142). A dishwasher or a dryer declared with its `run` / `stop`
  state had its energy from the first day, but its signature was learned
  only after *Learn from its state* was pressed on its card, which few
  people find. With integration 0.31.0 the learning starts when the
  appliance is created, and at the first synchronisation after the update
  for those that exist, with the entities of its device (phase, counter,
  programme) that no other appliance uses. Nothing changes in what is
  measured while it learns. Not for a relay (its steps are its own
  already), an appliance with a power sensor or a signature, nor one whose
  learning the user stopped or finished.
- The days already stored count: at its first catch-up the add-on reads the
  state's history over the stored days once (one request a day, the
  analysis is not run again) and keeps their runs, so the card shows what
  the past weeks hold instead of starting from nothing.
- A run that ends after midnight is one run. It was cut at midnight into
  two partial uses (a first half without its end, a tail without its
  start), which a dishwasher started in the evening did every time: half
  its uses were of no use to learn from, and its signature could not be
  recognised. The run now belongs to the day it starts in and is measured
  whole, on the hours the analysis already reads after the day (#131); one
  still running at the end of those hours is kept out of the learning.
- *Finish* for a state: offered once the curve found at least two of the
  appliance's uses with the learned signature (`min_found` in the status;
  `POST /api/teaching` answers `422 not_validated` before that). An
  appliance the curve cannot tell apart (a heat-pump dryer's slow 500 W)
  stays measured by its state, and its card says so.
- `tools/benchmark.py --learn-state ENTITY[=STATE]` replays that learning
  on recorded days.
- Integration 0.31.0: the card says when the recorder does not keep the
  state (nothing can be learned from it); *Stop learning* is remembered, so
  the learning does not start again by itself.

## 0.38.0

- Blocks of variable power (experimental option): a short stop no longer
  cuts a block (#133). An inverter heat pump stops for three or four minutes
  to defrost, or between heating and hot water, and runs again: each stop
  ended the block and started another, so a night's run was three or four
  uses, each with its own level before and often its own signature. A stop
  of up to 5 minutes is now part of the block when what follows it lasts at
  least 5 minutes (a kettle switched on after the end does not carry the
  block on); a dip of up to 2 minutes is passed as before.
- The blocks are grouped into signatures on their high level within 50 %
  instead of 30 %: the high level of a heat pump follows the weather and the
  hot water, and one appliance made five or six signatures to recognise and
  name. Existing `var-…` signatures are regrouped at the next analysis.
- Measured on a contributor's house against the heat pump's own sub-meter
  (6 days, 41 runs, 57 kWh): 48 blocks instead of 60, 32 runs found as one
  block instead of 26, two signatures in the registry instead of five, and
  44 kWh of the heat pump's energy in the blocks instead of 42. Nothing
  changes without the option.

## 0.37.0

- Multi-phase cycles: another appliance heating between a cycle's heatings,
  or over one of them, no longer cuts the cycle (#132). The heatings of a
  cycle were chained in start order, each against the one just before: a
  towel rail or an oven between the two heatings of a dishwasher (another
  power) cut the chain, and a car charging for two hours from before the
  first heating pushed the cycle's window after its own end. In a house
  that starts several loads at the same off-peak hour that is every night,
  and the programme was never proposed. A heating now joins the latest
  chain **of its own power** (within 15 %, at most 2 h 30 after its last
  heating): chains of different powers may interleave, each one a
  candidate of its own, and the other chain's heatings are taken out of
  the cycle's power like any other use. Only what heats before a cycle's
  first heating or after its last one bounds it, as before; two chains of
  one power are still kept apart.
- A top-up heating (#151, 0.36.0) is chained whatever heats between the
  first heating and it (it stopped at the next heating of any power).
- Two recognised cycles may now run over the same minutes (a washing
  machine during a dryer's run): the nearest to its template is recognised
  first and the other does not count again the low power that one took;
  their heatings are separate uses, each in its own cycle.
- Not changed: an unrelated heating of the cycle's own power between its
  heatings is still chained with them (a candidate with three heatings,
  not compared with the programme's two); once the programme is named, it
  is found from its heatings alone, as before.

## 0.36.0

- Multi-phase cycles: a short heating of a second element is a heating of
  the cycle (#151). A dishwasher heats for 21 minutes at 1.5 kW, switches a
  2.2 kW element on a few seconds later for three minutes, and heats a last
  time with that element for four and a half minutes two hours later. That
  last heating is shorter than a heating phase (5 minutes) and not of the
  first one's power: it stayed a plain use, as a kettle would, and the
  programme was a cycle with one heating that ended long before its end.
  The changeover now shows the appliance's second element: a short burst
  of heating power that starts within a minute of the end of a heating (or
  ends that close to its start), at another power. The bursts of that power
  that follow, up to 2 h 30 after the cycle's last heating and before
  another cycle's heating, are the cycle's (their energy is in it), and
  those lasting at least 2 min 30 are heatings of it: the cycle runs to
  them, and such a heating is a phase with its own start, length and power,
  so that the programme is learned and recognised with its two heatings.
- A short burst is still left alone when nothing shows it is the
  appliance's: one of another power (a kettle, a toaster), one of the
  heating's own power, one next to a cycle that showed no second element.
- A candidate cycle that low activity stretches past the longest cycle (4 h)
  after its last heating (a load that runs on beside it) is cut there
  instead of being dropped.

## 0.35.0

- Steps: a level change during a silence of the meter is a step (#149).
  Home Assistant records a reading when its value changes and some meters
  drop readings, so the curve can stay without a reading for a minute or
  more while an appliance draws a steady power. When the appliance stopped
  during such a silence, the reading that ends it was not judged (there was
  nothing in the detector's window before it): the rise had no fall, and the
  use was never counted. The level before that reading is now the one that
  held through the silence (the last reading before it; the median of the
  readings around that one when it is just one reading of a noisy level),
  and the step is dated at the reading that ends the silence. For a silence
  of 5 minutes at most: a longer one is a hole in the data, as before.
- Nothing changes for a meter that has no silence longer than the
  detector's window (20 s, or 3.1 times its reporting interval). The live
  view finds the same steps.

## 0.34.0

- A load that stops seconds before another starts is two steps (#150). A
  dishwasher ends a 1.5 kW heating and, six seconds later, switches a
  2.2 kW element on for three minutes: a meter reporting every 15 s shows
  one low reading between the two levels, and the step detector, which
  compares medians so that one reading cannot make a step, reported the net
  change only (a rise of 0.7 kW). The heating then never ended, the burst
  ended three times bigger than it began, and neither was a use: the
  programme's first heating was missing from every cycle. The analysis now
  reads such a dip on the readings themselves: shorter than what the
  detector tells apart, at least a step threshold under two **steady**
  levels that differ, and deep enough to be the stop of a load that
  started in the 6 hours before. The net step is replaced by the two that
  happened; the heating is one use that ends in the dip, the burst a short
  use of its own.
- Nothing changes away from such a dip: a load that switches off and on
  again (the level comes back), a hob modulating, a thermostat's bursts, an
  oven's pulses (the levels are not steady) and a low reading that stops
  nothing keep the detector's steps. On the reference data (15 days) four
  changeovers are found, the multi-phase cycles are the same, and one more
  run of a measured pump is found whole.
- Not in the live view, which shows the net step until the night.

## 0.33.0

- Pulse trains (#134), new option `pulse_trains`, off by default,
  experimental: an oven keeping its temperature switches its full power on
  for some tens of seconds, at irregular intervals, for the length of the
  bake. Each pulse was a use of its own, read at a different power by the
  meter (a pulse of one or two readings is often caught halfway), so one
  bake became a dozen signatures, none of them the oven, and a "multi-phase
  cycle to name". With the option, the nightly analysis first looks for
  such trains in the curve itself: excursions of less than 5 minutes above
  the level under them, at least 6 of them no more than 2 minutes apart,
  all of one power (the one their flat tops show, 600 W at least; a pulse
  caught halfway counts as that power). A train is one use of kind
  `cycling` (`pulses: true` in the report), with the energy of its pulses
  and the heating-up before the first one; trains of the same power are one
  signature, to name once. The trains are then taken out of the curve and
  the rest is analysed as before, so the appliances that run during a bake
  are found under it.
- A train the analysis already understands is left to it: a heater's
  regular bursts, a hob session whose pulses pair, the heatings of a
  recognised cycle.
- Without the option nothing changes (same reports, byte for byte, on the
  reference data). `tools/benchmark.py --pulses` measures the option.
- Integration 0.29.0: the option is in *Settings → Detection thresholds*.

## 0.32.0

- Multi-phase appliances: a cycle that runs through midnight (#131). A day
  was analysed up to midnight and a cycle was left to the day of its start,
  so a programme whose heatings are on both sides of midnight (a delayed
  start at 22:00 in off-peak hours, the second heating after midnight) was
  never a candidate, on either day, and a named programme was never
  recognised there. The analysis of a day now also reads the 4 h 20 after it
  (the longest cycle, and the load around it), **for the cycles only**: a
  cycle that starts before midnight is found whole and reported by the day
  of its start, once (`cycles`). The next day finds it again in its hours
  of context and, when it is a named programme, counts its heating after
  midnight as that cycle and not as a use of its own. Its energy is split
  at midnight as for any use: each day counts the hours it has of it; the
  hourly statistics count one use, on the day of the start.
- Everything else in a day's report is what it was: the steps, the uses and
  the energy of a day do not depend on the hours after it.
- A day analysed before those hours are recorded (the add-on restarted just
  after midnight, or an `analysis_time` before 04:20) is analysed with what
  there is and again at a later pass (`ahead_s` in the report: how long
  after the day was read).
- Fixed: with a named programme, a cycle recognised from its heatings whose
  template ended after the last reading of the day (both heatings late in
  the evening) made the analysis of that day fail.
- `tools/benchmark.py` reads the same hours after each day, and counts a
  cycle that runs through midnight once.

## 0.31.0

- Live view, guided mode (#129): the stop of the appliance being taught is
  no longer left to the feed's pairing alone (a confirmed off-step of about
  the size of the switch-on), which never saw the stop of a small appliance
  whose inrush passed the step threshold, a stop in stages or as a ramp, a
  stop another load moved with, an off-step smaller than the on-step, and
  came minutes late on a slow meter. Once the panel says which event is the
  appliance (`POST /api/live/guided`), the add-on also looks for its stop in
  the level of the house: back to what it was before the switch-on, for
  three readings. When the user says "it is off", it looks with wider rules
  (a wider tolerance on that level, two readings, a load of another size
  that came and went since, or a drop of about the on-step, in one step or
  spread over two minutes, when the level is not back) and, if nothing is
  clear after the meter's lag, answers with the largest drop it saw for the
  user to accept, or to give the time of the stop. An event closed that way
  carries `closed_by` (`baseline`, `drop`, `user`); the off-steps of that
  stop open no line of their own in the feed.
- Each decision of a guided use is logged at INFO level (`guided mode
  «name»: ...`): the event taken, its baseline, the stop found and by which
  rule, or what was seen when none was.
- Nothing changes for the events nobody guides, nor for the nightly
  analysis.

## 0.30.0

- Taught small appliances (#80): the stop as the house has it (#120). The
  plug measures its own appliance; the house meter sees what stops with it.
  Each day keeps, with each use of the plug, every low step down of the
  house curve at the plug's stop (`stop` in the use's `house`: time from the
  plug's edge, size, reactive power of what stopped), and what the plug lost
  there when it is the last stage of a stop in stages (`stop_plug_w`).
- A stop that is not the usual off-step and that two uses showed is learned
  as a stop of its own (`stops` in the template: size, tolerance, reactive
  power of all that stops there): the appliance with what shares its power
  strip, the last stage of a stop in stages. The search accepts an off-step
  that fits any of them; with a reactive power in the template, another stop
  only when its own reactive power is known and agrees. The use keeps the
  power of its on-step, and a stop in stages ends at its last stage.
- A reading of the plug taken while the appliance switches (92 W, 26 W half
  a minute later, then nothing) is no longer read as a stage: the off-step
  of that use is observed.
- Reports without a taught signature are unchanged, and so is a template
  whose plug showed no second stop twice. On the reference installation (a
  television, 9 days of its plug) nothing else stops with it the same way
  twice, and the held-out figures are those of before (`docs/design.md`,
  § 4.16).
- `tools/benchmark.py --teach`: the template's other stops are listed.

## 0.29.0

- Review: a new decision `reopen` (`POST /api/review`) for a signature that
  was named by mistake and goes **back to review** (#128, integration
  0.25.0: *Back to review* on an appliance). Once its appliance no longer
  declares it, the signature is `proposed` again, whatever its number of
  uses, instead of `ignored` as after a deleted appliance; it stays so until
  another decision. Nothing else changes: reports and registry are the same.

## 0.28.0

- The report gives each smart plug and sensor on its own (#64): `submeters`
  lists every measured or estimated device that drew something, with its
  name (the one of the Energy dashboard), its energy of the day and the
  changes of its per-minute power. The panel (integration 0.24.0) then shows
  one row per device in *What used energy* and in the timeline, instead of
  one row for all of them.
- The totals and the curve are unchanged (`submetered` and `estimated` are
  still there), so an older panel shows the new reports as before, and the
  reports made before this version keep their single row.
- The size stays bounded: at most 288 changes of power are kept per device
  and day (a standby that flickers by a watt is one entry), about 7 KB more
  per day (gzip) on an installation with 30 measured devices, 37 KB at the
  very most. The day summaries, kept longer, only keep the energy of each
  device.
- A peak names the devices of its measured and estimated parts (the largest,
  5 at most).
- A sub-meter given by hand (option `submeters`) is named after its sensor's
  friendly name instead of its entity id.

## 0.27.0

- Multi-phase appliances (#26): cycles whose low phases the curve does not
  show. Heatings of about the same power (within 15 %) at most 2 h 30 apart
  are one candidate cycle, whatever runs between them: a dishwasher's pump
  of a few tens of watts is often under the noise or mixed with the
  evening's loads, and its two heatings were two candidates, or none. A
  candidate with two heatings apart no longer needs low activity between
  them; its own power is counted above the load around it, and it is
  trimmed to its first and last active minute.
- Two cycles with 2 to 4 heatings are also compared on their heatings alone
  (power, duration, delay from the first heating) when that is closer: the
  registry now proposes a programme whose low phases change with what else
  the house draws. Template offsets are counted from the first heating.
- A validated template with 2 to 4 heatings is also searched from its
  heatings at the delays it gives (`skeleton: true` in the report's
  `cycles`): a cycle is recognised even when another appliance runs between
  its heatings, which keep their own activations.
- A recognised cycle's power outside its heatings is capped at 1.5 times its
  template's there (0 outside it): the loads running beside it are no longer
  counted in it.
- Without a validated template the reports are unchanged, except the list of
  candidate cycles.
- `tools/benchmark.py --cycle-truth ENTITY[=STATE]`: a connected appliance's
  operation state as the truth of its cycles, the appliance left in the
  curve; each `multiphase` signature of the registry is scored as if
  validated (runs found, right detections, energy against the run mode).

## 0.26.0

- Variable loads (#16). A switched load can be declared variable
  (`switched_loads[].variable: true` in the settings, `variable` on an
  appliance's switched-load source): an EV charger, an inverter heat pump
  whose entity (a relay, a charging state, a compressor sensor) tells when it
  runs. It is measured over each run from the curve like an operation state
  (mode `variable`, runs up to 12 hours), and it claims every step (and low
  step) within a minute of its runs: its modulation is no longer paired into
  uses of nothing real nor proposed for review. Its power is taken out of the
  multi-phase candidates and of the variable blocks. A use of another
  appliance inside one of its runs is counted in it.
- A named variable appliance: the `variable` signatures (#109) an appliance
  names or the review validated are looked for even without
  `variable_blocks`, and a block of their power absorbs the simple and
  cycling uses inside it (not above 1.25 times its power): they leave the
  activations and the daily signatures, and the block is measured again with
  them. Nothing moves before the user named it.
- Integration 0.23.0: *Power varies while it runs* when adding or linking an
  appliance driven by a switch, and on the switched loads of the options;
  English and French.

## 0.25.0

- Blocks of variable power (#109), option `variable_blocks`, off by default,
  experimental. An inverter heat pump starts with a ramp, modulates while it
  runs and ends with a step, in stages or with a ramp down: the pairing of
  on- and off-steps of the same size hardly ever made a use of it, and its
  energy stayed unexplained. With the option, the analysis ends with a look
  at what is left unexplained, minute by minute: what rises by at least the
  step threshold within 5 minutes (a step or a ramp) and stays at least half
  of it above the level before for 15 minutes to 12 hours, with a mean of at
  least the threshold, is one use, measured by its energy above that level.
- Such a use is an activation with `variable: true`, `level_w` and `max_w`;
  its `power_w` is its high level (90th percentile) and `duty` its mean over
  it. Blocks of similar power (30 %) make signatures of kind and band
  `variable` (`var-<power>w`) in the day and in the registry
  (`variable_tol`), proposed for review and nameable by an appliance.
- Nothing else of the analysis changes: the uses found from the steps are
  taken out before a block is measured; without the option the reports are
  byte-identical. On the reference installation (no heat pump) the step
  engine's figures are equal, and the unexplained share goes from 9.9 % to
  7.3 % (cooking sessions and unpaired heatings become blocks).
- `tools/benchmark.py --variable`: the share of the blocks and their
  signatures.
- Integration 0.20.0: the option in the settings (thresholds), English and
  French; the panel names the kind ("up to 1.3 kW, varying").

## 0.24.0

- A past day analysed again (`POST /api/analyze?day=`, the backfill, a
  change of settings) uses a device of the Energy dashboard whose sensor is
  unavailable now, when it has readings on that day (#104): it is a
  sub-meter of that day over the hours its readings cover (a plug added or
  dropped in the middle of the day is subtracted where it measured, 0 W
  elsewhere, as for any sub-meter with a gap), so the days it measured no
  longer change, and its appliance is no longer found again as a signature
  or a cold appliance while it is measured. The live view keeps today's
  rule (available now).
- The `unavailable` finding of such a device says, in `params`, whether its
  readings of the day were used (`history`) and the share of the day they
  cover (`coverage`); `config.tracked` gives its role that day.
- Integration 0.20.0: the panel tells the two cases in English and French.

## 0.23.0

- Peaks: the parts listed at a peak's maximum never add up to more than the
  house draws (#107). The known loads, then the signatures, are scaled down
  to what is left, as the curve already did for the totals; `scaled_from_w`
  keeps the power before. `unexplained_w` is never negative any more.
- Overlapping uses of one power are checked together: the closest size
  could pair the off-step of one cycle of an appliance with the on-step of
  another, and each such use passed on its own while the house never drew
  their sum. Wherever a use overlaps another of about its power, the load
  must now carry 80 % of the sum of the uses running there; the uses the
  load supports best are kept first. On the reference installation the
  negative peaks disappear, and 0 to 6 stacked uses a day (up to 1.3 kWh)
  go back to the unexplained part; quiet days are unchanged.

## 0.22.0

- Teacher plug for small appliances (#80), with `adaptive_threshold`,
  experimental. An appliance under the smallest step tracked that the curve
  can still show (the floor is the measured noise of the curve, not a fixed
  power) is no longer refused. What is learned is what the whole-house curve
  shows when the plug says it runs: its on-step and its off-step as the house
  meter sees them (they may differ, and differ from the plug's power), its
  reactive power when `reactive_power` reads it, its durations.
- Once the curve showed three uses, each night searches the day for the
  template learned from the days before (the analysis is not changed), and
  `GET /api/teaching` gives the result in `small`: uses found, right
  detections, and the detections' energy inside and outside the plug's uses.
  *Finish* is refused (`not_validated`) until five uses were searched for,
  70 % of them found and 80 % of the detections right; under that the plug is
  better kept as a sub-meter.
- A taught appliance gets a signature of kind `small` of its own
  (`taught-<power>w`) with its template. The daily analysis searches for it
  before the blind search of the long small uses: its own tolerance on each
  edge, its reactive power, its durations; more tolerant where an edge's
  reactive power confirms it (an edge hidden by a big load, another load that
  starts within a minute of the stop, a load of the same power that stops
  during the use), and never an edge of another reactive power nor a duration
  never seen. Its uses carry `taught`; a blind signature of the same power
  keeps the others. Without a taught signature the reports are unchanged.
- The nightly self-test covers a taught signature when its plug is kept as a
  sub-meter.
- `tools/benchmark.py --teach ENTITY[=NAME] --teach-days N`: a plug teaches
  for its first days, is removed, and the days after are scored against it.
  On the reference installation (a television of 93 W, 3 days of teaching,
  4 days and 4 sessions after) the taught signature is the television's (2
  detections, both right, 4 % of its energy outside its sessions, against 1
  right in 12 and 70 % for the blind signature of that power) but finds no
  more of it: no session whole either way, each one starting while the hob
  or other big loads switch. See `docs/design.md`, § 4.16.

## 0.21.0

- House meter (#97): the new option `house_entity` (also in the
  integration's options) takes a meter of the house itself, downstream of
  the battery and the solar inverter. The house curve, its steps and its
  peaks then come from it, and the residual is that meter minus the
  sub-meters: grid, solar and battery sensors read at different instants
  (a cloud integration polled every few seconds) no longer make false steps
  when the battery starts or stops or a cloud passes. They are still read
  for the day totals and the night threshold. The late solar readings are
  not set aside with such a meter, and `slow_solar_meter` is not reported.
  The live view follows the same meter, and does not mark a power change as
  doubtful because the production moved with it. A sensor missing from Home
  Assistant is reported as unavailable, and the analysis goes back to grid
  + solar + battery. Off by default: nothing changes without it.
- The meter must be downstream of the battery and the inverter and upstream
  of every sub-meter that is subtracted; a grid power sensor is still
  needed, for the day's import and export.
- With a house meter the reactive power (#112) is not read: its sensor is
  the grid meter's, and a power change of the house is not one of the grid.
  The report says so (`quality.reactive`: `reason: "house_meter"`). The
  adaptive threshold, the cold appliances and the long small uses read the
  house meter's curve as they read any other.
- `tools/benchmark.py --house ENTITY`, also read by `--from-report`.
- Integration 0.18.0: the *House power* field in the options, English and
  French.

## 0.20.1

- Long small uses beside a connected appliance (#115). While an appliance
  followed by its state (a dishwasher, a dryer) was in that state, the
  level the long small uses are read on was unknown from the start of the
  state to its end, two to four hours a day on some installations: a small
  appliance that started three minutes after a cycle was not found, the
  half hour before it being unknown. The level is now unknown only in the
  minutes where the appliance draws more than 30 W above its baseline; the
  minutes where it idles (the drying of a dishwasher) are read.
- No long small use is made across a stretch where such an appliance draws
  for more than a quarter of an hour, and what the house draws above the
  baseline during the state stays the appliance's: a use that starts
  during it is not reported. The appliance's own phases are never a long
  small use.
- `tools/benchmark.py` analyses each day on the window the add-on uses (no
  history after the end of the day), and `--from-report FILE` takes the
  meters, the devices and the switched loads from a daily report of the
  add-on. The figures given for the long small uses and the reactive power
  were measured without the connected appliances of the installation and
  were too good: the design document gives them again in the add-on's
  conditions.

## 0.20.0

- Reactive power (#112), with `adaptive_threshold` and the new option
  `reactive_power` (off by default, experimental): when the grid meter also
  reports its power factor, or its reactive power, each power change gets a
  reactive step next to its active one. It tells apart two small appliances
  of the same power, a motor, a heating element and an electronic power
  supply having different ones.
- The sensor is found on the device of the grid power sensor (its reactive
  power in var, else its power factor), or named with `reactive_entity`.
  Its unit, its rounding and its sign convention are read from its values;
  a power factor whose sign does not tell inductive from capacitive is not
  used, and the report says so (`quality.reactive`). The sign is trusted
  only when it is seen both with and against the sign of the active power,
  on 20 readings and 0.2 % of those that say something (not at about 100 %,
  not near zero power, not around a change of direction of the grid power).
- Small uses: an on-step and an off-step whose reactive steps disagree are
  no longer paired (the off-step of a compressor no longer closes a
  television of its power). Cold appliances: a step of another reactive
  power is not an edge of the appliance, and two appliances with the same
  steps and another reactive power are two appliances. Signatures of kind
  `small`: one power and two reactive powers are two signatures. The small
  uses, the cold appliances and the signatures that were measured carry
  their reactive power (`reactive_var`, var).
- A reactive step is measured only where its uncertainty allows: with a
  power factor rounded to one percent, while the house draws under about
  1 kW; and, with solar panels, only while they produce nothing. A step
  that is not measured is read as before.
- Nothing changes without `adaptive_threshold`, without `reactive_power`, or
  without such a sensor.
- `tools/benchmark.py --power-factor ENTITY` (or `--reactive ENTITY`): the
  analysis reads the reactive power, and a truth plug also gets its score
  without the uses that have another reactive power than the appliance's.
- Integration 0.17.0: the option and its sensor in the settings (thresholds).

## 0.19.0

- Long small uses (#110), with `adaptive_threshold`: a small appliance that
  stays on for hours (a television, a set-top box, a desktop computer at
  about 100 W) is looked for as one use. Its two steps are no longer enough
  to accept it: the level of the curve, without what is already explained,
  must go up at its start, stay up, and come down at its end. When a big
  load or the solar production hides one of its two steps, the other end is
  where the raised level stops; such a use is marked `completed`, and each
  end says how it was found (`detected` or `level`). A use the level does
  not support is not reported.
- An appliance that starts or stops in two steps a few seconds apart (two
  low steps of the same sign within a minute) is seen as one edge of their
  summed size.
- What is taken out of the level under a use: a load of the fixed
  thresholds or a switched load goes from the size of its on-step to the
  size of its off-step along a settling curve, so that a water heater
  that draws 100 W less when it stops than when it starts does not hide,
  or cut, the small use that runs with it.
- The low steps the cold appliances took (their detected and completed
  runs) are no longer paired into small uses, and a pair of low steps half
  an hour or more apart is dropped when the level does not support it: the
  `small_uses` list loses the fragments made of a television's on-step and
  a fridge's off-step, and the pairs of unrelated steps hours apart. The
  cold appliances themselves are found as before.
- A long small use that comes back (4 uses on 3 days, at the same power)
  becomes a signature of kind `small` (`small-90w`), proposed for review
  like the others: it can be named, validated and made an appliance. From
  the next analysis on, its uses are activations of the day (`small`), with
  their energy in the breakdown and in the statistics. A one-off stays in
  `small_uses` (`long`).
- Nothing changes without `adaptive_threshold`.
- `tools/benchmark.py --truth ENTITY[=NAME]`: a plug on an appliance that
  is not declared to the analysis is only the truth; the result says how
  many of its uses are found whole, the precision and the energy against
  the plug, split into what lies inside the plug's runs (the share of the
  appliance's consumption that is found) and outside them. With `--adaptive` the days are analysed in order.
- Integration 0.16.0: the panel names the kind of these signatures.

## 0.18.4

- A grid connection declared in the Energy dashboard by its power sensor
  alone (no import meter, Home Assistant 2025.11+) is read; it was skipped.
- The power sensor declared with an individual device of the Energy
  dashboard (`stat_rate`) is its sub-meter, before the sensor guessed from
  its energy sensor's device. A guessed sensor you excluded from the
  subtraction, or that teaches an appliance, stays the device's.

## 0.18.3

- The power sensors declared in the Energy dashboard are used. Since Home
  Assistant 2025.11 a grid, solar or battery source can carry its power
  sensor (`stat_rate`), in Home Assistant's sign convention (grid positive
  when importing, battery positive when discharging), including the sensor
  Home Assistant makes from an inverted or split one. It now wins over the
  sensor guessed from the energy sensor's device, which stays the fallback.
  A declared battery sensor raises no "battery sign" finding.
- `grid_invert` / `battery_invert` are not applied to a declared sensor
  (unless the grid or battery entity is set by hand): its sign is already
  Home Assistant's, and an option ticked for the guessed raw sensor would
  invert it again. The new finding `invert_ignored` says so, to untick it.
- Integration 0.15.2: the panel tells that finding in English and French.

## 0.18.2

- Labelled examples: "too small" is decided from the measured noise of the
  curve (#100), as learning from a measured device and the self-test do
  since 0.17.0. An example the analysis did not find and whose power is
  under the step threshold gets the new reason `small_untracked` in
  `GET /api/examples` when its power reaches the smallest step the curve can
  show (`quality.meters.visible_w` over the last 14 analysed days): seen on
  the whole-house curve, too small to be tracked yet. Under it, and while no
  report has the figure, it stays `too_small`.
- With `adaptive_threshold`, such an example is also looked for in the day's
  small uses, with the overlap rule of the activations: when one is the
  example, the reason is `small_untracked` and the item carries it in the
  new field `small_use`. The example stays pending: small uses are not
  tracked.
- Integration 0.15.1: the appliance's card tells the two cases of its
  labelled examples apart, English and French.

## 0.18.1

- Adaptive threshold: the low steps a switched load's transition makes are
  explained by that load (#99). A load under the step threshold behind a
  configured switch (a relay driving a 100 W pump, a towel rail on its low
  setting) left a low step each time it switched, and those steps could be
  paired into a small use, or learned as a cold appliance, although the
  installation already knew what they were. They are now matched to the
  switch's transitions with the rule of the other steps (within 30 s, the
  right sign, a size that agrees with the load's power, either polarity) and
  left out of the small uses and of the cold appliances.
- The switched load itself is unchanged: its power and its energy are still
  measured from the steps of the fixed thresholds only (a load seen only in
  the low steps stays at 0 W). No report field changes, and with
  `adaptive_threshold` off the reports are the ones of 0.18.0.

## 0.18.0

- Cold appliances (#89): fridges and freezers, behind the new option
  `cold_appliances`, **off by default** (experimental; it needs
  `adaptive_threshold` and does nothing without it). The low steps of the
  adaptive threshold that come back with the same sizes, the same run length
  and a regular pause are learned in the quiet hours (no solar production,
  no larger appliance switching; at least 5 runs) as one appliance: its
  on-step, its off-step (a compressor starts higher than it stops, which is
  what tells two such appliances apart), its usual run lengths and its usual
  pause.
- The appliance is then followed through the whole day with that model: a
  detection that spanned two runs is split, a run with one step missing is
  completed (the other edge is looked for in the curve where the run length
  says it is due), one or two runs missing between two others are filled.
  Where more is missing (busy hours) no run is reported: the energy is
  **estimated** from the duty learned in the quiet hours and given apart
  (`estimated_kwh`), an estimate, not a detection.
- A new kind of signature, `cold` (`cold-80w`), in the daily report
  (`cold`: the model, the runs with how each was found, the estimated spans,
  the energy) and in the registry, which keeps the model from day to day: on
  a day whose night taught nothing the appliance is still followed, and one
  that is gone is no longer reported. It is reviewed, named and counted in
  the hourly statistics like the others; its energy leaves the unexplained
  share of the day. Only these regular groups reach the review: the other
  small uses stay where they were.
- With either option off, the reports are the ones of 0.17.0. The live view
  is unchanged (cold appliances are a nightly analysis).
- Integration 0.15.0: *Cold appliances (fridge, freezer)* in the options
  (*Thresholds*), English and French; the panel names such a signature
  ("Runs in cycles all day, about 80 W, every 43 min"), shows its cycle in
  the review and says which part of its energy is estimated.
- `tools/benchmark.py --cold`: the days are analysed in order with the models
  learned before each, and a hidden device gets the score of the cold
  appliance its absence adds: runs found and right, by night and by day, and
  daily energy against the device's own meter.

## 0.17.0

- Step threshold adapted to the noise of the curve (#88), behind the new
  option `adaptive_threshold`, **off by default** (experimental). The fixed
  thresholds were chosen for the noisiest hour of the curve and apply at
  3 a.m. too, where a freezer's 80 W steps are twenty times the noise and
  were never found. With the option, the noise is measured along the curve
  (the robust spread, over the last 30 minutes, of the changes the step
  detector looks at) and a change smaller than the fixed thresholds is also
  kept when it reaches `max(40 W, 4 × noise)`: about 40 W in a quiet night,
  100 to 200 W under a changing sky, nothing where the curve is noisier.
- Such **small uses** are kept apart: listed in the daily report
  (`small_uses`: `start`, `end`, `power_w`, `on_w`, `off_w`), never in the
  activations, the signatures, the registry, the review, the breakdown of the
  curve nor the statistics. Everything else is found exactly as without the
  option (same steps, activations, signatures and energies), and the night
  threshold still decides which uses are normal ones. Grouping the small uses
  that come back regularly (a fridge, a freezer) and proposing those is the
  next step (#89).
- The live view applies the same rule and gives the same steps as the night;
  its feed does not show the small uses.
- "Too low for the whole-house curve" is now decided from the measured noise,
  not from the thresholds. Every report carries the meters' quality
  (`quality.meters`: reporting intervals of the grid and solar meters, noise
  of the curve apart from and during the solar hours, and `visible_w`, the
  smallest step the curve can show), whatever the option. Learning from a
  measured device and the self-test add `visible` to the learned signature:
  an appliance under the thresholds but above the noise is "seen on the
  whole-house curve, too small to be tracked yet" (integration 0.14.0 for
  the text); it is still not taught nor tested, since small uses are not
  tracked.
- Integration 0.14.0: *Threshold adapted to the noise of the curve* in the
  options (*Thresholds*), English and French.
- `tools/benchmark.py`: the meters' quality comes from the engine
  (`nilm_core/quality.py`); `--adaptive`; and a second score that needs no
  signature registry (a use of a hidden device is found when uses of similar
  power cover half of it), overall and apart from / during the solar hours,
  in the table, the JSON result and `--compare`.
- On the reference installation (8 days), with the option: 52 % of a hidden
  freezer's 110 cycles are found (56 % without solar production, 45 % with)
  and 82 % of the detections are right (92 % and 50 %); 42 small uses a day
  are listed; signatures, steps, energy shares and the other devices' scores
  are unchanged.

## 0.16.0

- The regular bursts of a thermostat are one cycling use (#87). A heater
  regulating on its own thermostat switches on for some tens of seconds every
  few minutes: its steps are too far apart for a cycling session, so each burst
  was a short use of its own (a "40 s appliance" used hundreds of times a
  month, hiding the appliances worth naming in the review). After the pairing,
  short uses (under 5 minutes) and cycling sessions of at least 600 W and of
  the same power (within 20 %) are grouped when they come back regularly: bursts
  less than 2 minutes apart are one block (a radiator bursting while its
  pilot-wire relay allows it), a block starts at most 15 minutes after the
  previous one and within 25 % of the usual period, and a series needs 4
  blocks (it may then miss one). Two kettles twenty minutes apart, a microwave
  used several times around a meal, hob sessions and the heating phases of
  multi-phase cycles are unchanged. The series is a cycling activation (power,
  duty, on-time, period) of the `cyc-…` signature, with `blocks`: when it was
  on.
- A cycling use is counted in the minutes it is on (its own on/off pattern)
  instead of its mean power all along: the curve and the hourly statistics of
  a thermostat, and of a hob, are exact. The energy of a use is unchanged.
- Entity suggestions compare each block of a series, so a relay or a
  thermostat that follows the bursts is still found.
- Live tab: a thermostat is one line per burst until its fourth block, then
  one session line (the lines of its bursts leave the feed; each new burst
  shows while it is on, then joins the session). A short use of at least 600 W
  is also compared with the cycling signatures.
- Solar: late readings no longer make false steps in the daytime (#86). The
  house load is grid + solar, two meters that do not report together: when a
  cloud passes, the grid reading moves at once and the solar reading comes
  later, so a step appeared, then cancelled itself (about half of the daytime
  steps of 300 to 600 W on the reference installation). With a PV meter, the
  samples whose solar value is about to move (by half the step threshold or
  more, within 60 s) are now set aside before the step detection, which gets
  the level before the doubt instead (`steps.SolarHold`): a cloud gives no
  step, and an appliance that switched meanwhile gives one step with its real
  size, up to a minute late. No setting; nothing changes without a PV meter
  nor while the panels produce nothing, and the curve and the energies are
  unchanged.
- The live view applies the same rule (same steps as the night): while the
  panels produce, the steps come once the solar value has changed, a minute
  later at most.
- New finding `slow_solar_meter` (*Things to check*, integration 0.13.0 for
  the translated text): the solar power sensor takes more than 60 s to report
  a change of the production, so clouds cannot be told from appliances in the
  daytime. The report's `quality` gets `solar_interval_s` and `solar_held`
  (only with a PV meter).
- Sub-meters that do not report with the grid meter no longer leave false
  steps (#85). A sub-meter is subtracted reading by reading, but a smart plug
  announces a change tens of seconds before or after the grid meter, or only
  every 40 s, and an appliance that modulates every few seconds is read at
  different instants by its plug and by the grid meter: the subtraction left
  pulses and holes of the appliance's power, so phantom steps, activations
  and signatures. The energy (curve, totals) keeps the subtraction; the
  steps it leaves are now marked as explained by the sub-meter and ignored
  by the pairing: a step where the sub-meter's own reading changes the other
  way while the house does not follow (its report), the house's step of the
  same size within 45 s of it, and the steps around a sub-meter that
  modulates. An installation whose sub-meters report with the grid meter is
  analysed exactly as before; estimated sub-meters explain nothing; a device
  hidden by the self-test keeps its steps. The report's `quality` gains
  `submeters`: per measured sub-meter, the steps explained and the measured
  lag of its reports (`lag_s`, `lag_min_s`, `lag_max_s`); `quality.steps`
  leaves the explained steps out. Live tab: with measured sub-meters a step
  is confirmed once none of them can explain it any more (about a minute
  after it, as with the night threshold), and a step made by a late report
  is cancelled; the live steps stay those of the night.
- Learn from a connected appliance (integration 0.13.0): an alert or event
  state (all its options among `off`, `on`, `present`, `confirmed`, `none`,
  `true`, `false`: "salt nearly empty", "programme finished"...) is no longer
  proposed as the phase or the programme; it stays listed for a manual
  choice. Between two programmes, the active one wins over the one selected
  for the next start (Home Connect `active_program` / `selected_program`).

## 0.15.0

- Containment suggestions require specificity, not just inclusion (#82). In
  winter, thermostats of water radiators, heating "comfort" sensors, a pool
  pump's schedule or a cover were suggested for any daytime signature: they
  contained its uses because both follow the clock. A containment candidate
  now also needs `lift` (`contained / time_share`) of at least 2 (an entity
  on half of the day or more is never suggested) and `shifted_chance` of at
  most 10⁻⁴: the chance of that many sessions inside if each session were
  moved to the same hours of the other compared days (Poisson-binomial,
  `baseline` the mean of those probabilities). `used` is kept but its
  threshold is lowered from 0.3 to 0.1 (a radiator whose relay is a switched
  load leaves only some of its cycles to its signature). Containment
  candidates are ranked by `lift`. Known limit: an entity on at the same
  hours every day cannot be told from a coincidence by containment.

## 0.14.0

- Connected appliances as ground truth (#79). An appliance can learn from its
  operation state (a `sensor` such as `run` / `stop`) instead of a power
  sensor: teacher `{"mode": "state", "on_states", "phase_entity"?,
  "energy_entity"?, "program_entity"?}`. Each run of the state is measured on
  the house curve (residual load above its baseline around the run, tolerant to
  a gradual start), classified like a measured run (steady, cycling,
  multi-phase), its phases named by the phase state, its programme noted, and
  its energy checked and scaled against a coarse energy counter once the runs
  counted 1 kWh. A multi-phase appliance learns one template per recorded
  programme; `POST /api/teaching` returns the other programmes' signatures in
  `programs`. The report's `ground_truth` and `GET /api/teaching` carry the new
  fields (`mode`, `program_recorded`, `named_phases`, `counter_kwh`,
  `counter_ratio`, `programs`...).
- Switched loads driven by an operation state (a `sensor` entity) are measured
  over each run (`known_loads[].mode: "run"`, `runs`) instead of from the power
  step at their transitions: a ramping start or a multi-phase cycle now gets
  its energy. Such a load marks no step and claims no power from the
  multi-phase candidates (its own signature can still be learned); it takes the
  room first in the curve breakdown. Relays (`switch`, `input_boolean`...)
  are unchanged.
- Flat power sensors: a device of the Energy dashboard whose power sensor stays
  constant all day while its energy counter increases is `energy_only` that
  day (not subtracted, not used by the self-test), with the new finding
  `flat_power_sensor` (`{name, power_entity, power_w, energy_kwh}`).
- Integration (0.12.0): websocket `energy_mapper/connected_devices`
  (administrators: the devices with an operation state and the entities
  proposed for each, with whether the recorder keeps them) and
  `energy_mapper/teach` with `mode: "state"` (on an appliance, or a new one
  named `name`, optionally tracked by its state); *Finish* keeps the state as a
  source and adds the learned signatures. The panel's *Appliances* tab gets
  *Learn from a connected appliance*, the learning card its energy, phases and
  programmes, and the finding *Power sensor stuck*.

## 0.13.0

- Night threshold (#77): the new option `night_step_threshold_w` (empty by
  default: off) lowers the step threshold only while the solar panels produce
  nothing. A step of at least `step_threshold_w` is kept as before; a smaller
  one, of at least `night_step_threshold_w`, only when the PV production is
  known and its median stays below 20 W in the minute before and after the
  step. It removes the false midday steps that come from the PV and grid
  meters drifting apart, and still reveals small evening appliances. No
  effect without a PV sensor; between 50 W and `step_threshold_w`, checked by
  the settings (`PUT /api/settings`).
- The nightly analysis (`detect_steps`, `report.find_steps`) and the live view
  (`StepStream`, `LiveDetector`) apply the same rule, so a replayed day still
  gives exactly the steps of the night. With the option, a live step is
  confirmed once the minute of PV after it is known.
- `GET /api/live`: `night_threshold_w` (null when off) and `now.pv_quiet`
  (whether it applies now), for the panel's guided mode ("too weak").
- Teaching, self-test and labelled examples call an appliance "too low for
  the whole-house curve" below the smallest threshold that applies (the night
  one when it applies).

## 0.12.0

- Live view, core (#17, part 1 of 4): the engine can now run on a stream of
  readings, for the coming *Live* tab of the panel. Nothing changes for the
  user yet: no new API, option or behaviour.
- `nilm_core/signal.py`: `SampleBuilder` builds the samples of the night one
  reading at a time (same hold rules for PV, battery and sub-meters, shared
  through `sample_at`), up to a time bound so that meters reported at
  different times are combined as the night combines them.
- `nilm_core/steps.py`: `StepStream` is the step detector of the night,
  streamed. Fed with the same points and meter interval, its confirmed steps
  are exactly those of `detect_steps`; a provisional step comes after 3
  readings (or 10 s), then is confirmed or cancelled (a spike).
- `nilm_core/live.py`: live events (a switch-on completed by its off-step with
  the night's pairing rule, alternating steps grouped into a session with the
  night's cycling rule, an off-step whose switch-on was not seen), the 3 best
  candidates of each event among the registry signatures and the switches that
  just changed, with a confidence score from 0 to 1, a "solar moved at the
  same time" flag, and `replay`, which streams a stored day.
- `Matcher.near` lists the registry signatures near a power, with the
  registry's tolerance, for the candidates.
- Live view, on-demand service (#17, part 2 of 4): `GET /api/live?since=<seq>`
  is a long-poll (25 s at most) with sequence numbers: a snapshot of the last
  15 minutes (curve, events, "now" summary), then only the new samples and
  the events that appeared or changed. `GET /api/live/stats` gives the state,
  readings per second, processing times (median, 99th percentile), lag and
  buffer sizes.
- The first request starts a `live` thread: it subscribes to the state
  changes of the analysed meters and switched loads only
  (`subscribe_entities` over the add-on's websocket client), replays the last
  15 minutes of history, reconnects and fills the gap after an outage, ranks
  the candidates again after a registry update or review decision, and
  starts again when the settings or the appliances' sources change. It stops
  after 2 minutes without a request (no cost when nobody looks) and, for 5
  minutes, when processing falls more than 30 s behind (self-protection). The
  nightly analysis is never affected.
- New option `live_view` (on by default): the kill switch of the live view.
- The websocket client waits for a message with a timeout without losing a
  frame received in part.
- Labelled examples (#17, part 3 of 4): an appliance pushed with `examples`
  (at most 20: `{"t_on", "t_off" or null, "power_w", "source": "live" |
  "guided", "created", "signature_id"?, "live"?}`) is a small ground truth.
  `GET /api/examples` finds each example again in the analysed days (the
  activation that overlaps it by half of the shorter, or that starts within
  30 s of an open one), proposes the signature most examples were found as
  for an appliance that has none seen yet (`link`, replacing its expected
  ones), reports a signature of another appliance (`conflict`) and
  contradicting examples (`disagreement`), and counts `found` of `total`,
  with the reason of each pending example.
- `GET /api/live/event?id=&session=`: one event of the running live session,
  to label it (404 `not_found`, 409 `session_ended`).
- Integration (0.10.0): websocket `energy_mapper/live/label` (administrators)
  labels a live event or a measured use: names an unnamed signature (the
  review's validate decision, creating the appliance), adds an example to an
  appliance (merging an unnamed signature into it), creates a new appliance
  tracked in the curve (its expected signature at once when the stop is
  known, else when the stop arrives or at night), by a switch, a power sensor
  or a teaching sensor, or never proposes a signature again. The examples are
  stored in the appliances' subentries (so in every backup), follow merges,
  and the night's `link` is applied automatically. `energy_mapper/appliances`
  shows each appliance's examples and what the night found of them.
- Panel: the *Live* tab (#17, part 4 of 4), for every user, after *To review*,
  with a pulsing dot while it streams. It subscribes only while it is shown
  and the page is visible. The house curve of the last 15 minutes with a
  marker on each switch-on ("?" to label, "✓" known; select one to label
  it); *Now*: the current power, what probably runs, the plugs and switches
  on, the unidentified rest and a split bar; *What just happened*: one line
  per event, completed by its stop, with its best candidate, a tag (new, seen
  before, known, labelled by you), the reasons of the candidates in words and
  the filter *To label*. Administrators label a line inline (candidates with
  score bars, a name with frequent names for that power, how to track it,
  the effect before and after saving), hide it (*Ignore*) or never see that
  signature again (*⋯*), and use the guided mode *I'm switching an appliance
  on* (two steps at once, nothing detected, too weak for the curve). Every
  status of the stream has its message. English and French, light and dark,
  from 360 px wide, keyboard accessible. The dev harness simulates a live
  stream.

## 0.11.0

- Findings (#34): each finding keeps its stable `kind` and gets structured
  `params` (the device `name`, the `source` of a missing power sensor:
  `grid`, `solar` or `device`, the `declared_kwh` and `measured_kwh` of a
  tracking gap), so the panel (integration 0.9.0) writes it in the user's
  language. `detail` stays, in English, as the fallback for older panels.
- Learn an appliance from a measured device (#14): an appliance pushed with a
  `teacher` (`{"entity_id": <power sensor>, "since"}`, a temporary smart plug)
  is learned from it. The sensor is never subtracted while it teaches (the
  appliance stays in the whole-house curve, as after the plug is gone; an
  Energy dashboard device gets the role `teacher`), and each analysed day keeps
  its runs in a new report field `ground_truth`: start, end, energy, power,
  kind (`steady`, `cycling` or `multiphase`, with the phases) and the periods
  the sensor reported.
- From these runs the add-on learns one signature of the existing kinds
  (steady power and duration band, cycling on-time and period, or the phase
  template of the most frequent programme), finds the registry signature it is
  and measures the recognition from the curve against the plug over the
  learning days: precision, recall, F1 and energy ratio, per day and in all.
  New `GET /api/teaching` (status) and `POST /api/teaching` (the signature to
  link, created as an expected signature when the registry has none; a
  multi-phase one with the learned template, so its cycles are recognised at
  once).
- The ground truth and the evaluation are a pure module of the engine
  (`nilm_core/groundtruth.py`), for the nightly self-test (#15) too.
- Nightly self-test (#15): after a pass, the newest day analysed is analysed
  again in memory with one measured device (a sub-meter that measures, not an
  estimate) **not subtracted**, from the histories already read. Its own
  readings are the truth; the signature learned from them is looked for in
  the hidden day (precision, recall, energy). The devices take turns (the
  oldest test first). The real report, the registry and the statistics never
  change; a failure only costs the test. Results in `/data/self_test.json`
  (60 days), summarised by the new `GET /api/self_test`: per device the
  success rate (the share of the true uses found again, from 5 uses; "not
  enough data" before, never 0 %), precision, energy ratio and trend.
- New setting and option `self_test_devices` (0 to 10, default 1; 0 disables
  the self-test).

## 0.10.0

- Settings (#33): `submeters_mode` `manual` makes `submeters` the exact list
  of sub-meters, possibly empty: "no sub-meters" now subtracts nothing
  instead of falling back to the Energy dashboard (it also overrides the
  add-on option). A `submeters` list alone is stored with the mode.
- Settings (#33): new `excluded_submeters`, automatic sub-meters (Energy
  dashboard or add-on option) that are not subtracted; their power stays in
  the residual and the tracked device gets the role `excluded`. Not accepted
  together with manual sub-meters.
- Integration 0.8.0 uses them: the options show which sub-meters and switched
  loads come from the Energy dashboard and which are user changes, and
  removing an automatic one from a list excludes it.
- Multi-phase appliances, first version (#26): dishwashers, washing machines
  and tumble dryers. Around each heating-like activation (steady, at least
  1 kW, 5 min to 2 h), the minutes where the load stays at least 50 W above
  the base (a local threshold far below the step threshold) are grouped into
  a candidate cycle and split into phases (heating, motor). Reports list them
  in a new `cycles` field.
- Signature registry: recurring candidate cycles (at least 3, clustered on a
  distance between their phase sequences) become signatures of kind
  `multiphase` (band `cycle`, id `cycle-<heating power>w`) with their
  template in `phases` and the typical energy of one cycle in `cycle_kwh`.
  They are proposed in the review like the other signatures.
- Once such a signature belongs to an appliance (named, or validated in the
  review), the nightly analysis recognises its cycles: each one becomes one
  activation (`multiphase: true`, its phases, its exact per-minute power)
  that replaces the activations inside it (its heating phases), so its
  energy, low-power phases included, is counted once. Before that, nothing
  changes in the attribution.
- An appliance can declare a `multiphase` signature as a source.

## 0.9.0

- Signature registry: each signature keeps its `occurrences` of the last 60
  days, `[start, duration_s, power_w]` (unix time, seconds, watts, integers),
  sorted by start, at most 600 (the most recent ones). They feed the day
  raster of the To review tab of the panel (#65) and come with each
  signature in `GET /api/review` and `GET /api/signatures`. Merged clusters
  union their occurrences; a signature carried forward without stored
  activations keeps its own, pruned to the window.
- A registry written by an older version is updated at the next start,
  from the stored day summaries (about 200 days are kept), so the existing
  signatures get their occurrences at once.

## 0.8.1

- Reports: new `estimated`, the part of `submetered` that comes from
  estimated devices (an estimation integration's power sensor driven by a
  light or another entity), in the curve points, the day totals and the peaks
  (part `estimated`). They are still subtracted before the analysis like the
  sub-meters; the panel shows them apart (#44).

## 0.8.0

- Entity suggestions compare attributes too (#43): `hvac_action` of climate
  entities and `action` of humidifiers, read as if they were states (a
  thermostat stays `heat` all winter; `hvac_action` tells when it heats).
  Their history is read in a separate, bounded request with attributes.
- Containment scoring (#43): an entity that stays in a state for long
  periods while the load cycles inside them is suggested when the signature
  only runs in that state (`match: "containment"`: share of its on-time
  inside, sessions inside, chance level, share of the entity's on periods
  used). Random entities and entities "on" most of the time stay rejected.
- The switched loads and the entities linked to an appliance are candidates:
  a suggestion that belongs to an appliance (one of its sources, or the same
  Home Assistant device) carries `appliance`, and the panel of the
  integration 0.6.0 proposes to merge the signature into it.
- Changes files version 2 (with the state at midnight and the attributes);
  the files of the last 30 days written before are read again once.
- `GET /api/review`: `attribute_candidates` in `suggest`; suggestions have
  `match`, `attribute` and `appliance`.

## 0.7.0

- Entity suggestions for the signatures to review (#41), with the integration
  0.5.0: every night the signatures proposed (and waiting) are compared with
  the state changes of the Home Assistant entities that may tell when an
  appliance runs (lights, switches, input booleans, fans, climate, water
  heaters, media players, binary sensors, `enum` sensors). An entity whose
  state changes at 80 % of a signature's starts and stops (at least 5 times on
  3 days), and whose own changes mostly happen then, is suggested, with the
  states in which the appliance runs. `GET /api/review` gives `suggestions`
  per signature and `suggest` (with the candidate domains that are not
  recorded).
- The changes of the candidate entities are read once per day from the
  recorder and kept 31 days in `/data/changes`; the suggestions in
  `/data/suggestions.json`.
- New setting `review_suggest_score` (80).
- History requests for many entities are split, so that a request stays
  short.

## 0.6.0

- Review of the signatures in the Energy Mapper panel (#10), with the
  integration 0.4.0: new endpoints `GET /api/review` (the signatures seen
  often enough to be an appliance, waiting and ignored, with their
  `review_state`) and `POST /api/review` (`validate`, `wait`, `ignore`,
  `restore`). Decisions are stored in the registry (`review` of a signature)
  and follow its id; a waiting signature comes back after twice as many uses
  or 14 days; an ignored one is kept after it fades out (the 100 most recent)
  so that it is not proposed again.
- New settings `review_min_uses` (5), `review_min_days` (3),
  `review_wait_days` (14) and `review_wait_factor` (2).

## 0.5.0

- The user's appliances, managed in Home Assistant by the Energy Mapper
  integration 0.3.0 (one config subentry each, #11): new endpoints
  `GET /api/appliances` and `PUT /api/appliances`, stored in
  `/data/appliances.json`. Signature sources give their signature its name
  (`label`, and the appliance's key as `appliance`; labels no appliance
  declares are cleared, and a declared signature lost from the registry is
  recreated); switched-load sources are analysed as switched loads named after
  the appliance; sub-meter sources are subtracted before the analysis.
- New endpoint `POST /api/signatures`: an appliance declared before it is seen
  ("Kettle, 2000 W"): an *expected* signature, named and never forgotten, whose
  id is taken by the first cluster of its group within 12 % of its power.
- New setting `excluded_switched_loads` (#33): switches of the Energy dashboard
  that are not measured as switched loads (their estimate is subtracted like
  any other). The integration adds the switch of a deleted appliance.
- Tracking gaps compare a switched load by entity, so a renamed one is still
  checked.

## 0.4.1

- Automatic configuration: Energy Mapper's own statistics
  (`energy_mapper:load_…` / `energy_mapper:signature_…`) in the Energy
  dashboard are recognised (role `energy_mapper`). An appliance whose
  estimate was replaced by its Energy Mapper statistic is no longer reported
  as unavailable, is never subtracted, and its relay stays a switched load
  with its learned polarity, without manual settings (#36). The mapping
  statistic id -> appliance is kept in `/data/statistic_ids.json`; a
  statistic the add-on cannot map gets the finding `unknown_statistic`.

## 0.4.0

- New endpoint `GET /api/hourly/YYYY-MM-DD`: the energy of each appliance per
  UTC hour of a day (switched loads by entity id, signatures by registry id),
  computed from the report's per-minute curve. The Energy Mapper integration
  0.2.0 imports it into Home Assistant's long-term statistics.
- `GET /api/days` also answers `generated`: when each full report was made,
  so the integration sees new and re-analysed days.

## 0.3.0

- Settings pushed by the Energy Mapper integration: new endpoints
  `GET /api/settings` and `PUT /api/settings`, stored in
  `/data/settings.json`. They take precedence over the add-on options; with
  no settings pushed, the add-on options work as before.

## 0.2.0

- Signature registry learned across days, with progressive forgetting
  (`half_life_days`, 30 by default) and stable signature ids; new endpoint
  `GET /api/signatures`; daily reports served with registry ids.
- Switched loads: learned power and polarity kept across days.
- Peaks: every report lists the day's top episodes (relative to the day's
  maximum) and flags as `notable` those above 80 % of the maximum of the last
  `peak_window_days` days (or above `peak_threshold_w` when it is set).
- Bounded storage: full reports gzip-compressed and kept
  `report_retention_days` (90) days, day summaries kept while they still
  count; existing reports are compressed on start.

## 0.1.0

- First version: nightly analysis of the previous day, configured from the
  Energy dashboard (manual overrides in the options).
- Backfill of the past days still held by the recorder on first start.
- Reports stored as JSON in `/data/reports` (included in Home Assistant backups).
- Internal HTTP API for the Energy Mapper integration, announced through
  Supervisor discovery.
