"""Keeps a copy of the project from before each action of an agent, and puts it back.

The copies stand in ~/.homebound, outside the project, so that they outlive it. A git repository of homebound's own
holds the files: git is quick to see what changed, and stores equal files once. The project's own repository is only
read, and nothing in it changes until somebody asks for an undo.

A copy holds:
- every file that the project's .gitignore does not name
- ignored files that nobody can make again, such as .env or a small database
- the branches, tags, stashes, HEAD and staged changes of the project's repository, and links to all of its history
- what a command is about to delete, if none of these cover it
It does not hold what programs make again, such as node_modules, or files over 50 MB that no command names.
"""

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

BIG = 50 * 2**20  # a larger file is only kept if a command is about to delete it
SMALL = (500, 20 * 2**20)  # files and bytes: an ignored folder up to this size is kept
MOST = (200000, 5 * 2**30)  # a project with more than this has no undo
ASIDE = (200000, 10 * 2**30)  # what one command may delete that is not in the copy already. It gets a second name, not a copy
COPIED = 2**30  # the same for files that a command writes over, which have to be copied
KEEP = (30 * 86400, 1000)  # seconds and actions
WAIT = 8  # seconds for one question to git
# Folders that programs make. If .gitignore names them, they are not kept.
MADE = {"node_modules", "bower_components", "target", "dist", "build", "out", "bin", "obj", ".next", ".nuxt", ".svelte-kit", ".output",
        ".venv", "venv", "env", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox", ".eggs", "coverage",
        "htmlcov", ".cache", ".parcel-cache", ".turbo", ".gradle", ".terraform", "Pods", "DerivedData", "vendor", "_build", "deps",
        ".dart_tool", ".angular", ".vite", "logs", "tmp", "temp", ".DS_Store"}
MADE_FILES = re.compile(r"\.(?:pyc|pyo|o|class|log|tmp|swp)$|^\.DS_Store$")
ALWAYS = "node_modules/\n__pycache__/\n*.pyc\n.venv/\n.DS_Store\n"  # also for a project without a .gitignore
TAKES = ("delete", "move", "perhaps")  # these leave the content of a file alone, so that a second name keeps it
CHANGES = ("destroy", "empty", "replace", "write to", "edit")
REPOSITORIES = 100  # inside a project, such as worktrees of agents
IN_PROGRESS = ("MERGE_HEAD", "MERGE_MSG", "MERGE_MODE", "CHERRY_PICK_HEAD", "REVERT_HEAD", "SQUASH_MSG")


class Off(Exception):
    """There is no undo for this project. The text says why."""


class Failed(Exception):
    """This time no copy could be made."""


class TooLarge(Exception):
    """A command would delete more than homebound keeps."""


def store_folder(environment):
    return environment.get("HOMEBOUND_DIR") or os.path.join(environment.get("HOME") or os.path.expanduser("~"), ".homebound")


def read_json(path, default):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as file:
            return json.load(file)
    except (OSError, ValueError):
        return default


def write_json(path, value):
    write_file(path, json.dumps(value).encode("utf-8", "surrogateescape"))


def write_file(path, data, mode=0o600):
    """All of it or nothing: a file that is half written is never seen."""
    handle, new = tempfile.mkstemp(prefix=".homebound-new-", dir=os.path.dirname(path))
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.chmod(new, mode)
        os.replace(new, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(new)
        raise


def size_text(size):
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return "%d %s" % (size, unit) if unit == "bytes" else "%.1f %s" % (size, unit)
        size /= 1024


class Undo:
    def __init__(self, project, environment=None):
        self.environment = dict(os.environ if environment is None else environment)
        self.project = os.path.realpath(project)
        self.home = store_folder(self.environment)
        name = re.sub(r"[^\w.-]", "_", os.path.basename(self.project))[:40] or "root"
        code = hashlib.sha256(os.fsencode(self.project)).hexdigest()[:12]
        self.at = os.path.join(self.home, "undo", "%s-%s" % (name, code))
        self.log_file = os.path.join(self.at, "log.jsonl")
        self.uncovered = []  # (path, size or None for a folder): what the last copy left out, relative to the project

    # ── git ──

    def clean(self):
        environment = {name: value for name, value in self.environment.items() if not name.startswith("GIT_")}
        environment.setdefault("PATH", os.defpath)
        environment.update(LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0")
        return environment

    def start(self, *words, feed=False):
        try:
            return subprocess.Popen(["git", *words], cwd=self.project if os.path.isdir(self.project) else "/", env=self.clean(),
                                    stdin=subprocess.PIPE if feed else subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
        except FileNotFoundError:
            raise Off("git is not installed")

    def end(self, process, data=None, wait=None, check=True):
        try:
            out, error = process.communicate(data, timeout=wait or self.wait)
        except BaseException as reason:
            process.kill()
            process.wait()
            if isinstance(reason, subprocess.TimeoutExpired):
                raise Failed("git needed more than %d seconds" % (wait or self.wait))
            raise
        if process.returncode and check:
            raise Failed("git said: " + os.fsdecode(error).strip()[:300])
        return out if process.returncode == 0 else None

    wait = WAIT

    def git(self, *words, data=None, check=True):
        """git with homebound's own repository."""
        return self.end(self.start(*self.own(), *words, feed=data is not None), data, check=check)

    def own(self):
        return "--git-dir=" + self.at + "/git", "--work-tree=" + self.project

    def theirs(self, repository, *words, data=None, check=True):
        """git with a repository of the project."""
        at = os.path.join(self.project, repository) if repository else self.project
        return self.end(self.start("--git-dir=" + os.path.join(at, ".git"), "--work-tree=" + at, "-c", "core.fsmonitor=false",
                                   "-c", "core.hooksPath=" + os.devnull, *words, feed=data is not None), data, check=check)

    # ── The store ──

    @contextlib.contextmanager
    def locked(self, wait=6):
        import fcntl

        os.makedirs(self.at, mode=0o700, exist_ok=True)
        for folder in (self.home, os.path.dirname(self.at), self.at):
            os.chmod(folder, 0o700)
        with open(self.at + "/lock", "w") as file:
            end = time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() > end:
                        raise Failed("another homebound is still at work on this project")
                    time.sleep(0.01)
            yield

    def ready(self):
        return os.path.exists(self.at + "/ready")

    def why_off(self):
        """The reason why this project has no undo, or None."""
        home = os.path.realpath(self.environment.get("HOME") or os.path.expanduser("~"))
        if self.project == "/" or (home + "/").startswith(self.project + "/"):
            return "it is your home folder, or holds it"
        if (os.path.realpath(self.home) + "/").startswith(self.project + "/"):
            return "homebound's own folder is inside it"
        if not shutil.which("git", path=self.environment.get("PATH", os.defpath)):
            return "git is not installed"
        return read_json(self.at + "/off", None)

    def create(self):
        sha256 = "sha256" in self.config_of("")
        self.end(self.start("init", "-q", "--bare", "--object-format=" + ("sha256" if sha256 else "sha1"), self.at + "/git"))
        os.makedirs(self.at + "/git/info", exist_ok=True)
        os.makedirs(self.at + "/git/refs/steps", exist_ok=True)
        for folder in ("states", "aside", "history"):
            os.makedirs(os.path.join(self.at, folder), exist_ok=True)
        for name, value in (("core.fsync", "none"), ("core.looseCompression", "1"), ("gc.auto", "0"), ("core.fileMode", "true"),
                            ("core.symlinks", "true"), ("core.autocrlf", "false"), ("core.untrackedCache", "false")):
            self.git("config", name, value)
        # Files are kept as they are, whatever .gitattributes says about line ends, or about large files that stand elsewhere.
        write_file(self.at + "/git/info/attributes", b"* -text -eol -filter -ident -working-tree-encoding\n")
        environment = dict(self.clean())
        environment.pop("GIT_CONFIG_GLOBAL")
        said = subprocess.run(["git", "config", "--global", "--type=path", "core.excludesFile"], env=environment,
                              capture_output=True)
        if said.returncode == 0:
            self.git("config", "core.excludesFile", os.fsdecode(said.stdout).strip())

    def config_of(self, repository):
        try:
            with open(os.path.join(self.common(repository) or "/nowhere", "config"), encoding="utf-8", errors="replace") as file:
                return file.read()
        except OSError:
            return ""

    # ── A copy of the files ──

    def files(self):
        """Brings the index of the store up to date, and returns the code of the tree with all files."""
        if self.repositories() and "" in self.repositories():
            with contextlib.suppress(OSError):
                with open(os.path.join(self.common(""), "info/exclude"), "rb") as file:
                    theirs = file.read()
                both = ALWAYS.encode() + theirs
                path = self.at + "/git/info/exclude"
                if not os.path.exists(path) or open(path, "rb").read() != both:
                    write_file(path, both)
        elif not os.path.exists(self.at + "/git/info/exclude"):
            write_file(self.at + "/git/info/exclude", ALWAYS.encode())
        changed = self.start(*self.own(), "ls-files", "-z", "-o", "-m", "--exclude-standard")
        ignored = self.start(*self.own(), "ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory")
        try:
            changed, ignored = self.end(changed), self.end(ignored)
        finally:
            for process in (changed, ignored):
                if isinstance(process, subprocess.Popen):
                    process.kill()
        modes = read_json(self.at + "/modes.json", {})
        before = dict(modes)
        self.uncovered, names = [], []
        nested = {name for name in read_json(self.at + "/nested.json", []) if os.path.lexists(os.path.join(self.project, name, ".git"))}
        for name in split(changed):
            if name.endswith("/"):
                nested.add(name.rstrip("/"))
            else:
                names.append(name)
        special = set()  # such as .env: of these the mode matters most
        for name in split(ignored):
            special.update(self.ignored(name, nested))
        names += self.files_of(sorted(nested)[:REPOSITORIES])
        names += sorted(special)
        # One list for all: what is gone is taken out, what is too large is left out.
        paths, folders, count, total = [], [], 0, 0
        for name in dict.fromkeys(names):
            full = os.path.join(self.project, name)
            try:
                info = os.lstat(full)
            except OSError:
                paths.append(name)  # its mode stays known, for when it comes back
                continue
            if stat.S_ISREG(info.st_mode):
                if info.st_size > BIG or not os.access(full, os.R_OK):
                    self.uncovered.append((name, info.st_size))
                    continue
                count, total = count + 1, total + info.st_size
                if count > MOST[0] or total > MOST[1]:
                    raise Off("it holds more than %d files or %s" % (MOST[0], size_text(MOST[1])))
                mode = stat.S_IMODE(info.st_mode)
                if mode not in (0o644, 0o755) or name in special or name in modes:
                    modes[name] = mode  # once in this list, a file stays in it
            elif not stat.S_ISLNK(info.st_mode):
                if stat.S_ISDIR(info.st_mode):
                    folders.append(name)  # it stands where a file was
                continue
            paths.append(name)
        if folders:
            self.git("update-index", "-z", "--force-remove", "--stdin", data=b"".join(os.fsencode(path) + b"\0" for path in folders))
        if paths:
            self.add(paths)
        for name in modes:  # git does not notice if only the mode changes
            with contextlib.suppress(OSError):
                info = os.lstat(os.path.join(self.project, name))
                if stat.S_ISREG(info.st_mode):
                    modes[name] = stat.S_IMODE(info.st_mode)
        if modes != before:
            write_json(self.at + "/modes.json", modes)
        if nested or os.path.exists(self.at + "/nested.json"):
            write_json(self.at + "/nested.json", sorted(nested))
        return self.git("write-tree").decode().strip()

    def add(self, paths):
        """Takes these files into the index as they are now, or out of it if they are gone."""
        data = b"".join(os.fsencode(path) + b"\0" for path in paths)
        words = ("update-index", "-z", "--add", "--remove", "--replace", "--stdin")
        try:
            self.git(*words, data=data)
        except Failed:
            if len(paths) > 2000:
                raise
            for path in paths:  # one of them changes right now, or has a name that git does not take
                if self.git(*words, data=os.fsencode(path) + b"\0", check=False) is None:
                    self.uncovered.append((path, 0))

    def files_of(self, repositories):
        """The files of the repositories inside the project, as their own .gitignore has it."""
        found, asked = [], []
        for name in repositories:
            at = os.path.join(self.project, name)
            asked.append((name, self.start("--git-dir=" + at + "/.git", "--work-tree=" + at, "-c", "core.fsmonitor=false", "ls-files", "-z",
                                           "-c", "-o", "--exclude-standard")))
        try:
            for name, process in asked:
                found += [name + "/" + one for one in split(self.end(process, check=False) or b"") if not one.endswith("/")]
        finally:
            for _, process in asked:
                if process.returncode is None:
                    process.kill()
        return found

    def ignored(self, name, nested):
        """What to keep of an ignored file or folder."""
        full = os.path.join(self.project, name)
        last = name.rstrip("/").rsplit("/", 1)[-1]
        if last in MADE or MADE_FILES.search(last):
            self.uncovered.append((name.rstrip("/"), None))
            return []
        found, size = [], 0
        if name.endswith("/"):
            for at, folders, files in os.walk(full):
                if ".git" in folders or ".git" in files:
                    nested.add(os.path.relpath(at, self.project))
                    folders[:] = []
                    continue
                folders[:] = [one for one in folders if one not in MADE]
                for one in files:
                    path = os.path.join(at, one)
                    found.append(os.path.relpath(path, self.project))
                    with contextlib.suppress(OSError):
                        size += os.lstat(path).st_size
                if len(found) > SMALL[0] or size > SMALL[1]:
                    self.uncovered.append((name.rstrip("/"), None))
                    return []
        else:
            found = [name]
        return found

    # ── A copy of what the project's repository knows ──

    def repositories(self):
        """The repositories in the project: "" is the project itself."""
        inside = [name for name in read_json(self.at + "/nested.json", []) if os.path.lexists(os.path.join(self.project, name, ".git"))]
        return ([""] if os.path.lexists(self.project + "/.git") else []) + inside[:REPOSITORIES]

    def git_folder(self, repository):
        """The .git folder. In a linked worktree, .git is a file that names it."""
        path = os.path.join(self.project, repository, ".git") if repository else self.project + "/.git"
        if os.path.isdir(path):
            return path
        try:
            with open(path, encoding="utf-8") as file:
                found = re.match(r"gitdir: (.+)", file.read())
        except (OSError, ValueError):
            return None
        found = os.path.normpath(os.path.join(os.path.dirname(path), found[1].strip())) if found else None
        return found if found and os.path.isdir(found) else None

    def common(self, repository):
        """The folder that all worktrees share."""
        at = self.git_folder(repository)
        if at is None:
            return None
        try:
            with open(at + "/commondir", encoding="utf-8") as file:
                return os.path.normpath(os.path.join(at, file.read().strip()))
        except (OSError, ValueError):
            return at

    def state(self):
        """What the project's repositories know, saved under the name that this returns."""
        found, refs_of, staged_of = {}, {}, read_json(self.at + "/staged.json", {})
        fresh = {}
        for repository in self.repositories():
            at, common = self.git_folder(repository), self.common(repository)
            if at is None:
                continue
            one = {"files": {}, "own": os.path.isdir(os.path.join(self.project, repository, ".git"))}
            for name in ("config", "info/exclude", "logs/refs/stash") + tuple("hooks/" + hook for hook in listed(common + "/hooks")
                                                                              if not hook.endswith(".sample")):
                self.note(one["files"], name, common)
            for name in ("HEAD",) + IN_PROGRESS:
                self.note(one["files"], name, at)
            if not one["own"]:  # in a linked worktree, .git is a small file
                self.note(one["files"], ".git", os.path.join(self.project, repository))
                for name in ("commondir", "gitdir", "locked"):
                    self.note(one["files"], name, at)
            one["rebase"] = [name for name in ("rebase-merge", "rebase-apply") if os.path.isdir(os.path.join(at, name))]
            if common not in refs_of:  # worktrees share them
                refs_of[common] = self.refs(repository)
                self.link_history(repository, common)
            one["refs"] = refs_of[common]
            text = base64.b64decode(one["files"].get("HEAD", ["", 0])[0]).decode("utf-8", "replace").strip()
            one["at"] = one["refs"].get(text[5:].strip()) if text.startswith("ref: ") else text or None
            head, mark = one["at"], None
            with contextlib.suppress(OSError):
                info = os.stat(at + "/index")
                mark = [head, info.st_mtime_ns, info.st_size, info.st_ino]
            if mark and staged_of.get(at, [None])[0] == mark and time.time_ns() - mark[1] > 2 * 10**9:
                one.update(staged_of[at][1])
                fresh[at], found[repository] = staged_of[at], one
                continue
            staged = self.theirs(repository, "diff-index", "--cached", "--raw", "-z", "--no-renames", "--abbrev=64", "HEAD",
                                 check=False) if head else None
            if staged is None:
                staged = self.theirs(repository, "ls-files", "-s", "-z", check=False) or b""
                one["all"] = True
            one["staged"] = base64.b64encode(staged).decode()
            fresh[at] = [mark, {key: one[key] for key in ("staged", "all") if key in one}]
            found[repository] = one
        if fresh != staged_of:
            write_json(self.at + "/staged.json", fresh)
        data = json.dumps(found, sort_keys=True).encode("utf-8", "surrogateescape")
        return self.keep_state(data)

    def keep_state(self, data):
        name = hashlib.sha256(data).hexdigest()[:32]
        if not os.path.exists(self.at + "/states/" + name):
            write_file(self.at + "/states/" + name, data)
        return name

    def refs(self, repository):
        """Its branches, tags and stash: name -> commit."""
        said = self.theirs(repository, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags", "refs/stash", check=False)
        return dict(reversed(line.split(" ", 1)) for line in os.fsdecode(said or b"").splitlines())

    @staticmethod
    def note(files, name, folder):
        with contextlib.suppress(OSError):
            path = os.path.join(folder, name)
            if os.path.isfile(path) and os.path.getsize(path) < 2**20:
                with open(path, "rb") as file:
                    files[name] = [base64.b64encode(file.read()).decode(), stat.S_IMODE(os.stat(path).st_mode)]

    def history(self, repository):
        """Where the history of a repository stands. Worktrees of the project share the one of the project."""
        if repository and self.common(repository) in (self.common(""), None):
            repository = ""
        return os.path.join(self.at, "history", hashlib.sha256(os.fsencode(repository)).hexdigest()[:12] if repository else "main")

    def link_history(self, repository, common):
        """Gives each file of the project's history a second name in the store. That takes no space, and it outlives .git."""
        source, to = common + "/objects", self.history(repository)
        os.makedirs(to, exist_ok=True)
        seen = read_json(to + ".json", {})
        before = dict(seen)
        for name in listed(source):
            if name != "pack" and not re.fullmatch(r"[0-9a-f]{2}", name):
                continue
            with contextlib.suppress(OSError):
                when = os.stat(os.path.join(source, name)).st_mtime_ns
                if seen.get(name) == when:
                    continue
                os.makedirs(os.path.join(to, name), exist_ok=True)
                have = set(listed(os.path.join(to, name)))
                for one in sorted(listed(os.path.join(source, name)), key=lambda one: one.endswith(".idx")):
                    if one not in have and not one.startswith((".", "tmp_")):
                        link_or_copy(os.path.join(source, name, one), os.path.join(to, name, one))
                seen[name] = when
        if seen != before:
            write_json(to + ".json", seen)
        places = [os.path.join(self.at, "history", one) for one in sorted(listed(self.at + "/history")) if not one.endswith(".json")]
        with contextlib.suppress(OSError):
            with open(source + "/info/alternates", encoding="utf-8") as file:
                places += [os.path.normpath(os.path.join(source, line)) for line in file.read().splitlines() if line]
        text = "".join(place + "\n" for place in places).encode()
        path = self.at + "/git/objects/info/alternates"
        if not os.path.exists(path) or open(path, "rb").read() != text:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            write_file(path, text)

    # ── Before an action ──

    def log(self):
        try:
            with open(self.log_file, encoding="utf-8", errors="surrogateescape") as file:
                lines = file.read().splitlines()
        except FileNotFoundError:
            return []
        found = []
        for line in lines:
            with contextlib.suppress(ValueError):  # a line that was cut off
                one = json.loads(line)
                if one["kind"] != "after":
                    found.append(one)
                    continue
                for step in reversed(found):
                    if step["id"] == one["of"]:
                        step["after"] = [one["tree"], one["state"]]
                        break
        return found

    def save_after(self, call, what):
        """Notes the state after an action, so that an undo can tell the agent's changes from the user's.

        Returns False if that is too late, or if no copy was made before the action.
        """
        steps = self.log()
        step = steps[-1] if steps else None
        if step is None or step["kind"] != "action" or "after" in step or (
                step["call"] != call if step.get("call") and call else step["what"] != what[:2000]):
            return False
        self.note_after(step["id"], self.files(), self.state())
        return True

    def note_after(self, number, tree, state):
        write_file(self.at + "/git/refs/steps/after-%d" % number, tree.encode() + b"\n")
        with open(self.log_file, "a", encoding="utf-8", errors="surrogateescape") as file:
            file.write(json.dumps({"kind": "after", "of": number, "tree": tree, "state": state}) + "\n")

    def save(self, what, tool="Bash", agent="claude", gone=(), kind="action", **more):
        """Makes a copy and writes it down as the state before `what`. `gone` holds pairs of a place that the command names
        and what it does there. Call it with the lock held."""
        if not self.ready():
            self.create()
        steps = self.log()
        number = steps[-1]["id"] + 1 if steps else 1
        # First the history, since most files are in it already, and are then not stored again.
        state, known = self.state(), self.repositories()
        tree = self.files()
        if self.repositories() != known:  # one inside the project was found on the way
            state = self.state()
        aside = self.put_aside(number, gone)
        step = {"id": number, "time": time.time(), "kind": kind, "agent": agent, "tool": tool, "what": what[:2000], "tree": tree,
                "state": state, "left": self.worth_naming()[:500], "modes": self.keep_state(json.dumps(read_json(self.at + "/modes.json", {}), sort_keys=True).encode()), **({"aside": aside} if aside else {}), **more}
        os.makedirs(self.at + "/git/refs/steps", exist_ok=True)  # `git repack` may have taken the empty folder away
        write_file(self.at + "/git/refs/steps/%d" % number, tree.encode() + b"\n")
        with open(self.log_file, "a", encoding="utf-8", errors="surrogateescape") as file:
            os.chmod(self.log_file, 0o600)
            file.write(json.dumps(step) + "\n")
        if not self.ready():
            write_file(self.at + "/ready", os.fsencode(self.project) + b"\n")
        return step

    def read_state(self, name):
        return read_json(self.at + "/states/" + (name or "none"), {})

    def put_aside(self, number, gone):
        """Keeps what a command names and the copy does not cover. A second name for a file is enough if it is only deleted."""
        done, count, total = {}, 0, 0
        for place, verb in gone:
            for path in self.left_out(place):
                full = os.path.join(self.project, path)
                name = hashlib.sha256(os.fsencode(path)).hexdigest()[:16]
                to = os.path.join(self.at, "aside", str(number), name)
                if path in done or not os.path.lexists(full) or verb not in TAKES + CHANGES or (
                        verb in CHANGES and not os.path.isfile(full)):
                    continue
                files = pairs(full, to)
                size = sum(os.lstat(source).st_size for source, _ in files)
                if count + len(files) > ASIDE[0] or total + size > (ASIDE[1] if verb in TAKES else COPIED):
                    if verb in ("delete", "destroy", "empty"):
                        shutil.rmtree(os.path.join(self.at, "aside", str(number)), ignore_errors=True)
                        raise TooLarge("%s (%s)" % (full, size_text(size)))
                    continue
                count, total = count + len(files), total + size
                for source, target in files:
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    link_or_copy(source, target, link=verb in TAKES)
                if files:
                    done[path] = name
        return [list(pair) for pair in done.items()]

    def worth_naming(self):
        """What the copy left out, but for what programs make again."""
        return [path for path, size in self.uncovered if size is not None or not (MADE & set(path.split("/")) or MADE_FILES.search(path))]

    def left_out(self, place):
        """What the copy does not hold of this place: paths from the project, or a full path outside it."""
        full = "/" + "/".join(place)
        if full != self.project and not full.startswith(self.project + "/"):
            return [full]
        rel, found = full[len(self.project) + 1 :], []
        for path in self.worth_naming():
            if path == rel or path.startswith(rel + "/") or not rel:
                inner = path
            elif rel.startswith(path + "/"):
                inner = rel
            else:
                continue
            found.append(inner)
        return found

    # ── Putting it back ──

    def history_of_steps(self, steps):
        """The actions that count at the end of the log, without those that were undone, and the undo that `redo` takes back."""
        actions, last, saved = [], None, {}
        for step in steps:
            if step["kind"] == "action":
                actions, last = actions + [step], None
            elif step["kind"] == "undo":
                saved[step["id"]] = actions
                actions, last = [one for one in actions if one["id"] < step["to"]], step
            elif step["kind"] == "redo":
                actions, last = saved.get(step["of"], actions), None
        return actions, last

    def changes(self, one, two):
        """(status, path, mode, code) for each file that differs between two trees. A is new in the second, D is gone from it."""
        if one == two:
            return []
        fields = self.git("diff-tree", "-r", "-z", "--raw", "--no-renames", one, two).split(b"\0")
        found = []
        for head, path in zip(fields[::2], fields[1::2]):
            _, mode, _, code, status = head.split(b" ")
            found.append((status.decode()[0], os.fsdecode(path), int(mode, 8), code.decode()))
        return found

    def last_change(self, actions, tree, state, wanted=None):
        """The newest action that changed something, or one of the wanted files. If nothing is known about the moment after an
        action, all that changed until the next one counts."""
        for step in reversed(actions):
            next_tree, next_state = step["tree"], step["state"]
            tree, state = step.get("after", [tree, state])
            if wanted:
                if any(wanted(path) for _, path, _, _ in self.changes(step["tree"], tree)) or any(
                        wanted(path) for path, _ in step.get("aside", [])):
                    return step
                tree = next_tree
                continue
            if step["tree"] != tree or self.git_changes(step["state"], state) or any(
                    not os.path.lexists(os.path.join(self.project, path)) for path, _ in step.get("aside", [])):
                return step
            tree, state = next_tree, next_state
        return None

    def git_changes(self, before, after):
        """Do two states of the repositories differ in something that an undo puts back?"""
        return bool(self.repositories_changed(before, after))

    def repositories_changed(self, before, after):
        if before == after:
            return set()
        one, two = self.read_state(before), self.read_state(after)
        return {name for name, old in one.items() if name not in two or old["staged"] != two[name]["staged"] or moved(old, two[name])
                or any(ref not in two[name]["refs"] for ref in old["refs"]) or lost_stashes(old, two[name])}

    def who(self, steps, now):
        """Who changed what since the first of these steps, as far as the moments after them are known.

        Returns two pairs of sets, for paths and for repositories: what the agent changed, and what the user changed last. Then, for
        each path that the user changed at all, the first step that has the user's last version in its copy, and for each repository the
        commit that the user was on last.
        """
        agent, user, git, user_git, versions, commits = set(), set(), set(), set(), {}, {}
        if len(steps) > 300:
            return None
        for step, after in zip(steps, steps[1:] + [now]):
            tree, state = step.get("after", [after["tree"], after["state"]])
            paths = {path for _, path, _, _ in self.changes(step["tree"], tree)}
            agent, user = agent | paths, user - paths
            theirs = {path for _, path, _, _ in self.changes(tree, after["tree"])}
            user |= theirs
            versions.update(dict.fromkeys(theirs, after))
            repositories = self.repositories_changed(step["state"], state)
            git, user_git = git | repositories, user_git - repositories
            if state != after["state"]:
                one, two = self.read_state(state), self.read_state(after["state"])
                theirs = {name for name in one if name in two and moved(one[name], two[name])}
                user_git |= theirs
                commits.update({name: two[name]["at"] for name in theirs})
        return agent, user, git, user_git, versions, commits

    def undo(self, number=None, only=(), just=False, everything=False):
        """Takes back an action and all after it. Returns (step, report).

        What the user changed last stays as it is, unless `everything` or `only` asks for it. If the agent changed it again after
        that, the user's version comes back, not the one from before the first action.
        """
        with self.locked(30):
            steps = self.log()
            actions, _ = self.history_of_steps(steps)
            if not steps:
                raise Failed("nothing was saved for this project yet")
            step = None
            if number is not None:
                step = next((one for one in steps if one["id"] == number), None)
                if step is None:
                    raise Failed("there is no action %d. `homebound log` lists them" % number)
            os.makedirs(self.project, exist_ok=True)
            now = self.save("undo", tool="", agent="you", kind="look")
            if step is None:
                step = self.last_change(actions, now["tree"], now["state"], self.chooser(only) if only else None)
                if step is None:
                    self.forget_last(now)
                    raise Failed("no action that was saved changed anything that is still to be taken back")
            whole = not only and not just
            self.rewrite_last(now, kind="undo" if whole else "part", to=step["id"], what="undo %d" % step["id"])
            later = next((one for one in steps if one["id"] > step["id"]), now)
            later = step["after"][0] if "after" in step else later["tree"]
            return step, self.put_back(step, now, later, steps, only, just, everything)

    def redo(self):
        with self.locked(30):
            steps = self.log()
            _, last = self.history_of_steps(steps)
            if last is None:
                raise Failed("there is no undo to take back")
            os.makedirs(self.project, exist_ok=True)
            now = self.save("redo", tool="", agent="you", kind="look")
            self.rewrite_last(now, kind="redo", of=last["id"], what="redo")
            return last, self.put_back(last, now, now["tree"], steps, (), False, False)

    def rewrite_last(self, step, **changes):
        step.update(changes)
        self.write_log(self.log()[:-1] + [step])

    def forget_last(self, step):
        self.write_log([one for one in self.log() if one["id"] != step["id"]])
        self.forget_refs(step["id"])

    def forget_refs(self, number):
        for name in ("%d", "after-%d"):
            with contextlib.suppress(OSError):
                os.unlink(self.at + "/git/refs/steps/" + name % number)

    def write_log(self, steps):
        lines = []
        for step in steps:
            lines.append({key: value for key, value in step.items() if key != "after"})
            if "after" in step:
                lines.append({"kind": "after", "of": step["id"], "tree": step["after"][0], "state": step["after"][1]})
        write_file(self.log_file, "".join(json.dumps(one) + "\n" for one in lines).encode("utf-8", "surrogateescape"))

    def put_back(self, step, now, later, steps, only, just, everything):
        report = {"files": [], "removed": [], "kept": [], "yours": [], "git": []}
        since = [one for one in steps if one["id"] >= step["id"]]
        known = None if only or just or everything else self.who(since, now)
        agent, user, git, user_git, versions, commits = known or (set(), set(), None, set(), {}, {})
        versions = {path: one for path, one in versions.items() if path not in user}
        wanted = self.chooser(only)
        if just:  # only what this one action changed, and only where nobody changed it again since
            mine = {path: code for _, path, _, code in self.changes(step["tree"], later)}
            again = {path for _, path, _, _ in self.changes(later, now["tree"])}
            changes = [one for one in self.changes(now["tree"], step["tree"]) if one[1] in mine]
            report["kept"] = [(path, "it was changed again later") for _, path, _, _ in changes if path in again and wanted(path)]
            changes = [one for one in changes if one[1] not in again]
        else:
            changes = self.changes(now["tree"], step["tree"])
        changes = [one for one in changes if wanted(one[1])]
        report["yours"] = [(path, path in agent) for _, path, _, _ in changes if path in user]
        changes = [one for one in changes if one[1] not in user and one[1] not in versions]
        modes = dict(self.read_state(step["modes"]))
        for source in {one["id"]: one for one in versions.values()}.values():
            own = {path for path, one in versions.items() if one["id"] == source["id"]}
            changes += [one for one in self.changes(now["tree"], source["tree"]) if one[1] in own]
            was = self.read_state(source["modes"])
            for path in own:
                modes.pop(path, None)
                modes.update({path: was[path]} if path in was else {})
        if not only and not just:
            self.put_back_git(step, now, report, True, git, user_git)
        self.write_files(changes, modes, report)
        now_modes = self.read_state(now["modes"])
        self.put_back_modes(modes, now_modes, {one[1] for one in changes} | user,
                            wanted if not just else mine.get)
        self.put_back_aside(since[:1] if just else since, now, wanted, report)
        if not only and not just:
            self.put_back_git(step, now, report, False, git, user_git)
            for name, commit in commits.items():
                if commit and self.theirs(name, "for-each-ref", "--count=1", "--contains", commit, check=False) == b"":
                    report["kept"].append(("your commit %s%s" % (commit[:8], " in " + name if name else ""),
                                           "no branch has it any more. `git branch saved %s` brings it back" % commit[:8]))
            with contextlib.suppress(Failed):
                tree = self.files()
                self.note_after(now["id"], tree, self.state())
                left = self.changes(tree, step["tree"])
                named = {path for path, _ in report["kept"] + report["yours"]} | set(versions)
                report["kept"] += [(path, "it changed at the same moment") for _, path, _, _ in left if path not in named]
        return report

    def chooser(self, only):
        chosen = [os.path.relpath(os.path.join(self.project, one), self.project) for one in only]
        return lambda path: not chosen or any(one in (".", path) or path.startswith(one + "/") for one in chosen)

    def write_files(self, changes, modes, report):
        for status, path, _, _ in changes:  # first what has to go, since a folder may have to come in its place
            full = os.path.join(self.project, path)
            if status == "D":
                try:
                    if self.real_parent(path) and (os.path.islink(full) or os.path.isfile(full)):
                        os.unlink(full)
                        report["removed"].append(path)
                    self.remove_empty(os.path.dirname(full))
                except OSError as error:
                    report["kept"].append((path, error.strerror))
        todo = [one for one in changes if one[0] != "D"]
        if not todo:
            return
        process = self.start(*self.own(), "cat-file", "--batch", feed=True)
        try:
            for _, path, mode, code in todo:
                process.stdin.write(code.encode() + b"\n")
                process.stdin.flush()
                head = process.stdout.readline().split()
                if len(head) != 3:
                    report["kept"].append((path, "its copy is lost"))
                    continue
                data = process.stdout.read(int(head[2]))
                process.stdout.read(1)
                full = os.path.join(self.project, path)
                try:
                    if not self.real_parent(path, make=True):
                        report["kept"].append((path, "a link stands in its way"))
                        continue
                    if os.path.isdir(full) and not os.path.islink(full):
                        os.rmdir(full)
                    if stat.S_ISLNK(mode):
                        with contextlib.suppress(FileNotFoundError):
                            os.unlink(full)
                        os.symlink(data, os.fsencode(full))
                    else:
                        right = modes.get(path, 0o644)
                        if bool(right & 0o100) != bool(mode & 0o100):  # git knows better if it may run
                            right = 0o755 if mode & 0o100 else 0o644
                        write_file(full, data, right)
                    report["files"].append(path)
                except OSError as error:
                    report["kept"].append((path, error.strerror))
        finally:
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()
            process.wait()

    def put_back_modes(self, was, now, done, wanted):
        """For files whose content is right already."""
        for path in set(was) - done:
            full = os.path.join(self.project, path)
            if was[path] != now.get(path) and wanted(path) and self.real_parent(path) and os.path.isfile(full) and not os.path.islink(full):
                with contextlib.suppress(OSError):
                    if stat.S_IMODE(os.stat(full).st_mode) & 0o100 == was[path] & 0o100:
                        os.chmod(full, was[path])

    def real_parent(self, path, make=False):
        """Is the way to this file made of real folders? Through a link, an undo would write somewhere else."""
        at = self.project
        if make:
            os.makedirs(at, exist_ok=True)
        for name in path.split("/")[:-1]:
            at = os.path.join(at, name)
            if os.path.islink(at):
                return False
            if not os.path.isdir(at):
                if not make or os.path.lexists(at):
                    return False
                os.mkdir(at)
        return True

    def remove_empty(self, folder):
        while folder.startswith(self.project + "/"):
            try:
                os.rmdir(folder)
            except OSError:
                return
            folder = os.path.dirname(folder)

    def put_back_aside(self, steps, now, wanted, report):
        done = set()
        for step in steps:
            for path, name in step.get("aside", []):
                source, full = os.path.join(self.at, "aside", str(step["id"]), name), os.path.join(self.project, path)
                if path in done or not wanted(path) or not os.path.lexists(source):
                    continue
                if not path.startswith("/") and not any(path == one or path.startswith(one + "/") for one in steps[0].get("left", [])):
                    continue  # it was made after the moment that we go back to
                done.add(path)
                try:
                    if not path.startswith("/") and not self.real_parent(path, make=True):
                        report["kept"].append((path, "a link stands in its way"))
                        continue
                    os.makedirs(os.path.dirname(full), exist_ok=True)
                    for one, target in pairs(source, full):
                        if os.path.lexists(target):
                            if same(one, target):
                                continue
                            old = os.path.join(self.at, "aside", str(now["id"]), "replaced", os.path.relpath(target, "/"))
                            os.makedirs(os.path.dirname(old), exist_ok=True)
                            shutil.move(target, old)
                        os.makedirs(os.path.dirname(target), exist_ok=True)
                        # Not a second name: a program that changes the file must not change the copy.
                        link_or_copy(one, target, link=os.lstat(one).st_size > 200 * 2**20)
                    report["files"].append(path)
                except OSError as error:
                    report["kept"].append((path, error.strerror))

    def put_back_git(self, step, now, report, before_files, changed, user):
        """HEAD, its branch and the staged changes go back. Lost branches, tags and stashes come back.

        Other branches stay as they are, since another agent may be at work on them. Nothing new is deleted. Only the
        repositories in `changed` are looked at, or all if it is None, and those in `user` keep their HEAD and their branch.
        """
        old, new = self.read_state(step["state"]), self.read_state(now["state"])
        for name, was in old.items():
            gone = self.git_folder(name) is None
            if before_files:
                if gone and was["own"]:
                    self.rebuild(name, was, report)
                elif gone and ".git" in was["files"]:
                    os.makedirs(os.path.join(self.project, name), exist_ok=True)
                    path = os.path.join(self.project, name, ".git")
                    if not os.path.lexists(path):
                        write_file(path, base64.b64decode(was["files"][".git"][0]), 0o644)
                    if self.git_folder(name) is None:
                        self.rebuild_worktree(path, was)
                    if self.git_folder(name) is None:
                        report["kept"].append((os.path.join(name, ".git"), "the repository that it belongs to is gone"))
                continue
            if self.git_folder(name) is None or changed is not None and name not in changed and name in new:
                continue
            stays = name in user and name in new
            where = "" if not name else " in " + name
            entry = new.get(name) or {"refs": self.refs(name), "files": {}, "at": None, "staged": None, "rebase": []}
            rebuilt = name not in new
            for commit in [code for ref, code in was["refs"].items() if entry["refs"].get(ref) != code] + [was["at"]] * bool(was["at"]):
                if self.theirs(name, "cat-file", "-e", commit, check=False) is None:
                    self.return_history(name)
                    break
            for one in entry.get("rebase", []):
                if one not in was["rebase"]:
                    self.theirs(name, "rebase", "--quit", check=False)
            head, moved = was["files"].get("HEAD"), False
            text = base64.b64decode(head[0]).decode("utf-8", "surrogateescape").strip() if head else ""
            branch = text[5:].strip() if text.startswith("ref: ") else None
            for ref, code in was["refs"].items():
                if ref == "refs/stash" or entry["refs"].get(ref) == code or ref in entry["refs"] and (stays or ref != branch):
                    continue
                if self.theirs(name, "update-ref", "-m", "homebound undo", ref, code, check=False) is None:
                    report["kept"].append((ref + where, "its commits are lost"))
                else:
                    moved = moved or ref == branch
                    report["git"].append("%s%s is back at %s" % (ref.split("/", 2)[-1], where, code[:8]))
            if stays:
                report["yours"].append(("the branch%s, on which you made a commit" % where, True))
            if not stays and head and (rebuilt or entry["files"].get("HEAD") != head):
                if branch:
                    self.theirs(name, "symbolic-ref", "HEAD", branch, check=False)
                    report["git"].append("on branch %s%s again" % (branch.split("/", 2)[-1], where))
                elif was["at"]:
                    self.theirs(name, "update-ref", "--no-deref", "-m", "homebound undo", "HEAD", was["at"], check=False)
                    report["git"].append("HEAD%s is back at %s" % (where, was["at"][:8]))
                moved = True
            for code, message in reversed(lost_stashes(was, entry)):
                if self.theirs(name, "stash", "store", "-m", message or "stash", code, check=False) is not None:
                    report["git"].append("the stash \"%s\"%s is back" % (message, where))
            at = self.git_folder(name)
            for one in IN_PROGRESS:
                path = os.path.join(at, one)
                if one in was["files"]:
                    if entry["files"].get(one) != was["files"][one]:
                        write_file(path, base64.b64decode(was["files"][one][0]), 0o644)
                elif one in entry["files"]:
                    with contextlib.suppress(OSError):
                        os.unlink(path)
            if not stays and (rebuilt or moved or entry["staged"] != was["staged"] or entry["at"] != was["at"]):
                self.put_back_index(name, was)

    def put_back_index(self, name, was):
        self.theirs(name, "read-tree", *(["--empty"] if was.get("all") or not was["at"] else [was["at"]]), check=False)
        staged = base64.b64decode(was["staged"])
        if was.get("all"):
            lines = [line for line in staged.split(b"\0") if line]
        else:
            fields, lines = staged.split(b"\0"), []
            for head, path in zip(fields[::2], fields[1::2]):
                _, mode, _, code, status = head.split(b" ")
                if status[:1] != b"U":
                    lines.append((b"0 " + b"0" * len(code) if status[:1] == b"D" else mode + b" " + code) + b"\t" + path)
        if lines:
            self.theirs(name, "update-index", "-z", "--index-info", data=b"".join(line + b"\0" for line in lines), check=False)
        self.theirs(name, "update-index", "-q", "--refresh", check=False)

    def rebuild_worktree(self, path, was):
        """`git worktree remove` also deletes what the main repository knows about the worktree."""
        with open(path, encoding="utf-8") as file:
            at = os.path.normpath(os.path.join(os.path.dirname(path), file.read().partition("gitdir: ")[2].strip()))
        if os.path.basename(os.path.dirname(at)) == "worktrees" and os.path.isdir(os.path.dirname(os.path.dirname(at))):
            os.makedirs(at, exist_ok=True)
            for one in ("commondir", "gitdir", "HEAD", "locked"):
                if one in was["files"]:
                    write_file(os.path.join(at, one), base64.b64decode(was["files"][one][0]), 0o644)

    def rebuild(self, name, was, report):
        """The whole .git is gone: makes it again from the history in the store."""
        at = os.path.join(self.project, name) if name else self.project
        os.makedirs(at, exist_ok=True)
        path = os.path.join(at, ".git")
        if os.path.lexists(path) and not os.path.isdir(path):
            return
        self.end(self.start("init", "-q", at))
        for one, (data, mode) in was["files"].items():
            if one not in ("HEAD", "logs/refs/stash") + IN_PROGRESS:
                os.makedirs(os.path.dirname(os.path.join(path, one)), exist_ok=True)
                write_file(os.path.join(path, one), base64.b64decode(data), mode)
        self.return_history(name)
        report["git"].append("the repository%s is back, with its history" % (" in " + name if name else ""))

    def return_history(self, name):
        source, to = self.history(name), (self.common(name) or "") + "/objects"
        for folder in listed(source):
            os.makedirs(os.path.join(to, folder), exist_ok=True)
            have = set(listed(os.path.join(to, folder)))
            for one in listed(os.path.join(source, folder)):
                if one not in have:
                    link_or_copy(os.path.join(source, folder, one), os.path.join(to, folder, one))

    # ── Keeping it small ──

    def tidy(self):
        """Drops old steps, and packs what is left."""
        with self.locked(1):
            steps = self.log()
            keep = [one for one in steps[-KEEP[1] :] if one["time"] > time.time() - KEEP[0]]
            for step in steps:
                if step not in keep:
                    self.forget_refs(step["id"])
                    shutil.rmtree(os.path.join(self.at, "aside", str(step["id"])), ignore_errors=True)
            if len(keep) != len(steps):
                self.write_log(keep)
            room = ASIDE[1]  # deleted files take up space as long as their second name stands here
            for step in reversed(keep):
                folder = os.path.join(self.at, "aside", str(step["id"]))
                room -= sum(os.lstat(one).st_size for one, _ in pairs(folder, "")) if os.path.isdir(folder) else 0
                if room < 0:
                    shutil.rmtree(folder, ignore_errors=True)
            used = {one[key] for one in keep for key in ("state", "modes")} | {one["after"][1] for one in keep if "after" in one}
            for name in listed(self.at + "/states"):
                if name not in used:
                    os.unlink(self.at + "/states/" + name)
            self.wait = 600
            self.git("repack", "-a", "-d", "-q")
            self.git("prune", "--expire=2.hours.ago")
            for repository in self.repositories():
                source, to = (self.common(repository) or "") + "/objects", self.history(repository)
                for folder in listed(to) if os.path.isdir(source) else ():
                    # What the project's own repository dropped when it packed itself is kept as long as the steps are.
                    current = set(listed(os.path.join(source, folder)))
                    for one in listed(os.path.join(to, folder)):
                        path = os.path.join(to, folder, one)
                        if one not in current and os.stat(path).st_ctime < time.time() - KEEP[0]:
                            os.unlink(path)
            write_json(self.at + "/tidied", len(keep) and keep[-1]["id"])

    def needs_tidying(self, step):
        return step["id"] - (read_json(self.at + "/tidied", 0) or 0) >= 300

    def forget(self):
        with self.locked():
            for name in listed(self.at):
                path = os.path.join(self.at, name)
                if name != "lock":
                    shutil.rmtree(path) if os.path.isdir(path) else os.unlink(path)


# ── Small things ──


def split(data):
    return [os.fsdecode(one) for one in data.split(b"\0") if one]


def listed(folder):
    try:
        return os.listdir(folder)
    except OSError:
        return []


def pairs(source, to):
    """Each file and link in a folder with its place in another one, or just the two if it is a file."""
    if os.path.islink(source) or not os.path.isdir(source):
        return [(source, to)]
    return [(os.path.join(at, name), os.path.join(to, os.path.relpath(os.path.join(at, name), source)))
            for at, folders, files in os.walk(source)
            for name in files + [one for one in folders if os.path.islink(os.path.join(at, one))]
            if stat.S_ISREG(os.lstat(os.path.join(at, name)).st_mode) or os.path.islink(os.path.join(at, name))]


def same(one, two):
    if os.path.islink(one) or os.path.islink(two):
        return os.path.islink(one) and os.path.islink(two) and os.readlink(one) == os.readlink(two)
    if not os.path.isfile(two) or os.path.getsize(one) != os.path.getsize(two):
        return False
    if os.path.samefile(one, two):
        return True
    with open(one, "rb") as first, open(two, "rb") as second:
        while True:
            left, right = first.read(2**20), second.read(2**20)
            if left != right:
                return False
            if not left:
                return True


def link_or_copy(source, to, link=True):
    if os.path.islink(source):
        os.symlink(os.readlink(source), to)
        return
    if link:
        try:
            os.link(source, to)
            return
        except FileExistsError:
            return
        except OSError:
            pass  # another disk
    shutil.copy2(source, to)


def moved(old, new):
    """Is another commit or branch checked out in this repository?"""
    return old["at"] != new["at"] or old["files"].get("HEAD") != new["files"].get("HEAD")


def lost_stashes(old, new):
    """(code, message) of the stashes that were there and are not any more, newest first."""
    def lines(state):
        data = base64.b64decode(state["files"].get("logs/refs/stash", ["", 0])[0]).decode("utf-8", "surrogateescape")
        return [(line.split(" ")[1], line.partition("\t")[2]) for line in reversed(data.splitlines()) if line.count(" ") > 1]

    have = {code for code, _ in lines(new)}
    return [one for one in lines(old) if one[0] not in have]


def in_background(program, *words, environment=None):
    """Starts homebound once more, on its own."""
    return subprocess.Popen([sys.executable, program, *words], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=True, env=environment)
