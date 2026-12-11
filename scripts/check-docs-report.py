#!/usr/bin/env python3
"""Run the pinned documentation validators; local results grant no authority."""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("documentation_adapter", ROOT / "standards/docs_report.py")
adapter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(adapter)



# Exact adoption locks require independent review; candidate metadata cannot exempt files.
ADOPTION_LOCK_SHA256S = frozenset({
    # 0.20.38 at e2fd653ff801fb228fca818e1d874ee685a4da62.
    "ba6a96d9239defd435b78ee57dadfcd836c48d61e5beb0aa5513bba30d7e6098",
    # 0.20.147 at 511eb0ab1c0f9f8697c44f5748ba93b25da5e0d9.
    "f0fb12ae0de7a9685af8615766482bbff4345822424809ac3366256246aecbc1",
    # 0.20.175 at 4b1433e841ba7adfed2487517f8231c342dce123.
    "7ee78efe90798f4e68f2438ebd48f1f654df64715182e96a399579eff021ee54",
})


def managed_document_copies(root):
    def verified_path(relative):
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts:
            raise RuntimeError("Invalid managed path")
        current = root
        for part in path.parts:
            current /= part
            if current.is_symlink():
                raise RuntimeError("Symlinked managed artifact")
        return current

    lock_bytes = verified_path(".governance/manifest.lock.json").read_bytes()
    if hashlib.sha256(lock_bytes).hexdigest() not in ADOPTION_LOCK_SHA256S:
        raise RuntimeError("Unreviewed new-project adoption lock")
    managed = json.loads(lock_bytes)["managedFiles"]
    for relative, expected in managed.items():
        if hashlib.sha256(verified_path(relative).read_bytes()).hexdigest() != expected:
            raise RuntimeError("Modified managed artifact: " + relative)
    return {path: digest for path, digest in managed.items()
            if path.startswith(".governance/docs/") and path.endswith(".md")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base")
    parser.add_argument("--complete", action="store_true")
    parser.add_argument("--deliverable")
    parser.add_argument("--prepared-plan", type=Path)
    args = parser.parse_args()
    if (
        args.complete != bool(args.deliverable and args.prepared_plan)
        or (not args.complete and (args.deliverable or args.prepared_plan))
        or (args.complete and not args.base)
    ):
        parser.error("--complete requires --base, --deliverable and --prepared-plan")
    try:
        lock = json.loads((ROOT / "standards/standards-lock.json").read_text())
        entries = {entry["id"]: entry for entry in lock["standards"]}
        if (
            lock.get("schema") != "subllm.documentation-pins/v1"
            or len(lock["standards"]) != 2
            or set(entries) != {"wellmanifest/docs", "wellmanifest/report"}
        ):
            raise RuntimeError("Unexpected documentation pin inventory")
        base = (
            args.base
            or subprocess.check_output(
                ["git", "merge-base", "HEAD", "refs/remotes/origin/main"], cwd=ROOT, text=True
            ).strip()
        )
        result = adapter.check(ROOT, entries, base, args.deliverable, args.prepared_plan, managed_document_copies(ROOT))
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
