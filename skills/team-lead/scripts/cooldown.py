"""Record, clear and read runtime quota cooldowns stored beside the Team Lead roster."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from roster_pool import (
    UnknownFieldError,
    account_statuses,
    fields,
    label,
    load_json_file,
    load_pool,
    mapping,
    resolve_roster_path,
    unknown_field_details,
)

STATE_VERSION = 1
DEFAULT_ESTIMATED_SECONDS = 300
SOURCES = ("reset", "retry_after", "estimated")
CONFIRMED_SOURCES = frozenset({"reset", "retry_after"})
SOURCE_RANK = {"estimated": 1, "retry_after": 2, "reset": 3}


class CooldownStateError(ValueError):
    """Raised when the persisted cooldown state file cannot be parsed or validated."""


def utc_now():
    return datetime.now(timezone.utc)


def ceil_second(dt):
    dt = dt.astimezone(timezone.utc)
    if dt.microsecond:
        dt = dt.replace(microsecond=0) + timedelta(seconds=1)
    return dt


def parse_timestamp(value, name="timestamp"):
    text = label(value, name)
    normalized = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError(f"{name} must include a timezone offset or Z")
        return dt.astimezone(timezone.utc)
    except OverflowError as error:
        raise ValueError(f"{name} is out of representable UTC range") from error
    except ValueError as error:
        if "timezone offset" in str(error):
            raise
        raise ValueError(f"{name} must be a valid ISO 8601 timestamp with timezone") from error


def format_timestamp(dt):
    dt = dt.astimezone(timezone.utc)
    if dt.microsecond:
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def state_path_for(roster_path):
    roster_path = Path(roster_path)
    return roster_path.parent / f"{roster_path.name}.cooldowns.json"


def lock_path_for(state_path):
    state_path = Path(state_path)
    return state_path.parent / f"{state_path.name}.lock"


def public_entry(entry):
    return {
        "providerInstanceId": entry["providerInstanceId"],
        "model": entry["model"],
        "until": entry["until"],
        "source": entry["source"],
    }


def _validate_entry(raw, index):
    name = f"cooldown entry {index}"
    fields(raw, name, ("providerInstanceId", "model", "until", "source"))
    provider = label(raw["providerInstanceId"], f"{name} providerInstanceId")
    model_raw = raw["model"]
    model = None if model_raw is None else label(model_raw, f"{name} model")
    until_dt = parse_timestamp(raw["until"], f"{name} until")
    source = label(raw["source"], f"{name} source")
    if source not in SOURCES:
        raise ValueError(f"{name} source must be one of {', '.join(SOURCES)}")
    return {
        "providerInstanceId": provider,
        "model": model,
        "until": format_timestamp(until_dt),
        "until_dt": until_dt,
        "source": source,
    }


def load_cooldowns(state_path, now=None):
    state_path = Path(state_path)
    try:
        data = load_json_file(state_path)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        raise CooldownStateError(f"invalid cooldown state at {state_path}: {error}") from error

    try:
        version = mapping(data, "cooldown state").get("version")
        if type(version) is not int or version != STATE_VERSION:
            raise ValueError(f"expected cooldown state version {STATE_VERSION}")
        fields(data, "cooldown state", ("version", "entries"))
        raw_entries = data["entries"]
        if not isinstance(raw_entries, list):
            raise ValueError("cooldown state entries must be a list")
        entries = []
        seen = set()
        for index, raw in enumerate(raw_entries):
            entry = _validate_entry(raw, index)
            key = (entry["providerInstanceId"], entry["model"])
            if key in seen:
                raise ValueError(f"duplicate cooldown entry for {key!r}")
            seen.add(key)
            entries.append(entry)
    except ValueError as error:
        raise CooldownStateError(f"invalid cooldown state at {state_path}: {error}") from error

    if now is not None:
        now = now.astimezone(timezone.utc)
        entries = [entry for entry in entries if entry["until_dt"] > now]
    return entries


def effective_cooldown(entries, provider, model, now):
    now = now.astimezone(timezone.utc)
    matches = [
        entry
        for entry in entries
        if entry["providerInstanceId"] == provider
        and entry["model"] in (model, None)
        and entry["until_dt"] > now
    ]
    if not matches:
        return None
    best = max(
        matches,
        key=lambda entry: (
            entry["until_dt"],
            SOURCE_RANK[entry["source"]],
            1 if entry["model"] is not None else 0,
        ),
    )
    return {
        **best,
        "scope": "account" if best["model"] is None else "model",
    }


def _merge_entry(existing, incoming):
    existing_confirmed = existing["source"] in CONFIRMED_SOURCES
    incoming_confirmed = incoming["source"] in CONFIRMED_SOURCES
    if existing_confirmed and not incoming_confirmed:
        return existing
    if incoming_confirmed and not existing_confirmed:
        return incoming
    if incoming["until_dt"] > existing["until_dt"]:
        return incoming
    if existing["until_dt"] > incoming["until_dt"]:
        return existing
    if SOURCE_RANK[incoming["source"]] >= SOURCE_RANK[existing["source"]]:
        return incoming
    return existing


@contextmanager
def _exclusive_lock(lock_path, timeout=10.0):
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+b") as handle:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + timeout
            delay = 0.005
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"timed out waiting for cooldown lock at {lock_path}") from error
                    time.sleep(delay)
                    delay = min(delay * 1.5, 0.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _atomic_write_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        delay = 0.01
        for attempt in range(25):
            try:
                os.replace(tmp_path, path)
                return
            except PermissionError:
                if os.name != "nt" or attempt == 24:
                    raise
                time.sleep(delay)
                delay = min(delay * 1.5, 0.1)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _serialize_state(entries):
    ordered = sorted(
        entries,
        key=lambda entry: (entry["providerInstanceId"], "" if entry["model"] is None else entry["model"]),
    )
    return {"version": STATE_VERSION, "entries": [public_entry(entry) for entry in ordered]}


def record_cooldown(roster_path, provider, model=None, *, until=None, retry_after=None, now=None):
    if until is not None and retry_after is not None:
        raise ValueError("specify at most one of --until or --retry-after")
    current = utc_now() if now is None else now.astimezone(timezone.utc)
    provider = label(provider, "providerInstanceId")
    if model is not None:
        model = label(model, "model")

    roster = load_json_file(roster_path)
    from live_limits import discover_driver_accounts, load_live_limits

    discovered = discover_driver_accounts(roster)
    load_pool(roster, discovered_by_driver=discovered)
    accounts = account_statuses(roster, discovered_by_driver=discovered)
    if provider not in accounts and discovered:
        live = load_live_limits(roster)
        discovered = discover_driver_accounts(roster, live_limits=live)
        accounts = account_statuses(roster, discovered_by_driver=discovered)
    if provider not in accounts:
        raise ValueError(f"unregistered account {provider!r} in roster {roster_path}")

    if until is not None:
        until_dt = parse_timestamp(until, "--until")
        if until_dt <= current:
            raise ValueError("--until must be in the future")
        source = "reset"
    elif retry_after is not None:
        if type(retry_after) is not int or retry_after < 1:
            raise ValueError("--retry-after must be a positive integer number of seconds")
        try:
            until_dt = ceil_second(current + timedelta(seconds=retry_after))
        except OverflowError as error:
            raise ValueError("--retry-after produces an out-of-range timestamp") from error
        source = "retry_after"
    else:
        until_dt = ceil_second(current + timedelta(seconds=DEFAULT_ESTIMATED_SECONDS))
        source = "estimated"

    incoming = {
        "providerInstanceId": provider,
        "model": model,
        "until": format_timestamp(until_dt),
        "until_dt": until_dt,
        "source": source,
    }
    state_path = state_path_for(roster_path)
    with _exclusive_lock(lock_path_for(state_path)):
        active = load_cooldowns(state_path, now=current)
        by_key = {(entry["providerInstanceId"], entry["model"]): entry for entry in active}
        key = (provider, model)
        effective = _merge_entry(by_key[key], incoming) if key in by_key else incoming
        by_key[key] = effective
        _atomic_write_json(state_path, _serialize_state(by_key.values()))
    return {
        "status": "recorded",
        **public_entry(effective),
        "state": str(state_path),
    }


def clear_cooldown(roster_path, provider, model=None, *, now=None):
    current = utc_now() if now is None else now.astimezone(timezone.utc)
    provider = label(provider, "providerInstanceId")
    if model is not None:
        model = label(model, "model")
    state_path = state_path_for(roster_path)
    if not state_path.exists():
        return {
            "status": "cleared",
            "providerInstanceId": provider,
            "model": model,
            "removed": False,
            "state": str(state_path),
        }
    with _exclusive_lock(lock_path_for(state_path)):
        active = load_cooldowns(state_path, now=current)
        by_key = {(entry["providerInstanceId"], entry["model"]): entry for entry in active}
        removed = by_key.pop((provider, model), None) is not None
        _atomic_write_json(state_path, _serialize_state(by_key.values()))
    return {
        "status": "cleared",
        "providerInstanceId": provider,
        "model": model,
        "removed": removed,
        "state": str(state_path),
    }


def list_cooldowns(roster_path, *, now=None):
    current = utc_now() if now is None else now.astimezone(timezone.utc)
    state_path = state_path_for(roster_path)
    active = load_cooldowns(state_path, now=current)
    ordered = sorted(
        active,
        key=lambda entry: (
            entry["until_dt"],
            entry["providerInstanceId"],
            "" if entry["model"] is None else entry["model"],
        ),
    )
    return {
        "status": "listed",
        "cooldowns": [public_entry(entry) for entry in ordered],
        "state": str(state_path),
    }


def _emit(payload):
    print(json.dumps(payload))
    return 0 if payload["status"] in ("recorded", "cleared", "listed") else 2


def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--roster",
        type=Path,
        default=argparse.SUPPRESS,
        help="use this roster instead of personal roster discovery",
    )

    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Cooldowns are stored in '<roster>.cooldowns.json' beside the active roster. "
            "Without --until or --retry-after, 'set' records a 5-minute estimated cooldown. "
            "Use --account-wide only when the provider states the entire account quota is exhausted."
        ),
    )
    parser.add_argument("--roster", type=Path, default=None, help="use this roster instead of personal roster discovery")
    subparsers = parser.add_subparsers(dest="command", required=True)

    set_parser = subparsers.add_parser("set", parents=[common], help="record a quota cooldown")
    set_parser.add_argument("provider", help="providerInstanceId from the roster (or discovered via accounts='all')")
    set_parser.add_argument("model", nargs="?", default=None, help="model ID (omit only with --account-wide)")
    set_parser.add_argument("--account-wide", action="store_true", help="block the entire account across all models")
    timing = set_parser.add_mutually_exclusive_group()
    timing.add_argument("--until", help="timezone-aware ISO 8601 reset timestamp (e.g. 2026-12-19T01:30:00+09:00)")
    timing.add_argument("--retry-after", type=int, help="positive retry delay in seconds")

    clear_parser = subparsers.add_parser("clear", parents=[common], help="clear a recorded cooldown")
    clear_parser.add_argument("provider", help="providerInstanceId to clear")
    clear_parser.add_argument("model", nargs="?", default=None, help="model ID (omit only with --account-wide)")
    clear_parser.add_argument("--account-wide", action="store_true", help="clear an account-wide cooldown")

    subparsers.add_parser("list", parents=[common], help="list active cooldowns beside the roster")

    args = parser.parse_args(argv)
    roster_path = None
    is_override = False

    try:
        roster_path, is_override = resolve_roster_path(args.roster)
        if args.command == "list":
            if is_override and not roster_path.exists():
                return _emit({"status": "invalid", "reason": "configured roster is missing", "source": str(roster_path)})
            return _emit(list_cooldowns(roster_path))

        if args.account_wide and args.model is not None:
            return _emit({"status": "invalid", "reason": "specify either MODEL or --account-wide, not both"})
        if not args.account_wide and args.model is None:
            return _emit({"status": "invalid", "reason": "specify MODEL or --account-wide"})

        model = None if args.account_wide else args.model
        if args.command == "set":
            return _emit(
                record_cooldown(
                    roster_path,
                    args.provider,
                    model,
                    until=args.until,
                    retry_after=args.retry_after,
                )
            )
        if is_override and not roster_path.exists():
            return _emit({"status": "invalid", "reason": "configured roster is missing", "source": str(roster_path)})
        return _emit(clear_cooldown(roster_path, args.provider, model))
    except FileNotFoundError:
        reason = (
            "configured roster is missing"
            if is_override or (roster_path is not None and roster_path.is_symlink())
            else "no personal Team Lead roster found"
        )
        return _emit({"status": "invalid", "reason": reason, "source": str(roster_path) if roster_path else None})
    except UnknownFieldError as error:
        details = unknown_field_details(error, roster_path)
        return _emit({"status": "invalid", **details, "source": str(roster_path)})
    except (OSError, ValueError, RuntimeError, TimeoutError, OverflowError) as error:
        return _emit({"status": "invalid", "reason": str(error), "source": str(roster_path) if roster_path else None})


if __name__ == "__main__":
    sys.exit(main())
