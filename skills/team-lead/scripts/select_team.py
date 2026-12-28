"""Select authorized profiles from the shared Team Lead roster."""

import argparse
import difflib
import json
from pathlib import Path
import re
import sys
import unicodedata

from cooldown import (
    effective_cooldown,
    format_timestamp,
    load_cooldowns,
    public_entry,
    state_path_for,
    utc_now,
)
from fallback import failure_scope
from live_limits import (
    discover_driver_accounts,
    discover_from_sources,
    live_cooldown_entry,
    load_live_limits,
    public_usage,
    rank_profile_accounts,
)
from roster_pool import (
    PERSONAL,
    UNKNOWN,
    UnknownFieldError,
    account_model_map,
    account_statuses,
    label,
    load_json_file,
    load_pool,
    resolve_roster_path,
    unknown_field_details,
)

HARNESSES = ("antigravity", "codex", "claude-code", "pi")
CAUSE_ORDER = (
    "inactive",
    "account_inactive",
    "outside_role",
    "excluded_for_attempt",
    "cooldown",
    "family_constraint",
    "model_capability_unknown",
    "model_unsupported",
)
# These mean the request does not fit the profile, so a declared fallback must not answer for it.
REQUEST_MISMATCHES = {"outside_role", "family_constraint"}


def identity(row):
    target = row["target"]
    return target["providerInstanceId"], target["model"]


def with_account(row, account):
    target = {**row["target"], "providerInstanceId": account}
    return {**row, "account": account, "target": target}


def normalized(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def names_for(row):
    model = row["target"]["model"]
    names = {normalized(n) for n in (row["id"], model, *row["aliases"])}
    tokens = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", model).casefold())
    names.update(token for token in tokens if len(token) >= 2 and any(c.isalpha() for c in token))
    return names - {""}


def choice_row(row):
    out = {
        "id": row["id"],
        "account": row["account"],
        "active": row["active"],
        "profile_active": row["profile_active"],
        "account_active": row["account_active"],
        "family": row["family"],
        "aliases": row["aliases"],
        "roles": row["roles"],
        "priorities": row["priorities"],
        "target": row["target"],
        "fallback": list(row.get("fallback", [])),
        "capabilityPolicy": row.get("capability_policy", "legacy"),
    }
    if row.get("multi_account"):
        out["accounts"] = list(row["accounts"])
    if row.get("accounts_mode") == "all":
        out["accounts_mode"] = "all"
        out["driver"] = row["driver"]
    if "description" in row:
        out["description"] = row["description"]
    return out


def resolve_name(name, agents, blocked):
    key = normalized(name)
    if name in agents:
        matches = [agents[name]]
    else:
        matches = [row for agent_id, row in agents.items() if key and normalized(agent_id) == key]
        if not matches:
            matches = [row for row in agents.values() if key in names_for(row)]
    words = name.split()
    if not matches and len(words) > 1:
        # "NAME xhigh": a registered name followed by a launch setting. Suggest it, never select it.
        known = [
            word
            for word in words
            if any(normalized(word) in names_for(row) for row in agents.values())
        ]
        partial = [
            row
            for row in agents.values()
            if any(normalized(word) in names_for(row) for word in known)
        ]
        if partial:
            extra = " ".join(word for word in words if word not in known)
            suggested = [row for row in partial if row["id"] not in blocked] or partial
            return None, {
                "status": "clarify",
                "choices": [choice_row(row) for row in suggested],
                "reason": f"No registered name matches {name!r} as a whole. {' '.join(known)!r} is "
                f"registered. If {extra!r} is a setting for this launch, select with the "
                "name alone and apply the setting to the target.",
            }
    if not matches:
        # Compare Hangul jamo for suggestions. Only exact names can select a target.
        query = unicodedata.normalize("NFD", key)
        choices = [
            choice_row(row)
            for row in agents.values()
            if query
            and difflib.get_close_matches(
                query,
                [unicodedata.normalize("NFD", n) for n in names_for(row)],
                n=1,
                cutoff=0.76,
            )
        ]
        return None, {
            "status": "clarify",
            "choices": choices,
            "reason": f"No registered name matches {name!r}. Which roster ID did you mean?",
        }
    choices = [row for row in matches if row["id"] not in blocked]
    if len(choices) == 1:
        return choices[0], None
    if choices:
        return None, {
            "status": "clarify",
            "choices": [choice_row(row) for row in choices],
            "reason": f"{name!r} matches multiple eligible profiles. Which roster ID did you mean?",
        }
    details = [{"id": row["id"], "causes": blocked[row["id"]]} for row in matches]
    reason = " ".join(f"{row['id']} is unavailable ({', '.join(row['causes'])})." for row in details)
    return None, {"status": "unavailable", "blocked": details, "reason": reason}


def _effective_limit_cooldown(cooldowns, evaluation, account, model, now):
    persisted = effective_cooldown(cooldowns, account, model, now)
    live_cd = live_cooldown_entry(evaluation, account, model, now)
    if persisted is None:
        return live_cd
    if live_cd is None:
        return persisted
    if live_cd["until_dt"] > persisted["until_dt"]:
        return live_cd
    return persisted


def capability_cause(row, account, account_models):
    if row.get("capability_policy") != "strict":
        return None
    declared = (account_models or {}).get(account)
    if declared is None:
        return "model_capability_unknown"
    return None if row["target"]["model"] in declared else "model_unsupported"


def eligible_agents(
    agents,
    roles,
    role,
    account_map,
    excluded,
    cooldowns,
    now,
    pins=None,
    family_permits=None,
    live_limits=None,
    account_models=None,
    excluded_accounts=None,
):
    blocked = {}
    usable_map = {}
    for agent_id, row in agents.items():
        model = row["target"]["model"]
        effective_accounts = [pins[agent_id]] if (pins and agent_id in pins) else row["accounts"]
        ranked_accounts, evals = rank_profile_accounts(
            effective_accounts, model, row["family"], live_limits, now
        )
        causes = set()
        if not row["profile_active"]:
            causes.add("inactive")
        if role not in row["roles"]:
            causes.add("outside_role")
        if family_permits and not family_permits(row["family"]):
            causes.add("family_constraint")

        usable = []
        active_accounts_seen = 0
        runtime_causes = set()
        single_causes = set()
        for acct in ranked_accounts:
            acct_causes = set()
            if not account_map[acct]:
                acct_causes.add("account_inactive")
            else:
                active_accounts_seen += 1
            if capability := capability_cause(row, acct, account_models):
                acct_causes.add(capability)
            if (acct, model) in excluded or acct in (excluded_accounts or ()):
                acct_causes.add("excluded_for_attempt")
            if effective_cooldown(cooldowns, acct, model, now) is not None:
                acct_causes.add("cooldown")
            if acct in evals and not evals[acct]["usable"]:
                acct_causes.add("cooldown")
            if not acct_causes:
                usable.append(acct)
            elif len(effective_accounts) == 1:
                single_causes = acct_causes
            elif account_map[acct]:
                runtime_causes.update(acct_causes)

        if not usable:
            if len(effective_accounts) == 1:
                causes.update(single_causes)
            elif active_accounts_seen == 0:
                causes.add("account_inactive")
            else:
                causes.update(runtime_causes)

        ordered = [cause for cause in CAUSE_ORDER if cause in causes]
        if ordered:
            blocked[agent_id] = ordered
        else:
            usable_map[agent_id] = usable

    candidates = [with_account(agents[i], usable_map[i][0]) for i in roles[role] if i not in blocked]
    return candidates, blocked, usable_map


def _assign_council_accounts(profiles_seq, usable_map):
    profile_by_id = {row["id"]: row for row in profiles_seq}
    owner_of = {}
    chosen = {}

    def try_place(profile_id, visited):
        model = profile_by_id[profile_id]["target"]["model"]
        accounts = usable_map[profile_id]
        # Prefer any free account first so earlier seats keep their primary account when possible.
        for acct in accounts:
            key = (acct, model)
            if key not in owner_of:
                owner_of[key] = profile_id
                chosen[profile_id] = acct
                return True
        for acct in accounts:
            key = (acct, model)
            if key in visited:
                continue
            visited.add(key)
            current_owner = owner_of[key]
            if try_place(current_owner, visited):
                owner_of[key] = profile_id
                chosen[profile_id] = acct
                return True
        return False

    for row in profiles_seq:
        if not try_place(row["id"], set()):
            return None
    return chosen


def _max_council_seats(candidates, usable_map):
    chosen = []
    for row in candidates:
        if _assign_council_accounts([*chosen, row], usable_map) is not None:
            chosen.append(row)
    return len(chosen)


def panel(candidates, named, usable_map, writers, count, strict):
    chosen = list(named)
    chosen_ids = {row["id"] for row in chosen}
    assignment = _assign_council_accounts(chosen, usable_map)
    if assignment is None:
        return []
    families = {row["family"] for row in chosen}
    families.update(writers | {UNKNOWN})
    for prefer_diversity in ([True] if strict else [True, False]):
        for row in candidates:
            if len(chosen) == count:
                break
            if row["id"] in chosen_ids:
                continue
            if prefer_diversity and row["family"] in families:
                continue
            trial = _assign_council_accounts([*chosen, row], usable_map)
            if trial is None:
                continue
            chosen.append(row)
            chosen_ids.add(row["id"])
            assignment = trial
            families.add(row["family"])
        if len(chosen) == count:
            return [with_account(row, assignment[row["id"]]) for row in chosen]
    return [with_account(row, assignment[row["id"]]) for row in chosen] if len(chosen) == count else []


def selected_row(row):
    result = {key: row[key] for key in ("id", "family", "target")}
    if "description" in row:
        result["description"] = row["description"]
    return result


def listed_row(row, account_map, cooldowns, now, live_limits=None, account_models=None):
    model = row["target"]["model"]
    if not row["multi_account"]:
        acct = row["accounts"][0]
        _, evals = rank_profile_accounts([acct], model, row["family"], live_limits, now)
        ev = evals.get(acct)
        cd = _effective_limit_cooldown(cooldowns, ev, acct, model, now)
        live_blocked = ev is not None and not ev["usable"]
        capability = capability_cause(row, acct, account_models)
        out = {
            "id": row["id"],
            "account": acct,
            "active": row["active"],
            "available": row["active"] and cd is None and not live_blocked and capability is None,
            "profile_active": row["profile_active"],
            "account_active": row["account_active"],
            "family": row["family"],
            "aliases": row["aliases"],
            "roles": row["roles"],
            "priorities": row["priorities"],
            "target": row["target"],
            "fallback": list(row.get("fallback", [])),
            "capabilityPolicy": row.get("capability_policy", "legacy"),
        }
        if "description" in row:
            out["description"] = row["description"]
        if capability is not None:
            out["capability"] = capability
        if cd is not None:
            out["cooldown"] = {"until": cd["until"], "source": cd["source"], "scope": cd["scope"]}
        if ev is not None:
            out["usage"] = public_usage(ev)
        return out

    ranked_accounts, evals = rank_profile_accounts(row["accounts"], model, row["family"], live_limits, now)
    acct_rows = []
    first_available = None
    for acct in ranked_accounts:
        acct_active = account_map[acct]
        ev = evals.get(acct)
        cd = _effective_limit_cooldown(cooldowns, ev, acct, model, now)
        live_blocked = ev is not None and not ev["usable"]
        capability = capability_cause(row, acct, account_models)
        acct_available = (
            row["profile_active"] and acct_active and cd is None and not live_blocked and capability is None
        )
        if acct_available and first_available is None:
            first_available = acct
        item = {"id": acct, "active": acct_active, "available": acct_available}
        if capability is not None:
            item["capability"] = capability
        if cd is not None:
            item["cooldown"] = {"until": cd["until"], "source": cd["source"], "scope": cd["scope"]}
        if ev is not None:
            item["usage"] = public_usage(ev)
        acct_rows.append(item)

    first_active = next((acct for acct in ranked_accounts if account_map[acct]), None)
    chosen_acct = first_available or first_active or (ranked_accounts[0] if ranked_accounts else row["account"])
    out = {
        "id": row["id"],
        "account": chosen_acct,
        "accounts": acct_rows,
        "active": row["active"],
        "available": first_available is not None,
        "profile_active": row["profile_active"],
        "account_active": row["account_active"],
        "family": row["family"],
        "aliases": row["aliases"],
        "roles": row["roles"],
        "priorities": row["priorities"],
        "target": {**row["target"], "providerInstanceId": chosen_acct},
        "fallback": list(row.get("fallback", [])),
        "capabilityPolicy": row.get("capability_policy", "legacy"),
    }
    if row.get("accounts_mode") == "all":
        out["accounts_mode"] = "all"
        out["driver"] = row["driver"]
    if "description" in row:
        out["description"] = row["description"]
    return out


def _validate_pins(args, agents):
    pins = {}
    named_exact = set(args.name)
    if args.reserve_reviewer:
        named_exact.add(args.reserve_reviewer)
    for raw_profile, raw_provider in getattr(args, "pin_account", ()):
        try:
            profile_id = label(raw_profile, "--pin-account profile ID")
            provider = label(raw_provider, "--pin-account provider")
        except ValueError as error:
            return None, {"status": "invalid", "reason": str(error)}
        if profile_id in pins:
            return None, {"status": "invalid", "reason": f"duplicate --pin-account for profile {profile_id!r}"}
        if profile_id not in agents:
            return None, {"status": "invalid", "reason": f"unknown profile in --pin-account: {profile_id!r}"}
        if provider not in agents[profile_id]["accounts"]:
            return None, {
                "status": "invalid",
                "reason": f"profile {profile_id!r} does not include account {provider!r}",
            }
        if profile_id not in named_exact:
            return None, {
                "status": "invalid",
                "reason": f"--pin-account requires naming or reserving exact profile ID {profile_id!r}",
            }
        pins[profile_id] = provider
    return pins, None


def _declared_fallbacks(problem, agents, pins):
    """Return the unavailable named profile and its fallback chain, in declared order.

    The chain is empty when the name is ambiguous, does not fit the request, or is pinned to an account.
    """
    fitting = [
        item["id"] for item in problem.get("blocked", []) if not REQUEST_MISMATCHES & set(item["causes"])
    ]
    if problem["status"] != "unavailable" or len(fitting) != 1 or fitting[0] in pins:
        return None, []
    chain = []
    queue = list(agents[fitting[0]]["fallback"])
    while queue:
        profile_id = queue.pop(0)
        if profile_id not in chain:
            chain.append(profile_id)
            queue.extend(agents[profile_id]["fallback"])
    return fitting[0], chain


def _select_once(
    agents,
    roles,
    families,
    account_map,
    args,
    excluded,
    pins,
    cooldowns,
    now,
    live_limits=None,
    account_models=None,
    excluded_accounts=None,
):
    role = "reviewer" if args.role == "council" else args.role
    cross_family = args.cross_family or bool(args.reserve_reviewer)
    writers = {families.get(model, UNKNOWN) for model in args.writer_model}
    if cross_family and UNKNOWN in writers:
        unmapped = ", ".join(dict.fromkeys(model for model in args.writer_model if model not in families))
        return {
            "status": "unavailable",
            "reason": f"Register model families for these writer model IDs before requesting independent review ({unmapped}).",
        }, []

    reserved = None
    family_permits = None
    if cross_family:
        excluded_families = writers | {UNKNOWN}
        family_permits = lambda family: family not in excluded_families
        if role == "worker":
            reviewers, reviewer_blocked, reviewer_usable = eligible_agents(
                agents, roles, "reviewer", account_map, excluded, cooldowns, now, pins, family_permits, live_limits,
                account_models, excluded_accounts
            )
            if args.reserve_reviewer:
                reviewer_view = {
                    pid: with_account(row, reviewer_usable[pid][0]) if pid in reviewer_usable else row
                    for pid, row in agents.items()
                }
                reserved, problem = resolve_name(args.reserve_reviewer, reviewer_view, reviewer_blocked)
                if problem:
                    problem["reason"] = f"Could not reserve the requested independent reviewer. {problem['reason']}"
                    if any("family_constraint" in row["causes"] for row in problem.get("blocked", [])):
                        problem["reason"] += (
                            " The reviewer needs a known family distinct from every writer model's family."
                        )
                    relevant = [row["id"] for row in problem.get("blocked", [])]
                    if not args.name:
                        relevant.extend(roles["worker"])
                    else:
                        for name in args.name:
                            matched, prob = resolve_name(name, agents, {})
                            if matched:
                                relevant.append(matched["id"])
                            elif prob and prob.get("choices"):
                                relevant.extend(choice["id"] for choice in prob["choices"])
                    return problem, relevant
                reserved = with_account(reserved, reviewer_usable[reserved["id"]][0])
                reviewers = [reserved]
            review_families = {row["family"] for row in reviewers}
            family_permits = lambda family: family != UNKNOWN and bool(review_families - {family})

    eligible, blocked, usable_map = eligible_agents(
        agents, roles, role, account_map, excluded, cooldowns, now, pins, family_permits, live_limits,
        account_models, excluded_accounts
    )
    role_view = {
        pid: with_account(row, usable_map[pid][0]) if pid in usable_map else row
        for pid, row in agents.items()
    }
    named = []
    handoffs = []
    for index, name in enumerate(args.name):
        row, problem = resolve_name(name, role_view, blocked)
        if problem:
            taken = {row["id"] for row in named}
            for other in args.name[index + 1 :]:
                matched, _ = resolve_name(other, role_view, blocked)
                if matched:
                    taken.add(matched["id"])
            original_id, chain = _declared_fallbacks(problem, agents, pins)
            target_id = next((pid for pid in chain if pid in usable_map and pid not in taken), None)
            if target_id is not None:
                named.append(with_account(agents[target_id], usable_map[target_id][0]))
                handoffs.append({"from": original_id, "to": target_id})
                continue
            if reserved and any("family_constraint" in item["causes"] for item in problem.get("blocked", [])):
                problem["reason"] += f" Choose a worker with a known family distinct from reviewer {reserved['id']!r}."
            relevant = [item["id"] for item in problem.get("blocked", [])] + chain
            for extra_name in args.name[index + 1 :]:
                matched, prob = resolve_name(extra_name, agents, {})
                if matched:
                    relevant.append(matched["id"])
                elif prob and prob.get("choices"):
                    relevant.extend(choice["id"] for choice in prob["choices"])
            if cross_family and role == "worker":
                relevant.extend([reserved["id"]] if reserved else roles["reviewer"])
            return problem, relevant
        named.append(with_account(row, usable_map[row["id"]][0]))

    if args.role == "council":
        if len({row["id"] for row in named}) != len(named):
            return {"status": "unavailable", "reason": "Each named seat needs a distinct provider/model target."}, []
        named_assignment = _assign_council_accounts(named, usable_map)
        if named_assignment is None:
            return (
                {"status": "unavailable", "reason": "Each named seat needs a distinct provider/model target."},
                [row["id"] for row in named],
            )
        if cross_family:
            families_named = [row["family"] for row in named]
            conflicts = [
                {"id": row["id"], "causes": ["family_constraint"]}
                for row in named
                if families_named.count(row["family"]) > 1
            ]
            if conflicts:
                return {
                    "status": "unavailable",
                    "blocked": conflicts,
                    "reason": "These named council members share a model family. Each seat needs a different family.",
                }, []
        selection = panel(eligible, named, usable_map, writers, args.count, cross_family)
    else:
        selection = named or eligible

    if not selection:
        reason = f"No eligible {args.role} selection satisfies the roster and request."
        if args.role == "council":
            targets = _max_council_seats(eligible, usable_map)
            known = len({r["family"] for r in eligible} - {UNKNOWN})
            reason = f"Council needs {args.count} seats. Found {targets} eligible targets across {known} known families."
        elif reserved:
            reason = f"No eligible worker can preserve the independence of reviewer {reserved['id']!r}."
        elif args.role == "worker" and cross_family:
            reason = "No eligible worker leaves an available reviewer from a different known family."
        relevant = list(roles[role])
        if cross_family and role == "worker":
            relevant.extend([reserved["id"]] if reserved else roles["reviewer"])
        return {
            "status": "unavailable",
            "blocked": [{"id": key, "causes": causes} for key, causes in blocked.items()],
            "reason": reason,
        }, relevant

    result = {"status": "selected", "candidates": [selected_row(row) for row in selection]}
    if handoffs and args.role == "council":
        result["fallbacks"] = handoffs
    elif handoffs:
        result["fallback_from"] = handoffs[0]["from"]
    if reserved:
        result["reserved_reviewer"] = selected_row(reserved)
    # Show who the independence rule alone removed, so the Lead can report a narrowed pool.
    narrowed = [
        {"id": key, "family": agents[key]["family"], "causes": causes}
        for key, causes in blocked.items()
        if causes == ["family_constraint"]
    ]
    if narrowed:
        result["excluded"] = narrowed
    return result, []


def _attach_cooldown_info(
    result, relevant_ids, agents, roles, families, account_map, args, excluded, pins, cooldowns, now,
    live_limits=None, account_models=None, excluded_accounts=None
):
    if result.get("status") != "unavailable" or (not cooldowns and not live_limits):
        return result

    found = {}
    for pid in dict.fromkeys(relevant_ids):
        row = agents.get(pid)
        if not row or not row["profile_active"]:
            continue
        model = row["target"]["model"]
        effective_accounts = [pins[pid]] if pid in pins else row["accounts"]
        _, evals = rank_profile_accounts(effective_accounts, model, row["family"], live_limits, now)
        for acct in effective_accounts:
            if not account_map[acct]:
                continue
            cd = _effective_limit_cooldown(cooldowns, evals.get(acct), acct, model, now)
            if cd is not None:
                key = (cd["providerInstanceId"], cd["model"])
                prev = found.get(key)
                if prev is None or cd["until_dt"] > prev["until_dt"]:
                    found[key] = cd

    if not found:
        return result

    ordered = sorted(
        found.values(),
        key=lambda entry: (
            entry["until_dt"],
            entry["providerInstanceId"],
            "" if entry["model"] is None else entry["model"],
        ),
    )
    result["cooldowns"] = [public_entry(entry) for entry in ordered]

    live_exhausted_pairs = set()
    future_times_set = {entry["until_dt"] for entry in cooldowns if entry["until_dt"] > now}
    if live_limits:
        for row in agents.values():
            model = row["target"]["model"]
            _, evals = rank_profile_accounts(row["accounts"], model, row["family"], live_limits, now)
            for acct, ev in evals.items():
                if not ev["usable"]:
                    live_exhausted_pairs.add((acct, model))
                    if ev["recovery_at"] is not None and ev["recovery_at"] > now:
                        future_times_set.add(ev["recovery_at"])

    # When computing the earliest retry time, drop per-attempt exclusions only for targets
    # that currently have a recorded cooldown or live exhaustion so retry timing reflects when limits lift.
    sim_excluded = {
        pair
        for pair in excluded
        if effective_cooldown(cooldowns, pair[0], pair[1], now) is None
        and pair not in live_exhausted_pairs
    }
    for candidate_time in sorted(future_times_set):
        sim_result, _ = _select_once(
            agents, roles, families, account_map, args, sim_excluded, pins, cooldowns, candidate_time, live_limits,
            account_models, excluded_accounts
        )
        if sim_result["status"] == "selected":
            result["next_retry_at"] = format_timestamp(candidate_time)
            break
    return result


def select(roster, args, cooldowns=(), now=None, live_limits=None, discovered_accounts=None):
    current = utc_now() if now is None else now
    effective_discovered = (
        discover_from_sources(roster, live_limits=live_limits)
        if discovered_accounts is None
        else discovered_accounts
    )
    agents, roles, families = load_pool(roster, discovered_by_driver=effective_discovered)
    account_map = account_statuses(roster, discovered_by_driver=effective_discovered)
    account_models = account_model_map(roster, account_map)
    active_cooldowns = [entry for entry in cooldowns if entry["until_dt"] > current]

    if args.list:
        accounts = {}
        for account, active in account_map.items():
            info = {"active": active}
            acct_cd = effective_cooldown(active_cooldowns, account, None, current)
            if acct_cd is not None:
                info["cooldown"] = {"until": acct_cd["until"], "source": acct_cd["source"]}
            accounts[account] = info
        out = {
            "status": "listed",
            "agents": [
                listed_row(row, account_map, active_cooldowns, current, live_limits, account_models)
                for row in agents.values()
            ],
            "accounts": accounts,
        }
        if active_cooldowns:
            ordered = sorted(
                active_cooldowns,
                key=lambda entry: (
                    entry["until_dt"],
                    entry["providerInstanceId"],
                    "" if entry["model"] is None else entry["model"],
                ),
            )
            out["cooldowns"] = [public_entry(entry) for entry in ordered]
        return out

    if args.role == "reviewer" and args.cross_family and not args.writer_model:
        return {
            "status": "unavailable",
            "reason": "Repeat --writer-model MODEL with the actual model ID of every writer to select an independent reviewer.",
        }
    if not agents:
        return {"status": "unavailable", "reason": "No profiles are registered in the Team Lead roster."}

    pins, pin_error = _validate_pins(args, agents)
    if pin_error is not None:
        return pin_error

    excluded = set(map(tuple, args.unavailable))
    excluded_accounts = set()
    stopped = []
    for account, model, failure_class in getattr(args, "failed", ()):
        scope = failure_scope(failure_class)
        if scope in ("terminal", "task"):
            stopped.append({"providerInstanceId": account, "model": model, "class": failure_class})
        elif scope == "account":
            excluded_accounts.add(account)
        else:
            excluded.add((account, model))
    if stopped:
        classes = list(dict.fromkeys(item["class"] for item in stopped))
        reason = f"Selection stopped after {', '.join(classes)}."
        if any(name != "execution_uncertain" for name in classes):
            # The request itself was rejected. Another account or model must not be tried with it.
            reason += " Report the rejection, and select again without that --failed entry only after the request changes."
        if "execution_uncertain" in classes:
            # A second attempt could duplicate work that is still running.
            reason += " Check whether the uncertain attempt is still running and stop it before selecting again with --unavailable."
        return {"status": "unavailable", "failed": stopped, "reason": reason}
    result, relevant = _select_once(
        agents, roles, families, account_map, args, excluded, pins, active_cooldowns, current, live_limits,
        account_models, excluded_accounts
    )
    return _attach_cooldown_info(
        result, relevant, agents, roles, families, account_map, args, excluded, pins, active_cooldowns, current,
        live_limits, account_models, excluded_accounts
    )


def emit(status, candidates=(), reason=None, source=None, **details):
    result = {"status": status, "candidates": candidates, "source": str(source) if source else None, **details}
    if reason:
        result["reason"] = reason
    print(json.dumps(result))
    return {"selected": 0, "listed": 0, "unconfigured": 1, "unavailable": 1, "clarify": 1, "invalid": 2}[status]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--roster", type=Path, help="use this roster instead of personal roster discovery")
    parser.add_argument(
        "--host",
        help="optional calling harness: " + ", ".join(HARNESSES) + "; t3-code is also accepted for existing callers",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true", help="show accounts, registered profiles and active flags")
    mode.add_argument("--role", choices=("worker", "reviewer", "research", "council"))
    parser.add_argument("--name", action="append", default=[], help="mandatory roster ID, model or alias")
    parser.add_argument("--writer-model", action="append", default=[], help="actual writer's model ID; repeat for each")
    parser.add_argument("--unavailable", action="append", nargs=2, default=[], metavar=("PROVIDER", "MODEL"))
    parser.add_argument(
        "--failed", action="append", nargs=3, default=[], metavar=("PROVIDER", "MODEL", "CLASS"),
        help="record a failed attempt using a failure class; repeatable",
    )
    parser.add_argument(
        "--pin-account",
        action="append",
        nargs=2,
        default=[],
        metavar=("PROFILE_ID", "PROVIDER"),
        help="pin an explicitly named or reserved profile ID to one of its accounts",
    )
    parser.add_argument("--cross-family", action="store_true", help="require known independent model families")
    parser.add_argument(
        "--reserve-reviewer",
        metavar="NAME",
        help="preserve an independent named reviewer while selecting workers",
    )
    parser.add_argument("--count", type=int, help="required council seats (default 2)")
    args = parser.parse_args()
    if args.host is not None and args.host not in (*HARNESSES, "t3-code"):
        return emit("invalid", reason="Supported calling harnesses: " + ", ".join(HARNESSES))
    if args.list and (
        args.name
        or args.count is not None
        or args.unavailable
        or args.failed
        or args.pin_account
        or args.cross_family
        or args.writer_model
        or args.reserve_reviewer is not None
    ):
        return emit("invalid", reason="selection constraints require --role")
    if args.count is not None and (args.role != "council" or args.count < 1):
        return emit("invalid", reason="--count must be positive and applies only to council")
    if args.role == "research" and args.cross_family:
        return emit("invalid", reason="--cross-family applies to worker, reviewer or council")
    if args.reserve_reviewer is not None and (args.role != "worker" or not args.reserve_reviewer.strip()):
        return emit("invalid", reason="--reserve-reviewer requires a nonempty reviewer name and --role worker")
    args.count = 2 if args.count is None else args.count
    seats = args.count if args.role == "council" else 1
    if len(args.name) > seats or any(not name.strip() for name in args.name):
        return emit("invalid", reason="each --name requires a nonempty name and an available seat")

    path = None
    is_override = False
    try:
        path, is_override = resolve_roster_path(args.roster)
        roster = load_json_file(path)
        now = utc_now()
        cooldowns = load_cooldowns(state_path_for(path), now=now)
        live_limits = load_live_limits(roster)
        discovered_accounts = discover_driver_accounts(roster, live_limits=live_limits)
        result = select(
            roster,
            args,
            cooldowns=cooldowns,
            now=now,
            live_limits=live_limits,
            discovered_accounts=discovered_accounts,
        )
    except FileNotFoundError:
        if is_override or (path is not None and path.is_symlink()):
            return emit("invalid", reason="configured roster is missing", source=path)
        return emit("unconfigured", reason="no personal Team Lead roster found")
    except UnknownFieldError as error:
        return emit("invalid", source=path, **unknown_field_details(error, path))
    except (OSError, ValueError, RuntimeError, OverflowError) as error:
        return emit("invalid", reason=str(error), source=path)
    return emit(**result, source=path)


if __name__ == "__main__":
    sys.exit(main())
