"""Exercise pool state and user-supplied names at the public selector boundary."""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SELECTOR = Path(__file__).resolve().parents[1] / "skills/team-lead/scripts/select_team.py"


class AgentPoolTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.roster = self.root / "roster.json"
        self.profiles = {
            "writer": {"account": "p-a", "model": "writer-1", "options": {},
                       "roles": {"worker": 1, "reviewer": 2}},
            "lead-review": {"account": "p-b", "model": "nebula-opus-1", "roles": {
                            "worker": 2, "reviewer": 4, "research": 1},
                            "options": {"effort": "max"}, "aliases": ["검토 전담", "Senior"]},
            "observer": {"account": "p-c", "model": "observer-1", "roles": {"reviewer": 1},
                         "options": {"useQuickMode": False}, "active": True},
        }
        self.accounts = {"p-a": {}, "p-b": {}, "p-c": {}, "p-unused": {}}
        self.config = {"version": 1, "accounts": self.accounts, "profiles": self.profiles,
                       "families": {"A": ["writer-1"], "B": ["nebula-opus-1"], "C": ["observer-1"]}}

    def save(self, payload=None):
        self.roster.write_text(json.dumps(self.config if payload is None else payload,
                                          ensure_ascii=False), encoding="utf-8")

    def call(self, *args):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        proc = subprocess.run([sys.executable, "-B", str(SELECTOR), "--roster", str(self.roster), *args],
                              cwd=self.root, capture_output=True, text=True, encoding="utf-8",
                              env=env, timeout=10)
        self.assertTrue(proc.stdout.strip(), proc.stderr)
        out = json.loads(proc.stdout)
        exit_codes = {"selected": 0, "listed": 0, "clarify": 1, "unavailable": 1, "invalid": 2}
        self.assertEqual(proc.returncode, exit_codes[out["status"]], out)
        if out["status"] != "selected":
            self.assertEqual(out["candidates"], [], out)
        return out

    def selected(self, role, *args):
        out = self.call("--role", role, *args)
        self.assertEqual(out["status"], "selected", out)
        return [row["target"] for row in out["candidates"]]

    def target(self, name):
        entry = self.profiles[name]
        return {"providerInstanceId": entry["account"], "model": entry["model"], "options": entry["options"]}

    def test_ids_model_tokens_and_configured_aliases_choose_one_target(self):
        self.save()
        for name in ("nebula-opus-1", "OPUS", "lead-review", "검토 전담", "Ｓｅｎｉｏｒ"):
            with self.subTest(name=name):
                self.assertEqual(self.selected("reviewer", "--name", name), [self.target("lead-review")])

    def test_list_shows_roles_account_and_profile_state_without_a_selection(self):
        self.profiles["observer"]["active"] = False
        self.profiles["lead-review"]["description"] = "검토를 맡은 계정"
        self.accounts["p-b"]["active"] = False
        self.save()
        output = self.call("--list")
        self.assertEqual(output["status"], "listed", output)
        self.assertEqual(output["accounts"], {"p-a": {"active": True}, "p-b": {"active": False},
                                              "p-c": {"active": True}, "p-unused": {"active": True}})
        rows = {row["id"]: row for row in output["agents"]}
        self.assertEqual(set(rows), set(self.profiles))
        reviewer = rows["lead-review"]
        self.assertEqual(reviewer["account"], "p-b")
        self.assertIs(reviewer["active"], False)
        self.assertIs(reviewer["account_active"], False)
        self.assertIs(reviewer["profile_active"], True)
        self.assertIs(rows["observer"]["active"], False)
        self.assertIs(rows["observer"]["account_active"], True)
        self.assertIs(rows["observer"]["profile_active"], False)
        self.assertEqual(reviewer["description"], self.profiles["lead-review"]["description"])
        self.assertCountEqual(reviewer["aliases"], ["검토 전담", "Senior"])
        self.assertCountEqual(reviewer["roles"], ["worker", "reviewer", "research"])
        self.assertEqual(reviewer["priorities"], {"worker": 2, "reviewer": 4, "research": 1})
        self.assertEqual(reviewer["target"], self.target("lead-review"))

    def test_empty_roles_leave_profile_listed_without_granting_membership(self):
        self.profiles["lead-review"]["roles"] = {}
        self.save()
        self.assertEqual(self.selected("worker"), [self.target("writer")])
        self.assertEqual(self.selected("reviewer"), [self.target("observer"), self.target("writer")])
        self.assertEqual(self.call("--role", "research")["status"], "unavailable")
        row = next(row for row in self.call("--list")["agents"] if row["id"] == "lead-review")
        self.assertEqual(row["roles"], [])

    def test_spoken_name_requires_a_registered_alias(self):
        self.save()
        before = self.roster.read_bytes()
        for name in ("오퍼스", "오푸스"):
            self.assertEqual(self.call("--role", "reviewer", "--name", name)["status"], "clarify")
        self.assertEqual(self.roster.read_bytes(), before)
        self.assertEqual(list(self.root.iterdir()), [self.roster])
        self.profiles["lead-review"]["aliases"].append("오퍼스")
        self.save()
        self.assertEqual(self.selected("reviewer", "--name", "오퍼스"), [self.target("lead-review")])

    def test_two_eligible_accounts_for_one_name_require_clarification(self):
        self.profiles["spare"] = dict(self.profiles["lead-review"], account="p-spare")
        self.accounts["p-spare"] = {}
        self.save()
        out = self.call("--role", "reviewer", "--name", "Senior")
        self.assertEqual(out["status"], "clarify", out)
        self.assertCountEqual([c["id"] for c in out["choices"]], ["lead-review", "spare"])
        reserve = self.call("--role", "worker", "--reserve-reviewer", "Senior")
        self.assertEqual(reserve["status"], "clarify", reserve)
        self.assertCountEqual([c["id"] for c in reserve["choices"]], ["lead-review", "spare"])
        self.assertEqual(self.selected("reviewer", "--name", "spare"), [self.target("spare")])
        self.accounts["p-spare"]["active"] = False
        self.save()
        self.assertEqual(self.selected("reviewer", "--name", "Senior"), [self.target("lead-review")])

    def test_unregistered_spelling_offers_a_choice_without_dispatch(self):
        self.save()
        out = self.call("--role", "reviewer", "--name", "Senio")
        self.assertEqual(out["status"], "clarify", out)
        self.assertIn("lead-review", [row["id"] for row in out["choices"]])

    def test_offline_exact_identity_takes_precedence_over_an_active_alias_collision(self):
        self.profiles["lead-review"]["active"] = False
        self.profiles["observer"]["aliases"] = ["lead-review"]
        self.save()
        out = self.call("--role", "reviewer", "--name", "lead-review")
        self.assertEqual(out["status"], "unavailable", out)
        self.assertEqual(out["blocked"], [{"id": "lead-review", "causes": ["inactive"]}])

    def test_a_single_toggle_immediately_affects_every_role_and_can_be_reversed(self):
        self.save()
        eligible = self.target("lead-review")
        for value in (False, True):
            self.profiles["lead-review"]["active"] = value
            self.save()
            for role in ("worker", "reviewer", "research"):
                with self.subTest(value=value, role=role):
                    out = self.call("--role", role, "--name", "Senior")
                    self.assertEqual(out["status"], "selected" if value else "unavailable", out)
                    self.assertEqual([c["target"] for c in out["candidates"]], [eligible] if value else [])
            self.assertEqual(eligible in self.selected("reviewer"), value)
            panel = self.call("--role", "council", "--count", "3", "--cross-family")
            self.assertEqual(panel["status"], "selected" if value else "unavailable", panel)

    def test_name_must_respect_role_transient_availability_and_verified_family(self):
        self.save()
        for args in (("--role", "worker", "--name", "observer"),
                     ("--role", "reviewer", "--name", "Senior", "--unavailable", "p-b", "nebula-opus-1"),
                     ("--role", "reviewer", "--name", "Senior", "--cross-family",
                      "--writer-model", "nebula-opus-1")):
            with self.subTest(args=args):
                out = self.call(*args)
                self.assertEqual(out["status"], "unavailable", out)
        out = self.call("--role", "reviewer", "--name", "definitely-an-unlisted-person")
        self.assertEqual(out["status"], "clarify", out)

    def test_inactive_account_cannot_supply_an_independent_reviewer(self):
        self.profiles["observer"]["roles"] = {}
        self.accounts["p-b"]["active"] = False
        self.save()
        out = self.call("--role", "worker", "--name", "writer", "--cross-family")
        self.assertEqual(out["status"], "unavailable", out)
        out = self.call("--role", "worker", "--reserve-reviewer", "lead-review")
        self.assertEqual(out["status"], "unavailable", out)
        self.assertEqual(out["blocked"], [{"id": "lead-review", "causes": ["account_inactive"]}])

    def test_pinned_council_members_are_kept_when_filling_independent_seats(self):
        self.save()
        panel = self.selected("council", "--name", "Senior", "--count", "2", "--cross-family")
        self.assertEqual(panel, [self.target("lead-review"), self.target("observer")])
        pinned = self.selected("council", "--count", "2", "--name", "Senior", "--name", "writer")
        self.assertEqual(pinned, [self.target("lead-review"), self.target("writer")])
        self.profiles["writer"]["active"] = False
        self.save()
        out = self.call("--role", "council", "--count", "2", "--name", "Senior", "--name", "writer")
        self.assertEqual(out["status"], "unavailable", out)

    def test_shared_author_family_cannot_fill_two_pinned_strict_seats(self):
        self.config["families"]["A"].append("observer-1")
        del self.config["families"]["C"]
        self.save()
        out = self.call("--role", "council", "--count", "2", "--name", "writer",
                        "--name", "observer", "--cross-family")
        self.assertEqual(out["status"], "unavailable", out)

    def test_invalid_account_references_flags_and_role_priorities_fail_closed(self):
        for value in (None, "false", 0, 1):
            for kind, key in (("accounts", "p-c"), ("profiles", "observer")):
                with self.subTest(field="active", value=value, kind=kind):
                    invalid = copy.deepcopy(self.config)
                    invalid[kind][key]["active"] = value
                    self.save(invalid)
                    self.assertEqual(self.call("--role", "reviewer")["status"], "invalid")
        for value in (None, False, True, "1", -1, 0, 1.5):
            with self.subTest(field="priority", value=value):
                invalid = copy.deepcopy(self.config)
                invalid["profiles"]["writer"]["roles"]["worker"] = value
                self.save(invalid)
                self.assertEqual(self.call("--role", "worker")["status"], "invalid")
        for value in ([], {"workers": 1}):
            with self.subTest(field="roles", value=value):
                invalid = copy.deepcopy(self.config)
                invalid["profiles"]["writer"]["roles"] = value
                self.save(invalid)
                self.assertEqual(self.call("--role", "worker")["status"], "invalid")
        self.profiles["writer"]["account"] = "missing"
        self.save()
        self.assertEqual(self.call("--role", "worker")["status"], "invalid")

    def test_legacy_rosters_are_invalid_even_when_explicitly_selected(self):
        for version, host in ((2, {"roles": {"reviewers": [self.target("lead-review")]}}),
                              (3, {"agents": {"reviewer": self.target("lead-review")}})):
            with self.subTest(version=version):
                self.save({"schema_version": version, "harnesses": {"t3-code": host}})
                before = self.roster.read_bytes()
                self.assertEqual(self.call("--role", "reviewer")["status"], "invalid")
                self.assertEqual(self.roster.read_bytes(), before)
                self.assertEqual(list(self.root.iterdir()), [self.roster])


if __name__ == "__main__":
    unittest.main()
