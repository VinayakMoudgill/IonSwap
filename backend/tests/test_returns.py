"""A return is recorded once, with sensible numbers, for every pack that went out."""
import pytest

from app import services as svc
from app.db import Battery, Driver
from app.scenarios import Ctx


def issue(c, driver, **ctx):
    r = c.rec(driver, **ctx)
    ids = r["best"]["pack_ids"]
    h = c.reserve(driver, ids, r["demand"]["target_kwh"], "r-" + driver, estimate=r["demand"])["reservation"]
    svc.handover(c.s, h["id"], ids)
    return ids


def back(c, bid, driver, km, kwh):
    return svc.record_return(c.s, {"battery_id": bid, "driver_id": driver, "km": km, "kwh_used": kwh})


def test_a_return_counts_once():
    c = Ctx()
    n = len(c.s.get(Driver, "D01").trips)
    bid = issue(c, "D01")[0]
    assert back(c, bid, "D01", 60, 2.4)["learned"]
    with pytest.raises(svc.SwapError) as e:
        back(c, bid, "D01", 60, 2.4)
    assert e.value.code == "not_out"
    assert len(c.s.get(Driver, "D01").trips) == n + 1


def test_a_pack_on_the_rack_cannot_be_returned():
    c = Ctx()
    with pytest.raises(svc.SwapError) as e:
        back(c, "B101", "D01", 60, 2.4)
    assert e.value.code == "not_out"


@pytest.mark.parametrize("km,kwh", [(0, 2.4), (-50, 2.4), (60, 0), (float("nan"), 2.4)])
def test_impossible_numbers_are_refused(km, kwh):
    c = Ctx()
    bid = issue(c, "D01")[0]
    with pytest.raises(svc.SwapError) as e:
        back(c, bid, "D01", km, kwh)
    assert e.value.code == "bad_return"
    assert c.s.get(Battery, bid).status == "issued"


def test_a_two_pack_vehicle_returns_both_and_learns_one_trip():
    c = Ctx()
    ids = issue(c, "D06", extra_cargo_kg=150)
    out = svc.state(c.s)["out"]
    assert [o["battery_ids"] for o in out] == [ids] and len(ids) == 2
    n = len(c.s.get(Driver, "D06").trips)
    assert back(c, ids[0], "D06", out[0]["km"], out[0]["kwh"])["learned"]
    assert [c.s.get(Battery, i).status for i in ids] == ["charging", "charging"]
    trips = c.s.get(Driver, "D06").trips
    assert len(trips) == n + 1 and 60 < trips[-1]["wh_per_km"] < 80
    assert svc.state(c.s)["out"] == []


def test_a_driver_can_only_hold_one_reservation():
    c = Ctx()
    first = c.reserve("D01", ["B102"], 3.0, "one")["reservation"]
    with pytest.raises(svc.SwapError) as e:
        c.reserve("D01", ["B104"], 3.0, "two")
    assert e.value.code == "already_held" and "B102" in e.value.message
    c.s.rollback()
    assert c.s.get(Battery, "B104").status == "available"
    assert c.reserve("D01", ["B102"], 3.0, "one")["duplicate"]      # the same request is still safe to repeat
    svc.release(c.s, first["id"], "Cancelled")
    assert c.reserve("D01", ["B104"], 3.0, "three")["reservation"]["status"] == "held"
