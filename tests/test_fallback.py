"""Verify model restrictions, declared fallbacks, failure classes and unknown-field errors."""

import json
import os
import shutil
import subprocess
import sys
import unittest
from argparse import Namespace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/team-lead"
sys.path.insert(0, str(SKILL / "scripts"))

from attempt_ledger import can_attempt, counts, empty_ledger, record  # noqa: E402
from fallback import classify_failure, retry_policy  # noqa: E402
from roster_pool import load_pool  # noqa: E402
from select_team import select  # noqa: E402


NOW = datetime(2026, 12, 27, tzinfo=timezone.utc)


def args(role="worker", name=None, failed=None, unavailable=None):
    return Namespace(
        list=False,
        role=role,
        name=[] if name is None else [name],
        writer_model=[],
        unavailable=[] if unavailable is None else unavailable,
        failed=[] if failed is None else failed,
        pin_account=[],
        cross_family=False,
        reserve_reviewer=None,
        count=2,
    )


def roster(accounts, profiles, families=None):
    return {
        "version": 1,
        "accounts": accounts,
        "families": families or {"f": ["m"], "g": ["n"]},
        "profiles": profiles,
    }


def run(data, cli_args, discovered=None):
    return select(data, cli_args, now=NOW, cooldowns=(), live_limits=None, discovered_accounts=discovered or {})


class FallbackTests(unittest.TestCase):
    def test_legacy_roster_selection_and_unavailable_alias(self):
        data = roster(
            {"a": {"active": True}, "b": {"active": True}},
            {"p": {"accounts": ["a", "b"], "model": "m", "options": {}, "roles": {"worker": 1}}},
        )
        selected = run(data, args(name="p"))
        self.assertEqual(selected["status"], "selected")
        selected = run(data, args(name="p", unavailable=[("a", "m")]))
        self.assertEqual(selected["candidates"][0]["target"]["providerInstanceId"], "b")

    def test_strict_capability_filters_unknown_and_accepts_declared(self):
        data = roster(
            {"unknown": {"active": True}, "good": {"active": True, "models": ["m"]}},
            {"p": {"accounts": ["unknown", "good"], "model": "m", "options": {}, "roles": {"worker": 1}, "capabilityPolicy": "strict"}},
        )
        result = run(data, args(name="p"))
        self.assertEqual(result["candidates"][0]["target"]["providerInstanceId"], "good")

    def test_legacy_allows_unknown_capability(self):
        data = roster({"a": {"active": True}}, {"p": {"account": "a", "model": "m", "options": {}, "roles": {"worker": 1}}})
        self.assertEqual(run(data, args(name="p"))["status"], "selected")

    def test_named_profile_uses_declared_fallback(self):
        data = roster(
            {"a": {"active": False}, "b": {"active": True}},
            {
                "primary": {"account": "a", "model": "m", "options": {}, "roles": {"worker": 1}, "fallback": ["spare"]},
                "spare": {"account": "b", "model": "n", "options": {}, "roles": {"worker": 2}},
            },
        )
        result = run(data, args(name="primary"))
        self.assertEqual(result["fallback_from"], "primary")
        self.assertEqual(result["candidates"][0]["id"], "spare")

    def test_terminal_failure_does_not_fallback(self):
        data = roster(
            {"a": {"active": True}, "b": {"active": True}},
            {
                "primary": {"account": "a", "model": "m", "options": {}, "roles": {"worker": 1}, "fallback": ["spare"]},
                "spare": {"account": "b", "model": "n", "options": {}, "roles": {"worker": 2}},
            },
        )
        result = run(data, args(name="primary", failed=[("a", "m", "invalid_request")]))
        self.assertEqual(result["status"], "unavailable")
        self.assertNotIn("fallback_from", result)

    def test_auth_excludes_account_wide(self):
        data = roster(
            {"a": {"active": True}, "b": {"active": True}},
            {"p": {"accounts": ["a", "b"], "model": "m", "options": {}, "roles": {"worker": 1}}},
        )
        result = run(data, args(name="p", failed=[("a", "m", "auth")]))
        self.assertEqual(result["candidates"][0]["target"]["providerInstanceId"], "b")
        result = run(data, args(name="p", failed=[("a", "m", "auth"), ("b", "m", "auth")]))
        self.assertEqual(result["status"], "unavailable")

    def test_model_unsupported_excludes_pair_only(self):
        data = roster(
            {"a": {"active": True}, "b": {"active": True}},
            {"p": {"accounts": ["a", "b"], "model": "m", "options": {}, "roles": {"worker": 1}}},
        )
        result = run(data, args(name="p", failed=[("a", "m", "model_unsupported")]))
        self.assertEqual(result["candidates"][0]["target"]["providerInstanceId"], "b")

    def test_fallback_cycle_and_unknown_target_rejected(self):
        data = roster(
            {"a": {"active": True}},
            {"p": {"account": "a", "model": "m", "options": {}, "roles": {"worker": 1}, "fallback": ["missing"]}},
        )
        with self.assertRaises(ValueError):
            load_pool(data)
        data["profiles"]["p"]["fallback"] = ["q"]
        data["profiles"]["q"] = {"account": "a", "model": "m", "options": {}, "roles": {"worker": 1}, "fallback": ["p"]}
        with self.assertRaises(ValueError):
            load_pool(data)

    def test_attempt_bounds_and_policy(self):
        ledger = empty_ledger()
        record(ledger, "t", "p", "a", "m", "transient")
        record(ledger, "t", "p", "a", "m", "transient")
        self.assertFalse(can_attempt(ledger, "t", "p", "a", "m"))
        self.assertEqual(counts(ledger, "t")[0], 2)
        self.assertEqual(retry_policy("quota_exhausted")["next"], "account")

    def test_failure_labels_are_normalized(self):
        self.assertEqual(classify_failure("rate-limit"), "rate_limited")
        self.assertEqual(classify_failure("something new"), "unknown")


def profile(account, model, roles, **extra):
    source = "accounts" if isinstance(account, list) else "account"
    return {source: account, "model": model, "options": {}, "roles": {role: 1 for role in roles}, **extra}


class HandoffBoundaryTests(unittest.TestCase):
    def choose(self, profiles, cooldowns=(), accounts=None, **overrides):
        accounts = accounts or {name: {} for name in "abc"}
        data = roster(accounts, profiles, {"f": ["m"], "g": ["n"], "h": ["o"]})
        cli_args = args()
        for key, value in overrides.items():
            setattr(cli_args, key, value)
        return select(data, cli_args, now=NOW, cooldowns=cooldowns, live_limits=None, discovered_accounts={})

    def test_strict_single_account_profile_hands_off_after_quota(self):
        result = self.choose(
            {
                "pinned": profile("a", "m", ["worker"], capabilityPolicy="strict", fallback=["pool"]),
                "pool": profile(["b", "c"], "n", ["worker"]),
            },
            accounts={"a": {"models": ["m"]}, "b": {}, "c": {}},
            name=["pinned"],
            failed=[["a", "m", "quota_exhausted"]],
        )
        self.assertEqual(result["fallback_from"], "pinned")
        self.assertEqual(result["candidates"][0]["target"]["providerInstanceId"], "b")

    def test_role_mismatch_and_family_conflict_do_not_hand_off(self):
        profiles = {
            "p": profile("a", "m", ["worker"], fallback=["q"]),
            "q": profile("b", "n", ["worker", "reviewer"]),
        }
        result = self.choose(profiles, role="reviewer", name=["p"])
        self.assertEqual(result["blocked"], [{"id": "p", "causes": ["outside_role"]}])
        profiles["p"]["roles"]["reviewer"] = 1
        result = self.choose(profiles, role="reviewer", name=["p"], cross_family=True, writer_model=["m"])
        self.assertEqual(result["blocked"], [{"id": "p", "causes": ["family_constraint"]}])

    def test_pinned_account_does_not_hand_off(self):
        result = self.choose(
            {"p": profile(["a", "c"], "m", ["worker"], fallback=["q"]), "q": profile("b", "n", ["worker"])},
            name=["p"], pin_account=[["p", "a"]], unavailable=[["a", "m"]],
        )
        self.assertEqual(result["status"], "unavailable")

    def test_rejected_or_uncertain_attempt_stops_account_rotation_and_unnamed_selection(self):
        profiles = {"p": profile(["a", "c"], "m", ["worker"]), "q": profile("b", "n", ["worker"])}
        for failure in ("invalid_request", "policy_refusal", "execution_uncertain"):
            for name in ([], ["p"]):
                with self.subTest(failure=failure, name=name):
                    result = self.choose(profiles, name=name, failed=[["a", "m", failure]])
                    self.assertEqual(result["status"], "unavailable")
                    self.assertEqual(
                        result["failed"], [{"providerInstanceId": "a", "model": "m", "class": failure}]
                    )

    def test_alias_shared_across_roles_hands_off_within_the_requested_role(self):
        result = self.choose(
            {
                "work": profile("a", "m", ["worker"], aliases=["shared"], fallback=["q"]),
                "review": profile("a", "m", ["reviewer"], aliases=["shared"]),
                "q": profile("b", "n", ["worker"]),
            },
            name=["shared"], unavailable=[["a", "m"]],
        )
        self.assertEqual(result["fallback_from"], "work")
        self.assertEqual(result["candidates"][0]["id"], "q")

    def test_council_fallback_skips_a_profile_that_already_holds_a_seat(self):
        result = self.choose(
            {
                "p": profile("a", "m", ["reviewer"], fallback=["q", "z"]),
                "q": profile("b", "n", ["reviewer"]),
                "z": profile("c", "o", ["reviewer"]),
            },
            role="council", name=["p", "q"], unavailable=[["a", "m"]],
        )
        self.assertEqual([row["id"] for row in result["candidates"]], ["z", "q"])
        self.assertEqual(result["fallbacks"], [{"from": "p", "to": "z"}])

    def test_retry_time_includes_a_cooling_fallback(self):
        until = NOW + timedelta(hours=1)
        cooldown = {"providerInstanceId": "b", "model": "n", "until": "2026-12-27T01:00:00Z",
                    "until_dt": until, "source": "reset"}
        result = self.choose(
            {"p": profile("a", "m", ["worker"], fallback=["q"]), "q": profile("b", "n", ["worker"])},
            cooldowns=[cooldown], accounts={"a": {"active": False}, "b": {}}, name=["p"],
        )
        self.assertEqual(result["next_retry_at"], "2026-12-27T01:00:00Z")

    def test_listing_marks_a_restricted_profile_unavailable(self):
        result = self.choose(
            {
                "single": profile("a", "m", ["worker"], capabilityPolicy="strict"),
                "pool": profile(["a", "b"], "m", ["worker"], capabilityPolicy="strict"),
            },
            accounts={"a": {}, "b": {"models": ["n"]}}, list=True,
        )
        single, pool = result["agents"]
        self.assertFalse(single["available"])
        self.assertEqual(single["capability"], "model_capability_unknown")
        self.assertFalse(pool["available"])
        self.assertEqual([row["capability"] for row in pool["accounts"]],
                         ["model_capability_unknown", "model_unsupported"])


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.roster = self.root / "roster.json"

    def run_script(self, script, *arguments):
        env = dict(os.environ, TEAM_LEAD_LIVE_LIMITS="0", PYTHONIOENCODING="utf-8")
        process = subprocess.run([sys.executable, "-B", str(script), *arguments], cwd=self.root, env=env,
                                 capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertTrue(process.stdout.strip(), process.stderr)
        return process.returncode, json.loads(process.stdout)

    def test_unknown_field_error_identifies_the_running_copy_and_roster(self):
        # Run from a separate copy with its own version, as an outdated install would.
        copy = self.root / "old-install"
        shutil.copytree(SKILL, copy, ignore=shutil.ignore_patterns("__pycache__"))
        text = (copy / "SKILL.md").read_text(encoding="utf-8")
        version = next(line for line in text.splitlines() if line.strip().startswith("version:"))
        (copy / "SKILL.md").write_text(text.replace(version, '  version: "0.0.1-old"'), encoding="utf-8")
        good = roster({"a": {}}, {"p": profile("a", "m", ["worker"])})
        for scope in ("accounts", "profiles"):
            data = json.loads(json.dumps(good))
            next(iter(data[scope].values()))["futureRule"] = "strict"
            self.roster.write_text(json.dumps(data), encoding="utf-8")
            before = self.roster.read_bytes()
            commands = (
                ("select_team.py", "--roster", str(self.roster), "--list"),
                ("select_team.py", "--roster", str(self.roster), "--role", "worker"),
                ("cooldown.py", "--roster", str(self.roster), "set", "a", "m"),
            )
            for script, *arguments in commands:
                with self.subTest(scope=scope, command=[script, *arguments]):
                    code, result = self.run_script(copy / "scripts" / script, *arguments)
                    self.assertEqual((code, result["status"]), (2, "invalid"))
                    self.assertFalse(result.get("candidates"))
                    self.assertEqual(result["skill"]["version"], "0.0.1-old")
                    self.assertTrue(os.path.samefile(result["skill"]["path"], copy))
                    for part in ("futureRule", "may be older", result["skill"]["path"], "0.0.1-old",
                                 str(self.roster)):
                        self.assertIn(part, result["reason"])
            self.assertEqual(self.roster.read_bytes(), before)

    def test_attempt_ledger_records_and_reports_errors_as_json(self):
        ledger = self.root / "attempts.json"
        script = SKILL / "scripts/attempt_ledger.py"
        attempt = ("--path", str(ledger), "--record", "--task", "t", "--profile", "p", "--account", "a", "--model", "m")
        self.assertEqual(self.run_script(script, *attempt, "--class", "transient")[0], 0)
        self.assertEqual(self.run_script(script, *attempt, "--class", "transient")[1]["n"], 2)
        code, result = self.run_script(script, *attempt, "--class", "transient")
        self.assertEqual((code, result["reason"]), (2, "attempt limit exceeded"))
        self.assertEqual(self.run_script(script, *attempt, "--class", "nonsense")[0], 2)
        listed = self.run_script(script, "--path", str(ledger), "--list")[1]
        self.assertEqual(len(listed["tasks"]["t"]["attempts"]), 2)


if __name__ == "__main__":
    unittest.main()
