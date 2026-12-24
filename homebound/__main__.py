"""The command line, and the hook that Claude Code calls before each tool call."""

import argparse
import json
import os
import signal
import sys

from . import __version__, core
from .effects import Refuse, Shell, show
from .policy import Policy

FILE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
SHELL_TOOLS = ("Bash", "Monitor")
PATIENCE = 10  # seconds for one call. After the 20 in hooks.json, an older Claude Code would let the call go on.


class TooLong(BaseException):
    """Not an Exception, so that nothing on the way takes it for a fault of its own."""


def project_of(folder):
    """The nearest folder upward that holds .git or .homebound.json, or the folder itself."""
    at = folder
    while True:
        if os.path.lexists(os.path.join(at, ".git")) or os.path.lexists(os.path.join(at, ".homebound.json")):
            return at
        if os.path.dirname(at) == at:
            return folder
        at = os.path.dirname(at)


def judge(event, environment):
    """The reason to refuse a tool call, or None."""
    tool, given = event.get("tool_name"), event.get("tool_input") or {}
    if not isinstance(tool, str) or not isinstance(given, dict):
        return "homebound cannot read this call, so the answer is no."
    if tool not in FILE_TOOLS and tool not in SHELL_TOOLS:
        return None
    if os.name == "nt":
        return "homebound does not work on Windows yet, only inside WSL. Remove it to go on."
    try:
        folder = event.get("cwd") or os.getcwd()
        if not isinstance(folder, str) or not folder.startswith("/"):
            return "homebound cannot tell which folder this call is in, so the answer is no."
        project = environment.get("CLAUDE_PROJECT_DIR") or project_of(folder)
        if tool in FILE_TOOLS:
            # Claude Code keeps its plans and its memory in these two folders, and writes them with its file tools.
            home = environment.get("HOME") or os.path.expanduser("~")
            policy = Policy(project, environment, [home + "/.claude/plans", home + "/.claude/projects"])
            text = given.get(FILE_TOOLS[tool])
            if not isinstance(text, str):
                return "homebound found no file name in this call."
            # Claude Code gives full paths. Should it ever leave this to the tool, `~` still means the home folder.
            for path in {text, home + text.strip()[1:] if text.strip() == "~" or text.strip().startswith("~/") else text}:
                Shell(policy, folder).check_path(path, "write to")
        elif isinstance(given.get("command"), str):
            Shell(Policy(project, environment), folder).check(given["command"])
        elif given.get("command") is not None:
            return "homebound cannot read this call, so the answer is no."
    except Refuse as reason:
        return "homebound said no. " + str(reason)
    return None


def too_long(*_):
    raise TooLong


def hook():
    if hasattr(signal, "setitimer"):
        signal.signal(signal.SIGALRM, too_long)
        signal.setitimer(signal.ITIMER_REAL, PATIENCE)
    try:
        reason = judge(json.load(sys.stdin), os.environ)
        if hasattr(signal, "setitimer"):
            signal.setitimer(signal.ITIMER_REAL, 0)
    except TooLong:
        reason = "homebound could not work out this command in %d seconds, so the answer is no. Split it up." % PATIENCE
    except Exception as error:  # a fault of homebound's own must not open the gate
        reason = "homebound failed while checking this call (%s: %s), so the answer is no." % (
            type(error).__name__, error)
    if reason:
        json.dump({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                          "permissionDecisionReason": reason}}, sys.stdout)
    return 0


def main(arguments=None):
    parser = argparse.ArgumentParser(prog="homebound", description="Keeps AI coding agents inside a project folder.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name, about, what in (("check", "Would this shell command be allowed? Nothing is run.", "command"),
                              ("write", "Would an agent be allowed to write this file?", "file"),
                              ("where", "Where does this path really lead?", "path")):
        one = commands.add_parser(name, help=about, description=about)
        one.add_argument(what)
        one.add_argument("--project", help="the project folder (default: the nearest one with .git)")
    commands.add_parser("hook", help="Read a Claude Code tool call from standard input and answer it.")
    given = parser.parse_args(arguments)
    if given.action == "hook":
        return hook()
    folder = os.getcwd()
    try:
        if given.action == "where":
            start = () if given.path.startswith("/") else Policy.locate(folder)
            print(show(core.resolve(core.MAX_LINKS, core.read_link, core.FOLLOW, start, core.pieces(given.path))))
            return 0
        shell = Shell(Policy(given.project or project_of(folder)), folder)
        if given.action == "write":
            shell.check_path(given.file, "write to")
        else:
            shell.check(given.command)
    except (Refuse, core.Unclear, RecursionError) as reason:
        print("no: %s" % reason)
        return 1
    print("yes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
