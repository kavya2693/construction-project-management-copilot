"""Work calendars and the single time convention used across the engine.

Convention (applies everywhere):
- Time is an integer calendar-day index counted from the project's ``origin`` date.
- An activity occupies working days only. ``start`` is the index of its first
  working day; ``finish`` is exclusive: the index after its last working day.
- A zero-duration milestone has ``start == finish`` on a working day.
- Lags are calendar days added to the predecessor's exclusive finish; the
  successor then rolls forward to its own next working day.
- Durations and float are counted in working days of the activity's calendar.
- Milestone variance and recovery are reported in calendar days.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta


@dataclass(frozen=True)
class CalendarSpec:
    calendar_id: str
    working_weekdays: frozenset[int]  # Monday == 0
    exceptions: dict[date, bool] = field(default_factory=dict)  # date -> is_working

    def is_working_date(self, d: date) -> bool:
        if d in self.exceptions:
            return self.exceptions[d]
        return d.weekday() in self.working_weekdays


class WorkCalendar:
    """Prefix-count calendar over a fixed horizon, extended on demand."""

    def __init__(self, spec: CalendarSpec, origin: date, horizon: int = 1500) -> None:
        if not spec.working_weekdays:
            raise ValueError(f"calendar {spec.calendar_id} has no working weekdays")
        self.spec = spec
        self.origin = origin
        self._working: list[int] = []
        self._horizon = 0
        self._extend(horizon)

    @property
    def calendar_id(self) -> str:
        return self.spec.calendar_id

    def _extend(self, horizon: int) -> None:
        for i in range(self._horizon, horizon):
            if self.spec.is_working_date(self.origin + timedelta(days=i)):
                self._working.append(i)
        self._horizon = horizon
        if not self._working:
            raise ValueError(f"calendar {self.spec.calendar_id} has no working days in horizon")

    def _ensure(self, index: int) -> None:
        while index >= self._horizon - 1 or len(self._working) < 2:
            self._extend(self._horizon * 2)

    def to_index(self, d: date) -> int:
        return (d - self.origin).days

    def to_date(self, index: int) -> date:
        return self.origin + timedelta(days=index)

    def is_working(self, index: int) -> bool:
        if index < 0:
            return self.spec.is_working_date(self.to_date(index))
        self._ensure(index)
        pos = bisect.bisect_left(self._working, index)
        return pos < len(self._working) and self._working[pos] == index

    def roll_forward(self, index: int) -> int:
        """First working day at or after ``index``."""
        index = max(index, 0)
        self._ensure(index + 400)
        pos = bisect.bisect_left(self._working, index)
        while pos >= len(self._working):
            self._extend(self._horizon * 2)
        return self._working[pos]

    def roll_back(self, index: int) -> int:
        """Last working day at or before ``index``."""
        self._ensure(index)
        pos = bisect.bisect_right(self._working, index) - 1
        if pos < 0:
            raise ValueError("no working day before index")
        return self._working[pos]

    def working_days_between(self, start: int, end: int) -> int:
        """Working days in the half-open range [start, end)."""
        if end <= start:
            return 0
        self._ensure(end)
        return bisect.bisect_left(self._working, end) - bisect.bisect_left(self._working, start)

    def finish_for(self, start: int, duration: int) -> int:
        """Exclusive finish of ``duration`` working days starting no earlier than ``start``."""
        s = self.roll_forward(start)
        if duration <= 0:
            return s
        pos = bisect.bisect_left(self._working, s)
        while pos + duration - 1 >= len(self._working):
            self._extend(self._horizon * 2)
        return self._working[pos + duration - 1] + 1

    def latest_start(self, finish: int, duration: int) -> int:
        """Latest working start such that ``finish_for(start, duration) <= finish``."""
        if duration <= 0:
            return self.roll_back(finish)
        self._ensure(finish)
        last_pos = bisect.bisect_left(self._working, finish) - 1
        first_pos = last_pos - duration + 1
        if first_pos < 0:
            raise ValueError("duration does not fit before finish")
        return self._working[first_pos]

    def working_indices(self, lo: int, hi: int) -> list[int]:
        """Working day indices in [lo, hi)."""
        self._ensure(hi)
        a = bisect.bisect_left(self._working, lo)
        b = bisect.bisect_left(self._working, hi)
        return self._working[a:b]


def parse_weekdays(text: str) -> frozenset[int]:
    names = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
    out: set[int] = set()
    for part in text.replace(";", ",").split(","):
        key = part.strip().lower()[:3]
        if not key:
            continue
        if key not in names:
            raise ValueError(f"unknown weekday '{part}'")
        out.add(names[key])
    return frozenset(out)


def weekday_text(days: Iterable[int]) -> str:
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    return ",".join(names[d] for d in sorted(days))
