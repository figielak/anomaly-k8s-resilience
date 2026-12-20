"""F-SHA / F-VER injections hit exactly the check they are meant for, and restore repairs.

Uses the local snapshot model/snapshots/ae-v1 (python -m model.train); skipped without it.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from model import snapshot
from model.snapshot import SnapshotError

SRC = ROOT / "model" / "snapshots" / "ae-v1"
SCRIPT = ROOT / "experiments" / "faults" / "store_fault.py"
pytestmark = pytest.mark.skipif(not SRC.exists(), reason="no local snapshot ae-v1")


@pytest.fixture
def store(tmp_path):
    root = tmp_path / "snapshots"
    root.mkdir()
    shutil.copytree(SRC, root / "ae-v1")
    (root / "LATEST").write_text("ae-v1\n")
    env = {**os.environ, "STORE_ROOT": str(root), "STORE_BACKUP": str(tmp_path / "bk")}

    def run(cmd: str) -> dict:
        out = subprocess.run(
            [sys.executable, str(SCRIPT), cmd],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(out.stdout)

    return root / "ae-v1", run


def reason(d: Path) -> str:
    with pytest.raises(SnapshotError) as e:
        snapshot.load(d)
    return e.value.reason


def test_corrupt_sha_is_caught_by_sha_and_restored(store):
    d, run = store
    assert run("corrupt-sha")["file"] == "model.pt"
    assert reason(d) == "sha"
    assert run("restore")["restored"] == ["ae-v1/model.pt"]
    snapshot.load(d)  # loads again


def test_tamper_version_passes_sha_but_fails_version(store):
    d, run = store
    out = run("tamper-version")
    assert out["torch_version"][1] == "1.13.1+cpu"
    assert reason(d) == "version"  # SHA256SUMS was rewritten: not "sha"
    run("restore")
    snapshot.load(d)


def test_double_injection_keeps_the_original_backup(store):
    d, run = store
    run("corrupt-sha")
    run("corrupt-sha")  # flips the byte back; backup must still be the original
    run("restore")
    snapshot.load(d)
