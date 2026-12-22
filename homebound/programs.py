"""Where everyday programs write: git, tar, curl, gzip, perl -i and so on.

effects.py follows the shell and the basic file commands. This file knows only which arguments of other programs name
the files that they change. What a program does beyond its arguments, homebound does not know.
"""

import re

from . import core
from .parts import Field, Mystery, Refuse, options, options_first

LOSES = {"checkout", "clean", "mv", "reset", "restore", "rm", "stash", "switch"}  # these can lose work
ADDS = {"add", "am", "apply", "cherry-pick", "commit", "init", "merge", "pull", "rebase", "revert", "submodule"}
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
            at = folder if at is None or folder.text.startswith("/") else Field(at.text.rstrip("/") + "/" + folder.text)
        return at

    def command_text(self, body, state, login=False):
        """Text that another shell runs."""
        if isinstance(body, Mystery):
            self.hidden(body.source)
            return
        inner = state.copy(values={name: None for name in state.values}, functions={})
        if login:
            inner.folders = None
        self.apart(lambda: self.nested(body.text, inner), inner)

    # ── git ──

    def run_git(self, args, state, before):
        places, rest = [], list(args)
        while rest and isinstance(rest[0], Field) and rest[0].text.startswith("-"):
            option = rest.pop(0).text
            if option in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") and rest:
                value = rest.pop(0)
                if option in ("-C", "--work-tree"):
                    places.append(value)
            elif option.startswith("--work-tree="):
                places.append(Field(option.split("=", 1)[1]))
        if not rest or isinstance(rest[0], Mystery):
            return
        what, rest = rest[0].text, rest[1:]
        handler = {"clone": self.git_clone, "worktree": self.git_worktree, "config": self.git_config,
                   "archive": self.git_output, "format-patch": self.git_output}.get(what)
        if handler is None and what not in LOSES | ADDS:
            return
        if any(isinstance(place, Mystery) for place in places) and what in ADDS:
            return
        here = self.deeper(places, state)
        if handler is not None:
            return handler(rest, state, here)
        texts = [plain(arg) for arg in rest]
        if "--dry-run" in texts or what == "clean" and any(re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", t or "") for t in texts):
            return
        if what == "stash" and texts[:1] in (["list"], ["show"]):
            return
        if what == "submodule" and texts[:1] in ([], ["status"], ["summary"]):
            return
        if what == "init":
            target = options(rest, "-b", "--initial-branch", "--template", "--separate-git-dir")[1][:1]
            here = self.deeper(places + target, state)
        self.git_in(here, state, what)

    def git_in(self, here, state, what):
        """git may work in the project and below it, but not on another one."""
        here = here or Field(".")
        if not here.text.startswith("/") and state.folders is None and what in ADDS:
            return
        for folder in self.folders(here.text, state):
            try:
                place = self.place(here.text, folder, state, core.FOLLOW)
            except core.Unclear:
                raise Refuse("homebound cannot tell where `%s` leads, so it cannot tell what `git %s` would change."
                             % (here.text, what))
            self.policy.ask_within(place, "run `git %s` in" % what)

    def git_at(self, target, here):
        """A path as git reads it after `-C here`."""
        if here is None or isinstance(target, Mystery) or target.text.startswith("/"):
            return target
        shift = len(here.text.rstrip("/")) + 1
        return Field(here.text.rstrip("/") + "/" + target.text, (i + shift for i in target.active))

    def git_clone(self, args, state, here):
        _, rest = options(args, "-b", "-o", "-c", "-j", "-u", "--branch", "--origin", "--config", "--depth", "--jobs",
                          "--reference", "--filter", "--template", "--separate-git-dir", "--upload-pack")
        if len(rest) > 1:
            self.change(self.git_at(rest[1], here), state, core.FOLLOW, "write to")
        elif rest and plain(rest[0]):
            name = re.sub(r"\.git$", "", rest[0].text.rstrip("/")).replace(":", "/").rsplit("/", 1)[-1]
            self.change(self.git_at(Field(name or "clone"), here), state, core.FOLLOW, "write to")
        elif rest:
            self.into(here or Field("."), state)

    def git_worktree(self, args, state, here):
        what, args = (plain(args[0]), args[1:]) if args else (None, [])
        rest = options(args, "-b", "-B", "--reason")[1]
        for target in {"add": rest[:1], "remove": rest[:1], "move": rest[:2]}.get(what, []):
            self.change(self.git_at(target, here), state, core.STAY, "delete" if what == "remove" else "write to")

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
        for file in values(found, "-f", "--file") if writes else ():
            self.change(self.git_at(file, here), state, core.FOLLOW, "write to")

    def git_output(self, args, state, here):
        for target in values(options(args, "-o", "--output", "--output-directory")[0], "-o", "--output",
                             "--output-directory"):
            self.arrive(self.git_at(target, here), state)

    def run_gh(self, args, state, before):
        texts = [plain(arg) for arg in args[:2]]
        if texts == ["repo", "clone"]:
            self.git_clone(args[2:], state, None)

    # ── Archives ──

    def run_tar(self, args, state, before):
        valued = ("-f", "-C", "-T", "-X", "-b", "-I", "-H", "-K", "-N", "-V", "-g", "-L", "-F", "--file", "--directory",
                  "--exclude", "--files-from", "--exclude-from", "--transform", "--strip-components", "--format",
                  "--use-compress-program", "--mode", "--owner", "--group", "--mtime", "-s", "--one-top-level")
        args = list(args)
        if args and plain(args[0]) and re.fullmatch(r"[A-Za-z]+", args[0].text):  # `tar xzf a.tgz`
            letters, args, first = args[0].text, args[1:], []
            for letter in letters:
                first.append(Field("-" + letter))
                if "-" + letter in valued and args:
                    first.append(args.pop(0))
            args = first + args
        found, rest = options(args, *valued)
        if has(found, *QUIET["tar"]):
            return
        if has(found, "-x", "--extract", "--get"):
            if has(found, "-P", "--absolute-names"):
                raise Refuse("With -P the archive itself says where its files go, which homebound cannot see.")
            places = values(found, "-C", "--directory")
            for end in range(1, len(places) + 1):
                self.into(self.deeper(places[:end], state), state)
            if not places:
                self.into(Field("."), state)
        elif has(found, "-c", "-r", "-u", "-A", "--create", "--append", "--update", "--delete"):
            for target in values(found, "-f", "--file"):
                if not far(target):
                    self.saves(target, state)
            if has(found, "--remove-files"):
                here = self.deeper(values(found, "-C", "--directory"), state)
                for target in rest:
                    self.change(self.git_at(target, here), state, core.STAY, "delete")

    run_bsdtar = run_gtar = run_tar

    def run_unzip(self, args, state, before):
        found, _ = options(args, "-d", "-P")
        if not has(found, *QUIET["unzip"]):
            places = values(found, "-d")
            self.into(places[-1] if places else Field("."), state)

    def run_zip(self, args, state, before):
        found, rest = options(args, "-b", "-n", "-P", "-s", "-t", "-tt", "-O", "--out")
        for target in values(found, "-O", "--out") or rest[:1]:
            self.saves(target, state)
        if has(found, "-m", "--move"):
            for target in rest[1:]:
                self.change(target, state, core.STAY, "delete")

    def run_7z(self, args, state, before):
        rest = [arg for arg in args if isinstance(arg, Mystery) or not arg.text.startswith("-")]
        what = plain(rest[0]) if rest else None
        if what in ("x", "e"):
            places = [Field(arg.text[2:]) for arg in args if plain(arg) and re.match(r"-o.", arg.text)]
            self.into(places[-1] if places else Field("."), state)
        elif what in ("a", "d", "u", "rn"):
            for target in rest[1:2]:
                self.saves(target, state)

    run_7za = run_7zz = run_7zr = run_7z

    def run_gzip(self, args, state, before):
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
    run_pigz = run_unpigz = run_pbzip2 = run_gzip

    # ── Downloads and copies between computers ──

    def run_curl(self, args, state, before):
        found, _ = options(
            args, "-o", "-H", "-d", "-X", "-u", "-A", "-e", "-b", "-c", "-D", "-F", "-T", "-K", "-x", "-w", "-m", "-r", "-E",
            "-C", "-Q", "-U", "-Y", "-y", "-z", "-P", "-t", "--output", "--output-dir", "--cookie-jar", "--dump-header",
            "--header", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--json", "--request", "--user",
            "--user-agent", "--form", "--url", "--write-out", "--max-time", "--connect-timeout", "--retry", "--proxy",
            "--trace", "--trace-ascii", "--etag-save")
        folder = values(found, "--output-dir")
        here = folder[-1] if folder else None
        self.known(here or Field("."), "write to")
        for target in values(found, "-o", "--output"):
            if plain(target) != "-":
                self.saves(self.git_at(target, here), state)
        for target in values(found, "-c", "-D", "--cookie-jar", "--dump-header", "--trace", "--trace-ascii", "--etag-save"):
            self.saves(target, state)
        if has(found, "-O", "--remote-name", "--remote-name-all"):
            self.into(here or Field("."), state)

    def run_wget(self, args, state, before):
        found, _ = options(args, "-O", "-P", "-o", "-a", "-U", "-e", "-t", "-T", "-w", "-Q", "-D", "-A", "-R", "-l", "-i", "-B",
                           "-I", "-X", "--output-document", "--directory-prefix", "--output-file", "--append-output",
                           "--header", "--user-agent", "--tries", "--timeout", "--user", "--password", "--post-data")
        for target in values(found, "-o", "-a", "--output-file", "--append-output"):
            self.saves(target, state)
        files, folders = values(found, "-O", "--output-document"), values(found, "-P", "--directory-prefix")
        if files:
            self.saves(files[-1], state)
        elif not has(found, "--spider", "-V", "--version", "-h", "--help"):
            self.into(folders[-1] if folders else Field("."), state)

    def run_scp(self, args, state, before):
        _, rest = options(args, "-c", "-F", "-i", "-J", "-l", "-o", "-P", "-S", "-X", "-D")
        if len(rest) > 1 and not far(rest[-1]):
            self.arrive(rest[-1], state)

    def run_ditto(self, args, state, before):
        _, rest = options(args, "--arch", "--bom")
        if len(rest) > 1:
            self.arrive(rest[-1], state)

    # ── Edits in place, and programs with an output file ──

    def run_perl(self, args, state, before):
        rest, edits, code = list(args), False, False
        while rest and isinstance(rest[0], Field) and rest[0].text.startswith("-") and rest[0].text != "-":
            option = rest.pop(0).text
            if option == "--":
                break
            edits = edits or bool(re.match(r"-[0-9acdlnpswtTuUWX]*i", option))
            if re.fullmatch(r"-(?!-|[MmIFi])[A-Za-z0-9]*[eE]", option):
                code = True
                rest = rest[1:]
        if edits:
            for target in rest if code else rest[1:]:
                self.change(target, state, core.STAY, "edit")

    run_ruby = run_perl

    def run_awk(self, args, state, before):
        found, rest = options(args, "-i", "-f", "-v", "-F", "--include", "--file", "--assign", "--field-separator")
        if any(plain(value) == "inplace" for value in values(found, "-i", "--include")):
            for target in rest if has(found, "-f", "--file") else rest[1:]:
                self.change(target, state, core.STAY, "edit")

    run_gawk = run_awk

    def run_sort(self, args, state, before):
        for target in values(options(args, "-k", "-t", "-S", "-T", "-o", "--output", "--key")[0], "-o", "--output"):
            self.saves(target, state)

    def run_split(self, args, state, before):
        _, rest = options(args, "-b", "-l", "-n", "-C", "-a", "-t", "--bytes", "--lines", "--number", "--suffix-length",
                          "--additional-suffix", "--filter")
        self.known(rest[1] if len(rest) > 1 else Field("x"), "write to")
        self.saves(Field(rest[1].text + "aa", rest[1].active) if len(rest) > 1 else Field("xaa"), state)

    def run_csplit(self, args, state, before):
        for target in values(options(args, "-f", "-b", "-n", "--prefix")[0], "-f", "--prefix") or [Field("xx")]:
            self.known(target, "write to")
            self.saves(Field(target.text + "00", target.active), state)

    def run_patch(self, args, state, before):
        found, rest = options(args, "-d", "-i", "-o", "-p", "-r", "-F", "-B", "-D", "-V", "-z", "--directory", "--input", "--output")
        if has(found, "--dry-run", "-C", "--check"):
            return
        here = self.deeper(values(found, "-d", "--directory"), state)
        targets = values(found, "-o", "--output") or rest[:1]
        for target in targets:
            self.saves(self.git_at(target, here), state)
        if not targets:
            self.into(here or Field("."), state)

    def run_sponge(self, args, state, before):
        for target in options(args)[1]:
            self.change(target, state, core.FOLLOW, "write to")

    run_mkfifo = run_sponge

    def run_mknod(self, args, state, before):
        for target in options(args, "-m", "--mode")[1][:1]:
            self.change(target, state, core.FOLLOW, "make")

    def run_crontab(self, args, state, before):
        found, _ = options(args, "-u")
        if args and not has(found, "-l", "-V", "-h", "--help"):
            raise Refuse("This would change the scheduled tasks of the user, which are outside the project. The user can "
                         "do it themselves.")

    def run_rename(self, args, state, before):
        found, rest = options(args)
        if not has(found, "-n", "--nono", "--no-act"):
            for target in rest[1:]:
                self.change(target, state, core.STAY, "move")

    # ── Programs that delete ──

    def run_rimraf(self, args, state, before):
        return self.run_rm(args, state, before)

    run_del = run_del_cli = run_trash_cli = run_rimraf

    def run_gio(self, args, state, before):
        if args and plain(args[0]) in ("trash", "remove"):
            return self.run_rm(args[1:], state, before)

    # ── Programs that run another command ──

    def run_su(self, args, state, before):
        found, rest = options(args, "-c", "-s", "-g", "-G", "-w", "--command", "--shell")
        login = has(found, "-l", "--login") or any(plain(arg) == "-" for arg in rest)
        for body in values(found, "-c", "--command"):
            self.command_text(body, state, login)

    def run_script(self, args, state, before):
        found, rest = options(args, "-c", "-O", "-I", "-B", "-T", "-t", "-m", "-E", "--command")
        for body in values(found, "-c", "--command"):
            self.command_text(body, state)
        self.saves(rest[0] if rest else Field("typescript"), state)
        if len(rest) > 1:  # `script -q /dev/null rm x` on a Mac
            self.launch(rest[1:], state)

    def run_watch(self, args, state, before):
        _, rest = options_first(args, "-n", "--interval")
        text = " ".join(arg.source if isinstance(arg, Mystery) else arg.text for arg in rest)
        self.command_text(Mystery(text) if any(isinstance(arg, Mystery) for arg in rest) else Field(text), state)

    def run_flock(self, args, state, before):
        _, rest = options_first(args, "-w", "-E", "--timeout", "--wait", "--conflict-exit-code")
        rest = rest[1:]
        if rest and plain(rest[0]) in ("-c", "--command"):
            for body in rest[1:2]:
                self.command_text(body, state)
        elif rest:
            self.launch(rest, state)

    def run_parallel(self, args, state, before):
        found, rest = options_first(args, "-j", "-a", "-N", "-n", "-S", "-I", "--jobs", "--arg-file", "--colsep", "--joblog",
                                    "--timeout", "--delay", "--retries")
        at = next((i for i, arg in enumerate(rest) if plain(arg) in (":::", ":::+", "::::")), None)
        if at is None:
            return self.run_xargs(rest, state, before)
        work, given = rest[:at], [arg for arg in rest[at + 1 :] if plain(arg) not in (":::", ":::+")]
        if plain(rest[at]) != ":::" or any(re.search(r"\{[^}]", plain(arg) or "") for arg in work):
            given = [Mystery("what `parallel` fills in")]
        for value in given:
            if len(work) == 1 and re.search(r"\s", plain(work[0]) or ""):  # the whole command in quotes
                text = work[0].text if "{}" in work[0].text else work[0].text + " {}"
                self.command_text(Mystery(text) if isinstance(value, Mystery) else Field(text.replace("{}", value.text)),
                                  state)
            elif any(plain(arg) == "{}" for arg in work):
                self.launch([value if plain(arg) == "{}" else arg for arg in work], state)
            elif any("{}" in (plain(arg) or "") for arg in work):
                self.launch([arg if "{}" not in (plain(arg) or "") else Mystery(arg.text) if isinstance(value, Mystery)
                             else Field(arg.text.replace("{}", value.text)) for arg in work], state)
            else:
                self.launch(work + [value], state)

    def run_fd(self, args, state, before):
        texts = [plain(arg) for arg in args]
        at = next((i for i, text in enumerate(texts) if text in ("-x", "-X", "--exec", "--exec-batch")), None)
        if at is None:
            return
        found, rest = options(args[:at], "-e", "-t", "-d", "-E", "-c", "-j", "-S", "-o", "--extension", "--type", "--exclude",
                              "--max-depth", "--search-path", "--base-directory", "--size", "--changed-within",
                              "--changed-before", "--threads", "--color", "--owner", "--max-results")
        base = self.deeper(values(found, "--base-directory", "-C"), state)
        starts = [self.git_at(start, base) for start in values(found, "--search-path") + rest[1:]] or [base or Field(".")]
        narrowed = bool(rest and plain(rest[0]) not in ("", ".", ".*")) or has(found, "-e", "--extension")
        hidden = has(found, "-H", "-u", "--hidden", "--unrestricted")
        without = () if hidden else [(".git", False), (".claude", False), (".homebound.json", False)]

        def every_match(verb):
            for start in starts:
                self.known(start, verb)
                self.change_some(start, None, state, verb, whole=not narrowed, deep=True, without=without)

        self.on_each(args[at + 1 :], state, every_match)

    run_fdfind = run_fd
