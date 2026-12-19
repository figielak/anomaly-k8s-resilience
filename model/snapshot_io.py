"""Snapshot transport over FTP and file integrity. Standard library only (no torch).

Layout on the server (root = /snapshots):
    /snapshots/ae-v1/{model.pt, preprocess.json, threshold.json, canary.json, meta.json, SHA256SUMS}
    /snapshots/ae-v2/...
    /snapshots/LATEST          text file with the name of the newest version

publish() is atomic for readers:
    1. upload all files to /snapshots/.tmp-<version>/
    2. rename the directory to /snapshots/<version>/       (fails if the version exists)
    3. upload .LATEST.tmp and rename it over LATEST        (RNFR/RNTO)
so a reader never sees a half-written snapshot or a LATEST pointing at one.

fetch() downloads into <dest>/.tmp-<version>/, checks SHA256SUMS and renames to
<dest>/<version>/. Model-level checks (version, weights, canary) are in model/snapshot.py.

Passive mode in Kubernetes: the client reaches the server through a Service (ClusterIP),
the server answers PASV with its own pod IP. ftplib by default ignores that address and
reuses the ClusterIP, where the passive port is not exposed - so the client trusts the
address from PASV (pod IPs are routable inside the cluster).

Credentials come from FTP_USER / FTP_PASSWORD, never from the URI.

CLI (from the repo root or /app in the image):
    python -m model.snapshot_io publish model/snapshots/ae-v1 ftp://model-store:21/snapshots
    python -m model.snapshot_io fetch ftp://model-store:21/snapshots/LATEST /tmp/snapshots
    python -m model.snapshot_io list ftp://model-store:21/snapshots
"""

from __future__ import annotations

import argparse
import ftplib
import hashlib
import io
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

FILES = ("model.pt", "preprocess.json", "threshold.json", "canary.json", "meta.json")
SUMS = "SHA256SUMS"
LATEST = "LATEST"
DEFAULT_PORT = 21


class IntegrityError(Exception):
    """Local files do not match SHA256SUMS (or it is missing)."""


class TransferError(Exception):
    """FTP problem. `reason`: connect, not_found, exists, denied, io."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    root: str  # e.g. /snapshots
    user: str
    password: str
    timeout: float = 5.0


def parse_uri(uri: str, timeout: float = 5.0) -> tuple[Target, str | None]:
    """ftp://host[:port]/snapshots[/<ref>] -> (Target, ref). ref = version, LATEST or None."""
    u = urlparse(uri)
    if u.scheme != "ftp" or not u.hostname:
        raise ValueError(f"not an ftp:// URI: {uri!r}")
    parts = [p for p in u.path.split("/") if p]
    if not parts:
        raise ValueError(f"no snapshot root in {uri!r}")
    root, ref = "/" + parts[0], (parts[1] if len(parts) > 1 else None)
    target = Target(
        host=u.hostname,
        port=u.port or DEFAULT_PORT,
        root=root,
        user=os.environ.get("FTP_USER", ""),
        password=os.environ.get("FTP_PASSWORD", ""),
        timeout=timeout,
    )
    return target, ref


# --------------------------------------------------------------------------- integrity


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def write_sums(directory: Path) -> None:
    lines = [f"{sha256(Path(directory) / f)}  {f}" for f in FILES]
    (Path(directory) / SUMS).write_text("\n".join(lines) + "\n")


def verify_sums(directory: Path) -> None:
    """Raise IntegrityError unless every file in FILES matches SHA256SUMS."""
    directory = Path(directory)
    if not (directory / SUMS).is_file():
        raise IntegrityError(f"{SUMS} missing")
    expected = {}
    for line in (directory / SUMS).read_text().splitlines():
        if line.strip():
            digest, name = line.split(maxsplit=1)
            expected[name.strip()] = digest
    if set(expected) != set(FILES):
        raise IntegrityError(
            f"{SUMS} lists {sorted(expected)}, expected {sorted(FILES)}"
        )
    for name, digest in expected.items():
        if not (directory / name).is_file():
            raise IntegrityError(f"{name} missing")
        if sha256(directory / name) != digest:
            raise IntegrityError(f"{name} does not match {SUMS}")


# --------------------------------------------------------------------------- FTP


def connect(t: Target) -> ftplib.FTP:
    ftp = ftplib.FTP(timeout=t.timeout)
    try:
        ftp.connect(t.host, t.port)
        ftp.login(t.user, t.password)
    except ftplib.error_perm as e:
        ftp.close()
        raise TransferError("denied", f"login as {t.user!r}: {e}") from e
    except (OSError, EOFError, ftplib.Error) as e:
        ftp.close()
        raise TransferError(
            "connect", f"{t.host}:{t.port}: {type(e).__name__}: {e}"
        ) from e
    ftp.set_pasv(True)
    ftp.trust_server_pasv_ipv4_address = True  # see module docstring
    return ftp


def publish(local_dir: Path, target: Target, update_latest: bool = True) -> dict:
    """Upload a verified local snapshot as <root>/<version>/ and point LATEST at it."""
    local_dir = Path(local_dir)
    verify_sums(local_dir)  # never publish a damaged snapshot
    version = json.loads((local_dir / "meta.json").read_text())["version"]
    if version != local_dir.name:
        raise ValueError(f"directory {local_dir.name!r} holds version {version!r}")

    t0 = time.perf_counter()
    ftp = connect(target)
    try:
        ftp.cwd(target.root)
        if version in _names(ftp, "."):
            raise TransferError("exists", f"{target.root}/{version} already published")
        tmp = f".tmp-{version}"
        if tmp in _names(ftp, "."):
            _remove_dir(ftp, tmp)  # leftover of an interrupted upload
        ftp.mkd(tmp)
        size = 0
        for name in (*FILES, SUMS):
            with (local_dir / name).open("rb") as f:
                ftp.storbinary(f"STOR {tmp}/{name}", f)
            size += (local_dir / name).stat().st_size
        ftp.rename(tmp, version)
        if update_latest:
            ftp.storbinary("STOR .LATEST.tmp", io.BytesIO(f"{version}\n".encode()))
            ftp.rename(".LATEST.tmp", LATEST)
    except ftplib.error_perm as e:
        raise TransferError("denied", str(e)) from e
    except (OSError, EOFError, ftplib.Error) as e:
        raise TransferError("io", f"{type(e).__name__}: {e}") from e
    finally:
        _quit(ftp)
    return {
        "version": version,
        "bytes": size,
        "latest": update_latest,
        "seconds": round(time.perf_counter() - t0, 4),
    }


def fetch(
    target: Target,
    ref: str,
    dest: Path,
    retries: int = 3,
    backoff_s: float = 0.5,
) -> dict:
    """Download <root>/<ref> (version or LATEST) into dest/<version>/ and check SHA256SUMS.

    Connection problems are retried with exponential backoff; a missing version is not.
    Returns version, path, bytes, attempts and timings in ms (connect, resolve, download,
    verify_sha).
    """
    dest = Path(dest)
    last: TransferError | None = None
    for attempt in range(1, retries + 1):
        try:
            result = _fetch_once(target, ref, dest)
            result["attempts"] = attempt
            return result
        except TransferError as e:
            if e.reason in ("not_found", "denied"):
                raise
            last = e
            if attempt < retries:
                time.sleep(backoff_s * 2 ** (attempt - 1))
    assert last is not None
    raise last


def versions(target: Target) -> list[str]:
    """Published versions, oldest first (by the number in ae-vN)."""
    ftp = connect(target)
    try:
        ftp.cwd(target.root)
        names = [n for n in _names(ftp, ".") if not n.startswith(".") and n != LATEST]
    except ftplib.Error as e:
        raise TransferError("io", str(e)) from e
    finally:
        _quit(ftp)
    return sorted(names, key=version_key)


def _fetch_once(target: Target, ref: str, dest: Path) -> dict:
    t: dict[str, float] = {}
    t0 = time.perf_counter()
    ftp = connect(target)
    t["connect"] = _ms(t0)
    try:
        ftp.cwd(target.root)
        t0 = time.perf_counter()
        version = _read_text(ftp, LATEST).strip() if ref == LATEST else ref
        t["resolve"] = _ms(t0)
        if not version or "/" in version:
            raise TransferError("io", f"bad version name {version!r}")

        t0 = time.perf_counter()
        tmp = dest / f".tmp-{version}"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        size = 0
        for name in (SUMS, *FILES):
            with (tmp / name).open("wb") as f:
                ftp.retrbinary(f"RETR {version}/{name}", f.write)
            size += (tmp / name).stat().st_size
        t["download"] = _ms(t0)
    except ftplib.error_perm as e:
        raise TransferError("not_found", f"{target.root}/{ref}: {e}") from e
    except (OSError, EOFError, ftplib.Error) as e:
        raise TransferError("io", f"{type(e).__name__}: {e}") from e
    finally:
        _quit(ftp)

    t0 = time.perf_counter()
    try:
        verify_sums(tmp)  # a damaged snapshot is not retried
    except IntegrityError as e:
        e.version = version  # type: ignore[attr-defined]  # lets callers skip this version
        raise
    t["verify_sha"] = _ms(t0)
    final = dest / version
    shutil.rmtree(final, ignore_errors=True)
    tmp.rename(final)
    return {"version": version, "path": str(final), "bytes": size, "timings_ms": t}


def _names(ftp: ftplib.FTP, path: str) -> list[str]:
    try:
        return [n.rsplit("/", 1)[-1] for n in ftp.nlst(path)]
    except ftplib.error_perm:  # some servers answer 550 for an empty directory
        return []


def _remove_dir(ftp: ftplib.FTP, path: str) -> None:
    for name in _names(ftp, path):
        ftp.delete(f"{path}/{name}")
    ftp.rmd(path)


def _read_text(ftp: ftplib.FTP, path: str) -> str:
    buf = io.BytesIO()
    ftp.retrbinary(f"RETR {path}", buf.write)
    return buf.getvalue().decode()


def _quit(ftp: ftplib.FTP) -> None:
    try:
        ftp.quit()
    except (OSError, EOFError, ftplib.Error):
        ftp.close()


def version_key(name: str) -> tuple[int, str]:
    m = re.search(r"(\d+)$", name)
    return (int(m.group(1)) if m else -1, name)


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 3)


# --------------------------------------------------------------------------- CLI

EXIT = {"connect": 2, "exists": 3, "denied": 4, "not_found": 5, "io": 6, "integrity": 7}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Publish / fetch / list model snapshots over FTP."
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("publish", help="upload a local snapshot directory")
    p.add_argument("dir", type=Path)
    p.add_argument("uri", help="ftp://host[:port]/snapshots")
    p.add_argument("--no-latest", action="store_true", help="do not move LATEST")
    f = sub.add_parser("fetch", help="download a version or LATEST")
    f.add_argument("uri", help="ftp://host[:port]/snapshots/<version|LATEST>")
    f.add_argument("dest", type=Path)
    f.add_argument("--retries", type=int, default=3)
    s = sub.add_parser("list", help="list published versions")
    s.add_argument("uri", help="ftp://host[:port]/snapshots")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "publish":
            target, _ = parse_uri(args.uri)
            out = publish(args.dir, target, update_latest=not args.no_latest)
        elif args.cmd == "fetch":
            target, ref = parse_uri(args.uri)
            out = fetch(target, ref or LATEST, args.dest, retries=args.retries)
        else:
            target, _ = parse_uri(args.uri)
            out = {"versions": versions(target)}
    except TransferError as e:
        print(json.dumps({"ok": False, "reason": e.reason, "detail": e.detail}))
        return EXIT[e.reason]
    except IntegrityError as e:
        print(json.dumps({"ok": False, "reason": "integrity", "detail": str(e)}))
        return EXIT["integrity"]
    print(json.dumps({"ok": True, **out}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
