"""Pulse trains (#134): a heating element switched on and off irregularly.

An oven holds its temperature with pulses of its full power: a few minutes
on while it heats up, then 10 to 60 s on and a few seconds to a minute off
for half an hour or more, with no regular period. A meter reporting every
5 to 15 s catches most of these pulses halfway, and the step detector, which
compares the level over some tens of seconds on each side of a change, sees
neither their size nor their ends: the bake becomes a dozen uses of any
power between the threshold and the pulse's, on- and off-steps of different
pulses paired together.

This module reads the pulses on the readings themselves:

1. **The floor** under the pulses is the morphological opening of the curve
   over ``max_on_s`` (a rolling minimum, then a rolling maximum): what is
   left when everything shorter than that is taken off. A load that stays on
   longer (a heat pump under the oven, a hob's plate at full power) is in
   the floor with its exact edges, and is not a pulse.
2. **An excursion** is a run of readings at least the step threshold above
   the floor. It shows a **plateau** where three consecutive readings agree:
   the only place where the size of a pulse can be read.
3. **A train** is a string of excursions of one power, each starting at most
   ``gap_s`` after the previous one ended. The powers are tried from the
   highest plateau down: the pulses of a power are the excursions that reach
   a share of it and whose plateaus, if any, are all at that power (within
   ``size_tol``). An excursion that holds another level is another
   appliance and stays in the curve; so does whatever exceeds the pulse's
   power. Excursions that show no plateau at all make trains last, from
   their highest readings.

A train is one cycling use of the pulse's power whose on-time is the area of
its pulses over that power: its energy is what the curve shows, however the
pulses were sampled. The trains the step engine did not already resolve
(:func:`unresolved`) are then taken off the curve (:func:`cleaned`), and the
step engine runs again on what is left: the other appliances are found as if
the pulsing one had its own meter.

Pure Python, standard library only; linear in the number of readings.
"""

from __future__ import annotations

import bisect
import statistics
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from .activations import Activation


@dataclass(frozen=True)
class PulseConfig:
    min_w: float = 600.0  # as the cycling sessions and the bursts: a heating element
    # a pulse is on for less than this (the bursts' own limit); longer, the
    # load is in the floor and is a use of its own
    max_on_s: float = 300.0
    gap_s: float = 120.0  # a pulse starts at most this long after the previous one ended
    min_pulses: int = 6
    size_tol: float = 0.2  # the cycling tolerance, on the power of the train
    # a plateau: three consecutive readings within this share of their median
    flat_tol: float = 0.1
    # an excursion that shows no plateau (a pulse caught halfway) belongs to
    # a train when it reaches this share of its power
    min_share: float = 0.4
    # the power of a train without any plateau: this quantile of its peaks
    peak_quantile: float = 0.9
    # heating up, the element stays on longer than a pulse: up to this
    max_heat_s: float = 1800.0
    # a train is left to the step engine when it made a use of the pulse's
    # power of at least this share of its pulses (a hob's session, a
    # thermostat's bursts, kettles one after the other)
    resolved_share: float = 0.5


PULSES = PulseConfig()


@dataclass
class Train:
    """The pulses of one power: ``pulses`` are ``(start, end, on_s)``, the
    span of each excursion and its on-time at ``power_w`` (its area over the
    power); ``taken`` maps the index of a reading to the watts of it that
    are the train's."""

    power_w: float
    pulses: list[tuple[float, float, float]]
    taken: dict[int, float] = field(default_factory=dict, repr=False)
    levels: list[float] = field(default_factory=list, repr=False)  # the plateaus its power was read on
    heating_s: float = 0.0  # the full-power stretch it starts with (:func:`_heating_up`)

    @property
    def start(self) -> float:
        return self.pulses[0][0]

    @property
    def end(self) -> float:
        return self.pulses[-1][1]

    @property
    def on_s(self) -> float:
        return sum(p[2] for p in self.pulses)

    @property
    def energy_kwh(self) -> float:
        return self.power_w * self.on_s / 3.6e6

    def on_periods(self) -> list[tuple[float, float]]:
        """Each pulse as one on-period of its on-time, in the middle of its
        excursion: the pulse at full power the readings are the trace of."""
        out = []
        for start, end, on_s in self.pulses:
            mid = (start + end) / 2
            out.append((mid - on_s / 2, mid + on_s / 2))
        return out

    def activation(self) -> Activation:
        """The train as one cycling use (its on-periods are known: its
        energy, minute by minute, is that of its pulses)."""
        on = self.on_periods()
        start, end = on[0][0], on[-1][1]
        durations = [b - a for a, b in on]
        periods = [b[0] - a[0] for a, b in pairwise(on)]
        use = Activation(
            start=start,
            end=end,
            power_w=round(self.power_w, 1),
            cycling=True,
            duty=round(min(1.0, sum(durations) / (end - start)), 3) if end > start else 1.0,
            cycles=len(on),
            on_s=round(statistics.median(durations), 1),
            period_s=round(statistics.median(periods), 1) if periods else None,
            pulses=True,
        )
        use._on = ([p[0] for p in on], [p[1] for p in on])
        return use


def _rolling(ts: Sequence[float], xs: Sequence[float], half_s: float, lowest: bool) -> list[float]:
    """The minimum (``lowest``) or the maximum of ``xs`` over
    ``[t - half_s, t + half_s]`` around each reading (a monotonic queue)."""
    out = [0.0] * len(ts)
    queue: deque[int] = deque()
    j = 0
    for i, t in enumerate(ts):
        while j < len(ts) and ts[j] <= t + half_s:
            while queue and (xs[j] <= xs[queue[-1]] if lowest else xs[j] >= xs[queue[-1]]):
                queue.pop()
            queue.append(j)
            j += 1
        while ts[queue[0]] < t - half_s:
            queue.popleft()
        out[i] = xs[queue[0]]
    return out


def floor(ts: Sequence[float], xs: Sequence[float], max_on_s: float) -> list[float]:
    """The curve without what lasts less than ``max_on_s``: its opening (a
    rolling minimum, then a rolling maximum, over that width). Never above
    the curve; a level held longer keeps its exact edges."""
    half = max_on_s / 2
    return _rolling(ts, _rolling(ts, xs, half, True), half, False)


@dataclass
class _Excursion:
    first: int
    last: int
    peak: float
    plateaus: list[float]


def _excursions(ts, heights, threshold_w: float, cfg: PulseConfig) -> list[_Excursion]:
    out: list[_Excursion] = []
    i, n = 0, len(ts)
    while i < n:
        if heights[i] < threshold_w:
            i += 1
            continue
        j = i
        while j + 1 < n and heights[j + 1] >= threshold_w:
            j += 1
        levels = []
        for k in range(i, j - 1):
            three = heights[k : k + 3]
            level = statistics.median(three)
            if max(three) - min(three) <= cfg.flat_tol * level:
                levels.append(level)
        out.append(_Excursion(i, j, max(heights[i : j + 1]), levels))
        i = j + 1
    return out


def find_trains(
    points: Sequence[tuple[float, float]],
    threshold_w: float,
    config: PulseConfig = PULSES,
    blocked: Iterable[float] = (),
) -> list[Train]:
    """The pulse trains of ``points`` (``(timestamp, watts)``, in time
    order), by start. ``blocked``: times of changes that are already
    explained (the reports of a sub-meter, a switched load): an excursion
    around one of them is not a pulse."""
    cfg = config
    ts = [p[0] for p in points]
    xs = [p[1] for p in points]
    n = len(ts)
    if n < 3:
        return []
    base = floor(ts, xs, cfg.max_on_s)
    heights = [x - b for x, b in zip(xs, base, strict=True)]
    # a reading holds until the next one (meters report on change)
    held = [min(b - a, cfg.max_on_s) for a, b in pairwise(ts)] + [0.0]
    after = lambda e: ts[min(e.last + 1, n - 1)]  # noqa: E731  where the excursion is over
    excursions = _excursions(ts, heights, threshold_w, cfg)
    stops = sorted(blocked)
    if stops:
        excursions = [
            e
            for e in excursions
            if bisect.bisect_left(stops, ts[max(e.first - 1, 0)]) == bisect.bisect_right(stops, after(e))
        ]
    free = set(range(len(excursions)))
    trains: list[Train] = []

    def chains(candidates: list[int]) -> list[list[int]]:
        out: list[list[int]] = []
        for k in candidates:
            if out and ts[excursions[k].first] - after(excursions[out[-1][-1]]) <= cfg.gap_s:
                out[-1].append(k)
            else:
                out.append([k])
        return [c for c in out if len(c) >= cfg.min_pulses]

    def emit(chain: list[int], power: float) -> None:
        train = Train(
            power, [], levels=[max(e.plateaus) for e in (excursions[k] for k in chain) if e.plateaus]
        )
        for k in chain:
            e = excursions[k]
            area = 0.0
            for i in range(e.first, e.last + 1):
                w = min(heights[i], power)
                train.taken[i] = w
                area += w * held[i]
            train.pulses.append((ts[e.first], after(e), area / power))
        free.difference_update(chain)
        trains.append(train)

    def fits(k: int, power: float) -> bool:
        e = excursions[k]
        if e.plateaus:  # it shows its power: the train's, and nothing else
            return all(abs(level - power) <= cfg.size_tol * power for level in e.plateaus)
        # caught halfway: under the power, and not far under it
        return cfg.min_share * power <= e.peak <= (1 + cfg.size_tol) * power

    def search(shown: bool) -> None:
        """The trains of the powers the free excursions show (``shown``: on
        their plateaus; else, for those without any, by their peaks), from
        the highest down."""
        level = (lambda e: max(e.plateaus)) if shown else (lambda e: e.peak)
        tried = float("inf")
        while True:
            levels = sorted(
                (level(excursions[k]) for k in free if bool(excursions[k].plateaus) == shown), reverse=True
            )
            levels = [x for x in levels if x < tried]
            if not levels:
                return
            group = [x for x in levels if x >= levels[0] * (1 - cfg.size_tol)]
            power = statistics.median(group)
            if power < cfg.min_w:
                return
            found = False
            for chain in chains([k for k in sorted(free) if fits(k, power)]):
                peaks = sorted(excursions[k].peak for k in chain)
                reach = peaks[int(cfg.peak_quantile * (len(peaks) - 1))]  # its highest readings
                if shown:
                    # the power is that of all the plateaus of this size (a
                    # pulse read while another short load is on reads too
                    # high); the train must show it on a pulse of its own,
                    # and its highest readings must reach it
                    if reach < (1 - cfg.size_tol) * power or not any(excursions[k].plateaus for k in chain):
                        continue
                    emit(chain, power)
                    found = True
                elif reach >= cfg.min_w:
                    # without any plateau the power is the highest readings of
                    # the train: its pulses are those that fit that power
                    span = ts[excursions[chain[0]].first], after(excursions[chain[-1]])
                    for sub in chains([k for k in sorted(free) if fits(k, reach)]):
                        if ts[excursions[sub[0]].first] < span[1] and after(excursions[sub[-1]]) > span[0]:
                            emit(sub, reach)
                            found = True
            if not found:
                # nothing at this power: on to the next one down (well under
                # it when the levels are far apart: a bounded number of tries)
                tried = min(group[-1], levels[0] * (1 - cfg.size_tol / 2))

    search(True)
    search(False)  # then the excursions that never show a plateau (every pulse caught halfway)
    trains.sort(key=lambda t: t.start)
    _heating_up(trains, ts, base, held, cfg)
    return trains


def _heating_up(trains: list[Train], ts, base, held, cfg: PulseConfig) -> None:
    """The full-power stretch a train starts with: an element that heats up
    stays on longer than a pulse (``max_on_s``), so it is in the floor.
    Where the floor, at most ``gap_s`` before the first pulse of a train,
    comes down from a level that was the train's power above (within
    ``size_tol``) for less than ``max_heat_s``, after rising to it from
    about where it came back, that stretch is the train's first pulse."""
    for train in trains:
        power = train.power_w
        first = bisect.bisect_left(ts, train.start)
        lo = bisect.bisect_left(ts, train.start - cfg.gap_s)
        if not 0 < lo < first:
            continue
        ref = min(base[lo : first + 1])  # the floor under the first pulse
        high = lambda k: base[k] - ref >= (1 - cfg.size_tol) * power  # noqa: E731, B023
        j = first - 1
        while j >= lo and not high(j):
            j -= 1
        if j < lo:
            continue
        i = j
        while i > 0 and high(i - 1) and ts[j] - ts[i - 1] < cfg.max_heat_s:
            i -= 1
        if i == 0 or high(i - 1) or abs(base[i - 1] - ref) > cfg.size_tol * power:
            continue  # on for longer, or not a stretch of its own
        if statistics.median(base[i : j + 1]) - ref > (1 + cfg.size_tol) * power:
            continue
        area = 0.0
        for k in range(i, j + 1):
            w = min(base[k] - ref, power)
            train.taken[k] = train.taken.get(k, 0.0) + w
            area += w * held[k]
        span = ts[j + 1] - ts[i]
        train.pulses.insert(0, (ts[i], ts[j + 1], min(area / power, span)))
        train.heating_s = span


def unresolved(
    trains: list[Train],
    uses: Sequence[Activation],
    config: PulseConfig = PULSES,
    margin_s: float = 0.0,
) -> list[Train]:
    """The trains the step engine did not resolve, given the ``uses`` it
    made. A pulse is resolved when a use of the train's power (within
    ``size_tol``) is that pulse: a steady use within its excursion
    (``margin_s`` on each side), or an on-period of a cycling use that
    overlaps it. A train with ``resolved_share`` of its pulses resolved is
    left as the step engine has it, and so is one inside a recognised
    multi-phase cycle (its heatings are the programme's)."""
    cfg = config
    programme = lambda a: bool(getattr(a, "multiphase", False))  # noqa: E731
    out = []
    for train in trains:
        if any(
            programme(a) and min(a.end, train.end) - max(a.start, train.start) > (train.end - train.start) / 2
            for a in uses
        ):
            continue
        same = [
            a
            for a in uses
            if a.start < train.end
            and a.end > train.start
            and not programme(a)
            and abs(a.power_w - train.power_w) <= cfg.size_tol * train.power_w
        ]
        on: list[tuple[float, float]] = []
        for a in same:
            if a.cycling:
                on += zip(*a.on_periods(), strict=True)
        steady = [a for a in same if not a.cycling]
        resolved = 0
        for start, end, _ in train.pulses:
            if any(a.start >= start - margin_s and a.end <= end + margin_s for a in steady) or any(
                a < end and b > start for a, b in on
            ):
                resolved += 1
        if resolved < cfg.resolved_share * len(train.pulses):
            out.append(train)
    return out


def cleaned(values: Sequence[float], trains: Iterable[Train]) -> list[float]:
    """``values`` (the watts of the points the trains were found on) without
    the pulses of ``trains``."""
    out = list(values)
    for train in trains:
        for i, w in train.taken.items():
            out[i] -= w
    return out
