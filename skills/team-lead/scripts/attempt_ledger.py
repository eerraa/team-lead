"""Small per-task attempt ledger kept separate from roster policy."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from cooldown import _atomic_write_json, _exclusive_lock, lock_path_for
from fallback import MAX_ATTEMPTS_PER_PROFILE, MAX_ATTEMPTS_PER_TARGET, MAX_ATTEMPTS_TOTAL, validate_failure_class
from roster_pool import load_json_file

DEFAULT_LIMITS = {
    "total": MAX_ATTEMPTS_TOTAL,
    "per_profile": MAX_ATTEMPTS_PER_PROFILE,
    "per_target": MAX_ATTEMPTS_PER_TARGET,
}


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def empty_ledger():
    return {"version": 1, "tasks": {}}


def load(path):
    path = Path(path)
    if not path.exists():
        return empty_ledger()
    return validate(load_json_file(path))


def save(path, ledger):
    validate(ledger)
    _atomic_write_json(path, ledger)


def validate(ledger):
    if not isinstance(ledger, dict) or ledger.get("version") != 1 or not isinstance(ledger.get("tasks"), dict):
        raise ValueError("attempt ledger must have version 1 and a tasks object")
    for task_id, task in ledger["tasks"].items():
        if not isinstance(task_id, str) or not isinstance(task, dict):
            raise ValueError("attempt ledger task entries must be objects")
        limits = task.get("limits", DEFAULT_LIMITS)
        if not isinstance(limits, dict) or any(type(limits.get(k)) is not int or limits[k] < 1 for k in DEFAULT_LIMITS):
            raise ValueError(f"task {task_id!r} has invalid limits")
        attempts = task.get("attempts", [])
        if not isinstance(attempts, list):
            raise ValueError(f"task {task_id!r} attempts must be a list")
        for attempt in attempts:
            if not isinstance(attempt, dict) or not all(key in attempt for key in ("profile", "account", "model", "class")):
                raise ValueError(f"task {task_id!r} has an invalid attempt")
            validate_failure_class(attempt["class"])
    return ledger


def counts(ledger, task_id):
    task = ledger.get("tasks", {}).get(task_id, {"limits": DEFAULT_LIMITS, "attempts": []})
    attempts = task.get("attempts", [])
    by_profile = {}
    by_target = {}
    for item in attempts:
        by_profile[item["profile"]] = by_profile.get(item["profile"], 0) + 1
        target = (item["account"], item["model"])
        by_target[target] = by_target.get(target, 0) + 1
    return len(attempts), by_profile, by_target


def can_attempt(ledger, task_id, profile, account, model):
    total, by_profile, by_target = counts(ledger, task_id)
    limits = ledger.get("tasks", {}).get(task_id, {}).get("limits", DEFAULT_LIMITS)
    return (
        total < limits["total"]
        and by_profile.get(profile, 0) < limits["per_profile"]
        and by_target.get((account, model), 0) < limits["per_target"]
    )


def record(ledger, task_id, profile, account, model, failure_class, retry_at=None):
    validate_failure_class(failure_class)
    tasks = ledger.setdefault("tasks", {})
    if task_id not in tasks:
        ledger["tasks"][task_id] = {"limits": dict(DEFAULT_LIMITS), "attempts": []}
    entry = ledger["tasks"][task_id]
    if not can_attempt(ledger, task_id, profile, account, model):
        raise RuntimeError("attempt limit exceeded")
    attempt = {
        "n": len(entry["attempts"]) + 1,
        "profile": profile,
        "account": account,
        "model": model,
        "class": failure_class,
        "at": _now(),
    }
    if retry_at is not None:
        attempt["retry_at"] = retry_at
    entry["attempts"].append(attempt)
    return attempt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true")
    mode.add_argument("--record", action="store_true")
    parser.add_argument("--task")
    parser.add_argument("--profile")
    parser.add_argument("--account")
    parser.add_argument("--model")
    parser.add_argument("--class", dest="failure_class")
    parser.add_argument("--retry-at")
    args = parser.parse_args()
    required = (args.task, args.profile, args.account, args.model, args.failure_class)
    if args.record and any(value is None for value in required):
        parser.error("--record requires --task --profile --account --model and --class")
    try:
        if args.list:
            print(json.dumps(load(args.path), indent=2))
            return 0
        with _exclusive_lock(lock_path_for(args.path)):
            ledger = load(args.path)
            item = record(ledger, args.task, args.profile, args.account, args.model, args.failure_class, args.retry_at)
            save(args.path, ledger)
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"status": "invalid", "reason": str(error)}))
        return 2
    print(json.dumps(item))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
