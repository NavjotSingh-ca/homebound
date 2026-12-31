"""How agents other than Claude Code ask before a tool call, and how homebound is switched on for them.

Each agent sends its own JSON to a hook. `event_of` puts that in the form that Claude Code uses, so that all of them are
judged in the same way, and `answer` puts the answer in the form that the agent reads. Codex uses Claude Code's form.
This follows the documentation of December 2026:
  Codex       https://learn.chatgpt.com/codex/hooks.md
  Cursor      https://cursor.com/docs/hooks
  Gemini CLI  https://geminicli.com/docs/hooks/reference
"""

import json
import os
import re
import shlex

AGENTS = ("claude", "codex", "cursor", "gemini")
FULL = {"codex": "Codex", "cursor": "Cursor", "gemini": "Gemini CLI", "claude": "Claude Code"}
PATCHED = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+?)\s*$", re.M)
FILE_KEYS = ("file_path", "path", "target_file", "filePath", "notebook_path")


class Unreadable(Exception):
    """This is not what the agent's documentation says. That counts as a no."""


def text_of(given, *names):
    return next((given[name] for name in names if isinstance(given.get(name), str) and given[name]), None)


def event_of(agent, event, environment):
    """The calls to judge, as Claude Code would send them, and the project folder if the agent names it."""
    if agent == "claude":
        return [event], None
    if not isinstance(event, dict):
        raise Unreadable("the call is no JSON object")
    given = event.get("tool_input")
    given = given if isinstance(given, dict) else {}
    tool, folder, project = event.get("tool_name"), text_of(event, "cwd"), None
    if agent == "cursor":
        roots = [root for root in event.get("workspace_roots") or [] if isinstance(root, str)]
        project = environment.get("CURSOR_PROJECT_DIR") or (roots[0] if roots else None)
        folder = text_of(given, "working_directory") or folder or project  # Cursor may leave `cwd` empty
        if event.get("hook_event_name") == "beforeShellExecution":
            tool, given = "Shell", event
    if agent == "gemini":
        project = environment.get("GEMINI_PROJECT_DIR")
        folder = os.path.join(folder or project or "", text_of(given, "dir_path") or "") or None
    if folder is None:
        raise Unreadable("it does not say which folder this is in")
    if tool in ("Bash", "Shell", "run_shell_command"):
        command = text_of(given, "command")
        if command is None:
            raise Unreadable("it holds no command")
        return [{"tool_name": "Bash", "tool_input": {"command": command}, "cwd": folder}], project
    if tool == "apply_patch":
        paths = PATCHED.findall(text_of(given, "command", "input", "patch") or "")
        if not paths:
            raise Unreadable("it does not say which files the patch changes")
    elif tool in ("Write", "Delete", "Edit", "write_file", "replace"):
        paths = [path for path in [text_of(given, *FILE_KEYS)] if path]
        if not paths:
            raise Unreadable("it names no file")
    else:
        return [], project
    return [{"tool_name": "Write", "tool_input": {"file_path": path}, "cwd": folder} for path in paths], project


def answer(agent, reason):
    """What to print. None stands for nothing."""
    if agent == "cursor":
        # Cursor takes silence for a fault. Its "allow" does not skip the questions that it asks the user itself.
        return {"permission": "deny", "user_message": reason, "agent_message": reason} if reason else {"permission": "allow"}
    if not reason:
        return None
    if agent == "gemini":
        return {"decision": "deny", "reason": reason}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


# ── Setup ──


def settings_file(agent, environment):
    home = environment.get("HOME") or os.path.expanduser("~")
    return {"codex": os.path.join(environment.get("CODEX_HOME") or home + "/.codex", "hooks.json"),
            "cursor": home + "/.cursor/hooks.json", "gemini": home + "/.gemini/settings.json"}[agent]


def entries(agent, program):
    """What to add to the settings: the name of an event -> one entry."""
    command = "python3 %s hook --agent %s" % (shlex.quote(program), agent)
    if agent == "cursor":
        one = {"command": command, "timeout": 20, "failClosed": True}
        return {"beforeShellExecution": one, "preToolUse": dict(one, matcher="Write|Delete"),
                **{name: {"command": command + " --after", "timeout": 20, "matcher": "Shell|Write|Delete"}
                   for name in ("postToolUse", "postToolUseFailure")}}
    if agent == "gemini":  # it counts in milliseconds
        return {name: {"matcher": "run_shell_command|write_file|replace", "hooks": [
            {"name": "homebound", "type": "command", "command": command + more, "timeout": 20000}]}
            for name, more in (("BeforeTool", ""), ("AfterTool", " --after"))}
    return {"PreToolUse": {"matcher": "Bash|apply_patch", "hooks": [{"type": "command", "command": command, "timeout": 20}]},
            "PostToolUse": {"matcher": "Bash|apply_patch", "hooks": [
                {"type": "command", "command": command + " --after", "timeout": 20, "async": True}]}}


def is_ours(entry):
    """Does an entry in the settings run homebound?"""
    return bool(re.search(r"homebound['\"\\]* hook\b", json.dumps(entry)))


def read_settings(path):
    try:
        with open(path, encoding="utf-8") as file:
            found = json.load(file)
    except FileNotFoundError:
        return {}
    if not isinstance(found, dict) or not isinstance(found.get("hooks", {}), dict) or not all(
            isinstance(one, list) for one in found.get("hooks", {}).values()):
        raise ValueError("it does not look like the settings of hooks")
    return found


def set_up(agent, program, environment, remove=False):
    """Adds homebound to the user's own settings of an agent, or takes it out. All else in them stays. Returns the path."""
    path = settings_file(agent, environment)
    found = read_settings(path)
    hooks = {name: kept for name, given in found.get("hooks", {}).items()
             for kept in [[entry for entry in given if not is_ours(entry)]] if kept or not given}
    for name, entry in {} if remove else entries(agent, program).items():
        hooks.setdefault(name, []).append(entry)
    if remove and "hooks" not in found:
        return path
    found["hooks"] = hooks
    if agent == "cursor":
        found.setdefault("version", 1)
    path = os.path.realpath(path)  # a link into a folder of dotfiles stays a link
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = json.dumps(found, indent=2, ensure_ascii=False) + "\n"
    with open(path + ".homebound-new", "w", encoding="utf-8") as file:
        file.write(text)
    if os.path.exists(path):
        os.chmod(path + ".homebound-new", os.stat(path).st_mode & 0o777)
    os.replace(path + ".homebound-new", path)
    return path


def is_on(agent, environment):
    """Is homebound in the user's settings of this agent? None if it cannot be told."""
    try:
        if agent == "claude":
            home = environment.get("CLAUDE_CONFIG_DIR") or (environment.get("HOME") or os.path.expanduser("~")) + "/.claude"
            with open(home + "/settings.json", encoding="utf-8") as file:
                plugins = json.load(file).get("enabledPlugins") or {}
            return any(name.startswith("homebound@") and on for name, on in plugins.items())
        return any(is_ours(entry) for given in read_settings(settings_file(agent, environment)).get("hooks", {}).values()
                   for entry in given)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, AttributeError):
        return None
