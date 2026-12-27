"""Rebuild the three public manufacturing archives, or verify them without writing."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# The helper package lives in the read-only case tree.
_previous = sys.dont_write_bytecode
try:
    sys.dont_write_bytecode = True
    from cases._lib import gerber_synth, ziputil
finally:
    sys.dont_write_bytecode = _previous

BOARDS = {
    "case1": "case1_555_typec_lamp",
    "case2": "case2_afe_tia_2layer",
    "case3": "case3_mcu_iso_4layer",
}


def package_path(case_dir, key):
    name = key + "_gerber.zip"
    primary = case_dir / "good" / "gerber" / name
    alternate = case_dir / "gerber" / name
    return alternate if alternate.is_file() and not primary.exists() else primary


def generate(case_dir, key, *, check=False):
    good = case_dir / "good"
    boards = sorted(good.rglob("*.epcb2"))
    if len(boards) != 1:
        raise ValueError(f"{good} 需要一份 .epcb2，找到 {len(boards)} 份")
    target = package_path(case_dir, key)
    if target.is_symlink() or not target.resolve().is_relative_to(case_dir.resolve()):
        raise ValueError("生产包路径越界")
    entries = gerber_synth.synthesize(boards[0])
    data = ziputil.build_deterministic_bytes(entries)
    expected = hashlib.sha256(data).hexdigest()
    if check:
        if not target.is_file():
            raise ValueError(f"缺少 {target}")
        actual = ziputil.sha256_file(target)
        if actual != expected:
            raise ValueError(f"{target.name} SHA-256 漂移，重算 {expected}，入库 {actual}")
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        stream = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
        staged = Path(stream.name)
        try:
            with stream:
                stream.write(data)
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
    return target, expected


def main(argv=None, *, repo_root=ROOT):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", nargs="?", choices=BOARDS)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--case", choices=BOARDS)
    group.add_argument("--all", action="store_true")
    parser.add_argument("--check", action="store_true", help="只读重算并核对 SHA-256")
    args = parser.parse_args(argv)
    if args.board and (args.all or args.case):
        parser.error("请使用单个案例名、--case 或 --all")
    selected = args.board or args.case
    failed = False
    for key in ([selected] if selected else BOARDS):
        try:
            path, digest = generate(Path(repo_root)/"cases"/BOARDS[key], key, check=args.check)
            print(f"PASS {key} {path.name} {digest}")
        except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError) as exc:
            print(f"FAIL {key}: {exc}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
