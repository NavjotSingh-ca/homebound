"""Agents other than Claude Code. The calls here have the form that each agent's documentation gives."""

import io
import json
import os
import subprocess
import sys
from unittest import mock

from homebound import __main__ as entry
from homebound import agents
from tests.test_commands import ROOT, Project


class AgentTest(Project):
    def call(self, agent, event, **environment):
        done = subprocess.run([sys.executable, ROOT + "/bin/homebound", "hook", "--agent", agent], text=True, capture_output=True,
                              input=event if isinstance(event, str) else json.dumps(event), cwd=self.home,
                              env=dict(HOME=self.home, PATH=os.environ["PATH"], **environment))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout) if done.stdout else None

    def test_codex(self):
        def ask(tool, command):
            said = self.call("codex", {"session_id": "1", "cwd": self.app, "hook_event_name": "PreToolUse", "tool_name": tool,
                                       "tool_use_id": "2", "tool_input": {"command": command}})
            return said and said["hookSpecificOutput"]["permissionDecision"]

        self.assertIsNone(ask("Bash", "rm -rf build"))
        self.assertEqual(ask("Bash", "rm -rf ../other"), "deny")
        patch = "*** Begin Patch\n*** Update File: %s\n@@\n-a\n+b\n*** End Patch"
        self.assertIsNone(ask("apply_patch", patch % "src/a.py"))
        self.assertEqual(ask("apply_patch", patch % "../other/keep.txt"), "deny")
        self.assertEqual(ask("apply_patch", patch % "src/a.py\n*** Move to: ../other/a.py"), "deny")
        self.assertEqual(ask("apply_patch", "*** Begin Patch\n*** Delete File: .homebound.json\n*** End Patch"), "deny")
        self.assertEqual(ask("apply_patch", "something else"), "deny")
        self.assertIsNone(ask("mcp__x__y", "rm -rf ../other"))

    def test_cursor(self):
        def shell(command, cwd="", **more):
            return self.call("cursor", {"hook_event_name": "beforeShellExecution", "command": command, "cwd": cwd,
                                        "sandbox": False, "workspace_roots": [self.app], **more})["permission"]

        self.assertEqual(shell("rm -rf build"), "allow")
        self.assertEqual(shell("rm -rf ../other"), "deny")
        self.assertEqual(shell("rm -rf ../src", self.app + "/build"), "allow")
        self.assertEqual(shell("rm -rf ../../other", self.app + "/build"), "deny")
        self.assertEqual(shell(None), "deny")

        def tool(name, **given):
            return self.call("cursor", {"hook_event_name": "preToolUse", "tool_name": name, "tool_input": given,
                                        "cwd": self.app, "workspace_roots": [self.app]})["permission"]

        self.assertEqual(tool("Write", file_path=self.app + "/src/a.py"), "allow")
        self.assertEqual(tool("Write", path=self.base + "/other/keep.txt"), "deny")
        self.assertEqual(tool("Delete", path=self.app + "/.homebound.json"), "deny")
        self.assertEqual(tool("Write", something="x"), "deny")
        self.assertEqual(tool("Read", file_path="/etc/passwd"), "allow")

    def test_gemini(self):
        def ask(tool, **given):
            said = self.call("gemini", {"session_id": "1", "cwd": self.app, "hook_event_name": "BeforeTool", "tool_name": tool,
                                        "tool_input": given}, GEMINI_PROJECT_DIR=self.app)
            return said and said["decision"]

        self.assertIsNone(ask("run_shell_command", command="rm -rf build"))
        self.assertEqual(ask("run_shell_command", command="rm -rf ../other"), "deny")
        self.assertIsNone(ask("run_shell_command", command="rm -rf ../src", dir_path="build"))
        self.assertEqual(ask("run_shell_command", command="rm -rf ../../other", dir_path="build"), "deny")
        self.assertEqual(ask("run_shell_command", command="rm keep.txt", dir_path=self.base + "/other"), "deny")
        self.assertIsNone(ask("write_file", file_path="src/new.py", content="x"))
        self.assertEqual(ask("write_file", file_path="../other/keep.txt", content="x"), "deny")
        self.assertEqual(ask("replace", file_path=".homebound.json", old_string="a", new_string="b"), "deny")
        self.assertIsNone(ask("read_file", file_path="/etc/passwd"))

    def test_what_cannot_be_read_is_a_no(self):
        for text in ("", "{", "[]", "3", "null"):
            self.assertEqual(self.call("cursor", text)["permission"], "deny", text)
            self.assertEqual(self.call("gemini", text)["decision"], "deny", text)
            self.assertIn("hookSpecificOutput", self.call("codex", text), text)

    def run_main(self, *arguments, folder=None):
        out = io.StringIO()
        before = os.getcwd()
        os.chdir(folder or self.app)
        try:
            with mock.patch.dict(os.environ, {"HOME": self.home}, clear=True), mock.patch("sys.stdout", out):
                code = entry.main(list(arguments))
        finally:
            os.chdir(before)
        return code, out.getvalue()

    def test_setup(self):
        for agent, name in (("codex", ".codex/hooks.json"), ("cursor", ".cursor/hooks.json"), ("gemini", ".gemini/settings.json")):
            with self.subTest(agent=agent):
                path, environment = self.home + "/" + name, {"HOME": self.home}
                self.assertFalse(agents.is_on(agent, environment))
                os.makedirs(os.path.dirname(path))
                event = next(iter(agents.entries(agent, "x")))
                mine = {"theme": "dark", "hooks": {event: [{"command": "mine"}], "other": []}}
                with open(path, "w") as file:
                    json.dump(mine, file)
                for _ in range(2):  # the second time changes nothing
                    self.assertEqual(self.run_main("setup", agent)[0], 0)
                self.assertTrue(agents.is_on(agent, environment))
                with open(path) as file:
                    found = json.load(file)
                self.assertEqual((found["theme"], found["hooks"][event][0]), ("dark", {"command": "mine"}))
                self.assertEqual(len(found["hooks"][event]), 2)
                self.assertEqual(self.run_main("setup", agent, "--remove")[0], 0)
                self.assertFalse(agents.is_on(agent, environment))
                with open(path) as file:
                    found = json.load(file)
                found.pop("version", None)
                self.assertEqual(found, mine)
                for broken in ("{", "[]", '{"hooks": 3}', '{"hooks": {"x": 3}}'):
                    with open(path, "w") as file:
                        file.write(broken)
                    self.assertEqual(self.run_main("setup", agent)[0], 1)
                    with open(path) as file:
                        self.assertEqual(file.read(), broken)

    def test_the_command_that_setup_writes_works(self):
        self.run_main("setup", "gemini")
        with open(self.home + "/.gemini/settings.json") as file:
            command = json.load(file)["hooks"]["BeforeTool"][0]["hooks"][0]["command"]
        done = subprocess.run(command, shell=True, capture_output=True, text=True, input=json.dumps(
            {"cwd": self.app, "tool_name": "run_shell_command", "tool_input": {"command": "rm -rf ../other"}}))
        self.assertEqual(json.loads(done.stdout)["decision"], "deny")

    def test_doctor(self):
        code, text = self.run_main("doctor", folder=self.app + "/src")
        self.assertEqual(code, 0)
        self.assertIn("Project folder:   %s\n" % self.app, text)
        self.assertIn("All is well.", text)
        self.assertIn("not looked at", text)
        with open(self.app + "/.homebound.json", "w") as file:
            file.write("{")
        self.assertEqual(self.run_main("doctor")[0], 1)
