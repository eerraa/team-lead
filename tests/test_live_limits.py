"""Verify live usage-based multi-account ranking, exhaustion handling and failover."""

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

sys.path.insert(0, str(SCRIPTS))
import cooldown as cooldown_mod  # noqa: E402
import live_limits  # noqa: E402
import select_team  # noqa: E402


NOW = datetime(2026, 12, 24, 8, 30, 0, tzinfo=timezone.utc)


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


def make_live_account(
    instance_id,
    *,
    five=0,
    week=0,
    five_in=4,
    week_in=100,
    checked_ago=0,
    pool="gemini",
    extra_windows=(),
    limits=True,
):
    if not limits:
        return {"id": f"env:{instance_id}", "driver": "antigravity", "displayName": instance_id, "limits": None}

    def win(suffix, kind, label, used, hours, duration_mins):
        row = {
            "id": f"{pool}-{suffix}",
            "kind": kind,
            "label": label,
            "usedPercent": used,
            "windowDurationMins": duration_mins,
        }
        if hours is not None:
            row["resetsAt"] = cooldown_mod.format_timestamp(NOW + timedelta(hours=hours))
        return row

    return {
        "id": f"env:{instance_id}",
        "driver": "antigravity",
        "displayName": instance_id,
        "limits": {
            "checkedAt": cooldown_mod.format_timestamp(NOW - timedelta(hours=checked_ago)),
            "windows": [
                win("5h", "session", "Session", five, five_in, 300),
                win("weekly", "weekly", "Weekly", week, week_in, 10080),
                *extra_windows,
            ],
        },
    }


class LiveLimitsRankingTests(unittest.TestCase):
    def rank(self, ids, accounts, *, model="gemini-4-neon", family="gemini", now=NOW):
        return live_limits.rank_profile_accounts(ids, model, family, accounts, now)

    def test_equal_weekly_use_picks_sooner_reset_and_matches_drain_formula(self):
        accounts = [
            make_live_account("late", week=50, week_in=150),
            make_live_account("soon", week=50, week_in=30),
        ]
        ordered, _ = self.rank(["late", "soon"], accounts)
        self.assertEqual(ordered, ["soon", "late"])

        _, evals = self.rank(["a"], [make_live_account("a", week=49, week_in=100)])
        self.assertAlmostEqual(evals["a"]["drain"], 0.5, places=4)

    def test_unstarted_week_wins_with_sliding_reset_or_missing_clock(self):
        busy = make_live_account("busy", week=10, week_in=60)
        sliding = make_live_account("sliding", week=0, week_in=168)
        noclock = make_live_account("noclock", week=0, week_in=None)
        running = make_live_account("running", week=0, week_in=167)

        ordered1, evals1 = self.rank(["busy", "sliding"], [busy, sliding])
        self.assertEqual(ordered1[0], "sliding")
        self.assertFalse(evals1["sliding"]["weekly"]["started"])
        self.assertAlmostEqual(evals1["sliding"]["drain"], 99.0, places=4)

        ordered2, evals2 = self.rank(["busy", "noclock"], [busy, noclock])
        self.assertEqual(ordered2[0], "noclock")
        self.assertFalse(evals2["noclock"]["weekly"]["started"])

        _, evals3 = self.rank(["running"], [running])
        self.assertTrue(evals3["running"]["weekly"]["started"])

    def test_five_hour_penalties_match_80_85_90_steps(self):
        ratios = []
        _, base_evals = self.rank(["a"], [make_live_account("a", five=0, week=49)])
        base = base_evals["a"]["drain"]
        for five in (79, 80, 85, 90):
            _, evals = self.rank(["a"], [make_live_account("a", five=five, week=49)])
            ratios.append(round(evals["a"]["drain"] / base, 2))
        self.assertEqual(ratios, [1.0, 0.85, 0.7, 0.5])

    def test_nearly_spent_week_and_hot_five_hour_are_last_resort_not_forbidden(self):
        nearly = make_live_account("nearly", week=91, week_in=1)
        hot = make_live_account("hot", five=92, week=10, week_in=5)
        ok = make_live_account("ok", week=60, week_in=160)

        ordered, evals = self.rank(["nearly", "hot", "ok"], [nearly, hot, ok])
        self.assertEqual(ordered, ["ok", "hot", "nearly"])
        self.assertTrue(evals["nearly"]["usable"])
        self.assertTrue(evals["hot"]["usable"])

    def test_exhausted_accounts_are_marked_unusable_and_recovery_waits_for_both(self):
        week_spent = make_live_account("w", week=99.3, week_in=0.5)
        five_spent = make_live_account("f", five=100, five_in=2)
        both_spent = make_live_account("b", five=100, five_in=1, week=100, week_in=50)
        _, evals = self.rank(["w", "f", "b"], [week_spent, five_spent, both_spent])
        self.assertFalse(evals["w"]["usable"])
        self.assertEqual(evals["w"]["reason"], "weekly_exhausted")
        self.assertFalse(evals["f"]["usable"])
        self.assertEqual(evals["f"]["reason"], "session_exhausted")
        self.assertFalse(evals["b"]["usable"])
        self.assertEqual(evals["b"]["recovery_at"], NOW + timedelta(hours=50))

    def test_past_reset_counts_as_unused(self):
        stale_exhausted = make_live_account("a", week=100, week_in=-1, checked_ago=2)
        ordered, evals = self.rank(["a"], [stale_exhausted])
        self.assertEqual(ordered, ["a"])
        self.assertTrue(evals["a"]["usable"])
        self.assertEqual(evals["a"]["weekly"]["used"], 0.0)
        self.assertFalse(evals["a"]["weekly"]["started"])

    def test_pool_matching_handles_native_third_party_unknown_and_single_pool(self):
        third_party = [
            {
                "id": "3p-5h",
                "kind": "session",
                "label": "Claude and GPT session",
                "usedPercent": 10,
                "resetsAt": cooldown_mod.format_timestamp(NOW + timedelta(hours=3)),
                "windowDurationMins": 300,
            },
            {
                "id": "3p-weekly",
                "kind": "weekly",
                "label": "Claude and GPT weekly",
                "usedPercent": 40,
                "resetsAt": cooldown_mod.format_timestamp(NOW + timedelta(hours=40)),
                "windowDurationMins": 10080,
            },
        ]
        acct = make_live_account("antigravity", week=99.5, extra_windows=third_party)

        _, gem_evals = self.rank(["antigravity"], [acct], model="gemini-4-neon", family="gemini")
        self.assertFalse(gem_evals["antigravity"]["usable"])

        _, claude_evals = self.rank(["antigravity"], [acct], model="claude-opus-5-5", family="claude")
        self.assertTrue(claude_evals["antigravity"]["usable"])
        self.assertEqual(claude_evals["antigravity"]["weekly"]["used"], 40.0)

        _, gpt_evals = self.rank(["antigravity"], [acct], model="gpt-6", family="unknown")
        self.assertTrue(gpt_evals["antigravity"]["usable"])

        _, mystery_evals = self.rank(["antigravity"], [acct], model="mystery", family="unknown")
        self.assertEqual(mystery_evals, {})

    def test_missing_limit_info_ranks_after_known_usable_and_before_exhausted(self):
        accounts = [
            make_live_account("a1", week=99.9),
            make_live_account("a2", limits=False),
            make_live_account("a3", week=60, week_in=80),
        ]
        ordered, evals = self.rank(["a1", "a2", "a3", "a4"], accounts)
        self.assertEqual(ordered, ["a3", "a2", "a4", "a1"])
        self.assertNotIn("a2", evals)
        self.assertNotIn("a4", evals)


class LiveLimitsSelectorIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.workspace = self.root / "work"
        self.home.mkdir()
        self.workspace.mkdir()
        self.roster = self.home / "roster.json"
        self.limits_file = self.root / "limits.json"
        self.fake_t3 = self.root / "fake_t3.py"
        self.fake_t3.write_text(
            "import pathlib, sys\n"
            "data = pathlib.Path(sys.argv[0]).with_name('limits.json').read_text(encoding='utf-8')\n"
            "if data == 'FAIL': sys.exit(1)\n"
            "print(data)\n",
            encoding="utf-8",
        )
        self.env = os.environ.copy()
        self.env.pop("TEAM_LEAD_ROSTER", None)
        self.env.pop("TEAM_LEAD_LIVE_LIMITS", None)
        self.env.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            TEAM_LEAD_T3_CLI=str(self.fake_t3),
            PYTHONIOENCODING="utf-8",
        )
        self.config = {
            "version": 1,
            "accounts": {
                "antigravity": {"active": True},
                "antigravity_2": {"active": True},
                "antigravity_3": {"active": True},
                "antigravity_4": {"active": True},
                "antigravity_5": {"active": True},
                "antigravity_6": {"active": True},
                "other": {"active": True},
            },
            "families": {
                "gemini": ["gemini-4-neon"],
                "other": ["other-model"],
            },
            "profiles": {
                "neon-work": {
                    "accounts": [
                        "antigravity",
                        "antigravity_2",
                        "antigravity_3",
                        "antigravity_4",
                        "antigravity_5",
                        "antigravity_6",
                    ],
                    "model": "gemini-4-neon",
                    "options": {"thought_level": "medium"},
                    "roles": {"worker": 1, "research": 1},
                    "aliases": ["네온"],
                },
                "neon-review": {
                    "accounts": [
                        "antigravity",
                        "antigravity_2",
                        "antigravity_3",
                        "antigravity_4",
                        "antigravity_5",
                        "antigravity_6",
                    ],
                    "model": "gemini-4-neon",
                    "options": {"thought_level": "high"},
                    "roles": {"reviewer": 1},
                    "aliases": ["네온"],
                },
                "other-review": {
                    "account": "other",
                    "model": "other-model",
                    "options": {},
                    "roles": {"reviewer": 2},
                },
            },
        }
        self.save_roster()

    def save_roster(self, payload=None):
        self.roster.write_text(
            json.dumps(self.config if payload is None else payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def save_limits(self, accounts):
        if accounts == "FAIL":
            self.limits_file.write_text("FAIL", encoding="utf-8")
        else:
            self.limits_file.write_text(json.dumps({"accounts": accounts}), encoding="utf-8")

    def run_cli(self, script, *args, expected_rc=0, env=None):
        proc = subprocess.run(
            [sys.executable, "-B", str(script), "--roster", str(self.roster), *args],
            cwd=self.workspace,
            env=env or self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, expected_rc, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def test_select_and_failover_follow_live_priority_and_skip_exhausted(self):
        # Realistic 6-account snapshot: #6 unstarted (top), #5 > #4 > #1, #2 & #3 exhausted.
        live = [
            make_live_account("antigravity", week=17, week_in=125, five=5),
            make_live_account("antigravity_2", week=99.85, week_in=8.4),
            make_live_account("antigravity_3", week=99.94, week_in=24),
            make_live_account("antigravity_4", week=64.6, week_in=48),
            make_live_account("antigravity_5", week=39.2, week_in=77, five=6),
            make_live_account("antigravity_6", week=0, week_in=168),
        ]

        # 1. Picks #6 first (unstarted week).
        first = select_team.select(self.config, make_args(role="worker", name=("네온",)), (), now=NOW, live_limits=live)
        self.assertEqual(first["candidates"][0]["target"]["providerInstanceId"], "antigravity_6")

        # 2. #6 hits a rate limit faster than cache refresh -> cooldown switches to #5 (not #1/#2/#3!).
        cooldown_mod.record_cooldown(self.roster, "antigravity_6", "gemini-4-neon", retry_after=300, now=NOW)
        entries = cooldown_mod.load_cooldowns(cooldown_mod.state_path_for(self.roster), now=NOW)
        second = select_team.select(
            self.config, make_args(role="worker", name=("네온",)), entries, now=NOW, live_limits=live
        )
        self.assertEqual(second["candidates"][0]["target"]["providerInstanceId"], "antigravity_5")

        # 3. Same-attempt --unavailable on #5 switches to #4, then #1, skipping exhausted #2/#3.
        third = select_team.select(
            self.config,
            make_args(role="worker", name=("네온",), unavailable=[("antigravity_5", "gemini-4-neon")]),
            entries,
            now=NOW,
            live_limits=live,
        )
        self.assertEqual(third["candidates"][0]["target"]["providerInstanceId"], "antigravity_4")

        fourth = select_team.select(
            self.config,
            make_args(
                role="worker",
                name=("네온",),
                unavailable=[("antigravity_5", "gemini-4-neon"), ("antigravity_4", "gemini-4-neon")],
            ),
            entries,
            now=NOW,
            live_limits=live,
        )
        self.assertEqual(fourth["candidates"][0]["target"]["providerInstanceId"], "antigravity")

        # 4. --list shows live priority order, usage metadata, and live_limit cooldown on exhausted accounts.
        listed = select_team.select(self.config, make_args(list_mode=True), entries, now=NOW, live_limits=live)
        neon_row = next(row for row in listed["agents"] if row["id"] == "neon-work")
        self.assertEqual(neon_row["account"], "antigravity_5")
        self.assertEqual(
            [a["id"] for a in neon_row["accounts"]],
            ["antigravity_6", "antigravity_5", "antigravity_4", "antigravity", "antigravity_2", "antigravity_3"],
        )
        by_acct = {a["id"]: a for a in neon_row["accounts"]}
        self.assertFalse(by_acct["antigravity_6"]["available"])
        self.assertEqual(by_acct["antigravity_6"]["cooldown"]["source"], "retry_after")
        self.assertTrue(by_acct["antigravity_5"]["available"])
        self.assertIn("score", by_acct["antigravity_6"]["usage"])
        self.assertNotIn("drain", by_acct["antigravity_6"]["usage"])
        self.assertEqual(by_acct["antigravity_6"]["usage"]["score"], 99.0)
        self.assertFalse(by_acct["antigravity_2"]["available"])
        self.assertEqual(by_acct["antigravity_2"]["cooldown"]["source"], "live_limit")
        self.assertEqual(by_acct["antigravity_2"]["usage"]["reason"], "weekly_exhausted")

    def test_all_exhausted_reports_earliest_next_retry_across_live_and_persisted_cooldowns(self):
        live = [
            make_live_account("antigravity", week=99.5, week_in=10),
            make_live_account("antigravity_2", week=99.8, week_in=2),
            make_live_account("antigravity_3", week=99.9, week_in=6),
            make_live_account("antigravity_4", week=99.5, week_in=12),
            make_live_account("antigravity_5", week=99.5, week_in=14),
            make_live_account("antigravity_6", week=10, week_in=80),
        ]
        # #6 has a 3-hour persisted cooldown; #2 resets in 2 hours -> earliest is #2 (+2h).
        cooldown_mod.record_cooldown(self.roster, "antigravity_6", "gemini-4-neon", retry_after=3 * 3600, now=NOW)
        entries = cooldown_mod.load_cooldowns(cooldown_mod.state_path_for(self.roster), now=NOW)

        out = select_team.select(
            self.config, make_args(role="worker", name=("neon-work",)), entries, now=NOW, live_limits=live
        )
        self.assertEqual(out["status"], "unavailable")
        self.assertEqual(out["blocked"], [{"id": "neon-work", "causes": ["cooldown"]}])
        self.assertEqual(out["next_retry_at"], cooldown_mod.format_timestamp(NOW + timedelta(hours=2)))
        self.assertEqual(out["cooldowns"][0]["providerInstanceId"], "antigravity_2")
        self.assertEqual(out["cooldowns"][0]["source"], "live_limit")

        # If #2 is inactive, earliest active recovery becomes #6 (+3h).
        cfg_inactive = copy.deepcopy(self.config)
        cfg_inactive["accounts"]["antigravity_2"]["active"] = False
        out_inactive = select_team.select(
            cfg_inactive, make_args(role="worker", name=("neon-work",)), entries, now=NOW, live_limits=live
        )
        self.assertEqual(out_inactive["next_retry_at"], cooldown_mod.format_timestamp(NOW + timedelta(hours=3)))
        self.assertNotIn("antigravity_2", [c["providerInstanceId"] for c in out_inactive["cooldowns"]])

        # Pure live exhaustion (no persisted cooldown file) still computes next_retry_at.
        all_live = [
            make_live_account(a, week=99.5, week_in=h)
            for a, h in [
                ("antigravity", 10),
                ("antigravity_2", 4),
                ("antigravity_3", 6),
                ("antigravity_4", 8),
                ("antigravity_5", 12),
                ("antigravity_6", 14),
            ]
        ]
        out_pure = select_team.select(
            self.config, make_args(role="worker", name=("neon-work",)), (), now=NOW, live_limits=all_live
        )
        self.assertEqual(out_pure["status"], "unavailable")
        self.assertEqual(out_pure["next_retry_at"], cooldown_mod.format_timestamp(NOW + timedelta(hours=4)))

    def test_pin_account_respects_live_exhaustion_without_fallback(self):
        live = [
            make_live_account("antigravity", week=10, week_in=80),
            make_live_account("antigravity_2", week=99.9, week_in=5),
            make_live_account("antigravity_3", week=0, week_in=168),
            make_live_account("antigravity_4", week=0, week_in=168),
            make_live_account("antigravity_5", week=0, week_in=168),
            make_live_account("antigravity_6", week=0, week_in=168),
        ]
        ok = select_team.select(
            self.config,
            make_args(role="worker", name=("neon-work",), pin_account=[("neon-work", "antigravity")]),
            (),
            now=NOW,
            live_limits=live,
        )
        self.assertEqual(ok["candidates"][0]["target"]["providerInstanceId"], "antigravity")

        blocked = select_team.select(
            self.config,
            make_args(role="worker", name=("neon-work",), pin_account=[("neon-work", "antigravity_2")]),
            (),
            now=NOW,
            live_limits=live,
        )
        self.assertEqual(blocked["status"], "unavailable")
        self.assertEqual(blocked["next_retry_at"], cooldown_mod.format_timestamp(NOW + timedelta(hours=5)))

    def test_council_distributes_overlapping_pool_accounts_by_live_priority(self):
        cfg = copy.deepcopy(self.config)
        del cfg["profiles"]["other-review"]
        cfg["profiles"]["neon-review-2"] = {
            "accounts": ["antigravity", "antigravity_2", "antigravity_3", "antigravity_4", "antigravity_5", "antigravity_6"],
            "model": "gemini-4-neon",
            "options": {"thought_level": "xhigh"},
            "roles": {"reviewer": 2},
        }
        live = [
            make_live_account("antigravity", week=70, week_in=120),
            make_live_account("antigravity_2", week=99.5, week_in=6),
            make_live_account("antigravity_3", week=99.5, week_in=10),
            make_live_account("antigravity_4", week=50, week_in=60),
            make_live_account("antigravity_5", week=20, week_in=40),
            make_live_account("antigravity_6", week=0, week_in=168),
        ]
        panel = select_team.select(cfg, make_args(role="council", count=2), (), now=NOW, live_limits=live)
        self.assertEqual(panel["status"], "selected")
        self.assertEqual(
            [(c["id"], c["target"]["providerInstanceId"]) for c in panel["candidates"]],
            [("neon-review", "antigravity_6"), ("neon-review-2", "antigravity_5")],
        )

    def test_subprocess_cli_uses_fake_t3_fails_open_and_stays_read_only(self):
        # Use future timestamps relative to real UTC now so subprocess CLI sees them active.
        now_real = cooldown_mod.utc_now()
        def real_acct(acct, week, hours):
            return {
                "id": f"env:{acct}",
                "driver": "antigravity",
                "displayName": acct,
                "limits": {
                    "checkedAt": cooldown_mod.format_timestamp(now_real),
                    "windows": [
                        {
                            "id": "gemini-5h",
                            "kind": "session",
                            "label": "Session",
                            "usedPercent": 0,
                            "resetsAt": cooldown_mod.format_timestamp(now_real + timedelta(hours=5)),
                            "windowDurationMins": 300,
                        },
                        {
                            "id": "gemini-weekly",
                            "kind": "weekly",
                            "label": "Weekly",
                            "usedPercent": week,
                            "resetsAt": cooldown_mod.format_timestamp(now_real + timedelta(hours=hours)),
                            "windowDurationMins": 10080,
                        },
                    ],
                },
            }

        self.save_limits(
            [
                real_acct("antigravity", 99.9, 6),
                real_acct("antigravity_2", 99.9, 8),
                real_acct("antigravity_3", 80, 120),
                real_acct("antigravity_4", 40, 120),
                real_acct("antigravity_5", 20, 40),
                real_acct("antigravity_6", 0, 168),
            ]
        )

        def snapshot():
            return {
                p.relative_to(self.home): (p.read_bytes() if p.is_file() else None)
                for p in sorted(self.home.rglob("*"))
            }

        before = snapshot()
        picked = self.run_cli(SELECTOR, "--role", "worker", "--name", "네온")
        self.assertEqual(picked["candidates"][0]["target"]["providerInstanceId"], "antigravity_6")
        self.assertEqual(before, snapshot())

        # Cooldown #6 -> CLI switches to #5 (highest remaining drain).
        self.run_cli(COOLDOWN, "set", "antigravity_6", "gemini-4-neon", "--retry-after", "600")
        picked2 = self.run_cli(SELECTOR, "--role", "worker", "--name", "네온")
        self.assertEqual(picked2["candidates"][0]["target"]["providerInstanceId"], "antigravity_5")

        # TEAM_LEAD_LIVE_LIMITS=0 falls back to static roster order (antigravity).
        disabled_env = dict(self.env, TEAM_LEAD_LIVE_LIMITS="0")
        static_pick = self.run_cli(SELECTOR, "--role", "worker", "--name", "네온", env=disabled_env)
        self.assertEqual(static_pick["candidates"][0]["target"]["providerInstanceId"], "antigravity")

        # CLI failure fails open to static roster order.
        self.save_limits("FAIL")
        failopen = self.run_cli(SELECTOR, "--role", "worker", "--name", "네온")
        self.assertEqual(failopen["candidates"][0]["target"]["providerInstanceId"], "antigravity")


class AllAccountsModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.workspace = self.root / "work"
        self.home.mkdir()
        self.workspace.mkdir()
        self.roster = self.home / "roster.json"
        self.settings_file = self.root / "settings.json"
        self.limits_file = self.root / "limits.json"
        self.fake_t3 = self.root / "fake_t3.py"
        self.fake_t3.write_text(
            "import pathlib, sys\n"
            "p = pathlib.Path(sys.argv[0]).with_name('limits.json')\n"
            "if not p.exists(): sys.exit(1)\n"
            "print(p.read_text(encoding='utf-8'))\n",
            encoding="utf-8",
        )
        self.env = os.environ.copy()
        self.env.pop("TEAM_LEAD_ROSTER", None)
        self.env.pop("TEAM_LEAD_LIVE_LIMITS", None)
        self.env.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            XDG_CONFIG_HOME=str(self.home / ".config"),
            TEAM_LEAD_T3_CLI=str(self.fake_t3),
            TEAM_LEAD_T3_SETTINGS=str(self.settings_file),
            PYTHONIOENCODING="utf-8",
        )
        self.config = {
            "version": 1,
            "accounts": {
                "codex": {"active": True},
                "antigravity": {"active": True},
            },
            "families": {
                "gemini": ["gemini-4-neon"],
                "gpt": ["gpt-6.3-astra"],
            },
            "profiles": {
                "neon-all": {
                    "driver": "antigravity",
                    "accounts": "all",
                    "model": "gemini-4-neon",
                    "options": {"thought_level": "medium"},
                    "roles": {"worker": 1},
                    "aliases": ["네온"],
                },
                "neon-explicit": {
                    "accounts": ["antigravity"],
                    "model": "gemini-4-neon",
                    "options": {"thought_level": "high"},
                    "roles": {"reviewer": 1},
                    "aliases": ["수동네온"],
                },
                "astra-work": {
                    "account": "codex",
                    "model": "gpt-6.3-astra",
                    "options": {"reasoningEffort": "medium"},
                    "roles": {"worker": 2},
                },
            },
        }
        self.save_roster()

    def save_roster(self, payload=None):
        self.roster.write_text(
            json.dumps(self.config if payload is None else payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def save_settings(self, provider_instances):
        self.settings_file.write_text(
            json.dumps({"providerInstances": provider_instances}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def save_limits(self, accounts):
        self.limits_file.write_text(json.dumps({"accounts": accounts}), encoding="utf-8")

    def run_cli(self, script, *args, expected_rc=0, env=None):
        proc = subprocess.run(
            [sys.executable, "-B", str(script), "--roster", str(self.roster), *args],
            cwd=self.workspace,
            env=env or self.env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        self.assertEqual(proc.returncode, expected_rc, (proc.stdout, proc.stderr))
        return json.loads(proc.stdout)

    def _real_acct(self, acct, week, hours, *, driver="antigravity", source_label=None):
        now_real = cooldown_mod.utc_now()
        return {
            "id": f"env:{acct}",
            "driver": driver,
            "displayName": acct,
            "sourceLabel": source_label,
            "limits": {
                "checkedAt": cooldown_mod.format_timestamp(now_real),
                "windows": [
                    {
                        "id": "gemini-5h",
                        "kind": "session",
                        "label": "Session",
                        "usedPercent": 0,
                        "resetsAt": cooldown_mod.format_timestamp(now_real + timedelta(hours=5)),
                        "windowDurationMins": 300,
                    },
                    {
                        "id": "gemini-weekly",
                        "kind": "weekly",
                        "label": "Weekly",
                        "usedPercent": week,
                        "resetsAt": cooldown_mod.format_timestamp(now_real + timedelta(hours=hours)),
                        "windowDurationMins": 10080,
                    },
                ],
            },
        }

    def test_invalid_all_and_driver_declarations_fail_closed(self):
        cases = {
            "all_without_driver": lambda p: p.pop("driver"),
            "all_blank_driver": lambda p: p.update(driver=" "),
            "driver_with_explicit_list": lambda p: p.update(accounts=["antigravity"]),
            "driver_with_single_account": lambda p: (p.pop("accounts"), p.update(account="antigravity")),
            "account_and_accounts_all": lambda p: p.update(account="antigravity"),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                broken = copy.deepcopy(self.config)
                mutate(broken["profiles"]["neon-all"])
                self.save_roster(broken)
                out = self.run_cli(SELECTOR, "--list", expected_rc=2)
                self.assertEqual(out["status"], "invalid")

    def test_all_mode_discovers_new_accounts_respects_disables_and_coexists_with_explicit(self):
        self.save_settings(
            {
                "codex": {"driver": "codex", "enabled": True},
                "antigravity": {"driver": "antigravity", "enabled": True},
                "antigravity_2": {"driver": "antigravity", "enabled": False},
                "antigravity_7": {"driver": "antigravity", "enabled": True},
            }
        )
        self.save_limits(
            [
                self._real_acct("antigravity", 60, 100),
                self._real_acct("antigravity_2", 0, 168),  # Disabled in T3 settings -> must stay excluded!
                self._real_acct("antigravity_7", 0, 168),  # Newly added in T3 settings -> auto-discovered!
            ]
        )

        # 1. neon-all automatically picks antigravity_7 without listing it in roster.json.
        picked = self.run_cli(SELECTOR, "--role", "worker", "--name", "네온")
        self.assertEqual(picked["candidates"][0]["target"]["providerInstanceId"], "antigravity_7")

        # 2. Explicit profile still uses only its explicitly listed account.
        manual = self.run_cli(SELECTOR, "--role", "reviewer", "--name", "수동네온")
        self.assertEqual(manual["candidates"][0]["target"]["providerInstanceId"], "antigravity")

        # 3. --list exposes accounts_mode='all', driver, and skips T3-disabled antigravity_2.
        listed = self.run_cli(SELECTOR, "--list")
        neon_row = next(r for r in listed["agents"] if r["id"] == "neon-all")
        self.assertEqual(neon_row["accounts_mode"], "all")
        self.assertEqual(neon_row["driver"], "antigravity")
        self.assertEqual([a["id"] for a in neon_row["accounts"]], ["antigravity_7", "antigravity"])
        self.assertNotIn("antigravity_2", listed["accounts"])
        self.assertTrue(listed["accounts"]["antigravity_7"]["active"])

        # 4. cooldown.py and --pin-account both accept dynamically discovered antigravity_7.
        pinned = self.run_cli(
            SELECTOR, "--role", "worker", "--name", "neon-all", "--pin-account", "neon-all", "antigravity_7"
        )
        self.assertEqual(pinned["candidates"][0]["target"]["providerInstanceId"], "antigravity_7")

        cd = self.run_cli(COOLDOWN, "set", "antigravity_7", "gemini-4-neon", "--retry-after", "600")
        self.assertEqual(cd["status"], "recorded")
        failover = self.run_cli(SELECTOR, "--role", "worker", "--name", "네온")
        self.assertEqual(failover["candidates"][0]["target"]["providerInstanceId"], "antigravity")

        # 5. Per-account active=false override in roster.json disables a specific discovered account.
        self.run_cli(COOLDOWN, "clear", "antigravity_7", "gemini-4-neon")
        self.config["accounts"]["antigravity_7"] = {"active": False}
        self.save_roster()
        overridden = self.run_cli(SELECTOR, "--role", "worker", "--name", "네온")
        self.assertEqual(overridden["candidates"][0]["target"]["providerInstanceId"], "antigravity")

    def test_all_mode_empty_driver_blocks_only_that_profile_and_fallback_ignores_cpa(self):
        # All antigravity instances disabled in T3 settings -> neon-all unavailable, astra-work still works!
        self.save_settings(
            {
                "codex": {"driver": "codex", "enabled": True},
                "antigravity": {"driver": "antigravity", "enabled": False},
            }
        )
        self.save_limits([self._real_acct("antigravity", 0, 168)])
        blocked = self.run_cli(SELECTOR, "--role", "worker", "--name", "neon-all", expected_rc=1)
        self.assertEqual(blocked["status"], "unavailable")
        self.assertEqual(blocked["blocked"], [{"id": "neon-all", "causes": ["account_inactive"]}])

        fallback_worker = self.run_cli(SELECTOR, "--role", "worker")
        self.assertEqual([c["id"] for c in fallback_worker["candidates"]], ["astra-work"])

        # Without settings.json, falls back to live_limits (ignoring sourceLabel != None CPA rows).
        self.settings_file.unlink()
        self.save_limits(
            [
                {
                    "id": "env:cliproxy:cpa-file.json",
                    "driver": "antigravity",
                    "sourceLabel": "CPA",
                    "limits": None,
                },
                self._real_acct("antigravity_9", 0, 168),
            ]
        )
        from_limits = self.run_cli(SELECTOR, "--role", "worker", "--name", "neon-all")
        self.assertEqual(from_limits["candidates"][0]["target"]["providerInstanceId"], "antigravity_9")


if __name__ == "__main__":
    unittest.main()
