from datetime import date

import pytest

from pmcopilot.calendar import CalendarSpec, WorkCalendar, parse_weekdays

MON = date(2027, 1, 4)


def cal(weekdays: str = "Mon,Tue,Wed,Thu,Fri,Sat", **exc: bool) -> WorkCalendar:
    return WorkCalendar(CalendarSpec("C", parse_weekdays(weekdays), {date.fromisoformat(k[1:].replace("_", "-")): v for k, v in exc.items()}), MON)


def test_finish_is_exclusive_and_skips_rest_days() -> None:
    c = cal()
    # Mon..Sat working, Sunday (index 6) off: 6 working days from Monday end on Saturday, finish index 6
    assert c.finish_for(0, 6) == 6
    # the 7th working day is the following Monday
    assert c.finish_for(0, 7) == 8
    assert c.working_days_between(0, 8) == 7


def test_start_rolls_forward_and_milestones_take_no_time() -> None:
    c = cal()
    assert c.roll_forward(6) == 7
    assert c.finish_for(6, 0) == 7


def test_exceptions_override_weekdays() -> None:
    c = cal(d2027_01_05=False, d2027_01_10=True)
    assert not c.is_working(1)
    assert c.is_working(6)
    assert c.finish_for(0, 2) == 3


def test_latest_start_inverts_finish() -> None:
    c = cal("Mon,Tue,Wed,Thu,Fri")
    for start in range(0, 30):
        for dur in range(1, 9):
            fin = c.finish_for(start, dur)
            ls = c.latest_start(fin, dur)
            assert c.finish_for(ls, dur) == fin


def test_calendar_without_working_days_is_rejected() -> None:
    with pytest.raises(ValueError):
        WorkCalendar(CalendarSpec("X", frozenset()), MON)


def test_weekday_parsing_rejects_unknown_names() -> None:
    with pytest.raises(ValueError):
        parse_weekdays("Mon,Funday")
