"""Model snapshot: the trained state of the autoencoder, without the environment.

A snapshot is a directory (e.g. ae-v1/) with:
    model.pt         state_dict (weights only; the class is in model/ae.py in the image)
    preprocess.json  feature order and scaling (fitted on benign training data)
    threshold.json   anomaly threshold
    canary.json      fixed records + the scores/decisions the creator computed for them
    meta.json        version, data, split, architecture, training, metrics, environment
    SHA256SUMS       sums of the five files above

load() accepts a snapshot only if, in this order:
    1. every file matches SHA256SUMS                     (reason "sha")
    2. meta.json fits this environment: torch major.minor,
       architecture, number and order of features        (reason "version")
    3. the weights load into the network                  (reason "weights")
    4. the canary records give the expected results       (reason "canary")
Unreadable JSON gives reason "format". The service becomes ready only after load().
"""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import torch

from model import ae, preprocess

FORMAT = 1
FILES = ("model.pt", "preprocess.json", "threshold.json", "canary.json", "meta.json")
SUMS = "SHA256SUMS"
CANARY_RTOL = 1e-5
CANARY_ATOL = 1e-6
CANARY_MARGIN = 0.01  # skip records whose score is within 1% of the threshold


class SnapshotError(Exception):
    """Snapshot rejected. `reason` is one of: sha, version, weights, canary, format."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


@dataclass
class Snapshot:
    model: ae.AE
    params: dict
    threshold: float
    meta: dict
    canary: dict
    timings_ms: dict = field(default_factory=dict)

    @property
    def version(self) -> str:
        return self.meta["version"]

    def score(self, raw: np.ndarray) -> np.ndarray:
        return ae.scores(self.model, preprocess.transform(raw, self.params))

    def predict(self, raw: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        s = self.score(raw)
        return s, s > self.threshold


# --------------------------------------------------------------------------- create


def make_canary(
    model: ae.AE,
    params: dict,
    threshold: float,
    candidates: np.ndarray,
    n: int,
    seed: int,
) -> dict:
    """Pick `n` raw records from `candidates` and store the results this model gives.

    Records too close to the threshold are skipped, so a tiny numeric difference
    between machines cannot flip a decision and fail the canary by accident.
    """
    s = ae.scores(model, preprocess.transform(candidates, params))
    safe = np.flatnonzero(np.abs(s / threshold - 1.0) > CANARY_MARGIN)
    rng = np.random.default_rng(seed)
    idx = np.sort(rng.choice(safe, size=min(n, len(safe)), replace=False))
    return {
        "features": params["features"],
        "rows": candidates[idx].tolist(),
        "expected_score": [float(v) for v in s[idx]],
        "expected_anomaly": [bool(v) for v in s[idx] > threshold],
        "rtol": CANARY_RTOL,
        "atol": CANARY_ATOL,
    }


def save(
    directory: Path,
    *,
    state_dict: dict,
    params: dict,
    threshold: dict,
    canary: dict,
    meta: dict,
) -> dict:
    """Write a new snapshot. Never overwrites: a version, once written, is immutable.

    Files go to .tmp-<name>/ first and the directory is renamed at the end, so a
    reader never sees a half-written snapshot. Returns file sizes in bytes.
    """
    directory = Path(directory)
    if directory.exists():
        raise FileExistsError(f"snapshot {directory} already exists")
    tmp = directory.with_name(f".tmp-{directory.name}")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)

    torch.save(state_dict, tmp / "model.pt")
    _write_json(tmp / "preprocess.json", params)
    _write_json(tmp / "threshold.json", threshold)
    _write_json(tmp / "canary.json", canary)
    meta = {**meta, "format": FORMAT}
    meta["files"] = {f: (tmp / f).stat().st_size for f in FILES if f != "meta.json"}
    _write_json(tmp / "meta.json", meta)
    write_sums(tmp)

    tmp.rename(directory)
    sizes = {f: (directory / f).stat().st_size for f in (*FILES, SUMS)}
    sizes["total"] = sum(sizes.values())
    return sizes


def write_sums(directory: Path) -> None:
    lines = [f"{_sha256(Path(directory) / f)}  {f}" for f in FILES]
    (Path(directory) / SUMS).write_text("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- load


def load(directory: Path) -> Snapshot:
    """Verify and load a snapshot (see module docstring). Raises SnapshotError."""
    directory = Path(directory)
    t: dict[str, float] = {}

    t0 = time.perf_counter()
    verify_sums(directory)
    t["verify_sha"] = _ms(t0)

    t0 = time.perf_counter()
    meta, params, threshold, canary = (
        _read_json(directory / f)
        for f in ("meta.json", "preprocess.json", "threshold.json", "canary.json")
    )
    try:
        check_compat(meta, params, canary)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise SnapshotError(
            "format", f"incomplete metadata: {type(e).__name__}: {e}"
        ) from e
    t["verify_version"] = _ms(t0)

    t0 = time.perf_counter()
    model = ae.build(meta["arch"])
    try:
        state = torch.load(
            directory / "model.pt", map_location="cpu", weights_only=True
        )
        model.load_state_dict(state, strict=True)
    except Exception as e:
        raise SnapshotError("weights", f"{type(e).__name__}: {e}") from e
    model.eval()
    t["load_weights"] = _ms(t0)

    snap = Snapshot(model, params, float(threshold["value"]), meta, canary)
    t0 = time.perf_counter()
    check_canary(snap)
    t["canary"] = _ms(t0)

    snap.timings_ms = t
    return snap


def verify_sums(directory: Path) -> None:
    sums_path = Path(directory) / SUMS
    if not sums_path.is_file():
        raise SnapshotError("sha", f"{SUMS} missing")
    expected = {}
    for line in sums_path.read_text().splitlines():
        if line.strip():
            digest, name = line.split(maxsplit=1)
            expected[name.strip()] = digest
    if set(expected) != set(FILES):
        raise SnapshotError(
            "sha", f"{SUMS} lists {sorted(expected)}, expected {sorted(FILES)}"
        )
    for name, digest in expected.items():
        path = Path(directory) / name
        if not path.is_file():
            raise SnapshotError("sha", f"{name} missing")
        if _sha256(path) != digest:
            raise SnapshotError("sha", f"{name} does not match {SUMS}")


def check_compat(meta: dict, params: dict, canary: dict) -> None:
    """Snapshot vs this environment: torch major.minor, architecture, features."""
    if meta.get("format") != FORMAT:
        raise SnapshotError(
            "version", f"snapshot format {meta.get('format')}, expected {FORMAT}"
        )
    have, want = (
        _major_minor(torch.__version__),
        _major_minor(meta["env"]["torch_version"]),
    )
    if have != want:
        raise SnapshotError(
            "version", f"snapshot built with torch {want}, environment has torch {have}"
        )
    if meta["arch"].get("name") != ae.ARCH_NAME:
        raise SnapshotError(
            "version", f"unknown architecture {meta['arch'].get('name')!r}"
        )
    n = len(params["features"])
    if meta["arch"]["layers"][0] != n or meta["arch"]["layers"][-1] != n:
        raise SnapshotError(
            "version", f"architecture {meta['arch']['layers']} vs {n} features"
        )
    if params.get("version") != preprocess.PARAMS_VERSION:
        raise SnapshotError(
            "version", f"preprocess params version {params.get('version')}"
        )
    if canary["features"] != params["features"]:
        raise SnapshotError(
            "version", "canary feature order differs from preprocess.json"
        )


def check_canary(snap: Snapshot) -> None:
    c = snap.canary
    got_s, got_a = snap.predict(np.asarray(c["rows"], dtype=np.float64))
    exp_s = np.asarray(c["expected_score"])
    if not np.allclose(got_s, exp_s, rtol=c["rtol"], atol=c["atol"]):
        worst = float(np.max(np.abs(got_s - exp_s)))
        raise SnapshotError("canary", f"scores differ (max abs diff {worst:.3g})")
    flipped = int(np.sum(got_a != np.asarray(c["expected_anomaly"])))
    if flipped:
        raise SnapshotError("canary", f"{flipped} decisions differ")


# --------------------------------------------------------------------------- helpers


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path: Path, obj: dict) -> None:
    path.write_text(json.dumps(obj, indent=1) + "\n")


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise SnapshotError("format", f"{path.name}: {e}") from e


def _major_minor(version: str) -> tuple[int, int]:
    major, minor = version.split("+")[0].split(".")[:2]
    return int(major), int(minor)


def _ms(t0: float) -> float:
    return round((time.perf_counter() - t0) * 1000, 3)
