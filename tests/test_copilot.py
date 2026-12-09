import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CopilotSupportTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.bin = self.home / "bin"
        self.bin.mkdir()
        for name in ("bash", "basename", "dirname", "ln", "mkdir", "rm"):
            executable = shutil.which(name)
            self.assertIsNotNone(executable, f"{name} is required")
            (self.bin / name).symlink_to(executable)
        python = self.bin / "python3"
        python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
        python.chmod(0o755)
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("COPILOT_", "MONGO_HARNESS_", "XDG_"))
            and key not in ("BASH_ENV", "ENV", "ZDOTDIR")
        }
        self.env.update(
            HOME=str(self.home),
            PATH=str(self.bin),
            MONGO_HARNESS_TARGETS="copilot",
        )

    def run_bash(self, *args: str) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [str(self.bin / "bash"), *args],
            env=self.env,
            text=True,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def install_cli_stub(self) -> None:
        binary = self.bin / "copilot"
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)

    def assert_skill_links(self, destination: Path) -> None:
        expected = {
            entry.parent.name: entry.parent
            for entry in (ROOT / "skills").glob("*/SKILL.md")
        }
        self.assertTrue(expected)
        self.assertEqual({entry.name for entry in destination.iterdir()}, set(expected))
        for name, source in expected.items():
            link = destination / name
            self.assertTrue(link.is_symlink(), str(link))
            self.assertEqual(link.resolve(), source.resolve())

    def test_cli_links_skills_into_overridden_home(self) -> None:
        self.install_cli_stub()
        self.env["COPILOT_HOME"] = str(self.home / "custom-copilot")
        self.run_bash(str(ROOT / "install-skills.sh"), "--target", "copilot")
        self.assert_skill_links(self.home / "custom-copilot" / "skills")
        self.assertFalse((self.home / ".copilot").exists())

    def test_missing_cli_and_sdk_profile_does_not_create_home(self) -> None:
        result = self.run_bash(str(ROOT / "install-skills.sh"), "--target", "copilot")
        self.assertIn("Skipping copilot: not installed", result.stderr)
        self.assertFalse((self.home / ".copilot").exists())

    def test_sdk_profile_is_detected_and_target_filter_is_respected(self) -> None:
        profile = self.home / ".copilot"
        profile.mkdir()
        command = 'source "$1/lib/detect-harnesses.sh"; mongoai_detect_installed'
        self.assertEqual(self.run_bash("-c", command, "test", str(ROOT)).stdout, "")
        (profile / "session-state").mkdir()
        self.assertEqual(
            self.run_bash("-c", command, "test", str(ROOT)).stdout,
            "copilot\n",
        )
        self.env["MONGO_HARNESS_TARGETS"] = "claude"
        self.assertEqual(self.run_bash("-c", command, "test", str(ROOT)).stdout, "")

    def test_plugin_auto_sync_detects_new_sdk_profile_despite_existing_cache(self) -> None:
        zsh = shutil.which("zsh")
        self.assertIsNotNone(zsh, "zsh is required")

        def load_plugin() -> None:
            subprocess.run(
                [zsh, "-f", "-i", "-c", 'source "$1"', "test",
                 str(ROOT / "workspace-mongo-ai-harness.plugin.zsh")],
                env=self.env,
                text=True,
                capture_output=True,
                check=True,
            )

        load_plugin()
        destination = self.home / ".copilot" / "skills"
        self.assertFalse(destination.exists())
        (self.home / ".copilot" / "session-state").mkdir(parents=True)
        load_plugin()
        self.assert_skill_links(destination)
        cache = self.home / ".cache/workspace-mongo-ai-harness/installed.fingerprint"
        self.assertIn("harnesses=copilot\n", cache.read_text())

    def test_mcp_merge_preserves_existing_config_and_uses_copilot_http_shape(self) -> None:
        self.install_cli_stub()
        config = self.home / ".copilot" / "mcp-config.json"
        config.parent.mkdir()
        custom = {"type": "local", "command": "example", "tools": ["read"]}
        config.write_text(json.dumps({"mcpServers": {"custom": custom}, "extra": True}))
        self.run_bash(str(ROOT / "install-mcp.sh"), "--target", "copilot")
        merged = json.loads(config.read_text())
        self.assertEqual(merged["mcpServers"]["custom"], custom)
        self.assertTrue(merged["extra"])
        catalog = json.loads((ROOT / "lib/mcp-servers.json").read_text())["mcpServers"]
        for name, spec in catalog.items():
            self.assertEqual(
                merged["mcpServers"][name],
                {"type": "http", "url": spec["url"], "tools": ["*"]},
            )


if __name__ == "__main__":
    unittest.main()
