"""Where everyday programs write: git, tar, curl, gzip, perl -i and so on.

effects.py follows the shell and the basic file commands. This file knows only which arguments of other programs name
the files that they change. What a program does beyond its arguments, homebound does not know.
"""

import os
import re

from . import core, unsaved
from .parts import Field, Mystery, Refuse, fill, in_folder, options, options_first, unknown_option, with_arguments
from .values import HIDDEN
from .wrappers import take_options

LOSES = {"checkout", "checkout-index", "clean", "filter-branch", "filter-repo", "mv", "read-tree", "reset", "restore", "rm",
         "stash", "switch"}  # these can lose work
ADDS = {"add", "am", "apply", "cherry-pick", "commit", "gc", "init", "lfs", "maintenance", "merge", "prune", "pull", "rebase",
        "replace", "revert", "update-index", "update-ref", "stage", "pack-refs", "repack", "fast-import", "unpack-objects",
        "index-pack", "prune-packed", "rerere", "subtree", "svn", "p4", "mergetool", "citool", "scalar", "merge-index"}
# These change something unless they have one of the first words, or only if they have one of the options or more words.
# `fetch` and `push` are in no list: in another project they lose nothing.
READS_WITHOUT = {
    "stash": (("list", "show"), ()), "submodule": ((None, "status", "summary"), ()), "bisect": (("log", "view"), ()),
    "notes": ((None, "list", "show"), ()), "reflog": ((None, "show", "exists", "list"), ()), "sparse-checkout": (("list",), ()),
    "remote": ((None, "show", "get-url"), ()), "worktree": (("list", "add", "remove", "move"), ()),
    "branch": ((), ("-d", "-D", "-m", "-M", "-c", "-C", "-f", "-u", "--delete", "--move", "--force", "--unset-upstream")),
    "tag": ((), ("-d", "--delete", "-a", "-s", "-f", "-m")),
}
FILTERS = ("--tree-filter", "--index-filter", "--msg-filter", "--env-filter", "--parent-filter", "--commit-filter",
           "--tag-name-filter")
# Settings and variables of git that hold a command. It adds a file name to those of an editor.
GIT_RUNS = re.compile(r"core\.(?:fsmonitor|pager|sshcommand|askpass|gitproxy)|pager\..+|diff\.external|diff\..+\.(?:command|textconv)"
                      r"|filter\..+\.(?:clean|smudge|process)|merge\..+\.driver|(?:diff|merge)tool\..+\.cmd|gpg\.program"
                      r"|(?P<edits>core\.editor|sequence\.editor)|(?P<maybe>alias\..+|credential\.(?:.+\.)?helper)")
GIT_EDITORS = ("GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "VISUAL", "EDITOR")
GIT_COMMANDS = ("GIT_PAGER", "PAGER", "GIT_SSH_COMMAND", "GIT_EXTERNAL_DIFF", "GIT_ASKPASS", "GIT_PROXY_COMMAND")
GIT_WRITES = ("GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY")
QUIET = {"tar": ("-O", "--to-stdout", "-t", "--list"), "unzip": ("-l", "-t", "-p", "-c", "-v", "-z", "-Z"),
         "zip": ("-c", "--test"), "gzip": ("-c", "-l", "-t", "--stdout", "--to-stdout", "--list", "--test")}


def has(found, *names):
    return any(name in names for name, _ in found)

def values(found, *names):
    return [value for name, value in found if name in names and value is not None]

def plain(arg):
    return arg.text if isinstance(arg, Field) else None

def far(arg):
    """`host:path` is on another computer."""
    text = plain(arg)
    return text is not None and ":" in text.split("/")[0]

def git_at(target, here):
    """A path as git reads it after `-C here`."""
    if here is None or isinstance(target, Mystery) or target.text.startswith("/"):
        return target
    if isinstance(here, Mystery):
        return Mystery(here.source + "/" + target.text)
    return in_folder(here, target)


def folded_place(place):
    return tuple(map(core.fold, place))


class Programs:
    # ── Helpers ──

    def saves(self, target, state, last=core.FOLLOW, verb="write to"):
        """One file that a program writes. `-` is the terminal."""
        if plain(target) != "-":
            self.change(target, state, last, verb)

    def into(self, folder, state, verb="write to"):
        """Any files in this folder."""
        self.known(folder, verb)
        self.change_some(folder, "*", state, verb, whole=False)

    def arrive(self, target, state):
        """A file, or any files in it if it is a folder."""
        self.known(target, "write to")
        if self.is_folder(target, state):
            self.into(target, state)
        else:
            self.change(target, state, core.FOLLOW, "write to")

    def deeper(self, folders, state):
        """`-C a -C b` is a/b. Gives the folder, or None if there is no such option."""
        at = None
        for folder in folders:
            self.known(folder, "write to")
            at = folder if at is None or folder.text.startswith("/") else in_folder(at, folder)
        return at

    def quoted_commands(self, args, state):
        """Each argument that holds a space is a command of its own, as for `tmux new 'npm test'`."""
        for arg in args:
            if re.search(r"\s", arg.source if isinstance(arg, Mystery) else arg.text):
                self.command_text(arg, state)

    def command_text(self, body, state, login=False, given=()):
        """Text that another shell runs, with what it is given as $0, $1 and so on."""
        if isinstance(body, Mystery):
            self.hidden(body.source)
            return
        inner = with_arguments(state.copy(values={name: None for name in state.values}, functions={}), given)
        if login:
            inner.folders = None
        self.apart(lambda: self.nested(body.text, inner), inner)

    # ── git ──

    def run_git(self, args, state):
        places, rest = [], list(args)
        while rest and (unknown_option(rest[0]) or isinstance(rest[0], Field) and rest[0].text.startswith("-")):
            option, value = unknown_option(rest[0]) or rest[0].text.partition("=")[::2]
            rest.pop(0)
            value = Field(value) if value and isinstance(value, str) else value or None
            if value is None and option in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env") and rest:
                value = rest.pop(0)
            if option in ("-C", "--git-dir", "--work-tree"):
                places.append((option, value))
            if option == "-c" and isinstance(value, Field):
                places += self.git_setting(*value.text.partition("=")[::2])
                self.git_command(*value.text.partition("=")[::2], state)
        for name, option in (("GIT_DIR", "--git-dir"), ("GIT_WORK_TREE", "--work-tree")):
            if name in state.values:
                places += [(option, value) for value in state.values[name] or [Mystery("$" + name)]]
        if not rest or isinstance(rest[0], Mystery):
            return
        what, rest = rest[0].text, rest[1:]
        if what in self.git_aliases:
            body = self.git_aliases[what]
            if body.startswith("!"):
                self.command_text(Field(body[1:]), state)
            elif body.split()[:1] not in ([], [what]):
                self.run_git(args[: len(args) - len(rest) - 1] + [Field(word) for word in body.split()] + rest, state)
        if what == "difftool":
            for body in values(options(rest, "-x", "--extcmd")[0], "-x", "--extcmd"):
                self.command_text(body, state)
        found, plain_args = options(rest, "-m", "-F", "--sort", "--format", "--contains", "-o", "--output", "--prefix",
                                    "--output-directory", "-x", "--exec", "--directory")
        texts = [plain(arg) for arg in rest]
        first = plain(plain_args[0]) if plain_args else None
        writes = what in LOSES | ADDS
        if what in READS_WITHOUT:
            allowed, needed = READS_WITHOUT[what]
            writes = first not in allowed if allowed else has(found, *needed) or bool(plain_args) and not has(
                found, "-a", "-r", "-v", "-vv", "-l", "-n", "--list", "--contains", "--no-contains", "--merged", "--no-merged",
                "--points-at", "--show-current", "--verify")
        if what == "symbolic-ref":
            writes = len(plain_args) > 1 or has(found, "-d", "--delete")
        folders = [value for option, value in places if option == "-C"]
        unknown = next((value for value in folders if isinstance(value, Mystery)), None)
        here = unknown or self.deeper(folders, state)
        others = [git_at(value.part(0, len(re.sub(r"(?<=.)/?\.git/?$", "", value.text)) or None), here)
                  if isinstance(value, Field) and value.text.strip("/") != ".git" else value if isinstance(value, Mystery)
                  else git_at(Field("."), here) for option, value in places if option != "-C" and value]
        self.git_variables(state, here)
        for body in values(found, "-x", "--exec") if what == "rebase" else ():
            self.command_text(body, state)
        if what == "submodule" and first == "foreach":
            inner = [arg for arg in rest[texts.index("foreach") + 1 :] if plain(arg) not in ("--recursive", "--quiet", "-q")]
            if len(inner) == 1:
                self.command_text(inner[0], state)
            elif inner:
                self.launch(inner, state)
        for body in values(options(rest, *FILTERS)[0], *FILTERS) if what == "filter-branch" else ():
            self.command_text(body, state)
        if what == "bisect" and first == "run":
            self.launch(rest[1:], state)
        for target in [value for name, value in found if name == "--output" and value]:
            self.saves(git_at(target, here), state)
        handler = {"clone": self.git_clone, "worktree": self.git_worktree, "config": self.git_config,
                   "archive": self.git_output, "format-patch": self.git_output, "bundle": self.git_output,
                   "checkout-index": self.git_output}.get(what)
        if handler is not None:
            handler(rest, state, here)
        for target in plain_args[:1] if what == "merge-file" and "-p" not in texts else ():
            self.saves(git_at(target, here), state)
        if what == "apply" and "--unsafe-paths" in texts:
            raise Refuse("With --unsafe-paths the patch itself says where it writes, which homebound cannot see.")
        for target in values(options(rest, "--export-marks")[0], "--export-marks") if what == "fast-export" else ():
            self.saves(git_at(target, here), state)
        if not writes or "--dry-run" in texts or what in ("clean", "mv", "rm", "add") and any(
                re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", text or "") for text in texts):
            return
        if what == "init":
            found, rest = options(rest, "-b", "--initial-branch", "--template", "--separate-git-dir")
            for target in values(found, "--separate-git-dir"):
                self.change(git_at(target, here), state, core.FOLLOW, "write to")
            here = git_at(rest[0], here) if rest else here
            self.gits.update(place + (".git",) for place in self.spots(here or Field("."), state) if state.folders)
        if what in ("rm", "mv", "checkout", "restore") and "--cached" not in texts:
            self.git_guarded(what, rest, state, here)
        for spot in others or [here]:
            self.git_in(spot, state, what)
            if what == "clean" and any(re.fullmatch(r"-[a-zA-Z]*[xX][a-zA-Z]*", text or "") for text in texts):
                for place in self.spots(spot or Field("."), state) if not isinstance(spot, Mystery) else ():
                    self.policy.note(place, "perhaps")  # it deletes ignored folders, which a copy may leave out
            if self.policy.keep_unsaved and what in LOSES:
                self.git_keeps(spot, state, what, rest)

    def git_setting(self, name, value):
        """`git -c NAME=VALUE`. Notes an alias, and gives the work tree that this sets."""
        name = name.lower()
        if name.startswith("alias."):
            self.git_aliases[name[6:]] = value
        return [("--work-tree", Field(value))] if name == "core.worktree" else []

    def git_command(self, name, value, state):
        """A setting may hold a command that git runs, now or later: `git config core.fsmonitor 'rm -rf ../x'`."""
        known = GIT_RUNS.fullmatch(name.lower())
        if not known or known["maybe"] and not value.startswith("!"):
            return
        self.command_text(Field(value.lstrip("!") + (" .git/COMMIT_EDITMSG" if known["edits"] else "")), state)

    def git_variables(self, state, here):
        """The same for variables that this command sets, and those that name a file for git to write."""
        for name in GIT_EDITORS + GIT_COMMANDS:
            for value in state.values.get(name) or ():
                self.command_text(value + (" .git/COMMIT_EDITMSG" if name in GIT_EDITORS else ""), state)
        for name in [name for name in state.values if name in GIT_WRITES or name.startswith("GIT_TRACE")]:
            for value in state.values[name] or ():
                # A trace goes to a file only if this is a full path.
                if value.text.startswith("/") or name in GIT_WRITES and value.text and state.folders is not None:
                    for place in self.spots(git_at(value, here), state):
                        self.policy.ask_within(place, "write to")

    def git_in(self, here, state, what):
        """git may work in the project and below it, but not on another one."""
        here = here or Field(".")
        if what not in LOSES and (isinstance(here, Mystery) or not here.text.startswith("/") and state.folders is None):
            return  # as in `cd "$REPO" && git commit`
        self.known(here, "change with git")
        self.policy.risky = self.policy.risky or what in LOSES
        for one in self.now(here, state):
            for place in self.spots(one, state):
                self.policy.ask_within(place, "run `git %s` in" % what)

    def git_guarded(self, what, args, state, here):
        """`git rm .homebound.json` is no better than `rm .homebound.json`."""
        for target in options(args, "-s", "--source", "-b", "-B", "--orphan")[1]:
            if isinstance(target, Mystery) or state.folders is None and not target.text.startswith("/"):
                continue
            if target.without is not None:
                continue  # a list, as in `git rm $(git ls-files --deleted)`: it could name any file, and rarely this one
            for one in self.now(git_at(target, here), state):
                for place in self.spots(one, state, core.STAY):
                    inside = [guarded for guarded in self.policy.guarded if (
                        core.under(folded_place(guarded), folded_place(place)) or what in ("rm", "mv")
                        and core.under(folded_place(place), folded_place(guarded)) and ".git" not in guarded)]
                    for guarded in inside:
                        if os.path.lexists("/" + "/".join(guarded)):
                            self.policy.ask(guarded, {"rm": "delete", "mv": "move"}.get(what, "change"))

    def git_keeps(self, here, state, what, args):
        """Raises Refuse if git would throw away work that is neither committed nor stashed."""
        first = plain(args[0]) if args else None
        for one in self.now(here or Field("."), state):
            for place in self.spots(one, state):
                folder = "/" + "/".join(place)
                if what == "stash":
                    if first in ("drop", "clear") and unsaved.stashes(folder):
                        raise Refuse("`git stash %s` would throw away stashed work in %s. `git stash pop` brings it back "
                                     "instead. The user can also do it themselves." % (first, folder))
                elif self.unstashed and unsaved.throws(what, args):
                    raise Refuse("This brings back a stash and then runs `git %s`, which may throw it away. Run them as "
                                 "two commands." % what)
                else:
                    names = unsaved.lost(what, args, folder)
                    if names:
                        unsaved.refuse("git " + what, args, names, folder)
        if what == "stash" and first == "pop":
            self.unstashed = True

    def git_clone(self, args, state, here):
        found, rest = options(args, "-b", "-o", "-c", "-j", "-u", "--branch", "--origin", "--config", "--depth", "--jobs",
                              "--reference", "--filter", "--template", "--separate-git-dir", "--upload-pack")
        for target in values(found, "--separate-git-dir"):
            self.change(git_at(target, here), state, core.FOLLOW, "write to")
        if len(rest) > 1:
            target = git_at(rest[1], here)
            self.known(target, "write to")
            if target.text.rstrip("/").rsplit("/", 1)[-1] in ("", ".", ".."):
                self.git_in(target, state, "clone")  # git does this only if the folder is empty
            else:
                self.gits.update(place + (".git",) for place in self.change(target, state, core.FOLLOW, "write to"))
        elif rest and plain(rest[0]):
            name = re.sub(r"\.git$", "", rest[0].text.rstrip("/")).replace(":", "/").rsplit("/", 1)[-1]
            target = git_at(Field(name or "clone"), here)
            self.gits.update(place + (".git",) for place in self.change(target, state, core.FOLLOW, "write to"))
        elif rest:
            self.into(here or Field("."), state)

    def git_worktree(self, args, state, here):
        what, args = (plain(args[0]), args[1:]) if args else (None, [])
        rest = options(args, "-b", "-B", "--reason")[1]
        if what in ("add", "remove", "move"):
            self.git_in(here, state, "worktree %s" % what)
        if self.policy.keep_unsaved and what == "remove" and rest and unsaved.said(options(args)[0], "-f", "--force"):
            for place in self.spots(git_at(rest[0], here), state) if isinstance(rest[0], Field) else ():
                self.keep(place, "git worktree remove", inside_project=False)
        for target in {"add": rest[:1], "remove": rest[:1], "move": rest[:2]}.get(what, []):
            self.change(git_at(target, here), state, core.STAY, "delete" if what == "remove" else "write to")

    def git_config(self, args, state, here):
        found, rest = options(args, "-f", "--file", "--type", "--default", "--comment", "--value")
        writes = has(found, "--unset", "--unset-all", "--add", "--replace-all", "--edit", "-e", "--remove-section",
                     "--rename-section")
        writes = writes or plain(rest[0] if rest else None) in ("set", "unset", "edit") or (
            len(rest) > 1 and plain(rest[0]) not in ("get", "list")
            and not has(found, "--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list"))
        if writes and has(found, "--global", "--system"):
            raise Refuse("This would change the git settings of the user or of the whole computer. Leave out --global "
                         "to change them for this project only.")
        pair = [plain(arg) or "" for arg in (rest[1:] if plain(rest[0] if rest else None) == "set" else rest)[:2]]
        if len(pair) == 2:
            self.git_setting(*pair)
            self.git_command(*pair, state)
            if pair[0].lower() == "core.worktree" and pair[1] and not has(found, "-f", "--file"):
                # From now on every `git reset --hard` works there. git reads this path from the .git folder.
                self.git_in(git_at(git_at(Field(pair[1]), Field(".git")), here), state, "reset")
        for file in values(found, "-f", "--file") if writes else ():
            self.change(git_at(file, here), state, core.FOLLOW, "write to")
        if writes and not has(found, "-f", "--file"):
            self.git_in(here, state, "config")

    def git_output(self, args, state, here):
        found, rest = options(args, "-o", "--output", "--output-directory", "--prefix")
        for target in values(found, "-o", "--output", "--output-directory", "--prefix"):
            self.arrive(git_at(target, here), state)
        if rest and plain(rest[0]) == "create":  # git bundle create FILE
            for target in rest[1:2]:
                self.saves(git_at(target, here), state)

    def run_glab(self, args, state):
        return self.run_gh(args, state)

    def run_gh(self, args, state):
        first, rest = [plain(arg) for arg in args[:2]], list(args[2:])
        if first in (["repo", "clone"], ["gist", "clone"]):
            self.git_clone([arg for i, arg in enumerate(rest) if Field("--") not in rest[: i + 1]], state, None)
        elif first in (["release", "download"], ["run", "download"]):
            found, _ = options(rest, "-D", "--dir", "-O", "--output", "-p", "--pattern", "-R", "--repo", "-n", "--name", "-A",
                               "--archive")
            for target in values(found, "-O", "--output"):
                self.saves(target, state)
            if not has(found, "-O", "--output"):
                self.into((values(found, "-D", "--dir") or [Field(".")])[-1], state)

    # ── Archives ──

    def run_tar(self, args, state):
        valued = ("-f", "-C", "-T", "-X", "-b", "-I", "-H", "-K", "-N", "-V", "-g", "-L", "-F", "--file", "--directory",
                  "--exclude", "--files-from", "--exclude-from", "--transform", "--strip-components", "--format",
                  "--use-compress-program", "--mode", "--owner", "--group", "--mtime", "-s", "--listed-incremental",
                  "--warning", "--checkpoint-action", "--to-command", "--info-script")
        args = list(args)
        if args and plain(args[0]) and re.fullmatch(r"[A-Za-z]+", args[0].text):  # `tar xzf a.tgz`
            letters, args, first = args[0].text, args[1:], []
            for letter in letters:
                first.append(Field("-" + letter))
                if "-" + letter in valued and args:
                    first.append(args.pop(0))
            args = first + args
        found, rest = options(args, *valued)
        found = [("-x" if name.startswith("--ext") else "-c" if name.startswith("--cr") else name, value) for name, value in found]
        for body in values(found, "--to-command", "-I", "-F", "--use-compress-program", "--info-script"):
            self.command_text(body, state)
        for body in values(found, "--checkpoint-action"):
            if plain(body) and body.text.startswith("exec="):
                self.command_text(Field(body.text[5:]), state)
        if has(found, *QUIET["tar"]):
            return
        places = values(found, "-C", "--directory")
        for target in values(found, "-g", "--listed-incremental"):
            self.saves(target, state)
        if has(found, "-x", "--extract", "--get"):
            if has(found, "-P", "--absolute-names"):
                raise Refuse("With -P the archive itself says where its files go, which homebound cannot see.")
            for end in range(1, len(places) + 1):
                self.into(self.deeper(places[:end], state), state)
            if not places:
                self.into(Field("."), state)
            for target in values(found, "--one-top-level"):
                self.into(git_at(target, self.deeper(places, state)), state)
        elif has(found, "-c", "-r", "-u", "-A", "--create", "--append", "--update", "--delete"):
            for target in values(found, "-f", "--file"):
                if not far(target):
                    self.saves(target, state)
            if has(found, "--remove-files"):
                here = self.deeper(places, state)
                for target in rest:
                    self.change(git_at(target, here), state, core.STAY, "delete")

    run_bsdtar = run_gtar = run_tar

    def run_unzip(self, args, state):
        found, _ = options(args, "-d", "-P")
        if not has(found, *QUIET["unzip"]):
            places = values(found, "-d")
            self.into(places[-1] if places else Field("."), state)

    def run_zip(self, args, state):
        found, rest = options(args, "-b", "-n", "-P", "-s", "-t", "-tt", "-O", "--out")
        for target in values(found, "-O", "--out") or rest[:1]:
            self.saves(target, state)
        if has(found, "-m", "--move"):
            for target in rest[1:]:
                self.change(target, state, core.STAY, "delete")

    def run_7z(self, args, state):
        rest = [arg for arg in args if isinstance(arg, Mystery) or not arg.text.startswith("-")]
        what = plain(rest[0]) if rest else None
        if what in ("x", "e"):
            places = [Field(arg.text[2:]) for arg in args if plain(arg) and re.match(r"-o.", arg.text)]
            self.into(places[-1] if places else Field("."), state)
        elif what in ("a", "d", "u", "rn"):
            for target in rest[1:2]:
                self.saves(target, state)

    run_7za = run_7zz = run_7zr = run_7z

    def run_gzip(self, args, state):
        found, rest = options(args, "-S", "-T", "-M", "-D", "-o", "--suffix", "--threads")
        if values(found, "-o"):  # zstd
            self.saves(values(found, "-o")[-1], state)
        elif not has(found, *QUIET["gzip"]):
            for target in rest:
                self.known(target, "replace")
                if has(found, "-r", "--recursive") and self.may_be_link(target, state):
                    raise Refuse("`%s` is or holds a link, and this command may follow it. Name the files." % target.text)
                self.saves(target, state, core.STAY, "replace")
                self.saves(target, state, core.FOLLOW, "replace")  # with -f they also go through a link

    run_gunzip = run_bzip2 = run_bunzip2 = run_xz = run_unxz = run_lzma = run_unlzma = run_zstd = run_unzstd = run_gzip
    run_brotli = run_gzip
    run_pigz = run_unpigz = run_pbzip2 = run_compress = run_uncompress = run_gzip

    # ── Downloads and copies between computers ──

    def run_curl(self, args, state):
        found, _ = options(
            args, "-o", "-H", "-d", "-X", "-u", "-A", "-e", "-b", "-c", "-D", "-F", "-T", "-K", "-x", "-w", "-m", "-r", "-E",
            "-C", "-Q", "-U", "-Y", "-y", "-z", "-P", "-t", "--output", "--output-dir", "--cookie-jar", "--dump-header",
            "--header", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json", "--request", "--user",
            "--user-agent", "--form", "--url", "--write-out", "--max-time", "--connect-timeout", "--retry", "--proxy",
            "--trace", "--trace-ascii", "--etag-save", "--stderr", "--hsts", "--alt-svc", "--libcurl")
        folder = values(found, "--output-dir")
        here = folder[-1] if folder else None
        self.known(here or Field("."), "write to")
        for target in values(found, "-o", "--output"):
            if plain(target) != "-":
                self.saves(git_at(target, here), state)
        for target in values(found, "-c", "-D", "--cookie-jar", "--dump-header", "--trace", "--trace-ascii", "--etag-save",
                             "--stderr", "--hsts", "--alt-svc", "--libcurl"):
            self.saves(target, state)
        if has(found, "-O", "--remote-name", "--remote-name-all"):
            self.into(here or Field("."), state)

    def run_wget(self, args, state):
        found, _ = options(args, "-O", "-P", "-o", "-a", "-U", "-e", "-t", "-T", "-w", "-Q", "-D", "-A", "-R", "-l", "-i", "-B",
                           "-I", "-X", "--output-document", "--directory-prefix", "--output-file", "--append-output",
                           "--header", "--user-agent", "--tries", "--timeout", "--user", "--password", "--post-data",
                           "--save-cookies", "--warc-file")
        for target in values(found, "-o", "-a", "--output-file", "--append-output", "--save-cookies", "--warc-file"):
            self.saves(target, state)
        files, folders = values(found, "-O", "--output-document"), values(found, "-P", "--directory-prefix")
        if files:
            self.saves(files[-1], state)
        elif not has(found, "--spider", "-V", "--version", "-h", "--help"):
            self.into(folders[-1] if folders else Field("."), state)

    def run_aria2c(self, args, state):
        found, _ = options(args, "-d", "-o", "-s", "-x", "-j", "-i", "-k", "--dir", "--out")
        here = (values(found, "-d", "--dir") or [Field(".")])[-1]
        self.into(here, state)
        for target in values(found, "-o", "--out"):
            self.saves(git_at(target, here), state)

    def run_scp(self, args, state):
        _, rest = options(args, "-c", "-F", "-i", "-J", "-l", "-o", "-P", "-S", "-X", "-D", "-b", "-B", "-R")
        if len(rest) > 1 and not far(rest[-1]):
            self.arrive(rest[-1], state)

    run_sftp = run_rcp = run_scp

    def run_mkdirp(self, args, state):
        return self.run_mkdir(args, state)

    def run_ditto(self, args, state):
        _, rest = options(args, "--arch", "--bom")
        if len(rest) > 1:
            self.arrive(rest[-1], state)

    run_ncp = run_cpy = run_cpy_cli = run_copyfiles = run_ditto

    # ── Edits in place, and programs with an output file ──

    def run_perl(self, args, state):
        rest, edits, code = list(args), False, False
        while rest and isinstance(rest[0], Field) and rest[0].text.startswith("-") and rest[0].text != "-":
            option = rest.pop(0).text
            if option == "--":
                break
            edits = edits or bool(re.match(r"-[0-9acdlnpswtTuUWX]*i", option))
            found = re.match(r"-(?![-MmiFIrCx])[0-9acdlnpstTuUvwWX]*(i.*)?[eE](.*)", option)
            if found:
                code = True
                self.source_code([Field(found[2])] if found[2] and not found[1] else rest[:1], state)
                rest = rest if found[2] and not found[1] else rest[1:]
            elif option in ("-I", "-r"):
                rest = rest[1:]
        if edits:
            for target in rest if code else rest[1:]:
                self.change(target, state, core.STAY, "edit")

    def run_uniq(self, args, state):
        for target in options(args, "-f", "-s", "-w")[1][1:2]:
            self.saves(target, state)

    run_ruby = run_perl

    def run_awk(self, args, state):
        found, rest = options(args, "-i", "-f", "-v", "-F", "--include", "--file", "--assign", "--field-separator")
        if rest and not has(found, "-f", "--file"):
            self.awk_script(rest[0], state)
        if any(plain(value) == "inplace" for value in values(found, "-i", "--include")):
            for target in rest if has(found, "-f", "--file") else rest[1:]:
                self.change(target, state, core.STAY, "edit")

    run_gawk = run_mawk = run_nawk = run_awk

    def run_sort(self, args, state):
        for target in values(options(args, "-k", "-t", "-S", "-T", "-o", "--output", "--key")[0], "-o", "--output"):
            self.saves(target, state)

    def run_split(self, args, state):
        _, rest = options(args, "-b", "-l", "-n", "-C", "-a", "-t", "--bytes", "--lines", "--number", "--suffix-length",
                          "--additional-suffix", "--filter")
        self.known(rest[1] if len(rest) > 1 else Field("x"), "write to")
        self.saves((rest[1] if len(rest) > 1 else Field("x")) + "aa", state)

    def run_csplit(self, args, state):
        for target in values(options(args, "-f", "-b", "-n", "--prefix")[0], "-f", "--prefix") or [Field("xx")]:
            self.known(target, "write to")
            self.saves(target + "00", state)

    def run_patch(self, args, state):
        found, rest = options(args, "-d", "-i", "-o", "-p", "-r", "-F", "-B", "-D", "-V", "-z", "--directory", "--input", "--output",
                              "--reject-file")
        if has(found, "--dry-run", "-C", "--check"):
            return
        here = self.deeper(values(found, "-d", "--directory"), state)
        targets = values(found, "-o", "--output") or rest[:1]
        for target in targets + values(found, "-r", "--reject-file"):
            self.saves(git_at(target, here), state)
        if not targets:
            self.into(here or Field("."), state)

    def run_chflags(self, args, state):
        """chflags, chattr and xattr change things about a file that are not in it."""
        for target in options(args)[1][1:]:
            self.change(target, state, core.FOLLOW, "change")

    def run_xattr(self, args, state):
        found, rest = options(args)
        if has(found, "-c", "-d", "-w"):
            for target in rest[0 if has(found, "-c") else 2 if has(found, "-w") else 1 :]:
                self.change(target, state, core.FOLLOW, "change")

    def run_link(self, args, state):
        for target in options(args)[1][1:2]:
            self.change(target, state, core.FOLLOW, "make")

    def run_runuser(self, args, state):
        found, rest = take_options("runuser", list(args), ("-u", "-g", "-G", "--user", "--group"))
        if has(found, "-u", "--user"):
            return self.launch(rest, state)
        return self.run_su(args, state)

    def run_sponge(self, args, state):
        for target in options(args)[1]:
            self.change(target, state, core.FOLLOW, "write to")

    run_mkfifo = run_sponge

    def run_mktemp(self, args, state):
        found, rest = options(args, "-p", "--tmpdir", "--suffix")
        for target in values(found, "-p", "--tmpdir"):
            self.into(target, state)
        for target in rest if not has(found, "-t", "-p", "--tmpdir") else ():
            self.saves(target, state)

    def run_setfacl(self, args, state):
        for target in options(args, "-m", "-x", "-M", "-X", "--modify", "--remove", "--restore", "--set")[1]:
            self.change(target, state, core.FOLLOW, "change")

    def run_mknod(self, args, state):
        for target in options(args, "-m", "--mode")[1][:1]:
            self.change(target, state, core.FOLLOW, "make")

    def run_crontab(self, args, state):
        found, _ = options(args, "-u")
        if (args or self.source) and not has(found, "-l", "-V", "-h", "--help"):
            raise Refuse("This would change the scheduled tasks of the user, which are outside the project. The user can "
                         "do it themselves.")

    def run_rename(self, args, state):
        found, rest = options(args)
        if not has(found, "-n", "--nono", "--no-act"):
            for target in rest[1:]:
                self.change(target, state, core.STAY, "move")

    run_prename = run_file_rename = run_rename

    # ── Programs that delete ──

    def run_rimraf(self, args, state):
        return self.run_rm(args, state)

    run_del = run_del_cli = run_trash_cli = run_rimraf

    run_chattr = run_chflags

    def run_gio(self, args, state):
        if args and plain(args[0]) in ("trash", "remove"):
            return self.run_rm(args[1:], state)

    def run_homebound(self, args, state):
        if args and plain(args[0]) in ("setup", "forget"):
            raise Refuse("Only the user runs `homebound %s`." % args[0].text)

    # ── Programs that run another command ──

    run_tmux = run_concurrently = run_nodemon = quoted_commands

    def run_hyperfine(self, args, state):
        self.quoted_commands(args, state)
        for name, target in options(args, "--export-json", "--export-csv", "--export-markdown", "--export-asciidoc",
                                    "--export-orgmode", "--output")[0]:
            if name.startswith("--export") and target:
                self.saves(target, state)

    def run_su(self, args, state):
        found, rest = options(args, "-c", "-s", "-g", "-G", "-w", "--command", "--shell")
        login = has(found, "-l", "--login") or any(plain(arg) == "-" for arg in rest)
        for body in values(found, "-c", "--command"):
            self.command_text(body, state, login)

    def run_script(self, args, state):
        found, rest = options(args, "-c", "-O", "-I", "-B", "-T", "-t", "-m", "-E", "--command")
        for body in values(found, "-c", "--command"):
            self.command_text(body, state)
        self.saves(rest[0] if rest else Field("typescript"), state)
        if len(rest) > 1:  # `script -q /dev/null rm x` on a Mac
            self.launch(rest[1:], state)

    def run_watch(self, args, state):
        _, rest = options_first(args, "-n", "--interval")
        text = " ".join(arg.source if isinstance(arg, Mystery) else arg.text for arg in rest)
        self.command_text(Mystery(text) if any(isinstance(arg, Mystery) for arg in rest) else Field(text), state)

    def run_entr(self, args, state):
        found, rest = options_first(args)
        if has(found, "-s"):
            for body in rest[:1]:
                self.command_text(body, state)
        else:
            self.launch(rest, state)

    def run_flock(self, args, state):
        _, rest = options_first(args, "-w", "-E", "--timeout", "--wait", "--conflict-exit-code")
        if rest and not (plain(rest[0]) or "").isdigit():
            self.writes(rest[0], state)  # it makes the lock if there is none
        rest = rest[1:]
        if rest and plain(rest[0]) in ("-c", "--command"):
            for body in rest[1:2]:
                self.command_text(body, state)
        elif rest:
            self.launch(rest, state)

    def run_parallel(self, args, state):
        found, rest = options_first(args, "-j", "-a", "-N", "-n", "-S", "-I", "--jobs", "--arg-file", "--colsep", "--joblog",
                                    "--timeout", "--delay", "--retries")
        at = next((i for i, arg in enumerate(rest) if plain(arg) in (":::", ":::+", "::::")), None)
        if at is None:
            return self.run_xargs(rest, state)
        work, given = rest[:at], [arg for arg in rest[at + 1 :] if plain(arg) not in (":::", ":::+")]
        if plain(rest[at]) != ":::" or any(re.search(r"\{[^}]", plain(arg) or "") for arg in work):
            given = [Mystery("what `parallel` fills in")]
        for value in given:
            if len(work) == 1 and re.search(r"\s", plain(work[0]) or ""):  # the whole command in quotes
                text = work[0].text if "{}" in work[0].text else work[0].text + " {}"
                self.command_text(Mystery(text) if isinstance(value, Mystery) else Field(text.replace("{}", value.text)),
                                  state)
            elif not any("{}" in (plain(arg) or "") for arg in work):
                self.launch(work + [value], state)
            elif isinstance(value, Mystery):
                self.launch([Mystery(arg.text) if "{}" in (plain(arg) or "") else arg for arg in work], state)
            else:
                self.launch([fill(arg, "{}", value) for arg in work], state)

    def fd_files(self, args):
        """Where `fd` starts, patterns for the names that it finds or None, whether it finds everything, and which folders
        it leaves out. Gives nothing if it follows links."""
        if any(isinstance(arg, Mystery) for arg in args):
            return None
        found, rest = options(args, "-e", "-t", "-d", "-E", "-c", "-j", "-S", "-o", "-C", "--extension", "--type", "--exclude",
                              "--max-depth", "--search-path", "--base-directory", "--size", "--changed-within",
                              "--changed-before", "--threads", "--color", "--owner", "--max-results")
        if has(found, "-L", "--follow"):
            return None
        base = self.deeper(values(found, "--base-directory", "-C"), None)
        starts = [git_at(start, base) for start in values(found, "--search-path") + rest[1:]] or [base or Field(".")]
        ends = values(found, "-e", "--extension")
        if ends and not any(end.has_glob() for end in ends):
            names = ["*." + end.text.lstrip(".") for end in ends]
        else:
            names = [None]
        whole = names == [None] and (not rest or plain(rest[0]) in ("", ".", ".*"))
        return starts, names, whole, () if has(found, "-H", "-u", "--hidden", "--unrestricted") else HIDDEN

    def run_fd(self, args, state):
        texts = [plain(arg) for arg in args]
        at = next((i for i, text in enumerate(texts) if text in ("-x", "-X", "--exec", "--exec-batch")), None)
        if at is None:
            return
        found = self.fd_files(args[:at])

        def every_match(verb, trees=False, through=False):
            if found is None:
                raise Refuse("homebound cannot tell which files this `fd` would %s." % verb)
            starts, names, whole, without = found
            for start in starts:
                for name in names:
                    self.change_some(start, name, state, verb, whole=whole, deep=True, without=without)
                    if through:
                        for link in self.below_now(start, name or "*", state, without, only_links=True):
                            self.change(link, state, core.FOLLOW, verb)

        self.on_each(args[at + 1 :], state, every_match,
                     found and self.below(found[0], [name or "*" for name in found[1]], found[3]))

    run_fdfind = run_fd
