"""Works out which files a shell command would change, and asks the rule in core.py about each.

It follows `cd`, variables, loops, functions, subshells and globs without running anything. Where a command can
go more than one way (did that `cd` work?), it checks every way. Where a target cannot be known, it refuses
and says what to write instead.
"""

import fnmatch
import itertools
import os
import re

from . import core
from .parts import Field, Mystery, Refuse, options
from .programs import Programs
from .syntax import CannotRead, Pipe, Simple, Sub, Text, Unknown, Var, read

MOST = 256  # ways a command can go before homebound stops counting
DELETES = re.compile(r"(?:^|[^\w.-])(?:rm|rmdir|unlink|shred|truncate|mv|dd)\s|\s-delete\b")
SAFE_DEVICES = re.compile(r"/dev/(null|zero|stdout|stderr|tty|fd/\d+)$")


class State:
    """What is known at one point of a command. `folders` is None if the current folder is unknown."""

    def __init__(self, folders, values, functions):
        self.folders = folders  # the folders that may be the current one, as the shell would write them
        self.values = values  # variable -> the Fields it may hold, or None if unknown
        self.functions = functions

    def copy(self, **changes):
        new = State(self.folders, dict(self.values), dict(self.functions))
        for name, value in changes.items():
            setattr(new, name, value)
        return new

    def key(self):
        return (self.folders, tuple(sorted(self.values.items(), key=lambda item: item[0])),
                tuple(sorted(self.functions)))


def join(*states):
    """What is known if any of these may be the case. None stands for a point that is never reached."""
    states = [state for state in states if state is not None]
    if not states:
        return None
    first = states[0].copy()
    for other in states[1:]:
        first.folders = None if None in (first.folders, other.folders) else first.folders | other.folders
        for name in set(first.values) | set(other.values):
            mine, theirs = first.values.get(name), other.values.get(name)
            both = None if None in (mine, theirs) else mine | theirs
            first.values[name] = both if both is None or len(both) <= MOST else None
        first.functions.update(other.functions)
    if first.folders is not None and len(first.folders) > MOST:
        first.folders = None
    return first


def show(place):
    return "/" + "/".join(place)


# ── Expansion ──


def braces(field):
    """{a,b} becomes two fields. Ranges and nesting are left to Refuse."""
    text = field.text
    opening = next((i for i in sorted(field.active) if text[i] == "{"), None)
    if opening is None:
        return [field]
    closing = next((i for i in sorted(field.active) if i > opening and text[i] in "{}"), None)
    if closing is None or text[closing] == "{":
        raise CannotRead("it nests braces")
    commas = [i for i in sorted(field.active) if opening < i < closing and text[i] == ","]
    if not commas:
        if ".." in text[opening:closing]:
            raise CannotRead("it uses a brace range")
        return [Field(text, field.active - {opening, closing})]
    found, edges = [], [opening] + commas + [closing]
    for start, end in zip(edges, edges[1:]):
        kept = list(range(opening)) + list(range(start + 1, end)) + list(range(closing + 1, len(text)))
        found += braces(Field("".join(text[i] for i in kept), (n for n, i in enumerate(kept) if i in field.active)))
    return found


class Shell(Programs):
    def __init__(self, policy, folder):
        self.policy, self.calls = policy, 0
        # The disk is read before the command runs, so what the command does to links itself is kept here.
        self.made = set()  # places where it puts a link, or a folder that may hold one
        self.removed = set()  # places that it deletes or moves away: a link in there may be gone
        self.fed = None  # text or a Mystery that the command reads from its standard input
        self.risky = set()  # variables that were given a deleting command at some point
        self.traps, self.exits = [], []  # what `trap` holds, and what was known where this shell may exit
        self.start = State(frozenset([folder]), {}, {})

    # ── Entry ──

    def check(self, command):
        """Raises Refuse if the command would change something it should not."""
        try:
            script = read(command)
        except (CannotRead, RecursionError) as error:
            if DELETES.search(command):
                raise Refuse("homebound cannot read this command (%s), and it seems to delete, move or overwrite "
                             "files. Split it into simpler commands." % error)
            return
        self.apart(lambda: self.script(script, self.start), self.start)

    def check_path(self, text, verb):
        """Raises Refuse if a file at this path may not be changed."""
        self.change(Field(text), self.start, core.FOLLOW, verb)

    def hidden(self, source):
        """Looks at shell text that is not followed any further."""
        if DELETES.search(source):
            raise Refuse("`%s` seems to delete, move or overwrite files in a way homebound cannot follow. "
                         "Run that part as a plain command." % shorten(source))

    def apart(self, run, state):
        """Follows what runs in a shell of its own. What it learns stays there, and its traps run when it ends."""
        outer, self.traps, self.exits = (self.traps, self.exits), [], []
        end = join(*(run() or ()), *self.exits) or state
        while self.traps:
            self.nested(self.traps.pop(), end)
        self.traps, self.exits = outer

    # ── Control flow. Each returns the state if it succeeds and the state if it fails. ──

    def script(self, script, state):
        good, bad = state, None
        for place, (how, node, background) in enumerate(script.items):
            if how == "&&":
                before = good
            elif how == "||":
                before = bad
            else:
                before = good if place == 0 else join(good, bad)
            if before is None:
                after = (None, None)
            elif background:
                self.apart(lambda: self.node(node, before), before)
                after = (before, None)
            else:
                after = self.node(node, before)
            if how == "&&":
                good, bad = after[0], join(bad, after[1])
            elif how == "||":
                good, bad = join(good, after[0]), after[1]
            else:
                good, bad = after
        return good, bad

    def node(self, node, state):
        if isinstance(node, Simple):
            return self.simple(node, state)
        if isinstance(node, Pipe):
            before = None
            for stage in node.stages:
                if isinstance(stage, Simple):
                    self.apart(lambda: self.simple(stage, state, before), state)
                else:
                    self.apart(lambda: self.node(stage, state), state)
                before = stage
            return state, state
        for redirect in node.redirects:
            self.redirect(redirect, state)
        for word in node.words or []:
            self.substitutions(word, state)
        return getattr(self, "do_" + node.kind)(node, state)

    def do_group(self, node, state):
        if not node.scripts:
            return state, state
        return self.script(node.scripts[0], state)

    def do_not(self, node, state):
        good, bad = self.script(node.scripts[0], state)
        return bad, good

    def do_subshell(self, node, state):
        self.apart(lambda: self.script(node.scripts[0], state), state)
        return state, state

    def do_function(self, node, state):
        new = state.copy()
        new.functions[node.name] = node.scripts[0]
        return new, None

    def do_if(self, node, state):
        ends, waiting, scripts = [], state, list(node.scripts)
        while len(scripts) > 1:
            test, body = scripts.pop(0), scripts.pop(0)
            if waiting is None:
                break
            good, waiting = self.script(test, waiting)
            if good is not None:
                ends += self.script(body, good)
        if scripts and waiting is not None:
            ends += self.script(scripts[0], waiting)
            waiting = None
        end = join(waiting, *ends)
        return end, end

    def do_case(self, node, state):
        ends = [state]
        for script in node.scripts:
            # A branch may fall through to the next, so each one starts from all that came before.
            ends += self.script(script, join(*ends) or state)
        end = join(*ends)
        return end, end

    def loop(self, state, once):
        """Runs `once` until nothing new is learned, since a later round may start where an earlier one ended."""
        for _ in range(6):
            before = len(self.made), len(self.removed)
            new = join(state, *once(state))
            if new.key() == state.key() and before == (len(self.made), len(self.removed)):
                return state, state
            state = new
        state = state.copy(folders=None, values={name: None for name in state.values})
        once(state)
        return state, state

    def do_while(self, node, state):
        def once(state):
            good, bad = self.script(node.scripts[0], state)
            return (bad,) + (self.script(node.scripts[1], good) if good is not None else (None, None))

        return self.loop(state, once)

    def do_for(self, node, state):
        values = None
        if node.name and node.words is not None:
            values = set()
            for word in node.words:
                for fields in self.expand(word, state):
                    values = None if values is None or any(isinstance(f, Mystery) for f in fields) else (
                        values | set(fields))
            if values is not None and len(values) > MOST:
                values = None
        if values is not None and not values:
            return state, state

        def once(state):
            new = state.copy()
            if node.name:
                new.values[node.name] = values if values is None else frozenset(values)
            return self.script(node.scripts[0], new)

        return self.loop(state, once)

    # ── Words ──

    def substitutions(self, word, state):
        """Follows the commands inside $(...), and looks at what else a word may hide."""
        for part in word.parts if word else ():
            if isinstance(part, Sub):
                self.apart(lambda: self.script(part.script, state), state)
            elif isinstance(part, Unknown) and ("$(" in part.source or "`" in part.source):
                self.hidden(part.source)

    def value(self, name, state):
        if name in state.values:
            return state.values[name]
        if name == "PWD":
            return None if state.folders is None else frozenset(map(Field, state.folders))
        known = self.policy.environment.get(name)
        return frozenset([Field(known)]) if known else None

    def output(self, part, state):
        """What $(...) prints, for the few commands where that is plain to see."""
        items = part.script.items
        if len(items) != 1 or not isinstance(items[0][1], Simple):
            return None
        node = items[0][1]
        words = [word.bare() for word in node.words]
        if node.sets or node.redirects or None in words or not words:
            return None
        if words == ["pwd"]:
            return self.value("PWD", state)
        if words[0] == "mktemp" and all(word in ("-d", "-q") for word in words[1:]):
            return frozenset([Field(self.policy.temporary + "/tmp.homebound")])
        if words == ["git", "rev-parse", "--show-toplevel"] and state.folders and len(state.folders) == 1:
            folder = next(iter(state.folders))
            while folder != "/":
                if os.path.lexists(folder + "/.git"):
                    return frozenset([Field(os.path.realpath(folder))])
                folder = os.path.dirname(folder)
        return None

    def expand(self, word, state):
        """The ways a word can turn out, each a list of fields."""
        whole = word.parts[0] if len(word.parts) == 1 else None
        if isinstance(whole, Var) and not whole.quoted and "IFS" not in state.values:
            found = self.value(whole.name, state)
            if found and any(re.search(r"\s", f.text) for f in found) and not any(set("*?[{") & set(f.text) for f in found):
                return [[Field(text) for text in field.text.split()] for field in found]
        ways = [("", (), False)]  # the text, its active positions, whether anything was quoted
        for part in word.parts:
            if isinstance(part, Text):
                pieces = [(part.text, () if part.quoted else range(len(part.text)), part.quoted)]
            else:
                found = None
                if isinstance(part, Var):
                    found = self.value(part.name, state)
                elif isinstance(part, Sub):
                    found = self.output(part, state)
                if found is None:
                    return [[Mystery(word.source)]]
                quoted = part.quoted
                if not quoted and ("IFS" in state.values or any(
                        re.search(r"\s", f.text) or any(c in "*?[" for i, c in enumerate(f.text) if i not in f.active)
                        for f in found)):
                    return [[Mystery(word.source)]]  # the shell would split it, or read it as a glob
                pieces = [(f.text, f.active, quoted) for f in found]
            ways = [(text + more, tuple(active) + tuple(len(text) + i for i in new), any_quoted or quoted)
                    for text, active, any_quoted in ways for more, new, quoted in pieces]
            if len(ways) > MOST:
                return [[Mystery(word.source)]]
        done = []
        for text, active, quoted in ways:
            if not text and not quoted:
                done.append([])
                continue
            try:
                fields = braces(Field(text, active))
            except CannotRead:
                return [[Mystery(word.source)]]
            for n, field in enumerate(fields):
                at = re.match(r"(?:\w+=)?(?=~)", field.text)  # bash also expands `of=~/x`
                if at and at.end() in field.active:
                    at = at.end()
                    home = self.value("HOME", state)
                    if field.text[at + 1 : at + 2] not in ("", "/") or not home or len(home) != 1:
                        return [[Mystery(word.source)]]
                    home = next(iter(home)).text
                    fields[n] = Field(field.text[:at] + home + field.text[at + 1 :],
                                      (i if i < at else i + len(home) - 1 for i in field.active if i != at))
            done.append(fields)
        return done

    # ── One command ──

    def simple(self, node, state, before=None):
        for _, word in node.sets:
            self.substitutions(word, state)
        for word in node.words:
            self.substitutions(word, state)
        for redirect in node.redirects:
            self.redirect(redirect, state)
        if not node.words:
            new = state.copy()
            for name, word in node.sets:
                self.assign(new, name, word)
            return new, new
        ways = [self.expand(word, state) for word in node.words]
        count = 1
        for way in ways:
            count *= len(way)
        if count > MOST:
            ways = [way if len(way) == 1 else [[Mystery(word.source)]] for way, word in zip(ways, node.words)]
        good, bad = [], []
        self.fed = self.input(node, state, before)
        for way in itertools.product(*ways):
            args = [field for fields in way for field in fields]
            after = self.launch(args, state, before) if args else (state, state)
            good.append(after[0])
            bad.append(after[1])
        return join(*good), join(*bad)

    def input(self, node, state, before):
        """What the command reads, if a heredoc, a here-string or an `echo` before the pipe shows it."""
        for redirect in reversed(node.redirects):
            if redirect.op in ("<<", "<<-") and redirect.plain is not None:
                return Field(redirect.plain)
            if redirect.op in ("<<", "<<-", "<<<"):
                ways = self.expand(redirect.target, state)
                return ways[0][0] if len(ways) == 1 and len(ways[0]) == 1 else Mystery(redirect.target.source)
        if isinstance(before, Simple) and before.words and before.words[0].bare() in ("echo", "printf"):
            ways = [self.expand(word, state) for word in before.words[1:]]
            fields = [field for way in ways for field in way[0]]
            if any(len(way) > 1 for way in ways) or any(isinstance(field, Mystery) for field in fields):
                return Mystery(" ".join(word.source for word in before.words[1:]))
            return Field(" ".join(f.text for f in fields if f.text not in ("-n", "-e")).replace("\\n", "\n"))
        return None

    def assign(self, state, name, word):
        found = None
        if word is not None:
            if DELETES.search(word.source + " "):
                self.risky.add(name)
            ways = self.expand(word, state)
            if all(len(way) <= 1 and not any(isinstance(f, Mystery) for f in way) for way in ways):
                # A glob is not expanded in an assignment, so what it holds is no pattern yet.
                fields = [way[0] if way else Field("") for way in ways]
                found = None if any(f.has_glob() for f in fields) else frozenset(Field(f.text) for f in fields)
        state.values[name] = found

    def redirect(self, redirect, state):
        self.substitutions(redirect.target, state)
        if redirect.op not in (">", ">>", ">|", "&>", "&>>", "<>", ">&"):
            return
        for way in self.expand(redirect.target, state):
            for field in way:
                if redirect.op == ">&" and isinstance(field, Field) and re.fullmatch(r"\d*-?", field.text):
                    continue
                self.change(field, state, core.FOLLOW, "write to")

    def launch(self, args, state, before=None):
        """Follows one command, given as fields."""
        self.calls += 1
        if self.calls > 20000:
            raise Refuse("This command can go too many ways for homebound to check. Split it up.")
        args = unwrap(args)
        if not args:
            return state, state
        if isinstance(args[0], Mystery):
            if self.risky & set(re.findall(r"\w+", args[0].source)):
                raise unknown_target(args[0], "do")
            return self.launch(args[1:], state, before) if len(args) > 1 else (state, state)  # `$SUDO rm x`
        name, args = args[0].text, args[1:]
        if name in state.functions:
            body = state.functions[name]
            inner = state.copy()
            del inner.functions[name]  # a function that calls itself is followed once
            good, bad = self.script(body, inner)
            for end in (good, bad):
                if end is not None:
                    end.functions[name] = body
            return join(good, bad, state), join(good, bad, state)
        name = name.rsplit("/", 1)[-1]
        action = getattr(self, "run_" + name.replace("-", "_"), None)
        if action is None:
            return state, state
        return action(args, state, before) or (state, state)

    # ── Commands that change what is known ──

    def run_cd(self, args, state, before):
        args = [a for a in args if isinstance(a, Mystery) or a.text not in ("-L", "--", "-q")]
        unknown = state.copy(folders=None)
        if not args:
            args = [f for f in self.value("HOME", state) or [Mystery("$HOME")]]
        if len(args) != 1 or isinstance(args[0], Mystery) or args[0].text.startswith("-") or args[0].has_glob():
            return unknown, state
        text = args[0].text
        if not text.startswith("/") and (state.folders is None or (
                not text.startswith(".") and (self.policy.environment.get("CDPATH") or "CDPATH" in state.values))):
            return unknown, state
        found = set()
        for folder in ["/"] if text.startswith("/") else state.folders:
            found.add(os.path.normpath(os.path.join(folder, text)))  # as the shell reads it
            try:
                found.add(show(self.place(text, folder, state, core.FOLLOW)))  # as the disk has it
            except core.Unclear:
                return unknown, state
        return state.copy(folders=frozenset(found)), state

    def run_pushd(self, args, state, before):
        return self.run_cd(args, state, before) if args else (state.copy(folders=None), state)

    def run_popd(self, args, state, before):
        return state.copy(folders=None), state

    def run_exit(self, args, state, before):
        self.exits.append(state)
        return None, None

    run_return = run_exit

    def run_false(self, args, state, before):
        return None, state

    def run_true(self, args, state, before):
        return state, None

    def run_export(self, args, state, before):
        new = state.copy()
        for arg in args:
            if isinstance(arg, Mystery):
                name, value = arg.source.split("=", 1)[0], None
            elif "=" in arg.text:
                name, text = arg.text.split("=", 1)
                value = None if arg.has_glob() else frozenset([Field(text)])
            else:
                continue
            new.values[name.rstrip("+")] = None if name.endswith("+") else value
        return new, state

    run_local = run_declare = run_typeset = run_readonly = run_export

    def run_read(self, args, state, before):
        new = state.copy()
        for arg in args:
            if isinstance(arg, Field):
                new.values[arg.text] = None
        new.values["REPLY"] = None
        return new, new

    run_unset = run_mapfile = run_readarray = run_getopts = run_read

    def run_eval(self, args, state, before):
        text = " ".join(a.source if isinstance(a, Mystery) else a.text for a in args)
        if any(isinstance(a, Mystery) for a in args):
            self.hidden(text)
            return state.copy(folders=None), state
        return self.nested(text, state)

    def run_trap(self, args, state, before):
        if args and isinstance(args[0], Field) and args[0].text not in ("-", "", "-l", "-p"):
            self.traps.append(args[0].text)
        elif args and isinstance(args[0], Mystery):
            self.hidden(args[0].source)

    def run_bash(self, args, state, before):
        fed = self.fed
        for place, arg in enumerate(args):
            if isinstance(arg, Mystery) or not arg.text.startswith("-"):
                return  # a script file: homebound does not read those
            if re.fullmatch(r"-[a-z]*c[a-z]*", arg.text) and place + 1 < len(args):
                self.command_text(args[place + 1], state)
                return
            if arg.text in ("-", "-s"):
                break
        if fed is not None:
            self.command_text(fed, state)

    run_sh = run_zsh = run_dash = run_ksh = run_bash

    def nested(self, text, state):
        try:
            script = read(text)
        except CannotRead:
            self.hidden(text)
            return state.copy(folders=None), state
        return self.script(script, state)

    # ── Commands that change files ──

    def run_rm(self, args, state, before):
        for target in options(args)[1]:
            self.change(target, state, core.STAY, "delete")

    run_unlink = run_trash = run_trash_put = run_rm

    def run_rmdir(self, args, state, before):
        found, targets = options(args)
        for target in targets:
            self.change(target, state, core.STAY, "delete")
            if ("-p", None) in found or ("--parents", None) in found:
                text = target.text.strip("/") if isinstance(target, Field) else ""
                while "/" in text:
                    text = text.rsplit("/", 1)[0]
                    lead = "/" if target.text.startswith("/") else ""
                    self.change(Field(lead + text), state, core.STAY, "delete")

    def run_shred(self, args, state, before):
        for target in options(args, "-n", "-s", "--iterations", "--size", "--random-source")[1]:
            self.change(target, state, core.FOLLOW, "destroy")

    def run_truncate(self, args, state, before):
        for target in options(args, "-s", "-r", "--size", "--reference")[1]:
            self.change(target, state, core.FOLLOW, "empty")

    def run_touch(self, args, state, before):
        for target in options(args, "-d", "-t", "-r", "--date", "--reference")[1]:
            self.change(target, state, core.FOLLOW, "change")

    def run_tee(self, args, state, before):
        for target in options(args)[1]:
            self.change(target, state, core.FOLLOW, "write to")

    def run_mkdir(self, args, state, before):
        for target in options(args, "-m", "--mode")[1]:
            self.known(target, "make")
            # `mkdir -p a/b/..` makes a, then a/b. What is there already is left as it is.
            ends = [i for i, c in enumerate(target.text) if c == "/" and i] + [len(target.text)]
            for end in ends:
                part = Field(target.text[:end], (i for i in target.active if i < end))
                if not self.exists(part, state):
                    self.change(part, state, core.FOLLOW, "make")

    def run_dd(self, args, state, before):
        for arg in args:
            if isinstance(arg, Mystery) and "of=" in arg.source:
                self.change(arg, state, core.FOLLOW, "write to")
            elif isinstance(arg, Field) and arg.text.startswith("of="):
                self.change(Field(arg.text[3:]), state, core.FOLLOW, "write to")

    def run_chmod(self, args, state, before):
        found, targets = options(args, "--reference", "--from")
        # A mode such as -x or -rwx looks like an option.
        mode = any(re.fullmatch(r"-[rwxXstugo]+", name) for name, _ in found) or any(
            name in ("--reference",) for name, _ in found)
        for target in targets if mode else targets[1:]:
            self.change(target, state, core.FOLLOW, "change")

    run_chown = run_chgrp = run_chmod

    def run_sed(self, args, state, before):
        found, rest = options(args, "-e", "-f", "-l", "--expression", "--file", "--line-length")
        if not any(name.startswith("-i") or name == "--in-place" for name, _ in found):
            return
        rest = [arg for arg in rest if isinstance(arg, Mystery) or arg.text]  # `sed -i ''` on a Mac
        if not any(name in ("-e", "-f", "--expression", "--file") for name, _ in found):
            rest = rest[1:]
        for target in rest:
            self.change(target, state, core.STAY, "edit")

    def run_mv(self, args, state, before):
        return self.copy(args, state, moves=True)

    def run_cp(self, args, state, before):
        return self.copy(args, state)

    def run_ln(self, args, state, before):
        found, rest = options(args, "-t", "-S", "--target-directory", "--suffix")
        if len(rest) == 1 and isinstance(rest[0], Field) and rest[0].has_glob():
            raise unknown_target(rest[0], "link")
        if len(rest) == 1 and not any(name in ("-t", "--target-directory") for name, _ in found):
            args = args + [Field(".")]  # `ln -s ../x` makes ./x
        return self.copy(args, state, links=True)

    def run_install(self, args, state, before):
        found, rest = options(args, "-m", "-o", "-g", "-t", "-S", "--mode", "--owner", "--group", "--target-directory")
        if any(name in ("-d", "--directory") for name, _ in found):
            return self.run_mkdir(rest, state, before)
        return self.copy(args, state, values=("-m", "-o", "-g", "--mode", "--owner", "--group"))

    def copy(self, args, state, moves=False, links=False, values=()):
        """mv, cp, ln and install: a list of sources, then where they go."""
        last = core.STAY if moves or links else core.FOLLOW
        found, rest = options(args, "-t", "-S", "--target-directory", "--suffix", *values)
        into = [value for name, value in found if name in ("-t", "--target-directory")]
        if into and into[-1] is not None:
            to, sources, folder = into[-1], rest, True
        elif rest and isinstance(rest[-1], Field) and rest[-1].has_glob():
            raise unknown_target(rest[-1], "write to")  # the last match is where the others go
        elif len(rest) < 2:
            if any(isinstance(arg, Mystery) for arg in rest):
                raise unknown_target(rest[0], "change")
            return None
        else:
            to, sources = rest[-1], rest[:-1]
            whole = any(name in ("-T", "--no-target-directory") for name, _ in found)
            folder = len(sources) > 1 or (not whole and self.is_folder(to, state))
            if links and any(name in ("-n", "-h", "--no-dereference") for name, _ in found):
                # `ln -sfn` replaces a link, where plain `ln -s` would put the new one into the folder behind it.
                self.known(to, "write to")
                self.change(Field(to.text.rstrip("/"), to.active), state, core.STAY, "write to")
        if moves:
            for source in sources:
                self.change(source, state, core.STAY, "move")
        places = []
        if not folder:
            places += self.change(to, state, last, "write to")
            if last == core.FOLLOW:
                self.through_links(sources[0], to, state)
        else:
            self.known(to, "write to")
            if to.has_glob():
                raise unknown_target(to, "write to")
            for source in self.named(sources, to, state):
                self.known(source, "copy")
                plain = source.text.rstrip("/")
                name = plain.rsplit("/", 1)[-1]
                if name in ("", ".", ".."):
                    # The contents of a folder, or a name that depends on the disk.
                    self.change_some(to, "*", state, "write to", whole=False)
                    if last == core.FOLLOW:
                        self.through_links(source, to, state)
                    continue
                front = to.text.rstrip("/") + "/"
                shift = len(front) - (len(plain) - len(name))
                child = Field(front + name, (i + shift for i in source.active if len(front) <= i + shift
                                             < len(front) + len(name)))
                places += self.change(child, state, last, "write to")
                if last == core.FOLLOW:
                    self.through_links(source, child, state)
        if links or any(self.may_be_link(source, state) for source in sources):
            self.made.update(places)
        return None

    def named(self, sources, to, state):
        """`cp a/* b` as `cp a/x a/y b`. The pattern is checked too, for files that are not there yet."""
        found = []
        for source in sources:
            if isinstance(source, Field) and source.has_glob():
                lead, _, name = source.text.rpartition("/")
                lead = lead or ("/" if source.text.startswith("/") else ".")
                if name and not any(source.text[i] in "*?[" and i < len(source.text) - len(name) for i in source.active):
                    self.change_some(to, name, state, "write to", whole=False)
                    found += self.children(Field(lead), name, state)
                    continue
            found.append(source)
        return found

    def through_links(self, source, to, state):
        """`cp -r a b` writes through links that stand in b already, where a has a file of the same name."""
        self.known(source, "copy")
        if source.has_glob() or to.has_glob():
            raise unknown_target(source, "copy")
        count = 0
        for folder in self.folders(source.text, state):
            try:
                top = show(self.place(source.text, folder, state, core.FOLLOW))
            except core.Unclear:
                raise unknown_target(source, "copy")
            for at, folders, files in os.walk(top):
                for name in folders + files:
                    count += 1
                    if count > 200000:
                        raise Refuse("%s is too large to look through. Copy a smaller part." % top)
                    for base in self.folders(to.text, state):
                        spot = Field(os.path.join(to.text, os.path.relpath(os.path.join(at, name), top)))
                        try:
                            link = os.path.islink(show(self.place(spot.text, base, state, core.STAY)))
                        except core.Unclear:
                            link = True
                        if link:
                            self.change(spot, state, core.FOLLOW, "write to")

    def run_rsync(self, args, state, before):
        found, rest = options(args, "-e", "--rsh", "--exclude", "--include", "--filter", "-f", "--exclude-from",
                              "--include-from", "--files-from", "--backup-dir", "--chmod", "--link-dest", "-T")
        if len(rest) < 2 or any(name in ("-n", "--dry-run") for name, _ in found):
            return
        to = rest[-1]
        if any(name == "--remove-source-files" for name, _ in found):
            for source in rest[:-1]:
                if isinstance(source, Mystery) or ":" not in source.text.split("/")[0]:
                    self.change(source, state, core.STAY, "move files out of")
        self.known(to, "write to")
        if ":" in to.text.split("/")[0]:
            return  # another computer
        if any(name.startswith("--del") for name, _ in found):
            self.change(to, state, core.FOLLOW, "replace")
        else:
            self.change_some(to, "*", state, "write to", whole=False)

    def run_find(self, args, state, before):
        starts, rest = [], list(args)
        while rest and isinstance(rest[0], Field) and rest[0].text in ("-H", "-L", "-P"):
            starts.append(rest.pop(0).text)
        follows = "-L" in starts or "-H" in starts
        starts = []
        while rest and (isinstance(rest[0], Mystery) or not rest[0].text.startswith(("-", "(", "!"))):
            starts.append(rest.pop(0))
        starts = starts or [Field(".")]
        names = [arg.text if isinstance(arg, Field) else arg.source for arg in rest]
        patterns = [names[i + 1] for i, name in enumerate(names[:-1]) if name in ("-name", "-iname")]
        without = [names[i + 2] for i, name in enumerate(names[:-2])
                   if name in ("!", "-not") and names[i + 1] in ("-path", "-wholename")]
        negated = sum(name in ("!", "-not") for name in names) > len(without)
        either = bool({"-o", "-or", ","} & set(names))
        # With `-o` or `!` a name test does not hold for every match.
        pattern = patterns[0] if patterns and not negated and not either else None
        narrowed = any(name in ("-name", "-iname", "-path", "-ipath", "-regex", "-iregex") for name in names)

        def every_match(verb):
            for start in starts:
                self.known(start, verb)
                if follows or start.has_glob():
                    raise Refuse("homebound cannot tell which files this `find` would %s. Start it from a plain "
                                 "folder, without -L." % verb)
                self.change_some(start, pattern, state, verb, whole=not narrowed, deep=True,
                                 without=[] if either else left_out(start.text, without))

        if "-delete" in names:
            every_match("delete")
        for place, name in enumerate(names):
            if name in ("-fprint", "-fprint0", "-fls", "-fprintf") and place + 1 < len(rest):
                self.change(rest[place + 1], state, core.FOLLOW, "write to")
            if name not in ("-exec", "-execdir", "-ok", "-okdir"):
                continue
            end = next((i for i in range(place + 1, len(names)) if names[i] in (";", "+")), len(names))
            self.on_each(rest[place + 1 : end], state, every_match)

    def on_each(self, args, state, every_match):
        """A command that `find -exec` or `xargs` runs on files. {} stands for them."""
        plain = [a for a in unwrap(args) if isinstance(a, Mystery) or a.text != "{}"]
        if not plain or isinstance(plain[0], Mystery):
            return
        name = plain[0].text.rsplit("/", 1)[-1]
        if name in ("sh", "bash", "zsh", "dash"):
            self.hidden(" ".join(a.source if isinstance(a, Mystery) else a.text for a in plain))
            return
        if name in ("mv", "cp", "ln", "install", "rsync", "dd"):
            raise Refuse("homebound cannot follow `%s` when it is run on a list of files. Name the files, or loop over "
                         "them with `for`." % name)
        verbs = {"rm": "delete", "unlink": "delete", "rmdir": "delete", "shred": "destroy", "truncate": "empty",
                 "touch": "change", "chmod": "change", "chown": "change", "chgrp": "change", "tee": "write to"}
        verbs.update({name: "delete" for name in ("rimraf", "trash", "trash-put", "del-cli")})
        verbs.update({name: "replace" for name in ("gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "zstd")})
        inline = name == "sed" and any(isinstance(a, Field) and a.text.startswith(("-i", "--in-place")) for a in plain)
        inline = inline or name in ("perl", "ruby") and any(
            isinstance(a, Field) and re.match(r"-[0-9acdlnpswtTuUWX]*i", a.text) for a in plain)
        if name in verbs or inline:
            every_match(verbs.get(name, "edit"))
            if name in ("rm", "unlink", "rmdir", "shred", "tee"):
                self.launch(plain, state)  # any files that are named beside {}

    def run_xargs(self, args, state, before):
        rest = list(args)
        valued = ("-n", "-P", "-I", "-L", "-s", "-d", "-a", "-E")
        while rest and isinstance(rest[0], Field) and rest[0].text.startswith("-"):
            option = rest.pop(0).text
            if option in valued and rest:
                value = rest.pop(0)
                if option == "-I" and isinstance(value, Field):
                    rest = [Field("{}") if isinstance(a, Field) and a.text == value.text else a for a in rest]

        def every_match(verb):
            node = before
            if isinstance(node, Simple) and node.words and node.words[0].bare() == "find":
                ways = [self.expand(word, state) for word in node.words[1:]]
                if all(len(way) == 1 for way in ways):
                    found = [field for way in ways for field in way[0] if not (
                        isinstance(field, Field) and field.text in ("-print", "-print0"))]
                    word = {"delete": "rm"}.get(verb, "touch")
                    self.run_find(found + [Field("-exec"), Field(word), Field("{}"), Field(";")], state, None)
                    return
            raise Refuse("`xargs` would %s files that homebound cannot see. Name them, or use `find ... -delete`."
                         % verb)

        self.on_each(rest, state, every_match)

    # ── Targets ──

    def known(self, target, verb):
        if isinstance(target, Mystery):
            raise unknown_target(target, verb)

    def is_folder(self, target, state):
        if isinstance(target, Mystery) or target.has_glob():
            return False
        if target.text.endswith("/") or target.text.rsplit("/", 1)[-1] in (".", ".."):
            return True
        try:
            folders = self.folders(target.text, state)
            if all(self.place(target.text, folder, state, core.STAY) in self.removed for folder in folders):
                return False  # `rm -f x && ln -s y x`
            return any(os.path.isdir(show(self.place(target.text, folder, state, core.FOLLOW))) for folder in folders)
        except core.Unclear as error:
            raise unclear(target.text, error)

    def exists(self, target, state):
        """Is this a folder now, wherever the command may be?"""
        if target.has_glob():
            return False
        try:
            return all(os.path.isdir(show(self.place(target.text, folder, state, core.FOLLOW)))
                       for folder in self.folders(target.text, state))
        except core.Unclear:
            return False

    def may_be_link(self, target, state):
        """Is this a link, or a folder that holds one?"""
        if isinstance(target, Mystery) or target.has_glob():
            return True
        for folder in self.folders(target.text, state):
            try:
                spot = show(self.place(target.text, folder, state, core.STAY))
            except core.Unclear:
                return True
            if os.path.islink(spot):
                return True
            count = 0
            for at, folders, files in os.walk(spot):
                count += len(folders) + len(files)
                if count > 50000 or any(os.path.islink(os.path.join(at, name)) for name in folders + files):
                    return True
        return False

    def folders(self, text, state):
        if text.startswith("/"):
            return ["/"]
        if state.folders is None:
            raise Refuse("homebound cannot tell which folder this command is in when it reaches `%s`. Use a full path, "
                         "or a plain `cd folder && ...`." % shorten(text))
        return sorted(state.folders)

    def place(self, text, folder, state, last):
        def disk(place):
            if any(core.under(made, place) for made in self.made):
                raise core.Unclear("this same command puts a link there first")
            target = core.read_link(place)
            if target is not None and any(core.under(gone, place) for gone in self.removed):
                raise core.Unclear("this same command removes a link there first")
            return target

        start = () if text.startswith("/") else core.resolve(core.MAX_LINKS, disk, core.FOLLOW, (), core.pieces(folder))
        return core.resolve(core.MAX_LINKS, disk, last, start, core.pieces(text))

    def change(self, target, state, last, verb):
        """Asks the rule about one target. Returns the places it stands for."""
        self.known(target, verb)
        if not target.text:
            return []
        if SAFE_DEVICES.match(target.text) and verb == "write to":
            return []
        if target.has_glob():
            return self.change_glob(target, state, last, verb)
        places = []
        for folder in self.folders(target.text, state):
            try:
                place = self.place(target.text, folder, state, last)
            except core.Unclear as error:
                raise unclear(target.text, error)
            self.policy.ask(place, verb)
            places.append(place)
            if verb in ("delete", "move"):
                self.removed.add(place)
            if last == core.STAY and target.text.endswith("/"):
                for link in self.halfway(target.text.rstrip("/"), folder, state):
                    self.policy.ask(link, verb)
        return places

    def halfway(self, text, folder, state):
        """The links that `rm link/` may stop at on a Mac, which follows one link there, where Linux follows all."""
        try:
            return core.links_behind(self.place(text, folder, state, core.STAY))
        except core.Unclear as error:
            raise unclear(text, error)

    def change_glob(self, target, state, last, verb):
        """A glob names children of a folder. Those there now are checked one by one, if it goes deeper."""
        text = target.text
        glob = min(i for i in target.active if text[i] in "*?[")
        begin = text.rfind("/", 0, glob) + 1
        end = text.find("/", glob)
        lead = Field(text[:begin] or ".")
        pattern = text[begin : end if end >= 0 else len(text)]
        if any(i not in target.active and text[i] in "*?[" for i in range(begin, begin + len(pattern))):
            raise unknown_target(target, verb)  # partly quoted
        if "**" in pattern:
            self.change_some(lead, text.rstrip("/").rsplit("/", 1)[-1], state, verb, whole=pattern == text[begin:],
                             deep=True)
            return []
        if end < 0:
            self.change_some(lead, pattern, state, verb, whole=verb in ("delete", "move", "destroy", "empty"))
            if last == core.FOLLOW:
                for one in self.children(lead, pattern, state):
                    self.change(one, state, last, verb)
            return []
        for one in self.children(lead, pattern, state):
            shift = len(one.text) - end
            self.change(Field(one.text + text[end:], (i + shift for i in target.active if i >= end)), state, last, verb)
        return []

    def children(self, lead, pattern, state):
        """What stands in a folder now and matches a pattern, as full paths."""
        found = []
        for folder in self.folders(lead.text, state):
            try:
                place = self.place(lead.text, folder, state, core.FOLLOW)
                names = sorted(os.listdir(show(place)))
            except (core.Unclear, OSError):
                continue  # nothing there, so nothing matches
            found += [Field(show(place + (name,))) for name in names if matches(pattern, name)]
        return found

    def change_some(self, lead, pattern, state, verb, whole, deep=False, without=()):
        """Some of what stands in a folder: children that match a pattern, or if `deep`, anything below it.

        `whole` says that this may be all of it. All of the project is too much, some of it is not.
        """
        for folder in self.folders(lead.text, state):
            try:
                place = self.place(lead.text, folder, state, core.STAY if deep else core.FOLLOW)
            except core.Unclear as error:
                raise unclear(lead.text, error)
            everything = whole and (pattern is None or not pattern.strip("*"))
            if deep and pattern is not None and matches("_" + pattern, "_" + lead.text.rstrip("/").rsplit("/", 1)[-1]):
                everything = True  # `find a -name a` finds a itself
            self.policy.ask_some(place, pattern, verb, everything, deep, without)
            if verb in ("delete", "move"):
                self.removed.add(place)


def left_out(start, paths):
    """The folders that `find START -not -path PATH` leaves out: (name, whether it must stand right in START)."""
    found = []
    for path in paths:
        name = path[:-2].rsplit("/", 1)[-1]
        if path == "*/%s/*" % name:
            found.append((name, False))
        elif path == "%s/%s/*" % (start, name):
            found.append((name, True))
    return [(name, direct) for name, direct in found if not set("*?[\\") & set(name)]


def matches(pattern, name):
    if name.startswith(".") and not pattern.startswith("."):
        return False
    return fnmatch.fnmatchcase(core.fold(name), core.fold(pattern).replace("[^", "[!"))


def shorten(text):
    text = " ".join(text.split())
    return text if len(text) <= 80 else text[:77] + "..."


def unclear(text, error):
    return Refuse("homebound cannot tell where `%s` leads: %s." % (shorten(text), error))


def unknown_target(target, verb):
    text = target.source if isinstance(target, Mystery) else target.text
    return Refuse("homebound cannot tell what `%s` stands for, so it cannot tell what this command would %s. "
                  "Write the path out." % (shorten(text), verb))


WRAPPERS = {  # commands that run another command, with their options that take a value
    "sudo": ("-u", "-g", "-h", "-p", "-C", "-T", "-U", "-D", "-R", "--user", "--group"), "doas": ("-u", "-C"),
    "command": (), "builtin": (), "exec": ("-a",), "nohup": (), "setsid": (), "caffeinate": ("-t", "-w"),
    "nice": ("-n",), "ionice": ("-c", "-n", "-p"), "stdbuf": ("-i", "-o", "-e"), "time": ("-f", "-o"),
    "busybox": (), "toybox": (), "chronic": (), "unbuffer": (), "arch": (), "fakeroot": ("-l", "-s", "-i", "-b"),
    "strace": ("-o", "-e", "-p", "-s", "-a", "-u", "-E", "-P", "-I", "-O", "-S"), "ltrace": ("-o", "-e", "-p", "-s", "-a", "-u"),
    "taskset": ("-c", "--cpu-list"), "xvfb-run": ("-e", "-f", "-n", "-p", "-s"),
    "systemd-run": ("-p", "-u", "-E", "-H", "-M", "--unit", "--property", "--setenv", "--description", "--slice"),
    "npx": ("-p", "--package"), "bunx": (), "pnpx": (),
    "timeout": ("-s", "-k", "--signal", "--kill-after"), "gtimeout": ("-s", "-k"), "env": ("-u", "--unset"),
}
RUNS = {("npm", "exec"), ("npm", "x"), ("pnpm", "exec"), ("pnpm", "dlx"), ("yarn", "exec"), ("yarn", "dlx"), ("bun", "x")}


def unwrap(args):
    """`sudo -u ann env A=1 rm x` is `rm x`."""
    args = list(args)
    while args and isinstance(args[0], Field):
        name = args[0].text.rsplit("/", 1)[-1]
        if len(args) > 1 and isinstance(args[1], Field) and (name, args[1].text) in RUNS:
            args, name = args[1:], "npx"
        if name not in WRAPPERS:
            break
        rest, valued = args[1:], WRAPPERS[name]
        given = {arg.text for arg in rest if isinstance(arg, Field)}
        while rest and isinstance(rest[0], Field) and rest[0].text.startswith("-"):
            option = rest.pop(0).text
            if option in ("-D", "--chdir", "-C") and name in ("sudo", "env") or option.startswith(
                    ("--chdir=", "-S", "--split-string")) and name == "env":
                raise Refuse("homebound does not follow `%s %s`. Use `cd folder && ...`." % (name, option))
            if option in valued and rest:
                rest.pop(0)
            if option == "--":
                break
        if name == "env":
            while rest and isinstance(rest[0], Field) and re.match(r"\w+=", rest[0].text):
                rest.pop(0)
        if name in ("timeout", "gtimeout") and rest or name == "taskset" and rest and not given & {"-c", "--cpu-list"}:
            rest.pop(0)
        if name in ("npx", "bunx", "pnpx") and rest and isinstance(rest[0], Field):
            rest[0] = Field(re.sub(r"(?<=.)@.*", "", rest[0].text))  # `npx rimraf@5`
        args = rest
    return args
