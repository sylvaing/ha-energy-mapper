"""A switched load is turned over, or held on, only on real evidence (#214).

The state a switch is in where the history starts is not a change of it, and
one step next to one change does not make an inverted load: a switch that
never changes in the day learns no power, has no on-period, and teaches the
registry nothing. Synthetic days only (no real data)."""

from __future__ import annotations

import datetime as dt
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "energy_mapper" / "app"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from nilm_core import AnalysisConfig, SwitchedLoadConfig, analyze, resolve_switched_load  # noqa: E402
from nilm_core.known import FLIP_MIN_MATCHED, explain_low_steps  # noqa: E402
from nilm_core.registry import update  # noqa: E402
from nilm_core.steps import Step  # noqa: E402
from synth import DAY0, HOUR, House, Steady  # noqa: E402

GRID = "sensor.grid_power"
RELAY = "switch.relay"
SINCE = DAY0 - 3 * HOUR  # where the histories start: the context before the day
END = DAY0 + 24 * HOUR
UTC_HOUR = lambda ts: dt.datetime.fromtimestamp(ts, dt.UTC).hour  # noqa: E731


def steps(*edges: tuple[float, float], low: bool = False) -> list[Step]:
    """Steps of the house load: ``(seconds after the start of the history, W)``."""
    return [Step(SINCE + t, d, 250, 250 + d, low=low) for t, d in sorted(edges)]


def states(*rows: tuple[float, str]) -> list[tuple[float, str]]:
    return [(SINCE + t, s) for t, s in rows]


def resolve(hist, found, cfg: SwitchedLoadConfig | None = None, since: float | None = SINCE):
    return resolve_switched_load(
        cfg or SwitchedLoadConfig(RELAY, "Relay"), hist, found, END, 300.0, since=since
    )


class InitialStateTest(unittest.TestCase):
    """The state the history starts in is where the switch was, not a change."""

    def assert_nothing(self, load, found):
        self.assertEqual((load.matched, load.intervals, load.inverted), (0, [], False))
        self.assertEqual(load.on_states, ("on",))
        self.assertEqual(load.power_w, 0.0)
        self.assertEqual([s.explained_by for s in found], [None] * len(found))

    def test_a_switch_that_never_changes_is_not_turned_over(self):
        # off all day; something of 1500 W starts as the history does
        found = steps((10, 1500), (5000, -1500), (40000, 900), (41000, -900))
        load = resolve(states((0, "off")), found)
        self.assert_nothing(load, found)
        self.assertEqual(load.transitions, 0)

    def test_nor_is_one_whose_history_starts_unavailable(self):
        # unavailable where the history starts, then the state it was in all along
        found = steps((3610, 1500), (9000, -1500))
        load = resolve(states((0, "unavailable"), (3600, "off")), found)
        self.assert_nothing(load, found)
        self.assertEqual(load.transitions, 0)

    def test_unavailable_blips_are_no_change(self):
        hist = states((0, "off"), (7200, "unavailable"), (7260, "off"), (30000, "unknown"), (30100, "off"))
        found = steps((5, 1500), (7265, 1200), (30105, 1300), (50000, -1300))
        load = resolve(hist, found)
        self.assert_nothing(load, found)
        self.assertEqual(load.transitions, 0)

    def test_a_switch_on_since_before_the_history_is_not_held_on_by_a_step(self):
        # the configured polarity: on all day, a step as the history starts
        found = steps((10, 1500), (5000, -1500))
        load = resolve(states((0, "on")), found)
        self.assert_nothing(load, found)

    def test_a_configured_or_learned_power_gives_no_on_period_either(self):
        cfg = SwitchedLoadConfig(RELAY, "Relay", power_w=1500.0)  # e.g. learned on earlier days
        found = steps((10, 1500), (5000, -1500))
        for state in ("on", "off"):
            load = resolve(states((0, state)), list(found), cfg)
            self.assertEqual((load.matched, load.intervals, load.inverted), (0, [], False), state)

    def test_an_on_period_that_began_before_the_history_is_kept_by_its_end(self):
        # on since before the history, switched off with a step: its real end
        found = steps((10, 700), (7200, -2000))
        load = resolve(states((0, "on"), (7200, "off")), found)
        self.assertEqual((load.transitions, load.matched, load.inverted), (1, 1, False))
        self.assertEqual(load.power_w, 2000.0)
        self.assertEqual(load.intervals, [(SINCE, SINCE + 7200)])
        self.assertEqual([s.explained_by for s in found], [None, "Relay"])

    def test_a_history_that_starts_with_a_change_counts_it(self):
        # no state where the history starts: the first one is a change
        found = steps((3605, 2000), (7200, -2000))
        load = resolve(states((3600, "on"), (7200, "off")), found)
        self.assertEqual((load.transitions, load.matched), (2, 2))
        self.assertEqual(load.intervals, [(SINCE + 3600, SINCE + 7200)])

    def test_without_the_start_of_the_history_every_state_is_a_change(self):
        # a direct call that does not say where the history starts: as before
        found = steps((5, 2000), (7200, -2000))
        load = resolve(states((0, "on"), (7200, "off")), found, since=None)
        self.assertEqual((load.transitions, load.matched), (2, 2))


class FlipEvidenceTest(unittest.TestCase):
    """The opposite polarity needs several changes confirmed by the load."""

    def test_one_matched_change_against_none_does_not_turn_the_load_over(self):
        # one on-period that drew nothing (a hot tank); another appliance
        # stops as the relay switches on
        hist = states((0, "off"), (20000, "on"), (30000, "off"))
        found = steps((19990, -600), (50000, 600))
        load = resolve(hist, found)
        self.assertEqual(
            (load.inverted, load.on_states, load.matched, load.intervals), (False, ("on",), 0, [])
        )
        self.assertEqual(load.transitions, 2)
        self.assertEqual([s.explained_by for s in found], [None, None])

    def test_two_matched_changes_do(self):
        # a pilot-wire radiator: one heating of the day, while its relay is off
        self.assertEqual(FLIP_MIN_MATCHED, 2)
        hist = states((0, "on"), (20000, "off"), (27000, "on"))
        found = steps((20005, 900), (27004, -900))
        load = resolve(hist, found)
        self.assertEqual((load.inverted, load.on_states), (True, ("off",)))
        self.assertEqual((load.transitions, load.matched, load.power_w), (2, 2, 900.0))
        self.assertEqual(load.intervals, [(SINCE + 20000, SINCE + 27000)])

    def test_a_few_matched_changes_among_many_do_not(self):
        # a relay that switches 12 times; twice a step of another appliance is next to it
        rows, t = [(0.0, "off")], 10000.0
        for _ in range(6):
            rows += [(t, "on"), (t + 600, "off")]
            t += 3000
        found = steps((10600 + 5, 800), (13000 - 5, -800))  # off at 10600, on at 13000
        load = resolve(states(*rows), found)
        self.assertEqual((load.transitions, load.inverted, load.matched), (12, False, 0))
        self.assertEqual(load.intervals, [])

    def test_the_low_steps_do_not_turn_a_load_over_on_one_step(self):
        hist = states((0, "off"), (20000, "on"), (30000, "off"))
        low = steps((19990, -100), low=True)
        marked = explain_low_steps(
            SwitchedLoadConfig(RELAY, "Relay"), hist, low, END, None, 20.0, since=SINCE
        )
        self.assertEqual((marked, low[0].explained_by), ([], None))
        # nor does a low step where the history starts hold it
        low = steps((10, 100), low=True)
        marked = explain_low_steps(
            SwitchedLoadConfig(RELAY, "Relay"), states((0, "off")), low, END, None, 20.0, since=SINCE
        )
        self.assertEqual(marked, [])


class DayTest(unittest.TestCase):
    """The whole analysis of a day on which the switch never changes."""

    def day(self, relay, power_w=0.0):
        # an appliance of 1500 W starts 20 s after the history does, and two more uses in the day
        uses = [
            (SINCE + 20, SINCE + 20 + 1800),
            (DAY0 + 9 * HOUR, DAY0 + 9.5 * HOUR),
            (DAY0 + 18 * HOUR, DAY0 + 18.5 * HOUR),
        ]
        hist = House(base_w=250, loads=[Steady(a, b, 1500) for a, b in uses]).histories(SINCE, END, dt=5)
        hist[RELAY] = relay
        cfg = AnalysisConfig(
            grid_entity=GRID, switched_loads=[SwitchedLoadConfig(RELAY, "Relay", power_w=power_w)]
        )
        return analyze(hist, cfg, DAY0, END, local_hour=UTC_HOUR)

    def assert_no_load(self, report):
        (k,) = report["known_loads"]
        self.assertEqual((k["matched"], k["on_s"], k["inverted"], k["transitions"]), (0, 0, False, 0))
        self.assertEqual(k["on_states"], ["on"])
        self.assertEqual(report["energy_kwh"]["known"].get("Relay", 0), 0)
        # the uses of the day are still another appliance's
        self.assertEqual(len([a for a in report["activations"] if abs(a["power_w"] - 1500) < 100]), 2)

    def test_off_all_day(self):
        report = self.day([(SINCE, "off")])
        self.assert_no_load(report)
        self.assertEqual(report["known_loads"][0]["power_w"], 0)

    def test_unavailable_blips_only(self):
        relay = [(SINCE, "unavailable"), (SINCE + 15, "off"), (DAY0 + 9 * HOUR - 10, "unavailable")]
        relay += [(DAY0 + 9 * HOUR, "off")]
        self.assert_no_load(self.day(relay))

    def test_off_all_day_with_a_power_learned_before(self):
        self.assert_no_load(self.day([(SINCE, "off")], power_w=1500.0))


# ---------------------------------------------------------------------------
D0 = dt.date(2027, 1, 1)


def midnight(day: dt.date) -> float:
    return dt.datetime.combine(day, dt.time(), dt.UTC).timestamp()


def summary(day: dt.date, known: dict) -> dict:
    return {
        "date": day.isoformat(),
        "start": midnight(day),
        "end": midnight(day) + 86400,
        "energy_kwh": {"house": 10.0},
        "max_house_w": 3000.0,
        "peaks": [],
        "signatures": [],
        "known_loads": [{"entity_id": RELAY, "name": "Relay", **known}],
        "activations": [],
    }


def nightly(sums: dict, day: dt.date, previous):
    return update(previous, sums, midnight(day + dt.timedelta(days=1)), None, UTC_HOUR)


# a day summary of an older version: turned over on one matched transition
BOGUS = {
    "power_w": 1512,
    "matched": 1,
    "transitions": 1,
    "on_states": ["off"],
    "inverted": True,
    "on_s": 86400,
}
QUIET = {"power_w": 0, "matched": 0, "transitions": 0, "on_states": ["on"], "inverted": False, "on_s": 0}
HEATING = {
    "power_w": 900,
    "matched": 20,
    "transitions": 30,
    "on_states": ["off"],
    "inverted": True,
    "on_s": 9000,
}


class RegistryTest(unittest.TestCase):
    def test_a_day_turned_over_on_one_transition_teaches_nothing(self):
        sums = {D0.isoformat(): summary(D0, BOGUS)}
        self.assertEqual(nightly(sums, D0, None)["switched_loads"], [])

    def test_what_such_a_day_taught_is_forgotten(self):
        # the registry of the older version learned the load from that day alone
        learned = {
            "entity_id": RELAY, "name": "Relay", "power_w": 1512, "inverted": True, "on_states": ["off"],
            "weight": 1.0, "days_seen": 1, "first_seen": D0.isoformat(), "last_seen": D0.isoformat(),
        }  # fmt: skip
        prev = nightly({}, D0, None)
        prev["switched_loads"] = [learned]
        d1 = D0 + dt.timedelta(days=1)
        sums = {D0.isoformat(): summary(D0, BOGUS), d1.isoformat(): summary(d1, QUIET)}
        self.assertEqual(nightly(sums, d1, prev)["switched_loads"], [])
        # a memory whose days are no longer among the summaries is carried, as before
        later = D0 + dt.timedelta(days=40)
        (kept,) = nightly({later.isoformat(): summary(later, QUIET)}, later, prev)["switched_loads"]
        self.assertEqual((kept["power_w"], kept["inverted"]), (1512, True))

    def test_a_load_really_inverted_is_learned_without_that_day(self):
        sums = {}
        for i in range(6):
            d = D0 + dt.timedelta(days=i)
            sums[d.isoformat()] = summary(d, BOGUS if i == 5 else HEATING)
        (m,) = nightly(sums, D0 + dt.timedelta(days=5), None)["switched_loads"]
        self.assertEqual(
            (m["power_w"], m["inverted"], m["on_states"], m["days_seen"]), (900, True, ["off"], 5)
        )
        self.assertEqual(m["last_seen"], (D0 + dt.timedelta(days=4)).isoformat())


if __name__ == "__main__":
    unittest.main()
