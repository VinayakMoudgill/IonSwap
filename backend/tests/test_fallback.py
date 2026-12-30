"""Every choice offered when no pack qualifies has to do something."""
import pytest
from sqlalchemy import select

from app import services as svc
from datetime import timedelta

from app.db import Battery, Driver, Event, Journey, Reservation, now
from app.scenarios import Ctx
from app.seed import HERE

LONG = {"declared_km": 105, "declared_reason": "long_trip"}


def choose(c, driver, ctx, kind, rid="fb-1", **kw):
    options = c.rec(driver, **ctx)["fallback"]["options"]
    o = next(o for o in options if o["kind"] == kind)
    return svc.choose_fallback(c.s, {"request_id": rid, "driver_id": driver, "kind": kind, "context": ctx,
                                     "pack_id": o.get("pack_id"), "station_id": o.get("station_id"),
                                     "next_pack_id": o.get("next_pack_id"), **kw})


def empty_rack(c, incoming_kwh=2.0):
    """Nothing available here, and enough charge left to reach another station."""
    for b in c.s.scalars(select(Battery).where(Battery.station_id == HERE, Battery.status == "available")):
        b.status = "quarantined"
    c.s.get(Driver, "D02").incoming_kwh = incoming_kwh
    c.s.commit()


def last_event(c):
    return c.s.scalars(select(Event).where(Event.kind == "fallback").order_by(Event.id.desc())).first()


def test_shorter_leg_reserves_and_can_be_handed_over():
    c = Ctx()
    out = choose(c, "D05", LONG, "shorter_leg", consent=True)
    ids = out["reservation"]["battery_ids"]
    assert c.s.get(Battery, ids[0]).status == "reserved"
    assert "agreed to two legs" in last_event(c).message
    assert svc.handover(c.s, out["reservation"]["id"], ids)["reservation"]["status"] == "committed"
    assert not c.s.get(Driver, "D05").in_queue


def test_shorter_leg_needs_consent():
    c = Ctx()
    with pytest.raises(svc.SwapError) as e:
        choose(c, "D05", LONG, "shorter_leg")
    assert e.value.code == "consent_required"
    assert not c.s.scalars(select(Reservation)).all()


def test_station_holds_remote_packs_once():
    c = Ctx()
    empty_rack(c)
    out = choose(c, "D02", {}, "station")
    r = c.s.get(Reservation, out["reservation"]["id"])
    assert r.station_id != HERE
    assert all(c.s.get(Battery, b).status == "reserved" for b in r.battery_ids)
    assert not c.s.get(Driver, "D02").in_queue
    again = svc.choose_fallback(c.s, {"request_id": "fb-1", "driver_id": "D02", "kind": "station"})
    assert again["duplicate"] and again["reservation"]["id"] == r.id


def test_station_refused_offline():
    c = Ctx()
    empty_rack(c)
    svc.set_online(c.s, False, True)
    with pytest.raises(svc.SwapError) as e:
        choose(c, "D02", {}, "station")
    assert e.value.code == "offline_paused"


def test_wait_and_escalate_are_recorded_and_keep_the_driver():
    c = Ctx()
    empty_rack(c)
    for i, kind in enumerate(("wait", "escalate")):
        out = choose(c, "D02", {}, kind, rid=f"fb-{i}")
        assert last_event(c).message == out["message"]
        assert last_event(c).payload["kind"] == kind
    assert c.s.get(Driver, "D02").in_queue


def test_stale_choice_is_refused():
    c = Ctx()
    with pytest.raises(svc.SwapError) as e:
        svc.choose_fallback(c.s, {"request_id": "x", "driver_id": "D05", "kind": "shorter_leg", "consent": True,
                                  "pack_id": "B999", "station_id": "SRT", "context": LONG})
    assert e.value.code == "options_changed"


def start_journey(c):
    out = choose(c, "D05", LONG, "shorter_leg", consent=True)
    j = c.s.scalars(select(Journey)).one()
    return out["reservation"], j, c.s.get(Reservation, j.second_id)


def test_journey_covers_the_whole_trip():
    c = Ctx()
    first, j, second = start_journey(c)
    assert abs(j.leg1_km + j.leg2_km - 105) < 1e-6
    pack = c.s.get(Battery, second.battery_ids[0])
    assert pack.station_id == j.station_id and pack.status == "reserved"
    assert svc.pack_energy(svc.pack_view(pack)).kwh >= j.leg2_kwh

    svc.handover(c.s, first["id"], first["battery_ids"])
    st = svc.state(c.s)
    assert st["journeys"][0]["status"] == "leg1"
    assert first["battery_ids"][0] not in [b for o in st["out"] for b in o["battery_ids"]]     # due at the second station, not here

    svc.handover(c.s, second.id, second.battery_ids)
    b1 = c.s.get(Battery, first["battery_ids"][0])
    assert (b1.status, b1.station_id) == ("charging", j.station_id) and b1.soc < 0.3
    assert c.s.get(Battery, second.battery_ids[0]).status == "issued"
    assert svc.journey_complete(c.s, j.id)["status"] == "complete"


def test_second_swap_needs_the_first_and_the_right_pack():
    c = Ctx()
    first, j, second = start_journey(c)
    with pytest.raises(svc.SwapError) as e:
        svc.handover(c.s, second.id, second.battery_ids)
    assert e.value.code == "journey_state"
    with pytest.raises(svc.SwapError) as e:
        svc.journey_complete(c.s, j.id)
    assert e.value.code == "journey_state"
    svc.handover(c.s, first["id"], first["battery_ids"])
    with pytest.raises(svc.SwapError) as e:
        svc.handover(c.s, second.id, ["B999"])
    assert e.value.code == "scan_mismatch"


@pytest.mark.parametrize("how", ["release", "expire"])
def test_dropping_the_first_pack_frees_the_second(how):
    c = Ctx()
    first, j, second = start_journey(c)
    if how == "release":
        svc.release(c.s, first["id"], "Cancelled by operator")
    else:
        c.s.get(Reservation, first["id"]).expires_at = now() - timedelta(seconds=1)
        c.s.commit()
        svc.expire_holds(c.s)
    assert j.status == "cancelled"
    c.s.expire_all()
    assert c.s.get(Battery, second.battery_ids[0]).status == "available"


def test_expired_second_hold_can_be_rebooked():
    c = Ctx()
    first, j, second = start_journey(c)
    svc.handover(c.s, first["id"], first["battery_ids"])
    second.expires_at = now() - timedelta(seconds=1)
    c.s.commit()
    new = svc.journey_rebook(c.s, j.id)["reservation"]
    assert new["id"] != second.id
    svc.handover(c.s, new["id"], new["battery_ids"])
    assert j.status == "leg2"


def test_both_packs_or_neither():
    c = Ctx()
    svc.set_online(c.s, False, True)
    with pytest.raises(svc.SwapError):
        choose(c, "D05", LONG, "shorter_leg", consent=True)
    c.s.rollback()
    assert not c.s.scalars(select(Battery).where(Battery.status == "reserved")).all()


def two_legs(c, driver):
    options = c.rec(driver, **LONG)["fallback"]["options"]
    return next((o for o in options if o["kind"] == "shorter_leg"), None)


def test_drivers_from_different_stations_never_share_a_second_pack(monkeypatch):
    c = Ctx()
    held, stations = [], []
    for i, (driver, at) in enumerate([("D05", HERE), ("D02", "KLK"), ("D01", HERE)]):
        monkeypatch.setattr(svc, "HERE", at)
        o = two_legs(c, driver)
        choose(c, driver, LONG, "shorter_leg", rid=f"m-{i}", consent=True)
        held += [o["pack_id"], o["next_pack_id"]]
        stations.append(o["station_id"])
    assert len(set(held)) == 6
    assert stations[:2] == ["SRT", "SRT"]     # both of its packs are now held
    assert stations[2] != "SRT"               # so the third driver is offered another station


def test_second_driver_with_a_stale_option_gets_a_new_one():
    c = Ctx()
    stale = two_legs(c, "D02")
    choose(c, "D05", LONG, "shorter_leg", rid="first", consent=True)
    with pytest.raises(svc.SwapError) as e:
        svc.choose_fallback(c.s, {"request_id": "second", "driver_id": "D02", "kind": "shorter_leg", "consent": True,
                                  "context": LONG, **{k: stale[k] for k in ("pack_id", "station_id", "next_pack_id")}})
    assert e.value.code == "options_changed"
    assert two_legs(c, "D02")["next_pack_id"] != stale["next_pack_id"]


def close_stock(c, keep=(HERE,)):
    for b in c.s.scalars(select(Battery).where(Battery.status == "available")):
        if b.station_id not in keep:
            b.status = "quarantined"
    c.s.commit()


def test_no_second_pack_anywhere_means_no_two_leg_offer():
    c = Ctx()
    close_stock(c)
    assert two_legs(c, "D05") is None
    assert "escalate" in [o["kind"] for o in c.rec("D05", **LONG)["fallback"]["options"]]


@pytest.mark.parametrize("keep", [(HERE,), ("GVP",), ()])
def test_rebook_moves_to_a_station_in_reach_or_says_there_is_none(keep):
    c = Ctx()
    first, j, second = start_journey(c)
    svc.handover(c.s, first["id"], first["battery_ids"])
    svc._free(c.s, second, "expired")
    c.s.commit()
    c.s.expire_all()
    close_stock(c, keep)
    if keep:
        new = svc.journey_rebook(c.s, j.id)["reservation"]
        assert j.station_id == keep[0]
        svc.handover(c.s, new["id"], new["battery_ids"])
        assert c.s.get(Battery, first["battery_ids"][0]).station_id == keep[0]
    else:
        with pytest.raises(svc.SwapError) as e:
            svc.journey_rebook(c.s, j.id)
        assert e.value.code == "no_pack"


def test_option_says_why_a_station_was_skipped():
    c = Ctx()
    assert two_legs(c, "D05")["note"] is None           # the preferred station has stock
    at_srt = c.s.scalars(select(Battery).where(Battery.station_id == "SRT")).all()
    at_srt[0].status = "reserved"
    at_srt[1].soc = 0.1
    c.s.commit()
    o = two_legs(c, "D05")
    assert o["station_id"] == "NHP"
    assert o["note"] == f"Sarita Vihar has no pack that covers the last {o['next_km']:.0f} km, so Nehru Place is offered"
    at_srt[1].status = "reserved"
    c.s.commit()
    assert two_legs(c, "D05")["note"] == "Sarita Vihar has no packs left, so Nehru Place is offered"


def test_a_hold_can_be_reopened_with_its_trip():
    c = Ctx()
    first, *_ = start_journey(c)
    h = next(h for h in svc.state(c.s)["holds"] if h["id"] == first["id"])
    assert h["station_id"] == HERE
    assert h["estimate"]["context"]["declared_km"] == 105
    count = lambda: len(c.s.scalars(select(Event).where(Event.kind == "no_pack")).all())
    n = count()
    c.rec("D05", **LONG, resume=True)
    assert count() == n


def request_of(c, driver):
    return next((q["request"] for q in svc.queue_public(c.s) if q["id"] == driver), None)


def test_escalation_stays_open_until_a_pack_is_handed_over():
    c = Ctx()
    assert request_of(c, "D05") is None
    choose(c, "D05", LONG, "escalate", rid="esc")
    r = request_of(c, "D05")
    assert r["kind"] == "escalate" and r["context"]["declared_km"] == 105
    c.rec("D05", **LONG)                                              # scanning again does not clear it
    assert request_of(c, "D05")["kind"] == "escalate"
    held = choose(c, "D05", LONG, "shorter_leg", rid="leg", consent=True)["reservation"]
    svc.release(c.s, held["id"], "Cancelled")
    assert request_of(c, "D05")["kind"] == "escalate"                 # a cancelled hold brings it back
    held = choose(c, "D05", LONG, "shorter_leg", rid="leg2", consent=True)["reservation"]
    svc.handover(c.s, held["id"], held["battery_ids"])
    assert "D05" not in svc.open_requests(c.s)


def test_wait_follows_the_pack():
    c = Ctx()
    empty_rack(c)
    choose(c, "D02", {}, "wait")
    r = request_of(c, "D02")
    pack = c.s.get(Battery, r["pack_id"])
    assert r["pack_state"] == "charging" and r["ready_min"] > 0
    pack.status = "available"
    assert request_of(c, "D02")["pack_state"] == "available"
    pack.status = "reserved"
    assert request_of(c, "D02")["pack_state"] == "gone"


def test_closing_takes_the_driver_off_the_queue_once():
    c = Ctx()
    with pytest.raises(svc.SwapError) as e:
        svc.close_request(c.s, "D05")
    assert e.value.code == "nothing_open"
    c.s.rollback()
    choose(c, "D05", LONG, "escalate")
    svc.close_request(c.s, "D05")
    assert not c.s.get(Driver, "D05").in_queue
    assert "D05" not in svc.open_requests(c.s)
    with pytest.raises(svc.SwapError):
        svc.close_request(c.s, "D05")
