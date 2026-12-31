"""The command line, and the hook that an agent calls before each tool call."""

import argparse
import json
import os
import signal
import sys

from . import __version__, agents, core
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


def judge_for(agent, event, environment):
    """As `judge`, for a call in the form of another agent."""
    try:
        calls, project = agents.event_of(agent, event, environment)
    except agents.Unreadable as error:
        return "homebound cannot read this call from %s (%s), so the answer is no." % (agents.FULL[agent], error)
    if agent != "claude":
        environment = {name: value for name, value in environment.items() if name != "CLAUDE_PROJECT_DIR"}
        if project:
            environment["CLAUDE_PROJECT_DIR"] = project
    return next((reason for reason in (judge(call, environment) for call in calls) if reason), None)


def too_long(*_):
    raise TooLong


def hook(agent="claude"):
    if hasattr(signal, "setitimer"):
        signal.signal(signal.SIGALRM, too_long)
        signal.setitimer(signal.ITIMER_REAL, PATIENCE)
    try:
        reason = judge_for(agent, json.load(sys.stdin), dict(os.environ))
        if hasattr(signal, "setitimer"):
            signal.setitimer(signal.ITIMER_REAL, 0)
    except TooLong:
        reason = "homebound could not work out this command in %d seconds, so the answer is no. Split it up." % PATIENCE
    except Exception as error:  # a fault of homebound's own must not open the gate
        reason = "homebound failed while checking this call (%s: %s), so the answer is no." % (
            type(error).__name__, error)
    said = agents.answer(agent, reason)
    if said:
        json.dump(said, sys.stdout)
    return 0


def doctor(project, folder):
    """Shows what holds here, and tries the rule on two commands. Returns 0 if all is well."""
    policy = Policy(project or project_of(folder))
    home = show(policy.project)
    print("homebound %s" % __version__)
    print("Project folder:   %s" % home)
    if not os.path.lexists(home + "/.git"):
        print("                  It holds no .git, so there is no way back from a mistake inside it.")
    print("May change too:   %s" % ", ".join(show(place) for place in policy.folders[1:]))
    guards = sorted({show(place) for place in policy.guarded if os.path.lexists(show(place))})
    print("Guarded:          %s" % (", ".join(os.path.relpath(place, home) for place in guards) or "nothing that is there now"))
    print("Unsaved work:     %s" % ("kept" if policy.keep_unsaved else
                                    'not looked at. Put {"keep_unsaved": true} in .homebound.json to keep it.'))
    states = {True: "on", False: "not set up", None: "its settings cannot be read"}
    for agent in agents.AGENTS:
        print("%-17s %s" % (agents.FULL[agent] + ":", states[agents.is_on(agent, os.environ)]))
    good = True
    for command, wanted in (("rm -rf /homebound-doctor", False), ("rm -rf homebound-doctor", True)):
        try:
            Shell(policy, home).check(command)
            said = True
        except Refuse:
            said = False
        good = good and said == wanted
        print("%-17s %s: %s" % ("Test:", command, ("allowed" if said else "refused") + ("" if said == wanted else ", which is wrong")))
    print("All is well." if good else "Something is wrong. Please open an issue.")
    return 0 if good else 1


def set_up(agent, remove):
    program = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "homebound")
    if not os.path.exists(program):
        print("Run this from a copy of the repository: git clone https://github.com/NavjotSingh-ca/homebound")
        return 1
    try:
        path = agents.set_up(agent, program, os.environ, remove)
    except (OSError, ValueError) as error:
        print("homebound cannot change %s (%s). Nothing was changed." % (agents.settings_file(agent, os.environ), error))
        return 1
    print("homebound is %s %s." % ("no longer in" if remove else "now in", path))
    if not remove:
        print("It runs %s, so leave that where it is." % program)
        print("In Codex, open /hooks and trust it. Until you do, Codex goes on without it." if agent == "codex" else
              "Restart %s to be sure that it reads this." % agents.FULL[agent])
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
    about = "Show what holds in this project, and whether homebound works."
    commands.add_parser("doctor", help=about, description=about).add_argument("--project", help="the project folder")
    about = "Switch homebound on for another agent, in your own settings of it."
    one = commands.add_parser("setup", help=about, description=about)
    one.add_argument("agent", choices=[agent for agent in agents.AGENTS if agent != "claude"])
    one.add_argument("--remove", action="store_true", help="switch it off again")
    one = commands.add_parser("hook", help="Read a tool call from standard input and answer it.")
    one.add_argument("--agent", choices=agents.AGENTS, default="claude")
    given = parser.parse_args(arguments)
    if given.action == "hook":
        return hook(given.agent)
    if given.action == "setup":
        return set_up(given.agent, given.remove)
    folder = os.getcwd()
    try:
        if given.action == "doctor":
            return doctor(given.project, folder)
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
