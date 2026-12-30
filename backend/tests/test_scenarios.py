import pytest

from app.scenarios import SCENARIOS, run


@pytest.mark.parametrize("sid", [s.id for s in SCENARIOS], ids=[f"{s.id}-{s.title}" for s in SCENARIOS])
def test_scenario(sid):
    r = run(sid)
    failed = [c for c in r["checks"] if not c["ok"]]
    assert r["error"] is None, r["error"]
    assert not failed, failed
    assert r["passed"]
