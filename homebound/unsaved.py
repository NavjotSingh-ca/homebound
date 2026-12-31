"""Would a git command throw away work that is saved nowhere? Only asked if .homebound.json says "keep_unsaved": true.

Once work is committed or stashed, git can bring it back. `git reset --hard`, `git clean -f` and a few others delete
what is neither. For this one question homebound asks git itself, with `git status` and `git clean -n`, which change
nothing. The answer is about the moment before the command, so work has to be saved in a command of its own.
"""

import os
import re
import subprocess

from .parts import Mystery, Refuse, options

WAIT = 6  # seconds for one question. The whole call has 10.
# `git clean -x` may delete these: a program made them, and makes them again.
MADE_AGAIN = {"node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".DS_Store"}


def ask_git(folder, *words):
    """What git prints, or None if there is no repository, and so nothing to lose."""
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    environment.update(LC_ALL="C", GIT_OPTIONAL_LOCKS="0")
    try:
        done = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", *words], cwd=folder,
                              env=environment, stdin=subprocess.DEVNULL, capture_output=True, timeout=WAIT)
    except (FileNotFoundError, NotADirectoryError):
        return None  # no such folder yet, or no git
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        raise Refuse("homebound could not ask git what is unsaved in %s (%s)." % (folder, type(error).__name__))
    if done.returncode:
        said = os.fsdecode(done.stderr).strip()
        if "not a git repository" in said or "must be run in a work tree" in said:  # the second one inside .git
            return None
        raise Refuse("homebound could not ask git what is unsaved in %s: %s" % (folder, said[:200]))
    return os.fsdecode(done.stdout)


def is_commit(folder, name):
    try:
        return bool(ask_git(folder, "rev-parse", "--verify", "--quiet", name + "^{commit}"))
    except Refuse:
        return False


def changed(folder, paths=(), staged=True, untracked=False, conflicts=True):
    """Files with changes that no commit holds. `staged` counts those that only the index holds too."""
    text = ask_git(folder, "status", "--porcelain", "-z", "--no-renames", "--ignore-submodules=all",
                   "--untracked-files=" + ("all" if untracked else "no"), "--", *paths)
    found = []
    for line in (text or "").split("\0"):
        index, tree, name = line[:1], line[1:2], line[3:]
        if not name or not conflicts and ("U" in line[:2] or line[:2] == "AA"):
            continue
        # A file that is gone has nothing left to lose.
        if index == "?" or tree in ("M", "T", "A", "U") or index == "U" or staged and index in ("M", "T", "A"):
            found.append(name)
    return found


def cleaned(folder, args):
    """What this `git clean` would delete, without what programs make again and without empty folders."""
    given, paths = options(args, "-e", "--exclude")
    words = ["-n"]
    for name, value in given:
        if name in ("-e", "--exclude"):
            if isinstance(value, Mystery) or value is None:
                continue  # one exclusion less only finds more
            words += ["-e", value.text]
        elif name in ("-d", "-x", "-X", "-f", "--force"):
            words.append(name)
    text = ask_git(folder, "clean", *words, "--", *known(paths))
    names = re.findall(r"^Would remove (.*)$", text or "", re.M)
    return [name for name in names if not made_again(name) and holds_something(os.path.join(folder, name))]


def made_again(name):
    return name.endswith(".pyc") or bool(MADE_AGAIN & set(name.rstrip("/").split("/")))


def below(folder):
    """Unsaved files in a folder that is about to be deleted, as paths from the top of its repository, and that top.

    What git ignores is not counted: a build folder, for example. A repository inside is asked for itself.
    """
    top = (ask_git(folder, "rev-parse", "--show-toplevel") or "").rstrip("\n")
    if not top:
        return "", []
    found = []
    for name in changed(folder, ["."], untracked=True):
        inner = os.path.join(top, name)
        if name.endswith("/") and os.path.lexists(os.path.join(inner, ".git")):
            found += [name + one for one in changed(inner, untracked=True)]
        elif not made_again(name):
            found.append(name)
    return top, found


def holds_something(path):
    if os.path.islink(path) or not os.path.isdir(path):
        return True
    return any(files or any(os.path.islink(os.path.join(at, name)) for name in folders)
               for at, folders, files in os.walk(path))


def known(paths):
    """The paths as git reads them, or none, which stands for everything, if one of them is unknown."""
    return [] if any(isinstance(path, Mystery) for path in paths) else [path.text for path in paths]


def said(found, *names):
    """Is one of these options given? git also takes `--har` for --hard."""
    return any(given == name or len(given) > 3 and given.startswith("--") and name.startswith(given)
               for given, _ in found for name in names)


def split(args):
    """The arguments before and after `--`, or None for the second if there is no `--`."""
    for place, arg in enumerate(args):
        if not isinstance(arg, Mystery) and arg.text == "--":
            return args[:place], args[place + 1 :]
    return args, None


def lost(what, args, folder):
    """The files whose changes `git WHAT ARGS` would throw away in this folder."""
    front, after = split(args)
    if what == "clean":
        return cleaned(folder, args)
    if what == "reset":
        found = options(front)[0]
        return changed(folder) if said(found, "--hard", "--merge") else []
    if what == "switch":
        found = options(front, "-c", "-C", "--create", "--force-create", "--orphan", "--conflict")[0]
        return changed(folder) if said(found, "-f", "--force", "--discard-changes") else []
    if what == "rm":
        found, paths = options(front)
        if said(found, "-f", "--force") and not said(found, "--cached"):
            return changed(folder, known(paths + (after or [])))
    if what == "restore":
        found, paths = options(front, "-s", "--source", "--conflict", "--pathspec-from-file")
        staged = said(found, "-S", "--staged")
        if said(found, "-p", "--patch") or staged and not said(found, "-W", "--worktree"):
            return []
        return changed(folder, known(paths + (after or [])), staged, conflicts=not said(found, "--ours", "--theirs"))
    if what == "checkout":
        found, paths = options(front, "-b", "-B", "--orphan", "--conflict", "--pathspec-from-file")
        if said(found, "-p", "--patch"):
            return []
        if said(found, "-f", "--force") and not after:
            return changed(folder)
        if said(found, "-b", "-B", "--orphan", "-t", "--track", "-d", "--detach"):
            return []
        commit = bool(paths) if after is not None else False
        if after is not None:
            paths = after
        elif paths and not isinstance(paths[0], Mystery) and is_commit(folder, paths[0].text):
            commit, paths = True, paths[1:]
        if not paths and not said(found, "--pathspec-from-file"):
            return []  # to another branch. git itself stops if that would lose changes.
        return changed(folder, known(paths), commit, conflicts=not said(found, "--ours", "--theirs"))
    return []


def throws(what, args):
    """Is this a command that throws away changes if there are any? Asked where homebound cannot look at them yet."""
    front, after = split(args)
    found, paths = options(front)
    if what == "checkout":
        return bool(after) or said(found, "-f", "--force") or any(text.startswith(".") for text in known(paths))
    if what == "restore":
        return not said(found, "-S", "--staged") or said(found, "-W", "--worktree")
    return what == "clean" or said(found, *{"reset": ("--hard", "--merge"), "rm": ("-f", "--force"),
                                            "switch": ("-f", "--force", "--discard-changes")}.get(what, ()))


def stashes(folder):
    return (ask_git(folder, "stash", "list") or "").splitlines()


def refuse(what, args, names, folder):
    listed = ", ".join(names[:5]) + (" and %d more" % (len(names) - 5) if len(names) > 5 else "")
    what = what if what == "This command" else "`%s`" % what
    raise Refuse("%s would throw away work in %s that is saved nowhere: %s. First run `git stash %s` or commit, "
                 "as a command of its own, then try again. The user can also do it themselves."
                 % (what, folder, listed, "-a" if what == "`git clean`" and said(options(args)[0], "-x", "-X") else "-u"))
