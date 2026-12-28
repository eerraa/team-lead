"""Rank multi-account pools by live T3 Code usage limits (c2switcher drain rule)."""

import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

from cooldown import format_timestamp, parse_timestamp

EXHAUSTED = 99.0
BOOTSTRAP_RESET_HOURS = 1.0
FIVE_HOUR_PENALTIES = (
    (90.0, 0.5),
    (85.0, 0.7),
    (80.0, 0.85),
)
FIVE_HOUR_ROTATION_CAP = 90.0
BURST_THRESHOLD = 94.0
BURST_BUFFER = 4.0
SLIDING_TOLERANCE_SECONDS = 60.0
DEFAULT_T3_TIMEOUT_SECONDS = 15.0

LABEL_STOPWORDS = frozenset(
    {"session", "weekly", "and", "or", "the", "for", "5h", "limit", "limits", "quota", "window", "primary"}
)


def _safe_parse_timestamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return parse_timestamp(value.strip(), "timestamp")
    except ValueError:
        return None


def _tokens(text):
    lowered = text.casefold()
    tokens = {token for token in re.findall(r"[a-z0-9]+", lowered) if not token.isdigit()}
    tokens.update(token for token in re.findall(r"[a-z]+", lowered) if len(token) >= 2)
    return tokens


def _profile_tokens(model, family):
    tokens = _tokens(model)
    if family and family != "unknown":
        tokens.add(family.casefold())
        tokens.update(_tokens(family))
    return tokens


def find_quota_windows(windows, model, family):
    """Match a profile's model and family to its session/weekly quota windows."""
    if not isinstance(windows, list):
        return None
    tokens = _profile_tokens(model, family)

    pools = {}
    for window in windows:
        if not isinstance(window, dict):
            continue
        wid = window.get("id")
        if not isinstance(wid, str):
            continue
        if wid.endswith("-5h"):
            pools.setdefault(wid[:-3], {})["session"] = window
        elif wid.endswith("-weekly"):
            pools.setdefault(wid[:-7], {})["weekly"] = window

    if pools:
        complete = {
            prefix: entry
            for prefix, entry in pools.items()
            if "session" in entry and "weekly" in entry
        }
        for prefix, entry in complete.items():
            if prefix and prefix.casefold() in tokens:
                return entry["session"], entry["weekly"]
        for entry in complete.values():
            label_tokens = set()
            for key in ("session", "weekly"):
                label = entry[key].get("label")
                if isinstance(label, str):
                    label_tokens.update(_tokens(label))
            label_tokens -= LABEL_STOPWORDS
            if tokens & label_tokens:
                return entry["session"], entry["weekly"]
        return None

    session_windows = [w for w in windows if isinstance(w, dict) and w.get("kind") == "session"]
    weekly_windows = [w for w in windows if isinstance(w, dict) and w.get("kind") == "weekly"]
    if not session_windows or not weekly_windows:
        return None
    session = next((w for w in session_windows if w.get("id") == "five_hour"), session_windows[0])
    weekly = next(
        (w for w in weekly_windows if w.get("id") in ("seven_day", "primary")),
        weekly_windows[0],
    )
    return session, weekly


def read_window(window, checked_at, now):
    used_raw = window.get("usedPercent")
    duration_raw = window.get("windowDurationMins")
    if isinstance(used_raw, bool) or not isinstance(used_raw, (int, float)):
        return None
    if isinstance(duration_raw, bool) or not isinstance(duration_raw, (int, float)):
        return None
    reset_at = _safe_parse_timestamp(window.get("resetsAt"))
    if reset_at is not None and reset_at <= now:
        return {"used": 0.0, "reset_at": None, "started": False}
    length_secs = float(duration_raw) * 60.0
    sliding = (
        used_raw == 0
        and reset_at is not None
        and checked_at is not None
        and abs((reset_at - checked_at).total_seconds() - length_secs) < SLIDING_TOLERANCE_SECONDS
    )
    return {
        "used": float(used_raw),
        "reset_at": reset_at,
        "started": reset_at is not None and not sliding,
    }


def evaluate_account(account, model, family, now):
    """Evaluate one live-limit account record for the given model and family."""
    if not isinstance(account, dict):
        return None
    raw_id = account.get("id")
    if not isinstance(raw_id, str) or not raw_id:
        return None
    instance_id = raw_id.split(":")[-1]
    limits = account.get("limits")
    if not isinstance(limits, dict):
        return None
    pair = find_quota_windows(limits.get("windows"), model, family)
    if pair is None:
        return None

    five_raw, week_raw = pair
    checked_at = _safe_parse_timestamp(limits.get("checkedAt"))
    five_hour = read_window(five_raw, checked_at, now)
    weekly = read_window(week_raw, checked_at, now)
    if five_hour is None or weekly is None:
        return None

    hours = (
        (weekly["reset_at"] - now).total_seconds() / 3600.0
        if weekly["started"]
        else BOOTSTRAP_RESET_HOURS
    )
    headroom = max(EXHAUSTED - weekly["used"], 0.0)
    factor = next((weight for threshold, weight in FIVE_HOUR_PENALTIES if five_hour["used"] >= threshold), 1.0)
    drain = (headroom / max(hours, 0.001)) * factor

    reason = None
    if weekly["used"] >= EXHAUSTED:
        reason = "weekly_exhausted"
    elif five_hour["used"] >= EXHAUSTED:
        reason = "session_exhausted"

    exhausted_resets = [w["reset_at"] for w in (weekly, five_hour) if w["used"] >= EXHAUSTED]
    recovery_at = (
        max(exhausted_resets)
        if exhausted_resets and all(reset is not None for reset in exhausted_resets)
        else None
    )

    return {
        "instance_id": instance_id,
        "name": account.get("displayName") or instance_id,
        "checked_at": checked_at,
        "five_hour": five_hour,
        "weekly": weekly,
        "hours": hours,
        "drain": drain,
        "burst_blocked": (weekly["used"] + BURST_BUFFER) >= BURST_THRESHOLD,
        "usable": reason is None,
        "reason": reason,
        "recovery_at": recovery_at,
    }


def index_live_accounts(live_limits):
    """Map provider instance IDs to their live-limit account records."""
    if not live_limits:
        return {}
    accounts = live_limits.get("accounts") if isinstance(live_limits, dict) else live_limits
    if not isinstance(accounts, list):
        return {}
    indexed = {}
    for entry in accounts:
        if not isinstance(entry, dict):
            continue
        raw_id = entry.get("id")
        if not isinstance(raw_id, str) or not raw_id:
            continue
        instance_id = raw_id.split(":")[-1]
        if instance_id not in indexed or (indexed[instance_id].get("limits") is None and entry.get("limits") is not None):
            indexed[instance_id] = entry
    return indexed


def rank_profile_accounts(account_ids, model, family, live_limits, now):
    """Order accounts: usable (ranked by drain score), unknown limit info, then exhausted."""
    indexed = index_live_accounts(live_limits)
    if not indexed:
        return list(account_ids), {}

    usable = []
    unknown = []
    exhausted = []
    evals = {}

    for index, acct in enumerate(account_ids):
        record = indexed.get(acct)
        ev = evaluate_account(record, model, family, now) if record is not None else None
        if ev is None:
            unknown.append((acct, index))
            continue
        evals[acct] = ev
        if ev["usable"]:
            usable.append((acct, ev, index))
        else:
            exhausted.append((acct, ev, index))

    usable.sort(
        key=lambda item: (
            item[1]["burst_blocked"],
            item[1]["five_hour"]["used"] >= FIVE_HOUR_ROTATION_CAP,
            -item[1]["drain"],
            -item[1]["weekly"]["used"],
            item[1]["hours"],
            item[1]["five_hour"]["used"],
            item[2],
        )
    )
    ordered = (
        [acct for acct, _, _ in usable]
        + [acct for acct, _ in unknown]
        + [acct for acct, _, _ in exhausted]
    )
    return ordered, evals


def live_cooldown_entry(ev, provider, model, now):
    """Convert an exhausted live-limit evaluation into an in-memory cooldown entry."""
    if ev is None or ev["usable"]:
        return None
    recovery_at = ev["recovery_at"]
    if recovery_at is None or recovery_at <= now:
        return None
    return {
        "providerInstanceId": provider,
        "model": model,
        "until": format_timestamp(recovery_at),
        "until_dt": recovery_at,
        "source": "live_limit",
        "scope": "model",
    }


def public_usage(ev):
    """Compact JSON summary of live usage for --list output."""
    info = {
        "score": round(ev["drain"], 4),
        "weekly_remaining": max(0, math.floor(100.0 - ev["weekly"]["used"])),
        "five_hour_remaining": max(0, math.floor(100.0 - ev["five_hour"]["used"])),
        "weekly_started": ev["weekly"]["started"],
    }
    if ev["reason"] is not None:
        info["reason"] = ev["reason"]
    return info


def _requested_all_drivers(roster):
    if not isinstance(roster, dict):
        return []
    profiles = roster.get("profiles")
    if not isinstance(profiles, dict):
        return []
    drivers = []
    for entry in profiles.values():
        if isinstance(entry, dict) and entry.get("accounts") == "all":
            driver = entry.get("driver")
            if isinstance(driver, str) and driver and driver == driver.strip() and driver not in drivers:
                drivers.append(driver)
    return drivers


def load_t3_settings():
    """Read T3 Code userdata settings.json if present; fail open to None."""
    override = os.environ.get("TEAM_LEAD_T3_SETTINGS")
    if override is not None:
        if not override.strip():
            return None
        path = Path(override)
    else:
        path = Path.home() / ".t3" / "userdata" / "settings.json"
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def discover_from_sources(roster, *, settings=None, live_limits=None):
    """Resolve enabled provider instance IDs per driver for accounts='all' profiles."""
    drivers = _requested_all_drivers(roster)
    if not drivers:
        return {}
    driver_set = set(drivers)
    discovered = {driver: [] for driver in drivers}
    disabled = set()
    has_provider_instances = False

    if isinstance(settings, dict) and isinstance(settings.get("providerInstances"), dict):
        has_provider_instances = True
        for instance_id, entry in settings["providerInstances"].items():
            if not isinstance(instance_id, str) or not instance_id or not isinstance(entry, dict):
                continue
            driver = entry.get("driver")
            if driver not in driver_set:
                continue
            if entry.get("enabled") is False:
                disabled.add(instance_id)
                continue
            if instance_id not in discovered[driver]:
                discovered[driver].append(instance_id)

    accounts_list = (
        live_limits.get("accounts")
        if isinstance(live_limits, dict)
        else live_limits
    )
    if isinstance(accounts_list, list):
        for entry in accounts_list:
            if not isinstance(entry, dict):
                continue
            driver = entry.get("driver")
            if driver not in driver_set:
                continue
            if entry.get("sourceLabel") is not None:
                continue
            raw_id = entry.get("id")
            if not isinstance(raw_id, str) or not raw_id:
                continue
            parts = raw_id.split(":")
            if len(parts) != 2 or not parts[1]:
                continue
            instance_id = parts[1]
            if instance_id in disabled:
                continue
            if instance_id not in discovered[driver]:
                discovered[driver].append(instance_id)

    if not has_provider_instances:
        roster_accounts = roster.get("accounts") if isinstance(roster, dict) else None
        if isinstance(roster_accounts, dict):
            for driver in drivers:
                if discovered[driver]:
                    continue
                for acct in roster_accounts:
                    if isinstance(acct, str) and (acct == driver or acct.startswith(f"{driver}_")):
                        if acct not in discovered[driver]:
                            discovered[driver].append(acct)

    return discovered


def discover_driver_accounts(roster, *, live_limits=None):
    """Discover T3-registered enabled instances for any profile using accounts='all'."""
    if not _requested_all_drivers(roster):
        return {}
    settings = load_t3_settings()
    return discover_from_sources(roster, settings=settings, live_limits=live_limits)


def should_fetch_live_limits(roster):
    """Only query host live limits when the roster can benefit from them."""
    if os.environ.get("TEAM_LEAD_LIVE_LIMITS") == "0":
        return False
    if not isinstance(roster, dict) or roster.get("version") != 1:
        return False
    if os.environ.get("TEAM_LEAD_T3_CLI", "").strip():
        return True
    accounts = roster.get("accounts")
    if isinstance(accounts, dict) and any(
        isinstance(key, str) and key.startswith("antigravity") for key in accounts
    ):
        return True
    profiles = roster.get("profiles")
    if isinstance(profiles, dict) and any(
        isinstance(entry, dict) and "accounts" in entry for entry in profiles.values()
    ):
        return True
    return False


def _resolve_t3_command():
    override = os.environ.get("TEAM_LEAD_T3_CLI")
    if override is not None:
        if not override.strip():
            return None
        cli = Path(override)
        if not cli.is_file():
            return None
        if cli.suffix.lower() == ".py":
            return [sys.executable, "-B", str(cli), "usage", "limits"]
        return [str(cli), "usage", "limits"]

    cli_name = "t3.cmd" if os.name == "nt" else "t3"
    cli = Path.home() / ".t3" / "bin" / cli_name
    if not cli.is_file():
        return None
    return [str(cli), "usage", "limits"]


def load_live_limits(roster, *, timeout=DEFAULT_T3_TIMEOUT_SECONDS):
    """Read cached usage limits from T3 Code CLI; fail open to None on any error."""
    if not should_fetch_live_limits(roster):
        return None
    cmd = _resolve_t3_command()
    if not cmd:
        return None
    kwargs = {}
    if os.name == "nt" and hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            **kwargs,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        payload = json.loads(proc.stdout)
    except ValueError:
        return None
    accounts = payload.get("accounts") if isinstance(payload, dict) else None
    return accounts if isinstance(accounts, list) else None
