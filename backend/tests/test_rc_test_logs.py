"""The release lab (rc-test/) reads the server log for its checks: a log it cannot get must fail them."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

RC_TEST = Path(__file__).resolve().parent.parent.parent / "rc-test"
NO_CONTAINER = b"Error response from daemon: No such container: glrc-upgrade-1\n"


@pytest.fixture
def rc(monkeypatch, tmp_path):
    """The rc-test package with a docker that answers what ``answer`` sets; ``rec`` keeps the results."""
    monkeypatch.syspath_prepend(str(RC_TEST))
    from rctest import checklist, lab
    from rctest.releases import v0_8_2

    result = {}
    monkeypatch.setattr(lab.subprocess, "run", lambda args, **_: subprocess.CompletedProcess(args, **result))
    checks: list[bool] = []
    rec = SimpleNamespace(check=lambda ok, *_: checks.append(ok) or ok)
    ctx = SimpleNamespace(lab=lab.Lab(tmp_path / "compose.yml", {}, tmp_path), rec=rec)
    return SimpleNamespace(
        ctx=ctx, checks=checks, LabError=lab.LabError, lock_waits=v0_8_2.lock_waits, log_errors=checklist.log_errors,
        answer=lambda code, out: result.update(returncode=code, stdout=out),
    )


def test_a_log_docker_cannot_give_is_no_clean_log(rc):
    rc.answer(1, NO_CONTAINER)
    with pytest.raises(rc.LabError, match="No such container"):
        rc.lock_waits(rc.ctx)
    with pytest.raises(rc.LabError, match="No such container"):
        rc.log_errors(rc.ctx, "upgrade")
    assert rc.checks == []


@pytest.mark.parametrize("log, clean", [
    (b"[INFO] started\n", True),
    (b"[INFO] started\n[WARNING] Health probe pass not saved (locked)\n", False),
    (b"", False),
])
def test_lock_waits_judges_the_log_it_got(rc, log, clean):
    rc.answer(0, log)
    rc.lock_waits(rc.ctx)
    assert rc.checks == [clean]
