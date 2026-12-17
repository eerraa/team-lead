"""Exercise the installed selector as a subprocess with a private synthetic roster."""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SELECTOR = Path(__file__).resolve().parents[1] / "skills/team-lead/scripts/select_team.py"


def profile(account, model, roles, **options):
    return {"account": account, "model": model, "options": options, "roles": roles}


def target(entry):
    return {"providerInstanceId": entry["account"], "model": entry["model"], "options": entry["options"]}


class SelectTeamTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.workspace = self.root / "work"
        self.home.mkdir()
        self.workspace.mkdir()
        self.roster = self.home / "chosen.json"
        self.env = os.environ.copy()
        self.env.pop("TEAM_LEAD_ROSTER", None)
        self.env.pop("REFINERY_USER_CONFIG", None)
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home),
                        XDG_CONFIG_HOME=str(self.home / ".config"))
        self.worker_a = profile("account-a", "write-a", {"worker": 4}, intensity="high")
        self.worker_b = profile("account-b", "write-b", {"worker": 9})
        self.reviewer_a = profile("account-a", "read-a", {"reviewer": 1})
        self.reviewer_b = profile("account-b", "read-b", {"reviewer": 2}, effort="max")
        self.reviewer_c = profile("account-c", "read-c", {"reviewer": 7})
        self.research = profile("account-c", "research-c", {"research": 2})
        self.profiles = {
            "worker-b": self.worker_b, "worker-a": self.worker_a, "reviewer-a": self.reviewer_a,
            "reviewer-b": self.reviewer_b, "reviewer-c": self.reviewer_c, "researcher": self.research,
        }
        self.config = {
            "version": 1,
            "accounts": {"account-a": {}, "account-b": {}, "account-c": {}},
            "families": {"A": ["write-a", "read-a"], "B": ["write-b", "read-b"],
                         "C": ["research-c", "read-c"]},
            "profiles": self.profiles,
        }
        self.save()

    def save(self, path=None):
        (path or self.roster).write_text(json.dumps(self.config), encoding="utf-8")

    def select(self, role, *args, explicit=True, status="selected"):
        cmd = [sys.executable, "-B", str(SELECTOR), "--role", role]
        if explicit:
            cmd.extend(["--roster", str(self.roster)])
        result = subprocess.run(cmd + list(args), cwd=self.workspace, env=self.env,
                                capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertTrue(result.stdout.strip(), result.stderr)
        out = json.loads(result.stdout)
        self.assertEqual(out["status"], status, out)
        self.assertEqual(result.returncode, {"selected": 0, "unavailable": 1, "clarify": 1,
                                           "unconfigured": 1, "invalid": 2}[status], out)
        if status != "selected":
            self.assertEqual(out["candidates"], [], out)
        return out

    def assert_targets(self, result, *profiles):
        self.assertEqual([row["target"] for row in result["candidates"]], [target(p) for p in profiles])

    def test_role_priority_orders_candidates_and_preserves_exact_options(self):
        self.worker_a["options"].update(accelerated=False)
        self.save()
        result = self.select("worker")
        self.assert_targets(result, self.worker_a, self.worker_b)
        self.assertEqual([row["family"] for row in result["candidates"]], ["A", "B"])
        self.worker_b["roles"]["worker"] = 4
        self.save()
        self.assert_targets(self.select("worker"), self.worker_b, self.worker_a)

    def test_name_followed_by_a_launch_setting_suggests_the_profile_without_selecting_it(self):
        self.worker_a["aliases"] = ["Builder"]
        self.save()
        self.assert_targets(self.select("worker", "--name", "Builder"), self.worker_a)
        result = self.select("worker", "--name", "Builder turbo", status="clarify")
        self.assertEqual([row["id"] for row in result["choices"]], ["worker-a"])
        self.assertIn("'turbo'", result["reason"])
        self.assertEqual(self.select("worker", "--name", "nobody turbo", status="clarify")["choices"], [])

    def test_unavailable_is_scoped_to_provider_and_model_and_preserves_retry_order(self):
        different_options = profile("account-a", "write-a", {"worker": 5}, intensity="low")
        other_account = profile("account-spare", "write-a", {"worker": 7}, intensity="low")
        self.config["accounts"]["account-spare"] = {}
        self.profiles.update(variant=different_options, spare=other_account)
        self.save()
        self.assert_targets(self.select("worker"), self.worker_a, different_options, other_account, self.worker_b)
        self.assert_targets(self.select("worker", "--unavailable", "account-a", "write-a"),
                            other_account, self.worker_b)
        self.assert_targets(self.select("worker"), self.worker_a, different_options, other_account, self.worker_b)

    def test_exhausted_worker_list_cannot_use_reviewers_or_researcher(self):
        self.select("worker", "--unavailable", "account-a", "write-a",
                    "--unavailable", "account-b", "write-b", status="unavailable")

    def test_worker_requires_an_eligible_independent_reviewer_in_strict_selection(self):
        self.worker_b["roles"]["worker"] = 1
        self.save()
        result = self.select("worker", "--cross-family", "--writer-model", "write-a",
                             "--unavailable", "account-c", "read-c")
        self.assert_targets(result, self.worker_a)

    def test_worker_reserves_named_reviewer_and_filters_both_writer_families(self):
        self.reviewer_b.update(aliases=["Pinned reviewer"], description="Selected reviewer")
        self.save()
        result = self.select("worker", "--reserve-reviewer", "Pinned reviewer", "--writer-model", "write-a")
        self.assert_targets(result, self.worker_a)
        self.assertEqual(result["reserved_reviewer"]["id"], "reviewer-b")
        self.assertEqual(result["reserved_reviewer"]["family"], "B")
        self.assertEqual(result["reserved_reviewer"]["target"], target(self.reviewer_b))
        self.assertEqual(result["reserved_reviewer"]["description"], "Selected reviewer")
        # The result names the worker that only the independence rule removed.
        self.assertEqual(result["excluded"],
                         [{"id": "worker-b", "family": "B", "causes": ["family_constraint"]}])
        self.assertNotIn("excluded", self.select("worker"))
        self.select("worker", "--name", "worker-b", "--reserve-reviewer", "Pinned reviewer",
                    status="unavailable")
        self.select("worker", "--reserve-reviewer", "Pinned reviewer", "--writer-model", "write-b",
                    status="unavailable")

    def test_review_reservation_does_not_substitute_for_an_unavailable_reviewer(self):
        self.reviewer_b["aliases"] = ["Pinned reviewer"]
        self.save()
        self.select("worker", "--reserve-reviewer", "Pinned reviewer",
                    "--unavailable", "account-b", "read-b", status="unavailable")
        self.select("worker", "--reserve-reviewer", "Pinned reviewre", status="clarify")
        self.select("worker", "--reserve-reviewer", "researcher", status="unavailable")
        self.select("reviewer", "--reserve-reviewer", "Pinned reviewer", status="invalid")

    def test_review_reservation_requires_known_families(self):
        self.profiles["reviewer-unknown"] = profile("account-c", "unsorted", {"reviewer": 1})
        self.profiles["worker-unknown"] = profile("account-a", "unclassified", {"worker": 2})
        self.save()
        self.select("worker", "--reserve-reviewer", "reviewer-unknown", status="unavailable")
        self.select("worker", "--name", "worker-unknown", "--reserve-reviewer", "reviewer-b",
                    status="unavailable")
        self.select("worker", "--reserve-reviewer", "reviewer-b", "--writer-model", "unmapped",
                    status="unavailable")

    def test_reviewer_excludes_all_writer_families(self):
        result = self.select("reviewer", "--cross-family",
                             "--writer-model", "write-a", "--writer-model", "write-b")
        self.assert_targets(result, self.reviewer_c)
        self.select("reviewer", "--cross-family", "--writer-model", "write-a",
                    "--writer-model", "write-b", "--unavailable", "account-c", "read-c",
                    status="unavailable")

    def test_missing_or_unmapped_writer_has_actionable_diagnostics(self):
        for options in ((), ("--writer-model", "unmapped")):
            with self.subTest(options=options):
                result = self.select("reviewer", "--cross-family", *options, status="unavailable")
                self.assertIn("writer", result["reason"].lower())

    def test_council_prefers_diverse_entries_and_requires_full_strict_panel(self):
        self.config["accounts"]["another-a-account"] = {}
        self.profiles["another-reviewer-a"] = profile("another-a-account", "write-a", {"reviewer": 2})
        self.reviewer_b["roles"]["reviewer"] = 3
        del self.profiles["reviewer-c"]
        self.save()
        self.assert_targets(self.select("council", "--count", "2"), self.reviewer_a, self.reviewer_b)
        self.select("council", "--count", "3", "--cross-family", status="unavailable")

    def test_research_uses_only_explicit_research_candidates(self):
        self.assert_targets(self.select("research"), self.research)
        self.select("research", "--unavailable", "account-c", "research-c", status="unavailable")
        del self.research["roles"]["research"]
        self.save()
        self.select("research", status="unavailable")

    def test_default_absent_and_explicit_missing_have_different_outcomes(self):
        self.select("worker", explicit=False, status="unconfigured")
        self.roster.unlink()
        self.select("worker", status="invalid")
        self.env["TEAM_LEAD_ROSTER"] = str(self.roster)
        self.select("worker", explicit=False, status="invalid")

    def test_personal_default_environment_and_explicit_path_precedence(self):
        default = self.home / ".config/team-lead/roster.json"
        default.parent.mkdir(parents=True)
        del self.profiles["worker-a"]
        self.save(default)
        self.assert_targets(self.select("worker", explicit=False), self.worker_b)
        env_roster = self.home / "override.json"
        del self.profiles["worker-b"]
        self.profiles["worker-a"] = self.worker_a
        self.save(env_roster)
        self.env["TEAM_LEAD_ROSTER"] = str(env_roster)
        self.assert_targets(self.select("worker", explicit=False), self.worker_a)
        self.assert_targets(self.select("worker"), self.worker_a, self.worker_b)

    def test_refinery_paths_and_environment_are_ignored(self):
        legacy = self.home / ".config/refinery/roster.json"
        legacy.parent.mkdir(parents=True)
        legacy.write_text('{"schema_version": 2, "harnesses": {}}', encoding="utf-8")
        previous = legacy.read_bytes()
        self.select("worker", explicit=False, status="unconfigured")
        self.env["REFINERY_USER_CONFIG"] = str(self.roster)
        self.select("worker", explicit=False, status="unconfigured")
        self.assertEqual(legacy.read_bytes(), previous)

    def test_four_calling_harnesses_and_existing_t3_callers_share_the_roster(self):
        baseline = self.select("worker", "--cross-family", "--reserve-reviewer", "reviewer-b")
        for host in ("antigravity", "codex", "claude-code", "pi", "t3-code"):
            with self.subTest(host=host):
                self.assertEqual(self.select("worker", "--cross-family", "--reserve-reviewer",
                                             "reviewer-b", "--host", host), baseline)

    def test_unknown_host_is_rejected(self):
        self.select("worker", "--host", "another-host", status="invalid")

    def test_malformed_roster_is_distinct_from_exhausted_candidates(self):
        malformed_options = copy.deepcopy(self.config)
        malformed_options["profiles"]["worker-a"]["options"] = "high"
        ambiguous_family = copy.deepcopy(self.config)
        ambiguous_family["families"]["A"].append("write-b")
        for data in ("{", json.dumps(malformed_options), json.dumps(ambiguous_family)):
            with self.subTest(data=data):
                self.roster.write_text(data, encoding="utf-8")
                self.select("worker", status="invalid")
                self.assertEqual(self.roster.read_text(encoding="utf-8"), data)

    def test_selection_never_modifies_workspace_or_roster(self):
        (self.workspace / "draft.md").write_text("existing work", encoding="utf-8")

        def snapshot():
            return {p.relative_to(self.root): (p.read_bytes() if p.is_file() else None)
                    for p in self.root.rglob("*")}

        before = snapshot()
        self.select("worker", "--cross-family")
        self.select("worker", "--reserve-reviewer", "reviewer-b")
        self.select("council")
        self.assertEqual(before, snapshot())


if __name__ == "__main__":
    unittest.main()
