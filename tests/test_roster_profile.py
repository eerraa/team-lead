"""Edit private rosters by hand and read them back through the selection CLI."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/team-lead/scripts"
ROLES = ("worker", "reviewer", "research")
OPUS = "claude-opus-5-5"


def target(account, model):
    return {"providerInstanceId": account, "model": model, "options": {"effort": "high"}}


class RosterProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.roster = self.home / "pool.json"
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        TEAM_LEAD_ROSTER=str(self.roster), PYTHONIOENCODING="utf-8")
        self.env.pop("REFINERY_USER_CONFIG", None)
        self.agents = {"first": target("main", "model-a"), "middle": target("work", OPUS),
                       "last": target("backup", "model-b")}

    def save_pool(self, roles=None):
        base = list(self.agents)
        roles = roles if roles is not None else {role: base for role in ROLES}
        accounts = {}
        profiles = {}
        for profile_id, definition in self.agents.items():
            entry = dict(definition)
            account = entry.pop("providerInstanceId")
            accounts[account] = {"active": True}
            entry["account"] = account
            entry["roles"] = {role: ordered.index(profile_id) + 1 for role, ordered in roles.items()
                              if profile_id in ordered}
            if entry["model"] == OPUS:
                entry.setdefault("aliases", ["오푸스", "오퍼스"])
            profiles[profile_id] = entry
        data = {"version": 1, "accounts": accounts, "families": {"claude": [OPUS]}, "profiles": profiles}
        self.roster.write_text(json.dumps(data), encoding="utf-8")

    def cli(self, script, *args, expected=0):
        proc = subprocess.run([sys.executable, "-B", str(SCRIPTS / script), *map(str, args)],
                              env=self.env, cwd=self.home, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, expected, (proc.stdout, proc.stderr))
        if not proc.stdout.strip() and expected == 2:  # argparse can reject contradictory flags.
            return {}
        return json.loads(proc.stdout)

    def edit(self, change):
        data = json.loads(self.roster.read_text(encoding="utf-8"))
        change(data)
        self.roster.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def request(self, role, *args, expected="selected"):
        result = self.cli("select_team.py", "--role", role, *args,
                          expected=0 if expected == "selected" else 1)
        self.assertEqual(result["status"], expected, result)
        if expected != "selected":
            self.assertEqual(result["candidates"], [], result)
        return result

    def by_id(self):
        return {row["id"]: row for row in self.cli("select_team.py", "--list")["agents"]}

    def order(self, role):
        return [row["id"] for row in self.request(role)["candidates"]]

    def blocked(self, result):
        rows = result["blocked"]
        blocked = {row["id"]: set(row["causes"]) for row in rows}
        self.assertEqual(len(blocked), len(rows), result)
        return blocked

    def test_hand_added_reviewer_is_named_toggled_and_removed(self):
        old_opus = target("work", OPUS)
        self.save_pool(roles={"worker": ["first"], "reviewer": ["middle", "first"], "research": ["first"]})
        original_order = self.order("reviewer")
        new_id = "personal-opus"

        def add(data):
            data["accounts"]["personal"] = {"active": True}
            data["profiles"][new_id] = {"account": "personal", "model": OPUS, "options": {"effort": "max"},
                                        "roles": {"reviewer": 3}, "aliases": ["개인 오퍼스", "오퍼스"]}
        self.edit(add)
        self.assertEqual(self.order("reviewer"), original_order + [new_id])
        row = self.request("reviewer", "--name", "개인 오퍼스")["candidates"][0]
        self.assertEqual(row["id"], new_id)
        self.assertEqual(row["target"], {"providerInstanceId": "personal", "model": OPUS,
                                         "options": {"effort": "max"}})
        for role in ("worker", "research"):
            self.assertNotIn(new_id, self.order(role))
        self.edit(lambda data: data["profiles"][new_id].update(active=False))
        unavailable = self.request("reviewer", "--name", "개인 오퍼스", expected="unavailable")
        self.assertEqual(self.blocked(unavailable), {new_id: {"inactive"}})
        self.assertEqual(self.request("reviewer", "--name", "오푸스")["candidates"][0]["target"], old_opus)
        self.edit(lambda data: data["profiles"][new_id].update(active=True))
        ambiguous = self.request("reviewer", "--name", "오퍼스", expected="clarify")
        self.assertCountEqual([row["id"] for row in ambiguous["choices"]], [original_order[0], new_id])
        self.edit(lambda data: data["profiles"].pop(new_id))
        self.assertEqual(self.order("reviewer"), original_order)
        self.assertNotIn(new_id, self.by_id())
        self.request("reviewer", "--name", "개인 오퍼스", expected="clarify")

    def test_listing_rejects_a_hand_edit_that_breaks_the_format(self):
        self.save_pool()
        mistakes = {
            "unregistered account": lambda data: data["profiles"]["middle"].update(account="missing"),
            "priority zero": lambda data: data["profiles"]["middle"]["roles"].update(reviewer=0),
            "unrecognized field": lambda data: data["profiles"]["middle"].update(effort="high"),
            "model in two families": lambda data: data["families"].update(other=[OPUS]),
        }
        for name, mistake in mistakes.items():
            with self.subTest(name):
                self.save_pool()
                self.edit(mistake)
                result = self.cli("select_team.py", "--list", expected=2)
                self.assertEqual(result["status"], "invalid", result)
                self.assertTrue(result["reason"], result)

    def test_model_removed_from_families_cannot_give_an_independent_review(self):
        self.save_pool()
        self.assertEqual(self.by_id()["middle"]["family"], "claude")
        self.edit(lambda data: data.update(families={"other": ["model-a"]}))
        self.assertEqual(self.by_id()["middle"]["family"], "unknown")
        result = self.request("reviewer", "--name", "middle", "--cross-family", "--writer-model", "model-a",
                              expected="unavailable")
        self.assertEqual(self.blocked(result), {"middle": {"family_constraint"}})
        unmapped = self.request("reviewer", "--cross-family", "--writer-model", OPUS, expected="unavailable")
        self.assertIn("Register model families", unmapped["reason"])

    def test_each_blocked_profile_reports_its_specific_cause(self):
        self.agents = {"resting": {**target("paused", OPUS), "active": False},
                       "busy": target("busy-account", OPUS), "writer": target("writer-account", OPUS)}
        self.save_pool(roles={"worker": ["writer"], "reviewer": ["resting", "busy"]})
        blocked = self.request("reviewer", "--name", "OPUS", "--unavailable", "busy-account", OPUS,
                               expected="unavailable")
        self.assertEqual(self.blocked(blocked), {"resting": {"inactive"}, "busy": {"excluded_for_attempt"},
                                                "writer": {"outside_role"}})
        independent = self.request("reviewer", "--name", "busy", "--cross-family", "--writer-model", OPUS,
                                   expected="unavailable")
        self.assertEqual(self.blocked(independent), {"busy": {"family_constraint"}})

    def test_unregistered_near_spelling_offers_a_choice_and_never_dispatches_it(self):
        self.save_pool()
        result = self.request("reviewer", "--name", "오프스", expected="clarify")
        self.assertIn("middle", [row["id"] for row in result["choices"]])

    def test_two_named_accounts_in_one_family_explain_why_the_council_cannot_be_formed(self):
        self.agents = {"main": target("main", OPUS), "spare": target("other", OPUS)}
        self.save_pool()
        result = self.request("council", "--name", "main", "--name", "spare", "--cross-family",
                              expected="unavailable")
        self.assertEqual(self.blocked(result), {"main": {"family_constraint"}, "spare": {"family_constraint"}})


if __name__ == "__main__":
    unittest.main()
