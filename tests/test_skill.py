from __future__ import annotations

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / ".agents" / "skills" / "configure-ai-delegation"
INSTALLED = Path.home() / ".qoder-cn" / "skills" / "configure-ai-delegation"


class SkillTestCase(unittest.TestCase):
    def test_frontmatter_references_and_safety_instructions(self):
        path = SKILL / "SKILL.md"
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual(lines[0], "---")
        end = lines.index("---", 1)
        metadata = dict(line.split(":", 1) for line in lines[1:end] if ":" in line)
        self.assertEqual(metadata["name"].strip(), "configure-ai-delegation")
        self.assertRegex(metadata["name"].strip(), r"^[a-z0-9-]+$")
        description = metadata["description"].strip()
        self.assertTrue(description)
        self.assertLessEqual(len(description), 1024)
        self.assertNotIn("\n", description)
        self.assertLess(len(lines), 500)
        self.assertNotIn("TODO:", text)
        self.assertTrue((SKILL / "references" / "configuration.md").is_file())
        self.assertIn("不索取或写入账号、密钥", text)
        self.assertIn("取得用户明确同意", text)
        self.assertIn("--allow-sync", text)
        self.assertIn("sync --pull-only", text)
        self.assertIn("未实际验证的宿主明确标为“未验证”", text)
        self.assertFalse((SKILL / "README.md").exists())

    @unittest.skipUnless(INSTALLED.is_dir(), "当前环境没有安装 Qoder 用户技能副本")
    def test_qoder_user_copy_is_identical(self):
        for relative in ("SKILL.md", "references/configuration.md"):
            self.assertEqual(
                (INSTALLED / relative).read_bytes(),
                (SKILL / relative).read_bytes(),
                relative,
            )


if __name__ == "__main__":
    unittest.main()
