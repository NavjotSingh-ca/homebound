"""The command line, and the hook that an agent calls before each tool call."""

import argparse
import json
import os
import re
import signal
import sys
import time

from . import __version__, agents, core
from .effects import Refuse, Shell, show
from .policy import Policy
from .undo import Failed, Off, TooLarge, Undo, in_background, write_json

FILE_TOOLS = {"Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
SHELL_TOOLS = ("Bash", "Monitor")
PROGRAM = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "homebound")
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


def judge(event, environment, seen=None):
    """The reason to refuse a tool call, or None. Adds what it found out to `seen`: (what, tool, policy, may it act?)."""
    seen = [] if seen is None else seen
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
            seen.append((text, tool, policy, bool(policy.asked)))
        elif isinstance(given.get("command"), str):
            shell = Shell(Policy(project, environment), folder)
            shell.check(given["command"])
            seen.append((given["command"], tool, shell.policy, shell.acts))
        elif given.get("command") is not None:
            return "homebound cannot read this call, so the answer is no."
    except Refuse as reason:
        return "homebound said no. " + str(reason)
    return None


def judge_for(agent, event, environment, seen=None):
    """As `judge`, for a call in the form of another agent."""
    try:
        calls, project = agents.event_of(agent, event, environment)
    except agents.Unreadable as error:
        return "homebound cannot read this call from %s (%s), so the answer is no." % (agents.FULL[agent], error)
    if agent != "claude":
        environment = {name: value for name, value in environment.items() if name != "CLAUDE_PROJECT_DIR"}
        if project:
            environment["CLAUDE_PROJECT_DIR"] = project
    return next((reason for reason in (judge(call, environment, seen) for call in calls) if reason), None)


def save_before(agent, seen, environment, call=None):
    """Makes a copy of the project before an action that may change it. Returns a reason to refuse the action, or None.

    If there can be no copy, only an action that may lose work is refused.
    """
    seen = [one for one in seen if one[3] and one[2].undo]
    if not seen:
        return None
    policy = seen[0][2]
    undo = Undo(show(policy.project), environment)
    if undo.why_off():
        return None
    risky = any(one[2].risky for one in seen)
    try:
        if not undo.ready():  # the first copy of a large project takes a while, so it goes on by itself if need be
            in_background(PROGRAM, "save", "--project", show(policy.project), environment=environment)
            end = time.monotonic() + 5
            while not undo.ready():
                if undo.why_off():
                    return None
                if time.monotonic() > end:
                    return ("homebound is still making its first copy of this project, so that all can be undone. "
                            "Try again in a moment.") if risky else None
                time.sleep(0.02)
        with undo.locked():
            step = undo.save(" ".join(one[0] for one in seen), seen[0][1], agent, [pair for one in seen for pair in one[2].asked],
                             **({"call": call} if isinstance(call, str) else {}))
        if undo.needs_tidying(step):
            in_background(PROGRAM, "tidy", "--project", show(policy.project), environment=environment)
    except Off as reason:
        turn_off(undo, reason)
    except TooLarge as reason:
        return ("homebound said no. This would delete %s, which is too large to keep a copy of. The user can do it themselves."
                % reason)
    except (Failed, OSError) as reason:
        if risky:
            return ("homebound could not make a copy first (%s), so the answer to a command that may lose work is no. The user "
                    "can do it themselves. `homebound forget` starts afresh, and {\"undo\": false} in .homebound.json switches this off." % reason)
    return None


BACKGROUND = re.compile(r"(?<![&<>|\\])&(?![&>])")


def after(agent):
    """The hook that runs after a tool call. It never says anything, and never fails."""
    signal.signal(signal.SIGALRM, too_long)
    signal.setitimer(signal.ITIMER_REAL, PATIENCE)
    try:
        event, environment = json.load(sys.stdin), dict(os.environ)
        calls, project = agents.event_of(agent, event, environment)
        what = " ".join(call["tool_input"].get("command") or call["tool_input"].get("file_path") or call["tool_input"].get("notebook_path")
                        or "" for call in calls)
        if not calls or not what or calls[0]["tool_input"].get("run_in_background") or (
                calls[0]["tool_name"] == "Bash" and BACKGROUND.search(what)):
            return 0  # it still goes on, so that this is not the moment after it
        undo = Undo(project or environment.get("CLAUDE_PROJECT_DIR") or project_of(calls[0]["cwd"]), environment)
        if undo.ready() and not undo.why_off():
            with undo.locked():
                undo.save_after(event.get("tool_use_id"), what)
    except (Exception, TooLong):
        pass
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
    if agent == "cursor":
        print("{}")
    return 0


def turn_off(undo, reason):
    os.makedirs(undo.at, exist_ok=True)
    write_json(undo.at + "/off", str(reason))


def too_long(*_):
    raise TooLong


def hook(agent="claude"):
    if hasattr(signal, "setitimer"):
        signal.signal(signal.SIGALRM, too_long)
        signal.setitimer(signal.ITIMER_REAL, PATIENCE)
    try:
        seen, environment = [], dict(os.environ)
        event = json.load(sys.stdin)
        reason = judge_for(agent, event, environment, seen) or save_before(agent, seen, environment, event.get("tool_use_id"))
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
    undo = Undo(home)
    off = "off in .homebound.json" if not policy.undo else undo.why_off()
    steps = undo.log() if undo.ready() else []
    print("Undo:             %s" % ("not possible: " + off if off else "%d actions saved in %s" % (
        sum(one["kind"] == "action" for one in steps), undo.at) if steps else "on. The first copy is made before the first action."))
    print("Unsaved work:     %s" % ("kept" if policy.keep_unsaved else
                                    'not looked at' + (", but undo brings it back" if not off else "")))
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


def ago(when):
    seconds = max(0, int(time.time() - when))
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            return "%d %s%s ago" % (seconds // size, name, "s" if seconds >= 2 * size else "")
    return "just now"


def summary(undo, step, after):
    """In a few words, what is different after a step."""
    count = {"A": 0, "D": 0, "M": 0}
    tree, state = step.get("after", [after["tree"], after["state"]])
    for status, _, _, _ in undo.changes(step["tree"], tree):
        count["M" if status == "T" else status] += 1
    count["D"] += sum(not os.path.lexists(os.path.join(undo.project, path)) for path, _ in step.get("aside", []))
    words = ["%d %s" % (count[key], name) for key, name in (("D", "gone"), ("M", "changed"), ("A", "new")) if count[key]]
    words += ["git"] if undo.git_changes(step["state"], state) else []
    return ", ".join(words)


def show_log(undo, most):
    with undo.locked(30):
        steps = [one for one in undo.log() if one["kind"] != "look"]
        if not steps:
            print("Nothing was saved for this project yet.")
            return 0
        now = undo.save("look", kind="look")
        undo.forget_last(now)
        found, later = [], now
        for step in reversed(steps):
            what = " ".join(step["what"].split())
            found.append((str(step["id"]), ago(step["time"]), step["agent"], what if len(what) <= 60 else what[:57] + "...",
                          summary(undo, step, later) or "-"))
            later = step
            if len(found) == most:
                break
    wide = [max(len(row[i]) for row in found) for i in range(4)]
    for row in reversed(found):
        print("%s  %s  %s  %s  %s" % (row[0].rjust(wide[0]), row[1].ljust(wide[1]), row[2].ljust(wide[2]), row[3].ljust(wide[3]), row[4]))
    print("\n`homebound undo` takes back the last one that changed something, `homebound undo %s` all since %s." % (
        found[0][0], found[0][0]))
    return 0


def show_step(undo, number):
    with undo.locked(30):
        steps = undo.log()
        step = next((one for one in steps if one["id"] == number), None)
        if step is None:
            raise Failed("there is no action %d. `homebound log` lists them" % number)
        later = next((one for one in steps if one["id"] > number), None)
        if later is None:
            later = undo.save("look", kind="look")
            undo.forget_last(later)
        print("%d, %s, %s: %s\n" % (number, ago(step["time"]), step["agent"], step["what"]), flush=True)
        text = undo.git("diff-tree", "-r", "-p", "--stat", "--no-renames", step["tree"], step["after"][0] if "after" in step else later["tree"])
    sys.stdout.flush()
    os.write(1, text or b"No file is different.\n")
    return 0


def tell(done, what, report):
    print("%s %s" % (done, " ".join(what.split())[:200]))
    for name, words in (("files", "back"), ("removed", "removed")):
        for path in report[name][:10]:
            print("  %s: %s" % (path, words))
        if len(report[name]) > 10:
            print("  and %d more" % (len(report[name]) - 10))
    for line in report["git"]:
        print("  git: %s" % line)
    for path, reason in report["kept"]:
        print("  NOT put back: %s (%s)" % (path, reason))
    for path, both in report["yours"][:10]:
        print("  kept as it is: %s (you changed it%s)" % (path, " after the agent did" if both else ""))
    if len(report["yours"]) > 10:
        print("  and %d more" % (len(report["yours"]) - 10))
    if not any(report[name] for name in ("files", "removed", "git", "kept")):
        print("  Nothing was different.")


def time_travel(given, folder):
    """The commands that work with the copies."""
    project = os.path.realpath(given.project or os.environ.get("CLAUDE_PROJECT_DIR") or project_of(folder))
    undo = Undo(project)
    try:
        if given.action == "save":
            if given.background:
                in_background(PROGRAM, "save", "--project", project)
                return 0
            if undo.why_off() or not Policy(project).undo:
                return 0
            undo.wait = 600  # nobody waits for this one
            try:
                with undo.locked(1 if undo.ready() else 0.1):
                    if not undo.ready():
                        undo.save("start", kind="look")
            except Off as reason:
                turn_off(undo, reason)
            return 0
        if given.action == "forget":
            undo.forget()
            print("All copies of %s are deleted." % project)
            return 0
        if undo.why_off():
            raise Failed("there is no undo here: %s" % undo.why_off())
        if given.action == "tidy":
            undo.tidy()
        elif given.action == "log":
            return show_log(undo, given.n)
        elif given.action == "show":
            return show_step(undo, given.number)
        elif given.action == "redo":
            step, report = undo.redo()
            undone = next((one for one in undo.log() if one["id"] == step["to"]), step)
            tell("Did it again:", undone["what"], report)
        else:
            step, report = undo.undo(given.number, [os.path.join(folder, one) for one in given.only], given.just, given.all)
            tell("Took back:" if step["kind"] == "action" else "Went back to before:", step["what"], report)
            print("\nThis is an undo that you can undo: homebound redo" if not given.only and not given.just else
                  "\nTo take this back too: homebound undo %d" % undo.log()[-1]["id"])
            return 1 if report["kept"] else 0
    except (Failed, OSError) as reason:
        print("homebound: %s." % reason)
        return 1
    return 0


def set_up(agent, remove):
    program = PROGRAM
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


def undo_parser(commands):
    def add(name, about, shown=True):
        one = commands.add_parser(name, description=about, **({"help": about} if shown else {}))
        one.add_argument("--project", help="the project folder (default: the nearest one with .git)")
        return one

    one = add("undo", "Put everything back as it was before the last action of an agent, or before action NUMBER.")
    one.add_argument("number", nargs="?", type=int)
    one.add_argument("--only", action="append", default=[], metavar="PATH", help="only this file or folder")
    one.add_argument("--just", action="store_true", help="only what this one action changed, and keep what came after it")
    one.add_argument("--all", action="store_true", help="also what you changed yourself since then")
    add("redo", "Take back the last undo.")
    add("log", "List the actions that can be undone.").add_argument("-n", type=int, default=15, help="how many")
    add("show", "Show what an action changed.").add_argument("number", type=int)
    add("forget", "Delete all copies of this project.")
    add("save", "Make the first copy now.", shown=False).add_argument("--background", action="store_true")
    add("tidy", "Drop old copies.", shown=False)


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
    undo_parser(commands)
    about = "Show what holds in this project, and whether homebound works."
    commands.add_parser("doctor", help=about, description=about).add_argument("--project", help="the project folder")
    about = "Switch homebound on for another agent, in your own settings of it."
    one = commands.add_parser("setup", help=about, description=about)
    one.add_argument("agent", choices=[agent for agent in agents.AGENTS if agent != "claude"])
    one.add_argument("--remove", action="store_true", help="switch it off again")
    one = commands.add_parser("hook", help="Read a tool call from standard input and answer it.")
    one.add_argument("--agent", choices=agents.AGENTS, default="claude")
    one.add_argument("--after", action="store_true", help="the call is over")
    given = parser.parse_args(arguments)
    if given.action == "hook":
        return after(given.agent) if given.after else hook(given.agent)
    if given.action == "setup":
        return set_up(given.agent, given.remove)
    try:
        folder = os.getcwd()
    except FileNotFoundError:  # it is what the agent deleted
        folder = os.environ.get("PWD") or "/"
    if given.action in ("undo", "redo", "log", "show", "save", "tidy", "forget"):
        return time_travel(given, folder)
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
