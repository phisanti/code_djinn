import unittest

from codedjinn.context.contextualiser import build_session_context_xml, build_system_context_xml
from codedjinn.context.sources.shell import SystemContext


class TestPromptComponents(unittest.TestCase):
    def test_build_environment_includes_working_directory(self) -> None:
        cwd = "/tmp/project"
        system_ctx = SystemContext(os_name="macOS", shell="zsh")
        xml = build_system_context_xml(system_ctx, cwd)

        self.assertIn("<system_context>", xml)
        self.assertIn("<working_directory>", xml)
        self.assertIn(cwd, xml)

    def test_build_command_context_escapes_output(self) -> None:
        xml = build_session_context_xml(
            {
                "command": "echo '<tag> & stuff'",
                "exit_code": 0,
                "output": "line1\n<tag>\n&\nline4",
            }
        )

        self.assertIn("<session_context>", xml)
        self.assertIn("&lt;tag&gt;", xml)
        self.assertIn("&amp;", xml)
        self.assertNotIn("<output>\nline1\n<tag>", xml)


if __name__ == "__main__":
    unittest.main()
