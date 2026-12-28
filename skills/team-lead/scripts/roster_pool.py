"""Validate the native Team Lead roster and order its registered profiles by role."""

import json
import os
from pathlib import Path
import re

UNKNOWN = "unknown"
ROLE_KEYS = ("worker", "reviewer", "research")
PERSONAL = "~/.config/team-lead/roster.json"
SKILL_ROOT = Path(__file__).absolute().parents[1]


class UnknownFieldError(ValueError):
    """Raised for fields this version does not know. They may carry rules, so they are never ignored."""


def running_skill():
    try:
        text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        match = re.search(r'^\s*version:\s*"?([^"\s]+)', text, re.MULTILINE)
    except (OSError, ValueError):
        match = None
    skill = {"path": str(SKILL_ROOT), "version": match.group(1) if match else "unknown"}
    source = str(SKILL_ROOT.resolve())
    if source != skill["path"]:
        skill["resolved_path"] = source
    return skill


def unknown_field_details(error, roster_path):
    """Explain an unknown roster field together with the skill copy that rejected it."""
    skill = running_skill()
    return {
        "reason": f"{error}. This copy of the skill may be older than the roster, or the field may be misspelled. "
        f"Running skill: {skill['path']} (version {skill['version']}). Roster: {roster_path}. "
        "Compare the version with the skill's source and other installed copies, then update the old copy. "
        "Do not remove the field to get past this error, because it may restrict which account or model is allowed.",
        "skill": skill,
    }


def resolve_roster_path(explicit=None):
    override = explicit or os.environ.get("TEAM_LEAD_ROSTER")
    path = Path(override or PERSONAL).expanduser().absolute()
    return path, bool(override)


def object_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate field: {key}")
        result[key] = value
    return result


def reject_constant(value):
    raise ValueError(f"invalid JSON constant: {value}")


def load_json_file(path):
    with Path(path).open(encoding="utf-8-sig") as stream:
        return json.load(stream, object_pairs_hook=object_fields, parse_constant=reject_constant)


def mapping(value, name):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object")
    return value


def label(value, name):
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{name} must be a nonempty string without surrounding spaces")
    return value


def labels(value, name):
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    return [label(item, name) for item in value]


def fields(value, name, required, optional=()):
    mapping(value, name)
    if missing := set(required) - value.keys():
        raise ValueError(f"{name} is missing required fields {sorted(missing)}")
    if extra := value.keys() - set(required) - set(optional):
        raise UnknownFieldError(f"{name} has unrecognized fields {sorted(extra)}")


def active_flag(record, name):
    active = record.get("active", True)
    if type(active) is not bool:
        raise ValueError(f"{name} active must be true or false")
    return active


def account_statuses(roster, discovered_by_driver=None):
    accounts = {}
    for account, entry in mapping(roster["accounts"], "accounts").items():
        label(account, "account ID")
        name = f"account {account!r}"
        fields(entry, name, (), ("active", "models"))
        accounts[account] = active_flag(entry, name)
        if "models" in entry:
            models = labels(entry["models"], f"{name} models")
            if len(models) != len(set(models)):
                raise ValueError(f"{name} models contains duplicate model IDs")
    if discovered_by_driver:
        for driver_accounts in discovered_by_driver.values():
            for account in driver_accounts:
                accounts.setdefault(account, True)
    return accounts


def account_model_map(roster, accounts):
    """Return declared account capabilities. None means the host has not declared them."""
    result = {}
    for account in accounts:
        entry = roster["accounts"].get(account)
        if not isinstance(entry, dict) or "models" not in entry:
            result[account] = None
            continue
        models = labels(entry["models"], f"account {account!r} models")
        result[account] = set(models)
    return result


def family_map(roster):
    families = {}
    for family, models in mapping(roster["families"], "families").items():
        label(family, "family")
        if family == UNKNOWN:
            raise ValueError("unknown is reserved for unmapped model families")
        for model in labels(models, "family models"):
            if model in families and families[model] != family:
                raise ValueError(f"model belongs to multiple families: {model}")
            families[model] = family
    return families


def profile_accounts(entry, name, accounts, discovered_by_driver=None):
    has_single = "account" in entry
    has_many = "accounts" in entry
    has_driver = "driver" in entry
    if has_single == has_many:
        raise ValueError(f"{name} must specify exactly one of 'account' or 'accounts'")
    if has_single:
        if has_driver:
            raise ValueError(f"{name} driver is only valid when accounts is 'all'")
        account = label(entry["account"], f"{name} account")
        if account not in accounts:
            raise ValueError(f"{name} references an unregistered account {account!r}")
        return [account], False, None
    if entry["accounts"] == "all":
        if not has_driver:
            raise ValueError(f"{name} with accounts 'all' requires 'driver'")
        driver = label(entry["driver"], f"{name} driver")
        if discovered_by_driver is not None and driver in discovered_by_driver:
            resolved = list(discovered_by_driver[driver])
        else:
            resolved = [
                account
                for account in accounts
                if account == driver or account.startswith(f"{driver}_")
            ]
        return resolved, True, driver
    if has_driver:
        raise ValueError(f"{name} driver is only valid when accounts is 'all'")
    raw = labels(entry["accounts"], f"{name} accounts")
    if not raw:
        raise ValueError(f"{name} accounts must be a nonempty list")
    seen = set()
    for account in raw:
        if account in seen:
            raise ValueError(f"{name} accounts contains duplicate account {account!r}")
        if account not in accounts:
            raise ValueError(f"{name} references an unregistered account {account!r}")
        seen.add(account)
    return raw, True, None


def profile_row(profile_id, entry, accounts, families, discovered_by_driver=None):
    label(profile_id, "profile ID")
    name = f"profile {profile_id!r}"
    fields(
        entry,
        name,
        ("model", "options", "roles"),
        (
            "account",
            "accounts",
            "driver",
            "active",
            "aliases",
            "description",
            "fallback",
            "capabilityPolicy",
        ),
    )
    account_list, multi_account, driver = profile_accounts(entry, name, accounts, discovered_by_driver)
    model = label(entry["model"], f"{name} model")
    options = mapping(entry["options"], f"{name} options")
    for key, value in options.items():
        label(key, "option name")
        if not isinstance(value, (str, bool)):
            raise ValueError(f"{name} option values must be strings or booleans")

    priorities = mapping(entry["roles"], f"{name} roles")
    fields(priorities, f"{name} roles", (), ROLE_KEYS)
    for role, priority in priorities.items():
        if type(priority) is not int or priority < 1:
            raise ValueError(f"{name} {role} priority must be a positive integer")

    capability_policy = entry.get("capabilityPolicy", "legacy")
    if capability_policy not in ("legacy", "strict"):
        raise ValueError(f"{name} capabilityPolicy must be 'legacy' or 'strict'")
    fallback = entry.get("fallback", [])
    if not isinstance(fallback, list) or any(not isinstance(item, str) or not item.strip() for item in fallback):
        raise ValueError(f"{name} fallback must be a list of profile IDs")
    if profile_id in fallback or len(fallback) != len(set(fallback)):
        raise ValueError(f"{name} fallback contains a self-reference or duplicate profile ID")

    profile_active = active_flag(entry, name)
    active_accounts = [account for account in account_list if accounts.get(account, True)]
    account_active = bool(active_accounts)
    primary_account = active_accounts[0] if active_accounts else (account_list[0] if account_list else None)
    row = {
        "id": profile_id,
        "account": primary_account,
        "accounts": account_list,
        "multi_account": multi_account,
        "active": profile_active and account_active,
        "profile_active": profile_active,
        "account_active": account_active,
        "family": families.get(model, UNKNOWN),
        "aliases": labels(entry.get("aliases", []), f"{name} aliases"),
        "roles": [role for role in ROLE_KEYS if role in priorities],
        "priorities": priorities,
        "fallback": list(fallback),
        "capability_policy": capability_policy,
        "target": {"providerInstanceId": primary_account, "model": model, "options": options},
    }
    if driver is not None:
        row["accounts_mode"] = "all"
        row["driver"] = driver
    if "description" in entry:
        row["description"] = label(entry["description"], f"{name} description")
    return row


def load_pool(roster, discovered_by_driver=None):
    version = mapping(roster, "roster").get("version")
    if type(version) is not int or version != 1:
        raise ValueError("expected a native Team Lead roster with version 1")
    fields(roster, "roster", ("version", "accounts", "families", "profiles"))
    accounts = account_statuses(roster, discovered_by_driver)
    families = family_map(roster)
    profiles = {
        profile_id: profile_row(profile_id, entry, accounts, families, discovered_by_driver)
        for profile_id, entry in mapping(roster["profiles"], "profiles").items()
    }
    for profile_id, row in profiles.items():
        for fallback_id in row["fallback"]:
            if fallback_id not in profiles:
                raise ValueError(f"profile {profile_id!r} fallback references unknown profile {fallback_id!r}")
            if not set(row["roles"]) & set(profiles[fallback_id]["roles"]):
                raise ValueError(f"profile {profile_id!r} fallback {fallback_id!r} has no shared role")

    def visit(profile_id, path):
        if profile_id in path:
            cycle = " -> ".join([*path, profile_id])
            raise ValueError(f"fallback cycle detected: {cycle}")
        for fallback_id in profiles[profile_id]["fallback"]:
            visit(fallback_id, [*path, profile_id])

    for profile_id in profiles:
        visit(profile_id, [])
    roles = {
        role: sorted(
            (profile_id for profile_id, row in profiles.items() if role in row["roles"]),
            key=lambda profile_id: profiles[profile_id]["priorities"][role],
        )
        for role in ROLE_KEYS
    }
    return profiles, roles, families
