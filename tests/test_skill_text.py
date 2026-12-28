"""Keep model names out of the distributed skill so examples cannot steer selection."""

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/team-lead"
# Model lines and their Korean spellings. Host names such as Codex or Claude Code stay allowed.
MODEL_NAMES = re.compile(
    r"(?i)\b(opus|sonnet|haiku|fable|mythos|astra|terra|luna|gpt|gemini|grok|neon|helium)\b"
    r"|오푸스|오퍼스|소네트|하이쿠|아스트라|제미나이|제미니|네온|헬륨|클로드")


class SkillTextTests(unittest.TestCase):
    def test_instructions_and_examples_name_no_specific_model(self):
        files = [path for path in SKILL.rglob("*") if path.suffix in {".md", ".json", ".py"}]
        files.append(ROOT / "docs/design.ko.md")
        self.assertGreaterEqual(len(files), 10)
        for path in files:
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                found = MODEL_NAMES.search(line)
                self.assertIsNone(found, f"{path.relative_to(ROOT)}:{number} names {found and found.group()!r}")


if __name__ == "__main__":
    unittest.main()
