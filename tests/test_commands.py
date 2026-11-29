"""Owner commands: right cwd and env, output kept out of the console, failures are exit 2."""

from __future__ import annotations

import os
import time

import pytest

from modelguard.commands import run_owner_command
from modelguard.errors import PipelineError


def _run(tmp_path, command, *, timeout_s=10, env=None, step="fetch"):
    run_owner_command(step, command, cwd=tmp_path, env=env or dict(os.environ),
                      timeout_s=timeout_s, log_dir=tmp_path / "logs")


def test_runs_in_cwd_with_env(tmp_path):
    _run(tmp_path, 'printf %s "$MG_X" > out.txt', env={**os.environ, "MG_X": "hello"})
    assert (tmp_path / "out.txt").read_text() == "hello"


def test_output_goes_to_logs_not_console(tmp_path, capfd):
    # The command text is printed (it's the manifest's); only its output must not be.
    _run(tmp_path, "printf 'secret%s\\n' -row; printf 'no%s\\n' te >&2")
    out, err = capfd.readouterr()
    assert "secret-row" not in out + err
    assert "note" not in out + err
    assert "fetch: done in" in err
    assert (tmp_path / "logs" / "fetch.stdout.log").read_text() == "secret-row\n"
    assert (tmp_path / "logs" / "fetch.stderr.log").read_text() == "note\n"


def test_nonzero_exit_raises_with_stderr_tail(tmp_path):
    with pytest.raises(PipelineError, match=r"fetch command failed \(exit 3\)") as e:
        _run(tmp_path, "echo boom >&2; exit 3")
    assert "  | boom" in str(e.value)


def test_tail_is_last_20_lines(tmp_path):
    with pytest.raises(PipelineError) as e:
        _run(tmp_path, "for i in $(seq 30); do echo line$i >&2; done; exit 1")
    lines = str(e.value).splitlines()
    assert "  | line11" in lines
    assert "  | line30" in lines
    assert "  | line10" not in lines


def test_timeout_kills_process_group(tmp_path):
    with pytest.raises(PipelineError, match="timed out after 1s"):
        _run(tmp_path, "sleep 60 & echo $! > child.pid; wait", timeout_s=1, step="train")
    pid = int((tmp_path / "child.pid").read_text())
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    pytest.fail(f"child {pid} survived the timeout")


def test_unknown_command_is_pipeline_error(tmp_path):
    with pytest.raises(PipelineError, match=r"exit 127"):
        _run(tmp_path, "definitely-not-a-command-xyz")


RUNNER = '''
import os, sys
from pathlib import Path
from modelguard.commands import run_owner_command
d = Path(sys.argv[1])
run_owner_command("train", "sleep 60 & echo $! > child.pid; wait", cwd=d,
                  env=dict(os.environ), timeout_s=120, log_dir=d / "logs")
'''


def test_interrupt_kills_process_group(tmp_path):
    # Final review I2: the owner's commands run in their own session, so Ctrl-C
    # never reaches them; ModelGuard must kill the group on the way out.
    import signal
    import subprocess
    import sys

    from conftest import process_gone, wait_for_text

    script = tmp_path / "runner.py"
    script.write_text(RUNNER)
    proc = subprocess.Popen([sys.executable, str(script), str(tmp_path)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pid = int(wait_for_text(tmp_path / "child.pid"))
    proc.send_signal(signal.SIGINT)
    proc.wait(timeout=10)
    assert process_gone(pid), "owner command survived Ctrl-C"
