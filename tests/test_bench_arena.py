"""Exercise real dispatch and verify failures independently of a planner saying done."""

import asyncio
import json

import pytest

from freefall import bench_arena as arena
from freefall.act.events import OSEvent
from freefall.providers.fake import FakeProvider


def test_dynamic_trials_use_real_interrupts_and_new_frames(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEFALL_PROVIDER", "openai:unused")
    monkeypatch.setattr(arena, "get_provider", lambda *_: pytest.fail("the default must stay offline"))
    path = tmp_path / "report.json"
    assert arena.main(["--output", str(path), "--seed", "7"]) == 0
    report = json.loads(path.read_text())
    assert report["provider"] == "offline"
    assert set(report["summary"]) == set(arena.CASES)
    assert all(row["score"] == 1000 for row in report["summary"].values())
    trials = {r["case"]: r for r in report["trials"]}
    for row in trials.values():
        assert row["passed"] and row["cue_applied"]
        assert row["latency_ms"] >= 0
        assert row["actions"] == 1 and row["errors"] == 0
        stamps = [e["ms"] for e in row["events"]]
        assert stamps == sorted(stamps)

    def events(case, kind):
        return [e for e in trials[case]["events"] if e["event"] == kind]

    assert events("correction", "speech_pause")[0]["ms"] < events("correction", "speech_resolved")[0]["ms"]
    assert events("correction", "input")[0]["tile"] != events("correction", "start")[0]["goal"]
    frames = events("reference", "frame")
    assert frames[0]["layout"][0] != frames[1]["layout"][0]
    assert events("reference", "input")[0]["tile"] == frames[0]["layout"][0]
    assert events("motion", "planner_update")[0]["accepted"]
    assert len(events("takeover", "interrupt")) >= 1
    assert events("takeover", "input")[0]["ms"] >= events("takeover", "handback")[0]["ms"]
    assert trials["takeover"]["kept_partner_edit"]
    assert events("stop", "decoy")[0]["ms"] < events("stop", "stop")[0]["ms"]
    assert trials["stop"]["status"] == "stopped"


def test_claiming_success_cannot_pass_without_progress_and_timed_out_runs_are_counted():
    liar = FakeProvider(script='done "already selected"\n')
    result = asyncio.run(arena.trial("stop", 12, liar))
    assert result["status"] == "done" and not result["passed"] and not result["cue_applied"]
    stalled = FakeProvider(script="click 120 160\n", first_token_s=10)
    timeout = asyncio.run(arena.trial("motion", 12, stalled, timeout=0.02))
    assert timeout["status"] == "timeout" and not timeout["passed"]
    assert arena.summarize([result, timeout])["p95_ms"] is None


def test_explicit_provider_that_ignores_motion_posts_stale_click(monkeypatch, tmp_path):
    board = arena.Board("motion", 12)
    x = arena.CENTERS[board.layout.index(board.goal)]
    stale = FakeProvider(script=f'click {x} 160\ndone "claimed"\n', first_token_s=0.2)
    monkeypatch.setattr(arena, "get_provider", lambda spec: stale)
    path = tmp_path / "stale.json"
    assert arena.main(["--provider", "fake:stale", "--scenario", "motion", "--seed", "12", "--output", str(path)]) == 1
    trial = json.loads(path.read_text())["trials"][0]
    assert trial["cue_applied"] and trial["errors"] == 1
    assert [e["tile"] for e in trial["events"] if e["event"] == "input"] == [board.alternative]
    assert "claimed" not in path.read_text()


def test_a_click_during_takeover_can_undo_the_partners_change():
    board = arena.Board("takeover", 1)
    board.human = True
    board.selected.add(board.alternative)
    x = arena.CENTERS[board.layout.index(board.alternative)]
    board.post(OSEvent("mouse_down", x=x, y=arena.Y))
    result = board.result("done")
    assert not result["passed"] and not result["kept_partner_edit"]
    assert result["errors"] == 1
    assert result["events"][0]["during_takeover"]


def test_false_stop_is_a_failure(monkeypatch):
    monkeypatch.setattr(arena, "is_stop", lambda _: True)
    result = asyncio.run(arena.trial("stop", 4, arena.PixelPlanner()))
    assert result["status"] == "stopped"
    assert not result["passed"]


def test_import_separates_arena_editions_and_excludes_voided_rounds(tmp_path, capsys):
    row = {"id": "studio", "edition": "size2", "role": "agent", "pass": True, "score": 850}
    path = tmp_path / "ladder.json"
    rounds = [
        dict(row, events=[{"type": "stale"}]),
        {**row, "pass": False, "score": 350, "events": [{"type": "override"}]},
        dict(row, voided=True, events=[{"type": "intervene"}]),
        dict(row, edition="old", voided=True),
    ]
    path.write_text(json.dumps({"rounds": rounds}))
    single = tmp_path / "single.json"
    single.write_text(json.dumps(dict(row, id="stop", events=[{"type": "print", "data": {"late": True}}])))
    assert arena.main(["--read-export", str(path), str(single)]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["kind"] == "skydive-arena-exports"
    assert "cups" not in doc
    summary = list(doc["summary"].values())
    assert len(summary) == 3
    assert summary[0] == dict(valid=2, voided=1, passed=1, mean_score=600, intervene=0, stale=1, override=1)
    assert summary[1]["mean_score"] is None
    assert summary[2]["late_prints"] == 1


def cups_run(**changes):
    return {
        "game": "A1-cups",
        "version": "A1-cups v1.1",
        "player": {"type": "agent", "name": "private-name"},
        "mode": "ladder",
        "summary": {"correct": 999, "score": 9999},
        "rounds": [{"level": 1, "correct": True, "rtMs": 800, "earlyClicks": 2, "trace": ["private-trace"]}],
        **changes,
    }


def test_cups_import_aggregates_single_and_all_runs_separately_from_arena_scores(tmp_path, capsys):
    single, batch, ordinary = (tmp_path / name for name in ("one.json", "all.json", "stop.json"))
    single.write_text(json.dumps(cups_run()))
    second = cups_run(
        rounds=[
            {"level": 1, "correct": True, "rtMs": 500, "earlyClicks": 1},
            {"level": 1, "correct": False, "rtMs": 20, "earlyClicks": 3},
            {"level": 2, "correct": False, "rtMs": None, "earlyClicks": 0},
        ]
    )
    runs = [second, cups_run(version="A1-cups v1.0"), cups_run(player={"type": "human"}), cups_run(mode="drill")]
    batch.write_text(json.dumps({"game": "A1-cups", "runs": runs}))
    ordinary.write_text(json.dumps({"id": "stop", "score": 777, "pass": True}))
    assert arena.main(["--read-export", str(single), str(batch), str(ordinary)]) == 0
    raw = capsys.readouterr().out
    assert "private-name" not in raw and "private-trace" not in raw
    report = json.loads(raw)
    assert list(report["summary"].values())[0]["mean_score"] == 777
    assert report["cups"]["self_reported"]
    by_level = report["cups"]["summary"]
    assert len(by_level) == 5
    assert by_level["A1-cups v1.1/agent/ladder/L1"] == dict(
        rounds=3, correct=2, early_clicks=6, rt_samples=2, median_rt_ms=650
    )
    assert by_level["A1-cups v1.1/agent/ladder/L2"]["median_rt_ms"] is None


@pytest.mark.parametrize("bad", [{"rtMs": -1}, {"rtMs": True}, {"correct": 1}, {"earlyClicks": -1}, {"level": 0}])
def test_invalid_cups_metrics_are_rejected(tmp_path, bad):
    path = tmp_path / "cups.json"
    run = cups_run()
    run["rounds"][0].update(bad)
    path.write_text(json.dumps(run))
    with pytest.raises(ValueError, match="A1-cups"):
        arena.read_exports([path])


@pytest.mark.parametrize("bad", [{"rounds": []}, {"rounds": [False]}, {"id": "stop", "score": 1001, "pass": False}])
def test_malformed_report_is_rejected(tmp_path, bad):
    path = tmp_path / "report.json"
    path.write_text(json.dumps(bad))
    with pytest.raises(SystemExit) as exc:
        arena.main(["--read-export", str(path)])
    assert exc.value.code == 2


def test_motion_matrix_counts_budget_and_blocked_input(tmp_path):
    out = tmp_path / "matrix.json"
    assert arena.main(["--scenario", "motion", "--motion-ms", "50", "285", "--output", str(out)]) == 0
    doc = json.loads(out.read_text())
    easy, late = (doc["by_delay_ms"][delay] for delay in ("50", "285"))
    assert easy["stale_prevented"] == 0 and late["stale_prevented"] == 1
    assert late["false_done"] == late["invalid_inputs"] == 0
    assert late["requests"] == 2 and late["image_bytes"] > 0
    assert doc["summary"]["motion"]["passed"] == 2


def test_a_late_distraction_leaves_the_intended_target_valid():
    row = asyncio.run(arena.trial("distractor", 7, arena.PixelPlanner()))
    assert row["passed"] and row["stale_prevented"] == 0
    assert row["usage"]["by_stage"] == {"plan": 1}
