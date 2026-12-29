"""Monotonic no-regression Ruff gate for ATLAS (E,F,I,UP,B,BLE001,C901 + atlas SLF001)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINE_PATH = ROOT / "scripts" / "ruff-baseline.json"
FORBIDDEN_CODES = {"F821"}
SCANS: tuple[tuple[str, ...], ...] = (
    ("check", "--no-cache", "atlas", "tests", "tools", "scripts", "--output-format=json"),
    ("check", "--no-cache", "atlas", "--select", "SLF001", "--output-format=json"),
)


def _run_ruff() -> list[dict[str, object]]:
    bin_path = os.environ.get("RUFF_BIN")
    base = [bin_path] if bin_path else [sys.executable, "-m", "ruff"]
    findings: list[dict[str, object]] = []
    for args in SCANS:
        try:
            proc = subprocess.run(
                [*base, *args],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        except OSError as exc:
            print(f"Failed to execute ruff ({base[0]}): {exc}", file=sys.stderr)
            raise SystemExit(2) from None
        raw_out = (proc.stdout or "").strip()
        if proc.returncode not in {0, 1} or not raw_out:
            detail = (proc.stdout or "") + (proc.stderr or "")
            sys.stderr.write(
                detail or f"ruff exited with code {proc.returncode} and empty JSON output\n"
            )
            raise SystemExit(proc.returncode if proc.returncode not in {0, None} else 2)
        try:
            parsed = json.loads(raw_out)
        except json.JSONDecodeError as exc:
            sys.stderr.write((proc.stdout or "") + (proc.stderr or ""))
            print(f"Invalid JSON output from ruff: {exc}", file=sys.stderr)
            raise SystemExit(proc.returncode if proc.returncode not in {0, None} else 2) from None
        if not isinstance(parsed, list):
            print("Unexpected non-list JSON output from ruff", file=sys.stderr)
            raise SystemExit(2)
        findings.extend(parsed)
    return findings


def _key(item: dict[str, object]) -> str:
    p = Path(str(item["filename"]))
    try:
        rel = p.resolve().relative_to(ROOT.resolve())
    except ValueError:
        rel = p
    return f"{rel.as_posix()}|{item['code']}"


def main() -> int:
    raw = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))["entries"]
    allowed = {str(k): int(v) for k, v in raw.items()}
    current = Counter(_key(item) for item in _run_ruff())
    forbidden = sorted(
        k for k, n in current.items() if n > 0 and k.rsplit("|", 1)[-1] in FORBIDDEN_CODES
    )
    regressions = [
        (k, n, allowed.get(k, 0)) for k, n in sorted(current.items()) if n > allowed.get(k, 0)
    ]
    base_total, cur_total = sum(allowed.values()), sum(current.values())
    print(f"Ruff debt: current={cur_total}, baseline={base_total}")
    for key in forbidden:
        print(f"Forbidden Ruff finding: {key}: {current[key]}", file=sys.stderr)
    for key, count, limit in regressions:
        print(f"Ruff regression: {key}: current={count}, allowed={limit}", file=sys.stderr)
    if forbidden or regressions:
        return 1
    if cur_total < base_total:
        print(f"Ruff debt reduced by {base_total - cur_total} finding(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
