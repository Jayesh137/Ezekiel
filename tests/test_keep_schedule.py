"""The schedule keeper: the dispatcher's decisions, made on GitHub itself.

Measured 2026-09-28: collect ran at 06:58 and next at 15:17 UTC, the heartbeat
failed twice on 475 minutes of stale data, and nothing had dispatched a single
run from 03:45 to 20:50 because the only dispatcher was a PC that was asleep.
These pin the rules the keeper inherits from scripts/dispatch_workflows.ps1.
"""

from datetime import UTC, datetime, timedelta

from scripts.keep_schedule import MAX_SLEEP_SECONDS, POLL_SECONDS, SCHEDULE, next_sleep, plan

NOW = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)


def run(minutes_ago, status="completed"):
    return {"status": status, "created_at": NOW - timedelta(minutes=minutes_ago)}


def fresh(**overrides):
    """Every scheduled workflow just ran and finished; override per workflow."""
    runs = {job["file"]: run(1) for job in SCHEDULE}
    runs.update({"backfill.yml": run(9999), "substrate-backfill.yml": run(9999),
                 "prune.yml": run(9999)})
    runs.update(overrides)
    return runs


def test_nothing_due_dispatches_nothing_and_says_when_to_wake():
    result = plan(fresh(), NOW)
    assert result.dispatch == []
    assert not result.in_progress
    # watch.yml (10 min) ran 1 min ago, so it is the first due, in 9 minutes.
    assert result.next_due_seconds == 9 * 60


def test_overdue_workflow_is_dispatched():
    result = plan(fresh(**{"collect.yml": run(20)}), NOW)
    assert result.dispatch == ["collect.yml"]


def test_one_dispatch_per_group_most_overdue_first():
    # collect 2x overdue (30/15), trace 1.33x (40/30): only collect goes, because a
    # second dispatch into the group would queue and be evicted by the third.
    result = plan(fresh(**{"collect.yml": run(30), "trace.yml": run(40)}), NOW)
    assert result.dispatch == ["collect.yml"]


def test_groups_are_independent():
    result = plan(fresh(**{"watch.yml": run(11), "collect.yml": run(16)}), NOW)
    assert sorted(result.dispatch) == ["collect.yml", "watch.yml"]


def test_never_queues_behind_a_busy_group():
    # A backfill the keeper never dispatches still occupies data-commit.
    runs = fresh(**{"collect.yml": run(30), "substrate-backfill.yml": run(5, "in_progress")})
    result = plan(runs, NOW)
    assert result.dispatch == []
    assert result.in_progress


def test_workflow_still_running_is_not_redispatched():
    result = plan(fresh(**{"watch.yml": run(30, "queued")}), NOW)
    assert "watch.yml" not in result.dispatch
    assert result.in_progress


def test_unreadable_run_list_is_not_dispatched_blind():
    runs = fresh(**{"collect.yml": run(45)})
    runs["watch.yml"] = None
    result = plan(runs, NOW)
    # watch is unknown, so it is not dispatched; the other group is unaffected.
    assert result.dispatch == ["collect.yml"]
    assert "watch.yml" in result.unreadable


def test_unreadable_group_member_counts_as_busy():
    # If we cannot tell whether a backfill is running, dispatching into its group
    # could queue behind it and be evicted: treat unknown as busy.
    runs = fresh(**{"collect.yml": run(30), "backfill.yml": None})
    assert plan(runs, NOW).dispatch == []


def test_never_run_workflow_is_due():
    runs = fresh()
    runs["scan.yml"] = "never"
    assert plan(runs, NOW).dispatch == ["scan.yml"]


def test_intervals_match_the_pc_dispatcher():
    import re

    text = open("scripts/dispatch_workflows.ps1", encoding="utf-8").read()
    ps1 = {f: int(m) for f, m in re.findall(r'File = "([\w.-]+)";\s*Minutes = (\d+)', text)}
    assert ps1 == {job["file"]: job["minutes"] for job in SCHEDULE}


def test_polls_while_a_run_is_in_flight():
    # Nothing announces a GITHUB_TOKEN-started run finishing, so the keeper polls.
    busy = plan(fresh(**{"collect.yml": run(2, "in_progress")}), NOW)
    assert next_sleep(busy) == POLL_SECONDS


def test_sleeps_until_next_due_when_idle_but_bounded():
    idle = plan(fresh(), NOW)  # watch due in 9 minutes
    assert next_sleep(idle) == MAX_SLEEP_SECONDS
    almost = plan(fresh(**{"watch.yml": run(9)}), NOW)  # due in 60s
    assert next_sleep(almost) == 65


def _keeper_yml():
    return open(".github/workflows/keeper.yml", encoding="utf-8").read()


def test_keeper_re_dispatches_itself_even_after_a_failure():
    # The chain is the keeper dispatching its successor. workflow_run cannot carry
    # it: a GITHUB_TOKEN-started run raises no workflow_run (measured 2026-09-28).
    import re

    text = _keeper_yml()
    step = text[text.index("- name: Re-dispatch the keeper"):]
    assert re.search(r"if:\s*always\(\)", step)
    assert "gh workflow run keeper.yml" in step
    assert "workflow_run" not in text.split("jobs:")[0].split("on:")[1]


def test_keeper_never_cancels_its_own_successor_creator():
    import re

    assert re.search(r"cancel-in-progress:\s*false", _keeper_yml())


# --- The cron gate: a cron run steps aside instead of evicting ---------------
from scripts.keep_schedule import gate  # noqa: E402


def test_cron_run_steps_aside_when_its_group_is_busy():
    # trace's 03:04 cron evicted the day's only analyze run, which was waiting.
    runs = fresh(**{"trace.yml": run(40), "analyze.yml": run(0, "queued")})
    proceed, reason = gate("trace.yml", runs, NOW)
    assert not proceed and "analyze.yml" in reason


def test_cron_run_steps_aside_when_the_keeper_already_ran_it():
    proceed, _ = gate("trace.yml", fresh(**{"trace.yml": run(10)}), NOW)
    assert not proceed


def test_cron_run_goes_ahead_when_idle_and_due():
    # The keeper is dead: the cron is the fallback and must still run.
    proceed, _ = gate("trace.yml", fresh(**{"trace.yml": run(45)}), NOW)
    assert proceed


def test_cron_gate_fails_open_on_an_unreadable_run_list():
    runs = fresh(**{"trace.yml": None, "collect.yml": None})
    assert gate("trace.yml", runs, NOW)[0]


def test_keeper_cron_steps_aside_while_a_keeper_runs():
    assert not gate("keeper.yml", {"keeper.yml": run(30, "in_progress")}, NOW)[0]
    assert gate("keeper.yml", {"keeper.yml": run(30)}, NOW)[0]


def test_watch_gate_ignores_the_busy_data_commit_group():
    runs = fresh(**{"watch.yml": run(15), "trace.yml": run(0, "in_progress")})
    assert gate("watch.yml", runs, NOW)[0]


# --- A run that did no work is not the workflow having run -------------------
from scripts import keep_schedule as ks  # noqa: E402


class _Resp:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class _Session:
    """Answers the runs list and each run's jobs from fixed data."""

    def __init__(self, rows, jobs=None):
        self.rows, self.jobs, self.job_reads = rows, jobs or {}, 0

    def get(self, url, **_):
        if url.endswith("/jobs"):
            self.job_reads += 1
            return _Resp({"jobs": self.jobs[int(url.split("/")[-2])]})
        return _Resp({"workflow_runs": self.rows})


def _row(run_id, minutes_ago, conclusion="success", event="workflow_dispatch", status="completed",
         ran_minutes=None):
    stamp = (NOW - timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z")
    row = {"id": run_id, "status": status, "conclusion": conclusion, "event": event,
           "created_at": stamp}
    if ran_minutes is not None:
        row["run_started_at"] = stamp
        row["updated_at"] = (NOW - timedelta(minutes=minutes_ago - ran_minutes)
                             ).isoformat().replace("+00:00", "Z")
    return row


def test_an_evicted_run_does_not_restart_the_interval():
    # 2026-09-30: analyze's only run that day was evicted at 03:04.
    s = _Session([_row(2, 60, "cancelled"), _row(1, 1500)])
    newest = ks.newest_run(s, "o/r", "analyze.yml")
    assert newest["created_at"] == NOW - timedelta(minutes=1500)


def test_a_short_cancelled_run_is_an_eviction():
    s = _Session([_row(2, 60, "cancelled", ran_minutes=1), _row(1, 1500)])
    assert ks.newest_run(s, "o/r", "analyze.yml")["created_at"] == NOW - timedelta(minutes=1500)


def test_a_run_cancelled_after_doing_work_counts_as_an_attempt():
    # 2026-10-27: analyze outgrew its 30-minute job ceiling, every run was
    # CANCELLED at the ceiling after 30 minutes of work, and a cancelled run
    # read as "never ran" - so the keeper re-dispatched it the moment the
    # group was free, 20 times a day, and collect/trace/scan starved behind it.
    s = _Session([_row(2, 60, "cancelled", ran_minutes=30), _row(1, 1500)])
    assert ks.newest_run(s, "o/r", "analyze.yml")["created_at"] == NOW - timedelta(minutes=60)


def test_a_gated_off_cron_run_does_not_restart_the_interval():
    ks._no_work_cache.clear()
    s = _Session([_row(12, 5, event="schedule"), _row(11, 40)],
                 jobs={12: [{"name": "gate", "conclusion": "success"},
                            {"name": "trace", "conclusion": "skipped"}]})
    assert ks.newest_run(s, "o/r", "trace.yml")["created_at"] == NOW - timedelta(minutes=40)
    ks.newest_run(s, "o/r", "trace.yml")
    assert s.job_reads == 1  # each run's jobs are read once


def test_a_cron_run_that_worked_counts():
    ks._no_work_cache.clear()
    s = _Session([_row(22, 5, event="schedule")],
                 jobs={22: [{"name": "gate", "conclusion": "success"},
                            {"name": "trace", "conclusion": "success"}]})
    assert ks.newest_run(s, "o/r", "trace.yml")["created_at"] == NOW - timedelta(minutes=5)


def test_a_running_run_counts_and_the_gate_excludes_its_own():
    s = _Session([_row(32, 0, status="in_progress", conclusion=None), _row(31, 50)])
    assert ks.newest_run(s, "o/r", "trace.yml", now=NOW)["status"] == "in_progress"
    assert ks.newest_run(s, "o/r", "trace.yml", exclude_run_id=32, now=NOW)["status"] == "completed"


def test_the_study_runs_every_six_hours_in_its_own_group():
    assert {"file": "study.yml", "minutes": 360, "group": "study"} in SCHEDULE
    assert ks.GROUP_MEMBERS["study"] == ["study.yml"]


def test_the_study_is_dispatched_on_its_own_clock_while_data_commit_is_busy():
    # Its own group: a running collect (data-commit busy) neither holds it back
    # nor is the study ever sent before its six hours are up.
    busy = {"collect.yml": run(2, "in_progress")}
    assert plan(fresh(**busy, **{"study.yml": run(361)}), NOW).dispatch == ["study.yml"]
    assert plan(fresh(**busy, **{"study.yml": run(359)}), NOW).dispatch == []


# --- ghost runs ------------------------------------------------------------------
# 2026-12-07 19:12 and 19:27 UTC: GitHub accepted a watch and a keeper dispatch
# and never created a job for either. Both stayed `queued` with no jobs for 17
# hours, refused cancel, force-cancel and delete, and as each workflow's NEWEST
# run they read as "busy" for ever: every watch cron stepped aside (the close
# watch was dead) and the keeper's hourly cron thought the chain was alive, so
# nothing was dispatched at all. Concurrency is on the JOB here, so a run really
# waiting for its group has started and lists its jobs; a ghost lists none.


def test_a_ghost_queued_run_with_no_jobs_is_not_the_newest_run():
    ks._ghost_cache.clear()
    s = _Session([_row(42, 17 * 60, status="queued", conclusion=None), _row(41, 18 * 60)],
                 jobs={42: []})
    newest = ks.newest_run(s, "o/r", "watch.yml", now=NOW)
    assert newest["status"] == "completed"
    assert newest["created_at"] == NOW - timedelta(minutes=18 * 60)


def test_a_freshly_queued_run_with_no_jobs_yet_still_counts_as_busy():
    ks._ghost_cache.clear()
    s = _Session([_row(52, 2, status="queued", conclusion=None), _row(51, 60)], jobs={52: []})
    assert ks.newest_run(s, "o/r", "watch.yml", now=NOW)["status"] == "queued"


def test_a_long_queued_run_waiting_for_its_group_still_counts_as_busy():
    # Its gate job ran; the work job waits for the concurrency group.
    ks._ghost_cache.clear()
    s = _Session([_row(62, 70, status="queued", conclusion=None), _row(61, 200)],
                 jobs={62: [{"name": "gate", "conclusion": "success"},
                            {"name": "trace", "status": "queued", "conclusion": None}]})
    assert ks.newest_run(s, "o/r", "trace.yml", now=NOW)["status"] == "queued"


def test_an_unreadable_job_list_never_makes_a_run_a_ghost():
    ks._ghost_cache.clear()

    class _Broken(_Session):
        def get(self, url, **kw):
            if url.endswith("/jobs"):
                raise ks.requests.ConnectionError("down")
            return super().get(url, **kw)

    s = _Broken([_row(72, 17 * 60, status="queued", conclusion=None), _row(71, 18 * 60)])
    assert ks.newest_run(s, "o/r", "watch.yml", now=NOW)["status"] == "queued"


def test_a_ghost_is_read_once():
    ks._ghost_cache.clear()
    s = _Session([_row(82, 17 * 60, status="queued", conclusion=None), _row(81, 18 * 60)],
                 jobs={82: []})
    ks.newest_run(s, "o/r", "watch.yml", now=NOW)
    ks.newest_run(s, "o/r", "watch.yml", now=NOW)
    assert s.job_reads == 1


def test_a_ghost_no_longer_blocks_the_cron_gate():
    # The gate reads through newest_run, so the watch cron runs again.
    ks._ghost_cache.clear()
    s = _Session([_row(92, 17 * 60, status="queued", conclusion=None), _row(91, 18 * 60)],
                 jobs={92: []})
    runs = {"watch.yml": ks.newest_run(s, "o/r", "watch.yml", now=NOW)}
    assert ks.gate("watch.yml", runs, NOW) == (True, "group idle and due")


def test_a_running_prune_holds_the_data_commit_group():
    # prune.yml rewrites data/transfers in the data-commit group (2026-12-08).
    runs = fresh(**{"collect.yml": run(30), "prune.yml": run(5, "in_progress")})
    assert plan(runs, NOW).dispatch == []


# --- lost runs -------------------------------------------------------------------
# 2026-12-08 19:07 UTC: tape run 48138248000 started its work job on runner
# "GitHub Actions 1000041922" and was never heard from again. It stayed
# `in_progress` for 14 hours against a 40-minute job ceiling; cancel answered
# "Cannot cancel a workflow run that is completed" and force-cancel "not in
# progress". The cron runs' gates stepped aside for it and the keeper read the
# tape group as busy - without a line in its log - so the tape census, the fill
# feed, co-firing and the script screen did no work at all. GitHub would have
# killed a job still running past its ceiling, so one is lost, not busy.


def _job(name, status, started_minutes_ago=None, conclusion=None):
    job = {"name": name, "status": status, "conclusion": conclusion}
    if started_minutes_ago is not None:
        job["started_at"] = (NOW - timedelta(minutes=started_minutes_ago)
                             ).isoformat().replace("+00:00", "Z")
    return job


def _lost_session(run_minutes_ago, job_started_minutes_ago):
    return _Session(
        [_row(48138248000, run_minutes_ago, status="in_progress", conclusion=None),
         _row(48100000000, run_minutes_ago + 30)],
        jobs={48138248000: [_job("gate", "completed", run_minutes_ago, "skipped"),
                            _job("tape", "in_progress", job_started_minutes_ago)]})


def test_a_run_whose_job_outlived_its_ceiling_is_lost_not_busy():
    ks._lost_cache.clear()
    s = _lost_session(14 * 60, 14 * 60)
    newest = ks.newest_run(s, "o/r", "tape.yml", now=NOW)
    assert newest["status"] == "completed", "a lost run held the tape group"
    runs = {"tape.yml": newest}
    assert ks.gate("tape.yml", runs, NOW)[0] is True


def test_a_job_still_inside_its_ceiling_is_busy():
    ks._lost_cache.clear()
    ceiling = ks.job_ceiling_minutes("tape.yml")
    s = _lost_session(ceiling + 60, ceiling)  # waited an hour for its group, then ran
    assert ks.newest_run(s, "o/r", "tape.yml", now=NOW)["status"] == "in_progress"


def test_the_ceiling_is_the_workflows_own():
    assert ks.job_ceiling_minutes("tape.yml") >= 34
    assert ks.job_ceiling_minutes("trace.yml") >= 125
    assert ks.job_ceiling_minutes("no-such-workflow.yml") == ks.HOSTED_JOB_MAX_MINUTES


def test_an_unreadable_job_list_never_makes_a_run_lost():
    ks._lost_cache.clear()

    class _Broken(_Session):
        def get(self, url, **kw):
            if url.endswith("/jobs"):
                raise ks.requests.ConnectionError("down")
            return super().get(url, **kw)

    s = _Broken([_row(5, 14 * 60, status="in_progress", conclusion=None), _row(4, 15 * 60)])
    assert ks.newest_run(s, "o/r", "tape.yml", now=NOW)["status"] == "in_progress"


def test_a_lost_run_is_read_once_and_a_young_one_not_at_all():
    ks._lost_cache.clear()
    s = _lost_session(14 * 60, 14 * 60)
    ks.newest_run(s, "o/r", "tape.yml", now=NOW)
    ks.newest_run(s, "o/r", "tape.yml", now=NOW)
    assert s.job_reads == 1
    young = _Session([_row(7, 5, status="in_progress", conclusion=None), _row(6, 60)])
    assert ks.newest_run(young, "o/r", "tape.yml", now=NOW)["status"] == "in_progress"
    assert young.job_reads == 0


def test_every_keeper_checkout_can_read_the_ceilings():
    """keep_schedule reads each workflow's job ceiling from its file; a sparse
    checkout without .github/workflows would judge every run on GitHub's
    six-hour limit instead."""
    from pathlib import Path
    missing = []
    for path in sorted((Path(ks.__file__).resolve().parent.parent / ".github" / "workflows").glob("*.yml")):
        for block in path.read_text(encoding="utf-8").split("sparse-checkout: |")[1:]:
            body = block.split("sparse-checkout-cone-mode", 1)[0]
            if "scripts/keep_schedule.py" in body and ".github/workflows" not in body:
                missing.append(path.name)
    assert not missing, f"keeper checkouts that cannot read the ceilings: {missing}"


def test_a_workflow_held_by_a_running_run_says_so():
    runs = fresh(**{"tape.yml": run(14 * 60, "in_progress")})
    assert any(n.startswith("tape.yml: in_progress since") for n in plan(runs, NOW).notes)
