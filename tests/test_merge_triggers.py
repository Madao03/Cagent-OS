"""A research note and disposition of a market trigger have separate lifetimes."""

from datetime import UTC, datetime
from types import SimpleNamespace

from cagent_os.research.g2_desk import Intelligence, Response, Run
from cagent_os.research.g2_strategy import P2bConfig
from cagent_os.research.g2_strategy_data import MU, _synthetic_quotes, calendar
from cagent_os.research.store import ResearchStore


class Market:
    def __init__(self):
        self.data = _synthetic_quotes(
            calendar(datetime(2026, 12, 17, 22, tzinfo=UTC), 190)
        )

    def daily_slice(self, cutoff, symbols, count):
        result = {}
        for s in symbols:
            bars = [
                v
                for v in self.data[s]["periods"]["1d"]
                if datetime.fromisoformat(v["available_at"]) <= cutoff
            ][-count:]
            result[s] = dict(
                self.data[s], as_of=bars[-1]["ends_at"], periods={"1d": bars}
            )
        return result


def service(root, db, time):
    return Intelligence(
        db,
        root,
        SimpleNamespace(
            clock=lambda: time[0], offline=False, market=Market(), universe=None
        ),
        None,
    )


def test_two_owners_pre_trigger_notes_and_once_only_handling(tmp_path):
    now = [datetime(2026, 12, 16, 22, tzinfo=UTC)]
    people = ("reader-a", "reader-b")

    def pending(user):
        return [
            x
            for x in desk.read(user)["strategy_alerts"]
            if x["instrument"] == MU and not x["handled"]
        ]

    with ResearchStore.create(tmp_path / "book", "test") as db:
        desk = service(tmp_path, db, now)
        for who in people:
            start = desk._strategy(who)
            row = next(s for s in start["latest"]["signals"] if s["instrument"] == MU)
            assert row["state"] == "watching"
            for i, action in enumerate(("initial", "research")):
                desk.act(
                    who,
                    Response(
                        kind="strategy",
                        action=action,
                        edition=1,
                        instrument=MU,
                        expected_version=i,
                        request_id="pre-" + action,
                        note="个人原话 " + who,
                        question="是否需要补充？",
                    ),
                )
        now[0] = now[0].replace(day=17)
        for who in people:
            current = desk._strategy(who)
            assert current["latest"]["signals"][0]["state"] == "triggered"
            assert len(pending(who)) == 1
            assert pending(who)[0]["signal_date"] == "2026-12-04"
        from cagent_os.research.strategy_alerts import Acknowledge, acknowledge

        cmd = Acknowledge(
            event_id=pending(people[0])[0]["event_id"],
            request_id="accept",
            expected_version=0,
        )
        receipt = acknowledge(desk, people[0], cmd)
        assert acknowledge(desk, people[0], cmd) == receipt
        assert not pending(people[0]) and len(pending(people[1])) == 1
    with ResearchStore.open(tmp_path / "book", "test") as db:
        desk = service(tmp_path, db, now)
        for who in people:
            desk._strategy(who)
        assert not pending(people[0]) and len(pending(people[1])) == 1
        assert acknowledge(desk, people[0], cmd) == receipt
        assert acknowledge(desk, people[1], cmd)["handled"]
        assert not pending(people[1])


def test_service_preserves_amd_when_display_window_rolls(tmp_path):
    now = [datetime(2026, 12, 4, 22, tzinfo=UTC)]
    with ResearchStore.create(tmp_path / "book", "test") as db:
        a = service(tmp_path, db, now)
        first = a._strategy("a")
        assert any(
            s["instrument"] == "NASDAQ:AMD" and s["age"] == 5
            for s in first["latest"]["signals"]
        )
    now[0] = now[0].replace(day=7)
    with ResearchStore.open(tmp_path / "book", "test") as db:
        a = service(tmp_path, db, now)
        second = a._strategy("a")

        def check(view):
            assert [
                (s["signal_date"], s["age"])
                for s in view["latest"]["signals"]
                if s["instrument"] == "NASDAQ:AMD"
            ] == [("2026-11-27", 6)]
            assert not [
                p
                for p in view["latest"]["positions"]
                if p["instrument"] == "NASDAQ:AMD"
            ]

        check(second)
        a._strategy(
            "a",
            Run(
                source="sample",
                sessions=20,
                config=P2bConfig(),
                expected_version=second["edition"],
                request_id="display",
            ),
        )
        check(a.read("a")["strategy"])
        assert a.edition("a", "strategy", 1)["days"][-1] == first["latest"]


def test_dual_http_only_disposes_my_stored_event_and_duplicate_is_safe(
    tmp_path, monkeypatch
):
    from test_g4d_isolation import session

    monkeypatch.setattr(
        Intelligence, "now", lambda self: datetime(2026, 12, 17, 22, tzinfo=UTC)
    )
    with session(tmp_path / "two") as (a, b):
        service = a.client.app.state.g2
        # Use the real offline app and a deterministic daily slice. Leave all
        # other routes, the member guard, actions and receipts in place.
        monkeypatch.setattr(service.desk.market, "daily_slice", Market().daily_slice)

        def activate(user):
            service.ensure_member(user.owner)
            demo = service.read(user.owner)["strategy"]
            user.read(
                "/g2/run",
                {
                    "source": "sample",
                    "config": demo["config"],
                    "sessions": 40,
                    "request_id": "run",
                    "expected_version": demo["edition"],
                },
            )
            return user.read("/daily")["g2"]["strategy_alerts"][0]

        event = activate(a)
        path = "/g2/triggers/ack"
        cmd = {
            "request_id": "ack",
            "event_id": event["event_id"],
            "expected_version": 0,
        }
        b.read(path, cmd, status=404)
        assert activate(b)["event_id"] == event["event_id"]
        receipt = a.read(path, cmd)
        assert receipt["handled"] and a.read(path, cmd) == receipt
        assert a.read(path, dict(cmd, request_id="again")) == receipt
        assert a.read("/daily")["g2"]["strategy_alerts"][0]["handled"]
        assert not b.read("/daily")["g2"]["strategy_alerts"][0]["handled"]
        assert b.read(path, cmd)["handled"]


def test_switching_sources_and_back_preserves_existing_daily_lock(tmp_path):
    now = [datetime(2026, 12, 4, 22, tzinfo=UTC)]
    with ResearchStore.create(tmp_path / "switch", "sample") as db:
        desk = service(tmp_path, db, now)
        start = desk._strategy("a")

        def switch(source, edition):
            return desk._strategy(
                "a",
                Run(
                    source=source,
                    config=P2bConfig(),
                    sessions=40,
                    expected_version=edition,
                    request_id="to-" + source,
                ),
            )

        demo = switch("demo", start["edition"])
        now[0] = now[0].replace(day=7)
        switch("sample", demo["edition"])
        result = desk.read("a")["strategy"]
        assert result["monitor"]["start"] == start["monitor"]["start"]
        assert result["monitor"]["alert_start"] == "2026-12-07"
        assert [
            (s["signal_date"], s["age"])
            for s in result["latest"]["signals"]
            if s["instrument"] == "NASDAQ:AMD"
        ] == [("2026-11-27", 6)]
        assert not result["latest"]["positions"]


def test_upgrade_does_not_repeat_confirmed_trigger(tmp_path):
    import json

    now = [datetime(2026, 12, 17, 22, tzinfo=UTC)]
    with ResearchStore.create(tmp_path / "upgrade", "sample") as db:
        desk = service(tmp_path, db, now)
        current = desk._strategy("a")
        desk.act(
            "a",
            Response(
                kind="strategy",
                action="confirm",
                edition=current["edition"],
                instrument=MU,
                expected_version=0,
                request_id="confirm",
                note="已核对这次触发",
            ),
        )
        # The earlier schema saved confirmations on the edition only.
        with db._access(write=True) as conn:
            current.pop("monitor")
            conn.execute(
                "UPDATE g2_editions SET summary=?,digest='legacy'",
                (json.dumps(current),),
            )
            conn.execute("UPDATE g2_actions SET payload='{}'")
            conn.execute("DELETE FROM strategy_alerts")
        desk._strategy("a")
        assert not [x for x in desk.read("a")["strategy_alerts"] if not x["handled"]]
