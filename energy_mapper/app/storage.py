"""Everything the add-on keeps, under ``<data>`` (part of the HA backups).

    reports/YYYY-MM-DD.json.gz    full daily report, with the per-minute curve
    summaries/YYYY-MM-DD.json.gz  the same without the curve, kept longer
    changes/YYYY-MM-DD.json.gz    state changes of the candidate entities (suggest.py),
                                  kept for the correlation window only
    suggestions.json              entity suggestions of the signatures to review
    registry.json                 signature registry (nilm_core.registry)
    settings.json                 user settings pushed by the integration
    statistic_ids.json            Energy Mapper statistic id -> appliance
    appliances.json               the user's appliances, pushed by the integration
                                  (with the estimate marks, #175)
    state.json                    small persistent state (last run...)

Reports written by older versions as plain ``reports/YYYY-MM-DD.json`` are
compressed (and get their summary) when the store is opened.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import gzip
import json
import logging
import os
import pathlib
import re
import tempfile

from appliances import AppliancesError
from appliances import estimate_marks as validate_marks
from appliances import validate as validate_appliances

_LOGGER = logging.getLogger(__name__)

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
GZ = ".json.gz"


def parse_day(value: str) -> dt.date | None:
    if not isinstance(value, str) or not DAY_RE.match(value):
        return None
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        return None


def _write_atomic(path: pathlib.Path, data, compress: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        raw = json.dumps(data, separators=(",", ":")).encode()
        with os.fdopen(fd, "wb") as f:
            f.write(gzip.compress(raw, compresslevel=6, mtime=0) if compress else raw)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def _read(path: pathlib.Path):
    data = path.read_bytes()
    if path.name.endswith(".gz"):
        data = gzip.decompress(data)
    return json.loads(data)


def summary_of(report: dict) -> dict:
    """A day summary: the report without its per-minute curve, nor the
    per-minute power of each sub-meter (#64; their energy is kept)."""
    out = {k: v for k, v in report.items() if k != "curve"}
    if isinstance(out.get("submeters"), list):
        out["submeters"] = [
            {k: v for k, v in m.items() if k != "power"} if isinstance(m, dict) else m
            for m in out["submeters"]
        ]
    return out


def _days_in(folder: pathlib.Path) -> list[str]:
    return sorted(day for p in folder.glob("*" + GZ) if parse_day(day := p.name.removesuffix(GZ)))


class ReportStore:
    def __init__(self, data_dir: str | os.PathLike):
        self.root = pathlib.Path(data_dir)
        self.reports = self.root / "reports"
        self.summaries = self.root / "summaries"
        self.reports.mkdir(parents=True, exist_ok=True)
        self.summaries.mkdir(parents=True, exist_ok=True)
        self.changes = self.root / "changes"
        self.suggestions_path = self.root / "suggestions.json"
        self._state_path = self.root / "state.json"
        self.registry_path = self.root / "registry.json"
        self.settings_path = self.root / "settings.json"
        self.statistic_ids_path = self.root / "statistic_ids.json"
        self.appliances_path = self.root / "appliances.json"
        self.self_test_path = self.root / "self_test.json"
        # summaries already read, for the nightly registry update (read-only)
        self._cache: dict[str, dict] = {}
        # incremented at every registry write: the live view ranks with the new one
        self.registry_version = 0
        self.migrate()

    def _report_path(self, day: str) -> pathlib.Path:
        return self.reports / f"{day}{GZ}"

    def _summary_path(self, day: str) -> pathlib.Path:
        return self.summaries / f"{day}{GZ}"

    def migrate(self) -> int:
        """Compress the plain JSON reports of older versions; returns how many."""
        n = 0
        for plain in sorted(self.reports.glob("*.json")):
            if not parse_day(plain.stem):
                continue
            try:
                report = json.loads(plain.read_text())
            except (OSError, ValueError):
                _LOGGER.warning("unreadable report %s left as is", plain.name)
                continue
            self.save(plain.stem, report)
            plain.unlink()
            n += 1
        if n:
            _LOGGER.info("%d report(s) compressed", n)
        return n

    # -- daily reports ------------------------------------------------------
    def days(self) -> list[str]:
        """Days with a full report (curve included)."""
        return _days_in(self.reports)

    def summary_days(self) -> list[str]:
        """Days with a summary (a superset of ``days()``)."""
        return sorted(set(_days_in(self.summaries)) | set(self.days()))

    def has(self, day: str) -> bool:
        return self._report_path(day).is_file() or self._summary_path(day).is_file()

    def load(self, day: str) -> dict | None:
        if not parse_day(day):
            return None
        try:
            return _read(self._report_path(day))
        except (OSError, ValueError, EOFError):
            return None

    def load_summary(self, day: str) -> dict | None:
        if not parse_day(day):
            return None
        try:
            return _read(self._summary_path(day))
        except (OSError, ValueError, EOFError):
            report = self.load(day)
            return summary_of(report) if report is not None else None

    def summaries_all(self) -> dict[str, dict]:
        """All the day summaries, read once and then kept in memory: callers
        must not modify them."""
        out = {}
        for day in self.summary_days():
            s = self._cache.get(day)
            if s is None:
                s = self.load_summary(day)
                if s is None:
                    continue
                self._cache[day] = s
            out[day] = s
        return out

    def save(self, day: str, report: dict) -> None:
        if not parse_day(day):
            raise ValueError(f"bad day: {day!r}")
        summary = summary_of(report)
        _write_atomic(self._summary_path(day), summary, compress=True)
        _write_atomic(self._report_path(day), report, compress=True)
        self._cache[day] = json.loads(json.dumps(summary))  # a copy, as read back

    # -- retention ------------------------------------------------------------
    def prune(
        self, today: dt.date, report_days: int, summary_days: float, changes_days: float | None = None
    ) -> dict:
        """Delete full reports older than ``report_days`` days, summaries
        older than ``summary_days`` days (a summary is never deleted while
        its full report is kept) and entity changes older than
        ``changes_days`` days (or without a summary)."""
        removed = {"reports": [], "summaries": [], "changes": []}
        for day in self.days():
            if (today - dt.date.fromisoformat(day)).days > report_days:
                self._report_path(day).unlink(missing_ok=True)
                removed["reports"].append(day)
        kept = set(self.days())
        for day in _days_in(self.summaries):
            if day not in kept and (today - dt.date.fromisoformat(day)).days > summary_days:
                self._summary_path(day).unlink(missing_ok=True)
                self._cache.pop(day, None)
                removed["summaries"].append(day)
        kept = set(self.summary_days())
        for day in self.changes_days():
            old = changes_days is not None and (today - dt.date.fromisoformat(day)).days > changes_days
            if old or day not in kept:
                self._changes_path(day).unlink(missing_ok=True)
                removed["changes"].append(day)
        return removed

    def size_bytes(self) -> int:
        total = 0
        for folder in (self.reports, self.summaries, self.changes):
            if not folder.is_dir():
                continue
            with os.scandir(folder) as it:
                total += sum(e.stat().st_size for e in it if e.is_file())
        for path in (
            self.registry_path,
            self._state_path,
            self.statistic_ids_path,
            self.suggestions_path,
            self.self_test_path,
        ):
            with contextlib.suppress(OSError):
                total += path.stat().st_size
        return total

    # -- entity changes and suggestions (suggest.py) ---------------------------
    def _changes_path(self, day: str) -> pathlib.Path:
        return self.changes / f"{day}{GZ}"

    def changes_days(self) -> list[str]:
        return _days_in(self.changes) if self.changes.is_dir() else []

    def load_changes(self, day: str) -> dict | None:
        if not parse_day(day):
            return None
        try:
            data = _read(self._changes_path(day))
        except (OSError, ValueError, EOFError):
            return None
        return data if isinstance(data, dict) else None

    def save_changes(self, day: str, data: dict) -> None:
        if not parse_day(day):
            raise ValueError(f"bad day: {day!r}")
        _write_atomic(self._changes_path(day), data, compress=True)

    def load_suggestions(self) -> dict | None:
        try:
            data = json.loads(self.suggestions_path.read_text())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def save_suggestions(self, data: dict) -> None:
        _write_atomic(self.suggestions_path, data)

    # -- nightly self-test (selftest.py, #15) ----------------------------------
    def load_self_test(self) -> dict | None:
        """The stored self-test results, or None when missing or corrupt."""
        try:
            data = json.loads(self.self_test_path.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("tests"), list):
            return None
        return data

    def save_self_test(self, data: dict) -> None:
        _write_atomic(self.self_test_path, data)

    # -- signature registry ---------------------------------------------------
    def load_registry(self) -> dict | None:
        """The stored registry, or None when missing or corrupt."""
        try:
            data = json.loads(self.registry_path.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not isinstance(data.get("signatures"), list):
            return None
        return data

    def save_registry(self, registry: dict) -> None:
        _write_atomic(self.registry_path, registry)
        self.registry_version += 1

    # -- user settings pushed by the integration ------------------------------
    def load_settings(self) -> dict:
        """The stored settings, unchecked ({} when missing or unreadable)."""
        try:
            data = json.loads(self.settings_path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as err:
            _LOGGER.warning("unreadable settings file, ignored: %s", err)
            return {}
        return data if isinstance(data, dict) else {}

    def save_settings(self, settings: dict) -> None:
        if settings:
            _write_atomic(self.settings_path, settings)
        else:
            self.settings_path.unlink(missing_ok=True)

    # -- Energy Mapper statistic ids (statistic_ids.known_statistics) ---------
    def load_statistic_ids(self) -> dict:
        """The stored mapping ({} when missing or unreadable)."""
        try:
            data = json.loads(self.statistic_ids_path.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def save_statistic_ids(self, mapping: dict) -> None:
        _write_atomic(self.statistic_ids_path, mapping)

    # -- small persistent state (last successful run) -------------------------
    def state(self) -> dict:
        try:
            return json.loads(self._state_path.read_text())
        except (OSError, ValueError):
            return {}

    def set_state(self, **values) -> None:
        _write_atomic(self._state_path, {**self.state(), **values})

    # -- the user's appliances, declared by the integration -------------------
    def load_appliances(self) -> list[dict]:
        """The stored appliances, re-validated ([] when missing or invalid)."""
        try:
            data = json.loads(self.appliances_path.read_text())
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as err:
            _LOGGER.warning("unreadable appliances file, ignored: %s", err)
            return []
        try:
            return validate_appliances(data)
        except AppliancesError as err:
            _LOGGER.warning("invalid appliances file, ignored: %s", err)
            return []

    def load_estimate_marks(self) -> list[str]:
        """The stored estimate marks (#175), re-validated ([] when missing
        or invalid)."""
        try:
            data = json.loads(self.appliances_path.read_text())
            validate_appliances(data)
            return validate_marks(data)
        except (OSError, ValueError):  # AppliancesError included
            return []

    def save_appliances(self, appliances: list[dict], estimate_marks: list[str] | tuple = ()) -> None:
        data: dict = {"appliances": appliances}
        if estimate_marks:
            data["estimate_marks"] = list(estimate_marks)
        _write_atomic(self.appliances_path, data)
