import os
import socket
from datetime import datetime, timedelta

from bridge.live import process_identity, run_is_dead
from bridge.progress import Progress, find_resumable

UNIVERSE = {"watchlist": ["NVDA", "AAPL"], "held": ["XOM"], "scout": []}


def make(tmp_path, date="2026-12-18", started=None):
    run_dir = tmp_path / date
    run_dir.mkdir()
    prog = Progress.new(run_dir, date, "execute", ["market"], UNIVERSE, ["NVDA", "AAPL", "XOM"])
    if started:
        prog.data["started"] = started.isoformat(timespec="seconds")
    prog.save()
    return prog


# progress -------------------------------------------------------------------------

def test_signals_survive_reload_and_errors_are_retried(tmp_path):
    prog = make(tmp_path)
    prog.record("NVDA", "Buy")
    prog.record("AAPL", "ERROR")
    again = Progress.load(tmp_path / "2026-12-18")
    assert again.signals == {"NVDA": "Buy"}
    assert again.pending() == ["AAPL", "XOM"]
    assert again.data["universe"] == UNIVERSE and again.data["mode"] == "execute"


def test_claim_on_resume_takes_ownership(tmp_path):
    prog = make(tmp_path)
    prog.claim(resumed=True)
    assert prog.data["pid"] == os.getpid() and prog.data["resumes"] == 1
    assert prog.is_alive()


# what to resume --------------------------------------------------------------------

def test_resumes_latest_unfinished_run(tmp_path):
    now = datetime(2026, 12, 19, 0, 45)
    make(tmp_path, "2026-12-17", started=now - timedelta(days=2))
    make(tmp_path, "2026-12-18", started=now - timedelta(hours=3))
    assert find_resumable(tmp_path, 20, now=now).date == "2026-12-18"


def test_finished_run_is_not_resumed(tmp_path):
    now = datetime(2026, 12, 19, 0, 45)
    make(tmp_path, started=now - timedelta(hours=3)).mark_finished()
    assert find_resumable(tmp_path, 20, now=now) is None


def test_old_run_is_not_resumed(tmp_path):
    now = datetime(2026, 12, 21, 21, 0)
    make(tmp_path, started=datetime(2026, 12, 18, 21, 45))
    assert find_resumable(tmp_path, 20, now=now) is None


def test_only_the_latest_run_counts(tmp_path):
    now = datetime(2026, 12, 19, 22, 0)
    make(tmp_path, "2026-12-18", started=now - timedelta(hours=10))
    make(tmp_path, "2026-12-19", started=now - timedelta(minutes=30)).mark_finished()
    assert find_resumable(tmp_path, 20, now=now) is None


def test_nothing_to_resume_without_runs(tmp_path):
    assert find_resumable(tmp_path / "missing", 20) is None


# dead process --------------------------------------------------------------------------

def test_own_process_is_alive():
    assert run_is_dead(process_identity()) is False


def test_missing_pid_is_dead():
    info = process_identity()
    info["pid"] = 2**22 + 12345  # above the usual pid_max
    assert run_is_dead(info) is True


def test_other_boot_is_dead():
    info = process_identity()
    if info["boot_id"] is None:  # only Linux has boot_id
        return
    info["boot_id"] = "another-boot"
    assert run_is_dead(info) is True


def test_other_host_is_unknown():
    info = {**process_identity(), "host": socket.gethostname() + "-other"}
    assert run_is_dead(info) is None


def test_reused_pid_is_dead():
    info = process_identity()
    if info["pid_start"] is None:  # only Linux has /proc/<pid>/stat
        return
    info["pid_start"] -= 1  # same PID, another process
    assert run_is_dead(info) is True
