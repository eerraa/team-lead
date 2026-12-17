"""Verify multi-account profiles, runtime cooldowns, pinning and concurrency."""

import argparse
import copy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills/team-lead/scripts"
SELECTOR = SCRIPTS / "select_team.py"
COOLDOWN = SCRIPTS / "cooldown.py"
EXAMPLE_ROSTER = ROOT / "skills/team-lead/assets/roster.example.json"

sys.path.insert(0, str(SCRIPTS))
import cooldown as cooldown_mod  # noqa: E402
import select_team  # noqa: E402


def make_args(
    *,
    role=None,
    list_mode=False,
    name=(),
    writer_model=(),
    unavailable=(),
    pin_account=(),
    cross_family=False,
    reserve_reviewer=None,
    count=2,
):
    return argparse.Namespace(
        list=list_mode,
        role=role,
        name=list(name),
        writer_model=list(writer_model),
        unavailable=[list(pair) for pair in unavailable],
        pin_account=[list(pair) for pair in pin_account],
        cross_family=cross_family,
        reserve_reviewer=reserve_reviewer,
        count=count,
    )


class MultiAccountCooldownTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.workspace = self.root / "work"
        self.home.mkdir()
        self.workspace.mkdir()
        self.roster = self.home / "roster.json"
        self.env = os.environ.copy()
        self.env.pop("TEAM_LEAD_ROSTER", None)
        self.env.pop("REFINERY_USER_CONFIG", None)
        self.env.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            PYTHONIOENCODING="utf-8",
        )
        self.config = {
            "version": 1,
            "accounts": {
                "acc-1": {"active": True},
                "acc-2": {"active": True},
                "acc-3": {"active": True},
                "other-acc": {"active": True},
            },
            "families": {
                "fam-a": ["model-a", "model-a-lite"],
                "fam-b": ["model-b"],
            },
            "profiles": {
                "pool-review": {
                    "accounts": ["acc-1", "acc-2", "acc-3"],
                    "model": "model-a",
                    "options": {"level": "xhigh"},
                    "roles": {"reviewer": 1},
                    "aliases": ["풀리뷰"],
                },
                "pool-work": {
                    "accounts": ["acc-1", "acc-2", "acc-3"],
                    "model": "model-a",
                    "options": {"level": "high"},
                    "roles": {"worker": 1},
                    "aliases": ["풀워크"],
                },
                "pool-alt-model": {
                    "accounts": ["acc-1", "acc-2"],
                    "model": "model-a-lite",
                    "options": {},
                    "roles": {"research": 1},
                },
                "other-review": {
                    "account": "other-acc",
                    "model": "model-b",
                    "options": {"effort": "max"},
                    "roles": {"reviewer": 2, "worker": 2},
                    "aliases": ["보조"],
                },
            },
        }
        self.save()

    def save(self, payload=None, path=None):
        target = path or self.roster
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.config if payload is None else payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def run_cli(self, script, *args, explicit=True, expected_rc=None, env=None):
        cmd = [sys.executable, "-B", str(script)]
        if explicit:
            cmd.extend(["--roster", str(self.roster)])
        cmd.extend(args)
        proc = subprocess.run(
            cmd,
            cwd=self.workspace,
            env=env or self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertTrue(proc.stdout.strip(), f"empty stdout; stderr={proc.stderr!r}")
        out = json.loads(proc.stdout)
        if expected_rc is not None:
            self.assertEqual(proc.returncode, expected_rc, (out, proc.stderr))
        return out, proc.returncode

    def select_cli(self, *args, status="selected", explicit=True, env=None):
        rc_map = {"selected": 0, "listed": 0, "unavailable": 1, "clarify": 1, "unconfigured": 1, "invalid": 2}
        out, _ = self.run_cli(SELECTOR, *args, explicit=explicit, expected_rc=rc_map[status], env=env)
        self.assertEqual(out["status"], status, out)
        return out

    def cooldown_cli(self, *args, status="recorded", explicit=True, env=None):
        rc = 0 if status in ("recorded", "cleared", "listed") else 2
        out, _ = self.run_cli(COOLDOWN, *args, explicit=explicit, expected_rc=rc, env=env)
        self.assertEqual(out["status"], status, out)
        return out

    def test_example_roster_validates_with_multi_account_and_single_account(self):
        out, rc = self.run_cli(SELECTOR, "--roster", str(EXAMPLE_ROSTER), "--list", explicit=False)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out["status"], "listed")
        by_id = {row["id"]: row for row in out["agents"]}
        self.assertEqual([a["id"] for a in by_id["a-main"]["accounts"]], ["example-account-a", "example-account-a2"])
        self.assertNotIn("accounts", by_id["b-review"])

    def test_invalid_account_and_accounts_declarations_are_rejected(self):
        cases = {
            "neither": lambda p: p.pop("accounts"),
            "both": lambda p: p.update(account="acc-1"),
            "empty": lambda p: p.update(accounts=[]),
            "duplicate": lambda p: p.update(accounts=["acc-1", "acc-1"]),
            "blank": lambda p: p.update(accounts=["acc-1", " "]),
            "padded": lambda p: p.update(accounts=[" acc-1 "]),
            "unregistered": lambda p: p.update(accounts=["acc-1", "missing"]),
            "not_list": lambda p: p.update(accounts="acc-1"),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                broken = copy.deepcopy(self.config)
                mutate(broken["profiles"]["pool-review"])
                self.save(broken)
                self.select_cli("--list", status="invalid")

    def test_multi_account_name_resolves_without_clarify_while_separate_profiles_still_clarify(self):
        out = self.select_cli("--role", "reviewer", "--name", "풀리뷰")
        self.assertEqual(len(out["candidates"]), 1)
        self.assertEqual(out["candidates"][0]["target"]["providerInstanceId"], "acc-1")

        self.config["profiles"]["other-review"]["aliases"].append("풀리뷰")
        self.save()
        ambiguous = self.select_cli("--role", "reviewer", "--name", "풀리뷰", status="clarify")
        self.assertCountEqual([c["id"] for c in ambiguous["choices"]], ["pool-review", "other-review"])

    def test_failover_handles_inactive_unavailable_and_cooldown_while_preserving_profile_priority(self):
        # 1. First account inactive -> selects acc-2, pool-review stays priority 1 ahead of other-review.
        self.config["accounts"]["acc-1"]["active"] = False
        self.save()
        out = self.select_cli("--role", "reviewer")
        self.assertEqual(
            [(c["id"], c["target"]["providerInstanceId"]) for c in out["candidates"]],
            [("pool-review", "acc-2"), ("other-review", "other-acc")],
        )

        # 2. Per-attempt --unavailable skips acc-2 -> selects acc-3 without writing state.
        out2 = self.select_cli("--role", "reviewer", "--name", "풀리뷰", "--unavailable", "acc-2", "model-a")
        self.assertEqual(out2["candidates"][0]["target"]["providerInstanceId"], "acc-3")
        self.assertFalse(cooldown_mod.state_path_for(self.roster).exists())

        # 3. Re-enable acc-1, record cooldown on acc-1 and acc-2 -> selects acc-3.
        self.config["accounts"]["acc-1"]["active"] = True
        self.save()
        self.cooldown_cli("set", "acc-1", "model-a", "--retry-after", "3600")
        self.cooldown_cli("set", "acc-2", "model-a", "--retry-after", "1800")
        out3 = self.select_cli("--role", "reviewer", "--name", "풀리뷰")
        self.assertEqual(out3["candidates"][0]["target"]["providerInstanceId"], "acc-3")

    def test_model_scoped_cooldown_shares_across_profiles_isolates_other_models_and_account_wide_blocks_all(self):
        self.cooldown_cli("set", "acc-1", "model-a", "--retry-after", "3600")
        # Both pool-review (xhigh) and pool-work (high) share (acc-1, model-a) cooldown.
        self.assertEqual(
            self.select_cli("--role", "reviewer", "--name", "pool-review")["candidates"][0]["target"]["providerInstanceId"],
            "acc-2",
        )
        self.assertEqual(
            self.select_cli("--role", "worker", "--name", "pool-work")["candidates"][0]["target"]["providerInstanceId"],
            "acc-2",
        )
        # Different model on acc-1 stays available.
        self.assertEqual(
            self.select_cli("--role", "research")["candidates"][0]["target"]["providerInstanceId"],
            "acc-1",
        )

        # Account-wide cooldown blocks all models on acc-1, and later expiry governs.
        self.cooldown_cli("set", "acc-1", "--account-wide", "--retry-after", "7200")
        self.assertEqual(
            self.select_cli("--role", "research")["candidates"][0]["target"]["providerInstanceId"],
            "acc-2",
        )
        listed = self.select_cli("--list", status="listed")
        self.assertIn("cooldown", listed["accounts"]["acc-1"])
        pool_row = next(r for r in listed["agents"] if r["id"] == "pool-review")
        acc1_row = pool_row["accounts"][0]
        self.assertEqual(acc1_row["id"], "acc-1")
        self.assertIs(acc1_row["available"], False)
        self.assertEqual(acc1_row["cooldown"]["scope"], "account")

    def test_all_accounts_cooling_down_returns_unavailable_and_earliest_retry(self):
        base = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)
        t1 = base + timedelta(hours=3)
        t2 = base + timedelta(hours=1)
        t3 = base + timedelta(hours=2)
        cooldown_mod.record_cooldown(self.roster, "acc-1", "model-a", until=t1.isoformat(), now=base)
        cooldown_mod.record_cooldown(self.roster, "acc-2", "model-a", until=t2.isoformat(), now=base)
        cooldown_mod.record_cooldown(self.roster, "acc-3", "model-a", until=t3.isoformat(), now=base)

        entries = cooldown_mod.load_cooldowns(cooldown_mod.state_path_for(self.roster), now=base)
        out = select_team.select(self.config, make_args(role="reviewer", name=("pool-review",)), entries, now=base)
        self.assertEqual(out["status"], "unavailable")
        self.assertEqual(out["blocked"], [{"id": "pool-review", "causes": ["cooldown"]}])
        self.assertEqual(out["next_retry_at"], cooldown_mod.format_timestamp(t2))
        self.assertEqual([c["providerInstanceId"] for c in out["cooldowns"]], ["acc-2", "acc-3", "acc-1"])

        # Same attempt carrying --unavailable for all 3 cooled-down accounts still reports next_retry_at.
        out_with_unavail = select_team.select(
            self.config,
            make_args(
                role="reviewer",
                name=("pool-review",),
                unavailable=[("acc-1", "model-a"), ("acc-2", "model-a"), ("acc-3", "model-a")],
            ),
            entries,
            now=base,
        )
        self.assertEqual(out_with_unavail["status"], "unavailable")
        self.assertEqual(out_with_unavail["next_retry_at"], cooldown_mod.format_timestamp(t2))

        # Inactive acc-2 must not be suggested as next_retry_at; acc-3 (t3) is the earliest active retry.
        cfg_inactive = copy.deepcopy(self.config)
        cfg_inactive["accounts"]["acc-2"]["active"] = False
        out_inactive = select_team.select(cfg_inactive, make_args(role="reviewer", name=("pool-review",)), entries, now=base)
        self.assertEqual(out_inactive["next_retry_at"], cooldown_mod.format_timestamp(t3))
        self.assertEqual([c["providerInstanceId"] for c in out_inactive["cooldowns"]], ["acc-3", "acc-1"])

        # Unnamed role skips fully cooled-down pool-review and selects other-review.
        unnamed = select_team.select(self.config, make_args(role="reviewer"), entries, now=base)
        self.assertEqual(unnamed["status"], "selected")
        self.assertEqual([c["id"] for c in unnamed["candidates"]], ["other-review"])

    def test_timezones_boundaries_estimated_merge_clear_and_priority_recovery(self):
        base = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)
        # +09:00 converted to UTC Z.
        rec = cooldown_mod.record_cooldown(
            self.roster, "acc-1", "model-a", until="2026-12-18T21:30:00+09:00", now=base
        )
        self.assertEqual(rec["until"], "2026-12-18T12:30:00Z")
        self.assertEqual(rec["source"], "reset")

        # Subsequent estimated set cannot downgrade a confirmed reset time.
        rec_est = cooldown_mod.record_cooldown(self.roster, "acc-1", "model-a", now=base)
        self.assertEqual(rec_est["until"], "2026-12-18T12:30:00Z")
        self.assertEqual(rec_est["source"], "reset")

        # Earlier confirmed reset cannot shorten a later confirmed reset.
        rec_earlier = cooldown_mod.record_cooldown(
            self.roster, "acc-1", "model-a", until="2026-12-18T11:00:00Z", now=base
        )
        self.assertEqual(rec_earlier["until"], "2026-12-18T12:30:00Z")

        # Estimated default is 5 minutes, and confirmed overrides estimated even if shorter.
        est_acc2 = cooldown_mod.record_cooldown(self.roster, "acc-2", "model-a", now=base)
        self.assertEqual(est_acc2["until"], "2026-12-18T10:05:00Z")
        self.assertEqual(est_acc2["source"], "estimated")
        conf_acc2 = cooldown_mod.record_cooldown(self.roster, "acc-2", "model-a", retry_after=120, now=base)
        self.assertEqual(conf_acc2["until"], "2026-12-18T10:02:00Z")
        self.assertEqual(conf_acc2["source"], "retry_after")

        state_path = cooldown_mod.state_path_for(self.roster)
        all_entries = cooldown_mod.load_cooldowns(state_path)
        # 1 second before acc-1 reset -> acc-2 already expired (10:02), so acc-2 is selected.
        before_reset = datetime(2026, 12, 18, 12, 29, 59, tzinfo=timezone.utc)
        res_before = select_team.select(self.config, make_args(role="reviewer", name=("pool-review",)), all_entries, now=before_reset)
        self.assertEqual(res_before["candidates"][0]["target"]["providerInstanceId"], "acc-2")

        # Exact boundary now == until -> acc-1 automatically returns to priority #1.
        at_reset = datetime(2026, 12, 18, 12, 30, 0, tzinfo=timezone.utc)
        res_at = select_team.select(self.config, make_args(role="reviewer", name=("pool-review",)), all_entries, now=at_reset)
        self.assertEqual(res_at["candidates"][0]["target"]["providerInstanceId"], "acc-1")

        # Manual clear releases acc-1 early; clearing missing entry still succeeds.
        cleared = cooldown_mod.clear_cooldown(self.roster, "acc-1", "model-a", now=base)
        self.assertIs(cleared["removed"], True)
        cleared_again = cooldown_mod.clear_cooldown(self.roster, "acc-1", "model-a", now=base)
        self.assertIs(cleared_again["removed"], False)
        entries_after = cooldown_mod.load_cooldowns(state_path, now=base)
        res_cleared = select_team.select(self.config, make_args(role="reviewer", name=("pool-review",)), entries_after, now=base)
        self.assertEqual(res_cleared["candidates"][0]["target"]["providerInstanceId"], "acc-1")

    def test_cooldown_cli_rejects_bad_timestamps_and_flags(self):
        self.cooldown_cli("set", "acc-1", "model-a", "--until", "2026-12-18T12:00:00", status="invalid")
        self.cooldown_cli("set", "acc-1", "model-a", "--until", "2020-01-01T00:00:00Z", status="invalid")
        self.cooldown_cli("set", "acc-1", "model-a", "--retry-after", "0", status="invalid")
        self.cooldown_cli("set", "acc-1", "model-a", "--retry-after", "-10", status="invalid")
        self.cooldown_cli("set", "acc-1", status="invalid")
        self.cooldown_cli("set", "acc-1", "model-a", "--account-wide", status="invalid")
        self.cooldown_cli("set", "unknown-acc", "model-a", status="invalid")
        self.cooldown_cli("clear", "acc-1", status="invalid")
        self.cooldown_cli("clear", "acc-1", "model-a", "--account-wide", status="invalid")

    def test_council_and_reserve_reviewer_with_multi_accounts_and_reassignment(self):
        # One multi-account profile with 3 accounts occupies only 1 council seat.
        only_pool = copy.deepcopy(self.config)
        del only_pool["profiles"]["other-review"]
        self.save(only_pool)
        self.select_cli("--role", "council", "--count", "2", status="unavailable")

        # Overlapping multi-account lists: p1=[acc-1, acc-2], p2=[acc-1] -> reassigns p1 to acc-2!
        overlap = {
            "version": 1,
            "accounts": {"acc-1": {}, "acc-2": {}, "acc-3": {}},
            "families": {"fam-a": ["model-a"]},
            "profiles": {
                "p1": {"accounts": ["acc-1", "acc-2"], "model": "model-a", "options": {"tier": "high"}, "roles": {"reviewer": 1}},
                "p2": {"accounts": ["acc-1"], "model": "model-a", "options": {"tier": "max"}, "roles": {"reviewer": 2}},
            },
        }
        self.save(overlap)
        panel = self.select_cli("--role", "council", "--count", "2")
        self.assertEqual(
            [(c["id"], c["target"]["providerInstanceId"]) for c in panel["candidates"]],
            [("p1", "acc-2"), ("p2", "acc-1")],
        )

        # If p1 is pinned to acc-1, p1 MUST NOT be reassigned; 2-seat council cannot form.
        self.select_cli(
            "--role", "council", "--count", "2", "--name", "p1", "--name", "p2",
            "--pin-account", "p1", "acc-1",
            status="unavailable",
        )

        # When acc-2 is cooling down, council fails now and reports next_retry_at = acc-2 expiry.
        base = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)
        t_acc2 = base + timedelta(minutes=45)
        cooldown_mod.record_cooldown(self.roster, "acc-2", "model-a", until=t_acc2.isoformat(), now=base)
        entries = cooldown_mod.load_cooldowns(cooldown_mod.state_path_for(self.roster), now=base)
        blocked_panel = select_team.select(overlap, make_args(role="council", count=2), entries, now=base)
        self.assertEqual(blocked_panel["status"], "unavailable")
        self.assertEqual(blocked_panel["next_retry_at"], cooldown_mod.format_timestamp(t_acc2))

        # Reserve reviewer + cross-family when reviewer cools down at +1h and only compatible worker at +2h.
        self.save(self.config)
        t_rev = base + timedelta(hours=1)
        t_work = base + timedelta(hours=2)
        cooldown_mod.record_cooldown(self.roster, "acc-1", "model-a", until=t_rev.isoformat(), now=base)
        cooldown_mod.record_cooldown(self.roster, "acc-2", "model-a", until=t_rev.isoformat(), now=base)
        cooldown_mod.record_cooldown(self.roster, "acc-3", "model-a", until=t_rev.isoformat(), now=base)
        cooldown_mod.record_cooldown(self.roster, "other-acc", "model-b", until=t_work.isoformat(), now=base)
        entries2 = cooldown_mod.load_cooldowns(cooldown_mod.state_path_for(self.roster), now=base)
        res_both = select_team.select(
            self.config,
            make_args(role="worker", reserve_reviewer="pool-review"),
            entries2,
            now=base,
        )
        self.assertEqual(res_both["status"], "unavailable")
        self.assertEqual(res_both["next_retry_at"], cooldown_mod.format_timestamp(t_work))
        self.assertNotIn("excluded", res_both)

        # When family constraint alone prevents selection even without cooldowns, omit next_retry_at.
        res_impossible = select_team.select(
            self.config,
            make_args(role="reviewer", name=("pool-review",), cross_family=True, writer_model=("model-a",)),
            entries2,
            now=base,
        )
        self.assertEqual(res_impossible["status"], "unavailable")
        self.assertNotIn("next_retry_at", res_impossible)

    def test_pin_account_selects_pinned_account_and_never_falls_back(self):
        # Pin to acc-2 even though acc-1 is healthy.
        pinned = self.select_cli(
            "--role", "reviewer", "--name", "pool-review", "--pin-account", "pool-review", "acc-2"
        )
        self.assertEqual(pinned["candidates"][0]["target"]["providerInstanceId"], "acc-2")

        # Cool down acc-2 -> pinned request MUST return unavailable (no fallback to acc-1/acc-3).
        self.cooldown_cli("set", "acc-2", "model-a", "--retry-after", "1800")
        blocked = self.select_cli(
            "--role", "reviewer", "--name", "pool-review", "--pin-account", "pool-review", "acc-2",
            status="unavailable",
        )
        self.assertEqual(blocked["blocked"], [{"id": "pool-review", "causes": ["cooldown"]}])
        self.assertIn("next_retry_at", blocked)
        self.assertEqual([c["providerInstanceId"] for c in blocked["cooldowns"]], ["acc-2"])

        # Reserve reviewer with --pin-account.
        reserved = self.select_cli(
            "--role", "worker", "--reserve-reviewer", "pool-review", "--pin-account", "pool-review", "acc-3"
        )
        self.assertEqual(reserved["reserved_reviewer"]["target"]["providerInstanceId"], "acc-3")

        # Invalid pin usages fail closed.
        self.select_cli("--role", "reviewer", "--pin-account", "pool-review", "acc-1", status="invalid")
        self.select_cli("--role", "reviewer", "--name", "풀리뷰", "--pin-account", "pool-review", "acc-1", status="invalid")
        self.select_cli("--role", "reviewer", "--name", "pool-review", "--pin-account", "pool-review", "other-acc", status="invalid")
        self.select_cli(
            "--role", "reviewer", "--name", "pool-review",
            "--pin-account", "pool-review", "acc-1", "--pin-account", "pool-review", "acc-3",
            status="invalid",
        )
        self.select_cli("--list", "--pin-account", "pool-review", "acc-1", status="invalid")

    def test_state_files_are_isolated_per_roster_path_even_in_same_directory(self):
        roster_a = self.home / "chosen.json"
        roster_b = self.home / "other.json"
        default_roster = self.home / ".config/team-lead/roster.json"
        self.save(path=roster_a)
        self.save(path=roster_b)
        self.save(path=default_roster)

        # Record cooldown only on roster_a.
        self.run_cli(COOLDOWN, "--roster", str(roster_a), "set", "acc-1", "model-a", "--retry-after", "3600", explicit=False, expected_rc=0)
        out_a, _ = self.run_cli(SELECTOR, "--roster", str(roster_a), "--role", "reviewer", "--name", "pool-review", explicit=False, expected_rc=0)
        out_b, _ = self.run_cli(SELECTOR, "--roster", str(roster_b), "--role", "reviewer", "--name", "pool-review", explicit=False, expected_rc=0)
        out_default, _ = self.run_cli(SELECTOR, "--role", "reviewer", "--name", "pool-review", explicit=False, expected_rc=0)

        self.assertEqual(out_a["candidates"][0]["target"]["providerInstanceId"], "acc-2")
        self.assertEqual(out_b["candidates"][0]["target"]["providerInstanceId"], "acc-1")
        self.assertEqual(out_default["candidates"][0]["target"]["providerInstanceId"], "acc-1")

        # TEAM_LEAD_ROSTER picks up roster_a's cooldowns.
        env_with_var = dict(self.env, TEAM_LEAD_ROSTER=str(roster_a))
        out_env, _ = self.run_cli(SELECTOR, "--role", "reviewer", "--name", "pool-review", explicit=False, expected_rc=0, env=env_with_var)
        self.assertEqual(out_env["candidates"][0]["target"]["providerInstanceId"], "acc-2")

    def test_selector_and_list_never_create_or_modify_state_or_lock_files(self):
        def snapshot():
            return {
                p.relative_to(self.root): (p.read_bytes() if p.is_file() else None)
                for p in sorted(self.root.rglob("*"))
            }

        # 1. No state file present.
        before_absent = snapshot()
        self.select_cli("--list", status="listed")
        self.select_cli("--role", "reviewer", "--name", "pool-review")
        self.cooldown_cli("list", status="listed")
        self.assertEqual(before_absent, snapshot())

        # 2. Expired entry present in state file -> still never modified or locked by reads.
        state_path = cooldown_mod.state_path_for(self.roster)
        expired_payload = {
            "version": 1,
            "entries": [
                {
                    "providerInstanceId": "acc-1",
                    "model": "model-a",
                    "until": "2020-01-01T00:00:00Z",
                    "source": "reset",
                }
            ],
        }
        state_path.write_text(json.dumps(expired_payload), encoding="utf-8")
        before_expired = snapshot()
        out = self.select_cli("--role", "reviewer", "--name", "pool-review")
        self.assertEqual(out["candidates"][0]["target"]["providerInstanceId"], "acc-1")
        self.select_cli("--list", status="listed")
        self.cooldown_cli("list", status="listed")
        self.assertEqual(before_expired, snapshot())

    def test_concurrent_cooldown_writers_preserve_all_updates(self):
        cfg = copy.deepcopy(self.config)
        for i in range(8):
            cfg["accounts"][f"worker-{i}"] = {"active": True}
        self.save(cfg)

        procs = [
            subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    str(COOLDOWN),
                    "--roster",
                    str(self.roster),
                    "set",
                    f"worker-{i}",
                    f"model-{i}",
                    "--retry-after",
                    "3600",
                ],
                cwd=self.workspace,
                env=self.env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            for i in range(8)
        ]
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=20)
            self.assertEqual(proc.returncode, 0, (stdout, stderr))
            self.assertEqual(json.loads(stdout)["status"], "recorded")

        listed = self.cooldown_cli("list", status="listed")
        keys = {(c["providerInstanceId"], c["model"]) for c in listed["cooldowns"]}
        self.assertEqual(keys, {(f"worker-{i}", f"model-{i}") for i in range(8)})

    def test_corrupted_state_file_fails_closed_without_overwriting(self):
        state_path = cooldown_mod.state_path_for(self.roster)
        bad_contents = [
            "{not valid json",
            json.dumps({"version": 2, "entries": []}),
            json.dumps(
                {
                    "version": 1,
                    "entries": [
                        {"providerInstanceId": "acc-1", "model": "model-a", "until": "2026-12-18T12:00:00", "source": "reset"}
                    ],
                }
            ),
            json.dumps(
                {
                    "version": 1,
                    "entries": [
                        {"providerInstanceId": "acc-1", "model": "model-a", "until": "2026-12-18T12:00:00Z", "source": "reset"},
                        {"providerInstanceId": "acc-1", "model": "model-a", "until": "2026-12-18T13:00:00Z", "source": "reset"},
                    ],
                }
            ),
        ]
        for content in bad_contents:
            with self.subTest(content=content):
                state_path.write_text(content, encoding="utf-8")
                sel_err = self.select_cli("--role", "reviewer", status="invalid")
                self.assertIn(str(state_path), sel_err["reason"])
                set_err = self.cooldown_cli("set", "acc-1", "model-a", "--retry-after", "60", status="invalid")
                self.assertIn(str(state_path), set_err["reason"])
                clr_err = self.cooldown_cli("clear", "acc-1", "model-a", status="invalid")
                self.assertIn(str(state_path), clr_err["reason"])
                self.assertEqual(state_path.read_text(encoding="utf-8"), content)

    def test_named_worker_cross_family_reports_reviewer_cooldown_and_retry_time(self):
        base = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)
        t_rev = base + timedelta(hours=1)
        cooldown_mod.record_cooldown(self.roster, "other-acc", "model-b", until=t_rev.isoformat(), now=base)
        entries = cooldown_mod.load_cooldowns(cooldown_mod.state_path_for(self.roster), now=base)

        out = select_team.select(
            self.config,
            make_args(role="worker", name=("pool-work",), cross_family=True),
            entries,
            now=base,
        )
        self.assertEqual(out["status"], "unavailable")
        self.assertEqual(out["blocked"], [{"id": "pool-work", "causes": ["family_constraint"]}])
        self.assertEqual(out["next_retry_at"], cooldown_mod.format_timestamp(t_rev))
        self.assertEqual([c["providerInstanceId"] for c in out["cooldowns"]], ["other-acc"])

        # After the reviewer cooldown expires, the exact same request succeeds.
        recovered = select_team.select(
            self.config,
            make_args(role="worker", name=("pool-work",), cross_family=True),
            entries,
            now=t_rev,
        )
        self.assertEqual(recovered["status"], "selected")
        self.assertEqual(recovered["candidates"][0]["id"], "pool-work")

    def test_council_reselection_with_pinned_filled_seat_prevents_account_duplication(self):
        overlap = {
            "version": 1,
            "accounts": {"acc-a": {}, "acc-b": {}, "acc-c": {}},
            "families": {"fam-a": ["model-a"]},
            "profiles": {
                "q": {"accounts": ["acc-a", "acc-c"], "model": "model-a", "options": {"tier": "high"}, "roles": {"reviewer": 1}},
                "p": {"accounts": ["acc-a", "acc-b"], "model": "model-a", "options": {"tier": "max"}, "roles": {"reviewer": 2}},
            },
        }
        self.save(overlap)
        first = self.select_cli("--role", "council", "--count", "2")
        self.assertEqual(
            [(c["id"], c["target"]["providerInstanceId"]) for c in first["candidates"]],
            [("q", "acc-a"), ("p", "acc-b")],
        )
        # q succeeded on acc-a; p failed on acc-b. Pinning q to acc-a prevents silently moving q to acc-c.
        self.cooldown_cli("set", "acc-b", "model-a", "--retry-after", "1800")
        reselect = self.select_cli(
            "--role", "council", "--count", "2", "--name", "q", "--name", "p",
            "--pin-account", "q", "acc-a",
            status="unavailable",
        )
        self.assertIn("next_retry_at", reselect)
        self.assertEqual([c["providerInstanceId"] for c in reselect["cooldowns"]], ["acc-b"])

    def test_overflow_timestamps_and_huge_retry_after_return_structured_invalid(self):
        self.cooldown_cli("set", "acc-1", "model-a", "--until", "9999-12-31T23:59:59-01:00", status="invalid")
        self.cooldown_cli("set", "acc-1", "model-a", "--retry-after", "999999999999999", status="invalid")
        state_path = cooldown_mod.state_path_for(self.roster)
        bad = json.dumps(
            {
                "version": 1,
                "entries": [
                    {
                        "providerInstanceId": "acc-1",
                        "model": "model-a",
                        "until": "9999-12-31T23:59:59-01:00",
                        "source": "reset",
                    }
                ],
            }
        )
        state_path.write_text(bad, encoding="utf-8")
        self.select_cli("--role", "reviewer", status="invalid")
        self.cooldown_cli("list", status="invalid")
        self.assertEqual(state_path.read_text(encoding="utf-8"), bad)

    def test_clarify_choices_reflect_currently_available_account(self):
        self.config["profiles"]["other-review"]["aliases"].append("풀리뷰")
        self.save()
        self.cooldown_cli("set", "acc-1", "model-a", "--retry-after", "3600")

        # 1. Ambiguous alias match.
        clarify = self.select_cli("--role", "reviewer", "--name", "풀리뷰", status="clarify")
        by_id = {c["id"]: c for c in clarify["choices"]}
        self.assertEqual(by_id["pool-review"]["target"]["providerInstanceId"], "acc-2")
        self.assertEqual(by_id["pool-review"]["account"], "acc-2")
        self.assertEqual(by_id["pool-review"]["accounts"], ["acc-1", "acc-2", "acc-3"])
        self.assertNotIn("multi_account", by_id["pool-review"])
        self.assertNotIn("multi_account", by_id["other-review"])
        self.assertNotIn("accounts", by_id["other-review"])

        # 2. Partial "NAME setting" suggestion and 3. fuzzy spelling suggestion never leak internal keys.
        for query in ("풀리뷰 xhigh", "풀리븨"):
            with self.subTest(query=query):
                res = self.select_cli("--role", "reviewer", "--name", query, status="clarify")
                self.assertTrue(res["choices"])
                for item in res["choices"]:
                    self.assertNotIn("multi_account", item)
                    if item["id"] == "pool-review":
                        self.assertEqual(item["target"]["providerInstanceId"], "acc-2")
                        self.assertEqual(item["accounts"], ["acc-1", "acc-2", "acc-3"])
                    else:
                        self.assertNotIn("accounts", item)

    def test_council_multiple_named_cooldowns_report_all_blocking_cooldowns(self):
        base = datetime(2026, 12, 18, 10, 0, 0, tzinfo=timezone.utc)
        t1 = base + timedelta(hours=1)
        t2 = base + timedelta(hours=3)
        cooldown_mod.record_cooldown(self.roster, "acc-1", "model-a", until=t1.isoformat(), now=base)
        cooldown_mod.record_cooldown(self.roster, "acc-2", "model-a", until=t1.isoformat(), now=base)
        cooldown_mod.record_cooldown(self.roster, "acc-3", "model-a", until=t1.isoformat(), now=base)
        cooldown_mod.record_cooldown(self.roster, "other-acc", "model-b", until=t2.isoformat(), now=base)
        entries = cooldown_mod.load_cooldowns(cooldown_mod.state_path_for(self.roster), now=base)

        out = select_team.select(
            self.config,
            make_args(role="council", count=2, name=("pool-review", "other-review")),
            entries,
            now=base,
        )
        self.assertEqual(out["status"], "unavailable")
        self.assertEqual(out["next_retry_at"], cooldown_mod.format_timestamp(t2))
        providers = {c["providerInstanceId"] for c in out["cooldowns"]}
        self.assertEqual(providers, {"acc-1", "acc-2", "acc-3", "other-acc"})


if __name__ == "__main__":
    unittest.main()
