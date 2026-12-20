"""Damage / repair the NEWEST snapshot on the FTP model-store (fault F-SHA).

Runs INSIDE the model-store pod (stdlib only), source sent on stdin:
    kubectl exec -i deploy/model-store -- python - corrupt-sha    < experiments/faults/store_fault.py
    kubectl exec -i deploy/model-store -- python - restore        < experiments/faults/store_fault.py

corrupt-sha     flips one byte of model.pt. SHA256SUMS is left alone, so the integrity
                check must catch it (snapshot_rejected reason=sha).
restore         puts the original files back (copies kept in /tmp/fault-backup).
Every command prints one JSON line with what it did.
"""

import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

ROOT = Path(os.environ.get("STORE_ROOT", "/srv/ftp/snapshots"))  # env: tests only
BACKUP = Path(os.environ.get("STORE_BACKUP", "/tmp/fault-backup"))


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def backup(d: Path, *names: str) -> None:
    dst = BACKUP / d.name
    dst.mkdir(parents=True, exist_ok=True)
    for n in names:
        if not (dst / n).exists():  # keep the ORIGINAL if injected twice
            shutil.copy2(d / n, dst / n)


def main() -> int:
    cmd = sys.argv[1]
    if cmd == "restore":
        restored = []
        for vdir in sorted(BACKUP.glob("*")):
            for f in vdir.iterdir():
                shutil.copy2(f, ROOT / vdir.name / f.name)
                restored.append(f"{vdir.name}/{f.name}")
            shutil.rmtree(vdir)
        print(json.dumps({"cmd": cmd, "restored": restored}))
        return 0

    version = (ROOT / "LATEST").read_text().strip()
    d = ROOT / version
    if cmd == "corrupt-sha":
        backup(d, "model.pt")
        p = d / "model.pt"
        b = bytearray(p.read_bytes())
        offset = len(b) // 2
        b[offset] ^= 0xFF
        p.write_bytes(bytes(b))
        out = {"file": "model.pt", "offset": offset, "sha_now": sha(p)}
    else:
        print(json.dumps({"error": f"unknown command {cmd}"}))
        return 2
    print(json.dumps({"cmd": cmd, "version": version, **out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
