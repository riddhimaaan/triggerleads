"""The skill files: text that Claude Code would change before Claude reads it."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

SKILLS = Path(__file__).resolve().parent.parent / "skills"


class SkillText(unittest.TestCase):
    def test_no_dollar_digit(self):
        # Claude Code puts the skill arguments in place of $0, $1, $2 ... so "$1 a run" becomes "<arg> a run".
        for f in sorted(SKILLS.glob("*/SKILL.md")):
            for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                self.assertIsNone(re.search(r"\$\d", line), f"{f.parent.name}/SKILL.md:{i}: write 'N USD', not '$N'")

    def test_no_removed_commands(self):
        gone = ("--from-sheet", "--rows", "--find-emails", "TL picks", "Pick column")
        for f in sorted(SKILLS.glob("*/SKILL.md")):
            text = f.read_text(encoding="utf-8")
            for word in gone:
                self.assertNotIn(word, text, f"{f.parent.name}/SKILL.md uses '{word}'")


if __name__ == "__main__":
    unittest.main()
