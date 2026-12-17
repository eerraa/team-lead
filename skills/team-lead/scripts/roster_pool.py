"""Validate the native Team Lead roster and order its registered profiles by role."""

import json
import os
from pathlib import Path

UNKNOWN = "unknown"
ROLE_KEYS = ("worker", "reviewer", "research")
PERSONAL = "~/.config/team-lead/roster.json"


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
        raise ValueError(f"{name} has unrecognized fields {sorted(extra)}")


def active_flag(record, name):
    active = record.get("active", True)
    if type(active) is not bool:
        raise ValueError(f"{name} active must be true or false")
    return active


def account_statuses(roster):
    accounts = {}
    for account, entry in mapping(roster["accounts"], "accounts").items():
        label(account, "account ID")
        name = f"account {account!r}"
        fields(entry, name, (), ("active",))
        accounts[account] = active_flag(entry, name)
    return accounts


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


def profile_accounts(entry, name, accounts):
    has_single = "account" in entry
    has_many = "accounts" in entry
    if has_single == has_many:
        raise ValueError(f"{name} must specify exactly one of 'account' or 'accounts'")
    if has_single:
        account = label(entry["account"], f"{name} account")
        if account not in accounts:
            raise ValueError(f"{name} references an unregistered account {account!r}")
        return [account], False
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
    return raw, True


def profile_row(profile_id, entry, accounts, families):
    label(profile_id, "profile ID")
    name = f"profile {profile_id!r}"
    fields(
        entry,
        name,
        ("model", "options", "roles"),
        ("account", "accounts", "active", "aliases", "description"),
    )
    account_list, multi_account = profile_accounts(entry, name, accounts)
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

    profile_active = active_flag(entry, name)
    active_accounts = [account for account in account_list if accounts[account]]
    account_active = bool(active_accounts)
    primary_account = active_accounts[0] if active_accounts else account_list[0]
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
        "target": {"providerInstanceId": primary_account, "model": model, "options": options},
    }
    if "description" in entry:
        row["description"] = label(entry["description"], f"{name} description")
    return row


def load_pool(roster):
    version = mapping(roster, "roster").get("version")
    if type(version) is not int or version != 1:
        raise ValueError("expected a native Team Lead roster with version 1")
    fields(roster, "roster", ("version", "accounts", "families", "profiles"))
    accounts = account_statuses(roster)
    families = family_map(roster)
    profiles = {
        profile_id: profile_row(profile_id, entry, accounts, families)
        for profile_id, entry in mapping(roster["profiles"], "profiles").items()
    }
    roles = {
        role: sorted(
            (profile_id for profile_id, row in profiles.items() if role in row["roles"]),
            key=lambda profile_id: profiles[profile_id]["priorities"][role],
        )
        for role in ROLE_KEYS
    }
    return profiles, roles, families
