"""Works out which files a shell command would change, and asks the rule in core.py about each.

It follows `cd`, variables, loops, functions, subshells and globs without running anything. Where a command can
go more than one way (did that `cd` work?), it checks every way. Where a target cannot be known, it refuses
and says what to write instead.
"""

import fnmatch
import itertools
import os
import re
import shlex
import time

from . import core, unsaved
from .find import ACTIONS, File, Tests, file_at, files_below
from .parts import NUMBER, Field, Known, Mystery, Refuse, fill, in_folder, options, pattern, with_arguments
from .programs import Programs, has
from .syntax import Array, CannotRead, Pipe, Simple, Sub, Text, Unknown, Var, Word, read
from .tools import Tools
from .values import Values, numbers
from .wrappers import FOUND, plain_name, unwrap

MOST = 256  # ways a command can go before homebound stops counting
MANY = 4096  # words that braces can stand for, and letters in a path
SPECIAL = re.compile(r"[]*?[{},~]")  # what can be active in a Field
DELETES = re.compile(r"(?:^|[^\w.-])(?:rm|rmdir|unlink|shred|truncate|mv|dd)\s|\s-delete\b")
# The same for all that may change a file. Used for the few commands that homebound cannot read at all.
CHANGES = re.compile(r"(?:^|[^\w.-])(?:%s)\s|>(?!&|\s*/dev/)" % "|".join(
    "cp ln install touch mkdir tee sed chmod chown chgrp rsync scp tar unzip zip gzip gunzip git curl wget patch perl xargs "
    "find sort split npx npm pnpm yarn make docker podman eval sh bash zsh".split()))
DESTROYS = ("delete", "move", "destroy", "empty")  # doing this to all of a folder is too much, even inside the project
# Programs that change no files, unless the shell writes their output to one.
READERS = set("cd pushd popd dirs ls ll dir tree pwd echo printf cat bat head tail less more wc grep egrep fgrep rg ag ack zgrep zcat diff "
              "cmp comm file stat du df which type command whereis whoami id groups uname hostname date cal uptime env printenv set "
              "unset export local declare typeset readonly alias unalias read true false : test [ [[ let shift exit return break "
              "continue wait jobs fg bg sleep seq expr basename dirname realpath readlink jq sort uniq cut tr rev fold column nl od "
              "xxd hexdump strings md5sum sha1sum sha256sum shasum cksum b2sum ps top htop pgrep kill pkill killall lsof netstat ss "
              "ping dig host nslookup ssh man tldr help history trap homebound shellcheck cloc tokei".split())
GIT_READS = set("status log diff show branch remote rev-parse ls-files ls-tree ls-remote blame grep describe shortlog reflog tag "
                "rev-list cat-file for-each-ref merge-base name-rev whatchanged count-objects var version help fetch push".split())
SAFE_DEVICES = re.compile(r"/dev/(null|zero|stdout|stderr|tty|fd/\d+)$")


class State:
    """What is known at one point of a command. `folders` is None if the current folder is unknown."""

    def __init__(self, folders, values, functions):
        self.folders = folders  # the folders that may be the current one, as the shell would write them
        self.values = Known(values)
        self.functions = functions
        self.back = None  # the folders that `cd -` may go to
        self.stack = ()  # the folders that `popd` goes back to, or None if unknown
        self.slips = {}  # folder -> the `cd` that has to fail for a command to run there

    def copy(self, **changes):
        new = State(self.folders, dict(self.values), dict(self.functions))
        new.back, new.stack, new.slips = self.back, self.stack, self.slips
        for name, value in changes.items():
            setattr(new, name, value)
        new.values = Known(new.values)
        return new

    def key(self):
        return (self.folders, self.back, self.stack, tuple(sorted(self.values.items(), key=lambda item: item[0])),
                tuple(sorted(self.functions)))


HOPEFUL = [False]  # set while a script on the disk is read: then what a variable may hold counts, though it may hold more


def join(*states):
    """What is known if any of these may be the case. None stands for a point that is never reached."""
    states = [state for state in states if state is not None]
    if not states:
        return None
    first = states[0].copy()
    for other in states[1:]:
        # A folder that is also reached without a slip is no slip.
        first.slips = {folder: how for folder, how in {**first.slips, **other.slips}.items()
                       if (folder in first.slips or folder not in (first.folders or ()))
                       and (folder in other.slips or folder not in (other.folders or ()))}
        first.folders = None if None in (first.folders, other.folders) else first.folders | other.folders
        first.back = None if None in (first.back, other.back) else first.back | other.back
        first.stack = first.stack if first.stack == other.stack else None
        values = {}
        for name in set(first.values) | set(other.values):
            mine, theirs = first.values.get(name), other.values.get(name)
            both = (mine or theirs if HOPEFUL[0] else None) if None in (mine, theirs) else mine | theirs
            values[name] = both if both is None or len(both) <= MOST else None
        first.values = Known(values)
        first.functions.update(other.functions)
    if first.folders is not None and len(first.folders) > MOST:
        first.folders = None
    return first


def show(place):
    return "/" + "/".join(place)


# ── Expansion ──


def braces(field):
    """{a,b} becomes two fields, and so do {1..2} and {a,{b,c}d}."""
    found, todo = [], [field]
    while todo:
        if len(found) + len(todo) > MANY:
            raise CannotRead("its braces stand for too many words")
        field = todo.pop()
        text, marks = field.text, sorted(i for i in field.active if field.text[i] in "{,}")
        opening = next((i for i in marks if text[i] == "{"), None)
        if opening is None:
            found.append(field)
            continue
        level, commas, closing = 0, [], None
        for i in marks:
            if i >= opening:
                level += {"{": 1, "}": -1, ",": 0}[text[i]]
                if level == 0:
                    closing = i
                    break
                if text[i] == "," and level == 1:
                    commas.append(i)
        if closing is None:
            raise CannotRead("a brace is not closed")
        steps = None if commas else brace_range(text[opening + 1 : closing])
        if commas:
            edges = [opening] + commas + [closing]
            made = [field.part(0, opening) + field.part(start + 1, end) + field.part(closing + 1)
                    for start, end in zip(edges, edges[1:])]
        elif steps:
            made = [field.part(0, opening) + step + field.part(closing + 1) for step in steps]
        else:
            after = "".join(text[i] for i in marks if i > closing)
            if after.count("}") > after.count("{"):  # bash takes `{a},b}` for a} and b
                raise CannotRead("a brace is closed twice")
            made = [Field(text, field.active - {opening, closing}, field.without)]
        todo += reversed(made)
    return found


def brace_range(inside):
    """What {1..5}, {01..10}, {a..e} or {0..10..2} gives, or None if this is none of these."""
    found = re.fullmatch(r"(-?\d+)\.\.(-?\d+)(?:\.\.(-?\d+))?", inside)
    if found:
        steps = numbers(int(found[1]), int(found[2]), int(found[3] or 1))
        wide = max(map(len, found.group(1, 2))) if re.search(r"(^|\.\.)-?0\d", inside) else 0
        return [NUMBER] if steps is None else [str(step).zfill(wide) for step in steps]
    if re.fullmatch(r"[a-z]\.\.[a-z]|[A-Z]\.\.[A-Z]", inside):
        return [chr(step) for step in numbers(ord(inside[0]), ord(inside[3]))]
    if ".." in inside:
        raise CannotRead("it uses a brace range")
    return None


class Enough(Exception):
    """A script on the disk is too long to be read to its end."""


class Shell(Programs, Tools, Values):
    def __init__(self, policy, folder):
        self.policy, self.calls = policy, 0
        self.acts = False  # may this change any file?
        self.until = None  # when to stop reading a script
        # The disk is read before the command runs, so what the command does to links itself is kept here.
        self.made = set()  # places where it puts a link, or a folder that may hold one
        self.removed = set()  # places that it deletes or moves away: a link in there may be gone
        self.gits = set()  # places where it makes a .git, as `git clone` does
        self.source = None  # where the command reads its standard input from, as values.feed gives it
        self.around = None  # the same for the brackets or the loop that it stands in
        self.scripts = {}  # place -> the text that it writes to a file there, to be followed if it runs that file
        self.unstashed = False  # it brings back a stash, which is then saved nowhere
        self.git_aliases = {}  # git's own names for commands, set with `git config` or `git -c`
        self.aliases = {}  # what `alias` sets, since some shells use it at once
        self.risky = set()  # variables that were given a deleting command at some point
        self.traps, self.exits = [], []  # what `trap` holds, and what was known where this shell may exit
        self.start = State(frozenset([folder]), {}, {})

    # ── Entry ──

    def check(self, command):
        """Raises Refuse if the command would change something it should not."""
        try:
            script = read(command)
        except (CannotRead, RecursionError) as error:
            self.acts = True
            if DELETES.search(command) or CHANGES.search(command):
                raise Refuse("homebound cannot read this command (%s), and it seems to change files. Split it into "
                             "simpler commands." % error)
            return
        self.apart(lambda: self.script(script, self.start), self.start)

    def check_path(self, text, verb):
        """Raises Refuse if a file at this path may not be changed."""
        self.change(Field(text), self.start, core.FOLLOW, verb)

    def hidden(self, source, signs=DELETES):
        """Looks at shell text that is not followed any further."""
        if DELETES.search(source) or signs.search(source) or self.risky & set(re.findall(r"\w+", source)):
            raise Refuse("`%s` seems to change files in a way homebound cannot follow. Run that part as a plain command."
                         % shorten(source))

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

    def node(self, node, state, before=None):
        if isinstance(node, Simple):
            return self.simple(node, state, before)
        if isinstance(node, Pipe):
            before = None
            for stage in node.stages:
                self.apart(lambda: self.node(stage, state, before), state)
                if before is None or not self.is_filter(stage):
                    before = stage
            return state, state
        for redirect in node.redirects:
            self.redirect(redirect, state)
        for word in node.words or []:
            self.substitutions(word, state)
        outer, self.around = self.around, self.feed(node, before)
        try:
            return getattr(self, "do_" + node.kind)(node, state)
        finally:
            self.around = outer

    def do_group(self, node, state):
        if not node.scripts:
            return state, state
        return self.script(node.scripts[0], state)

    def do_sum(self, node, state):
        self.within_sum(node.name)
        new = self.summed(node.name, state)
        return new, new

    def within_sum(self, text):
        if "$(" in text or "`" in text:
            self.hidden(text)

    @staticmethod
    def summed(text, state):
        """After `((i++))` or `((n = 2))`, i and n hold numbers."""
        new = state.copy()
        for name in re.findall(r"([A-Za-z_]\w*)\s*(?:\+\+|--|(?:[-+*/%&|^]|<<|>>)?=(?!=))", text) + re.findall(
                r"(?:\+\+|--)\s*([A-Za-z_]\w*)", text):
            new.values[name] = frozenset([NUMBER])
        return new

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
        end = join(*ends[node.name == "every" :])  # with a branch for all else, one of them is taken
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
        values, words = None, node.words
        if words is None and node.name.isidentifier():  # `for x; do` goes through what "$@" holds
            words = [Word([Var("@[@]", True)], '"$@"')]
        if words is not None:
            values = set()
            for word in words:
                for fields in self.expand(word, state):
                    values = None if values is None or any(isinstance(f, Mystery) for f in fields) else (
                        values | {field.one_at_a_time() for field in fields})
            if values is not None and len(values) > MOST:
                values = None
        if values is not None and not values:
            return state, state

        if not node.name.isidentifier():
            self.within_sum(node.name)

        def once(state):
            if not node.name.isidentifier():  # for ((i = 0; i < 9; i++))
                return self.script(node.scripts[0], self.summed(node.name, state))
            new = state.copy()
            new.values[node.name] = values if values is None else frozenset(values)
            return self.script(node.scripts[0], new)

        return self.loop(state, once)

    # ── Words ──

    def substitutions(self, word, state):
        """Follows the commands inside $(...), and looks at what else a word may hide."""
        for part in word.parts if word else ():
            if isinstance(part, Sub):
                self.apart(lambda: self.script(part.script, state), state)
            elif isinstance(part, Var) and isinstance(part.word, Word):
                self.substitutions(part.word, state)
            elif isinstance(part, Array):
                for inner in part.words:
                    self.substitutions(inner, state)
            elif isinstance(part, Unknown) and ("$(" in part.source or "`" in part.source):
                self.hidden(part.source)

    def expand(self, word, state):
        """The ways a word can turn out, each a list of fields."""
        filled = [part for part in word.parts if not isinstance(part, Text) or part.text]
        whole = word.parts[0] if len(word.parts) == 1 else None
        array = filled[0] if len(filled) == 1 and isinstance(filled[0], Var) and filled[0].name.endswith("[@]") else None
        if array and array.op is None:
            found = self.value(array.name, state)
            if found is None or not array.quoted and ("IFS" in state.values or any(
                    re.search(r"[\s*?[]|^$", f.text) for fields in found for f in fields if not f.has_glob())):
                return [[Mystery(word.source)]]
            return [list(fields) for fields in found]
        if isinstance(whole, Var) and whole.op is None and not whole.quoted and "IFS" not in state.values:
            found = self.value(whole.name, state)
            if found and any(re.search(r"\s", f.text) for f in found) and not any(set("*?[{") & set(f.text) for f in found):
                return [[Field(text) for text in field.text.split()] for field in found]
        if isinstance(whole, Sub) and not whole.quoted and not whole.sign and "IFS" not in state.values:
            found = self.output(whole.script, state)
            if found is not None and not any(re.search(r"\s", f.text) for f in found):
                return [found]
        ways = [(Field(""), False)]  # the text so far, and whether anything was quoted
        for part, following in itertools.zip_longest(word.parts, word.parts[1:]):
            if isinstance(part, Text):
                active = () if part.quoted else (found.start() for found in SPECIAL.finditer(part.text))
                pieces, quoted = [Field(part.text, active)], part.quoted
            elif isinstance(part, Var) and isinstance(following, Text) and re.match(r":[ahrtePA](?!\w)", following.text):
                return [[Mystery(word.source)]]  # to zsh, $x:h is the folder of x
            else:
                found = self.part_value(part, state)
                if found is None:
                    return [[Mystery(word.source)]]
                quoted = getattr(part, "quoted", True)
                if not quoted and ("IFS" in state.values or any(
                        re.search(r"\s", f.text) or any(c in "*?[" for i, c in enumerate(f.text) if i not in f.active)
                        for f in found)):
                    return [[Mystery(word.source)]]  # the shell would split it, or read it as a glob
                pieces = found
            ways = [(text + more, any_quoted or quoted) for text, any_quoted in ways for more in pieces]
            if len(ways) > MOST:
                return [[Mystery(word.source)]]
        done = []
        for text, quoted in ways:
            if not text.text and not quoted:
                done.append([])
                continue
            try:
                fields = braces(text)
            except CannotRead:
                return [[Mystery(word.source)]]
            for n, field in enumerate(fields):
                at = re.match(r"(?:\w+=)?(?=~)", field.text)  # bash also expands `of=~/x`
                if at and at.end() in field.active:
                    at = at.end()
                    home = self.value("HOME", state)
                    if field.text[at + 1 : at + 2] not in ("", "/") or not home or len(home) != 1:
                        return [[Mystery(word.source)]]
                    fields[n] = field.part(0, at) + next(iter(home)).text + field.part(at + 1)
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
        self.source = self.feed(node, before)
        if node.words[0].bare() in ("cat", "echo", "printf"):
            for redirect in node.redirects:
                if redirect.op in (">", ">>", ">|"):
                    targets = self.expand(redirect.target, state)
                    self.note_script(targets[0] if len(targets) == 1 else [], self.input(node, state), state)
        # `A=x command` sets A for this command alone.
        before, state = state.values, state.copy() if node.sets else state
        for name, word in node.sets:
            self.assign(state, name, word)
        for way in itertools.product(*ways):
            args = [field for fields in way for field in fields]
            ends = self.launch(args, state) if args else (state, state)
            good.append(ends[0])
            bad.append(ends[1])
        ends = join(*good), join(*bad)
        for end in ends if node.sets else ():
            for name in {name + tail for name, _ in node.sets for tail in ("", "[@]")} if end else ():
                dict.pop(end.values, name, None)
                if name in before:
                    dict.__setitem__(end.values, name, before[name])
        return ends

    def assign(self, state, name, word):
        found, part = None, word.parts[-1] if word is not None and word.parts else None
        if isinstance(part, Array):
            self.assign_array(state, name, word, part)
            return
        if word is not None:
            if DELETES.search(word.source + " "):
                self.risky.add(name)
            ways = self.expand(word, state)
            if all(len(way) <= 1 and not any(isinstance(f, Mystery) for f in way) for way in ways):
                # A glob is not expanded in an assignment, so what it holds is no pattern yet.
                fields = [way[0] if way else Field("") for way in ways]
                if all(f.without is not None or not f.has_glob() for f in fields):
                    found = frozenset(f if f.has_glob() else Field(f.text) for f in fields)
            part = word.parts[0] if len(word.parts) == 1 else None
            if isinstance(part, Sub):  # `files=$(git ls-files '*.py')`, to be used one at a time
                listed = self.output(part.script, state, "text")
                found = frozenset(listed) if listed else None
        state.values[name] = found

    def assign_array(self, state, name, word, array):
        if DELETES.search(word.source + " "):
            self.risky.add(name)
        old, added = self.value(name + "[@]", state) if array.more else frozenset([()]), []
        for one in array.words:
            ways = self.expand(one, state)
            if len(ways) != 1 or any(isinstance(field, Mystery) for field in ways[0]):
                old = None
                break
            added += ways[0]
        state.values[name] = None  # the first of them, or in zsh all
        # What is in it already is not added again, so that a loop comes to an end.
        state.values[name + "[@]"] = old and frozenset(fields + tuple(f for f in added if not array.more or f not in fields)
                                                       for fields in old)

    def redirect(self, redirect, state):
        self.substitutions(redirect.target, state)
        if redirect.op not in (">", ">>", ">|", "&>", "&>>", "<>", ">&"):
            return
        if not SAFE_DEVICES.match(redirect.target.source) and not re.fullmatch(r"\d+|-", redirect.target.source):
            self.acts = True
        for way in self.expand(redirect.target, state):
            for field in way:
                if redirect.op == ">&" and isinstance(field, Field) and re.fullmatch(r"\d*-?", field.text):
                    continue
                self.change(field, state, core.FOLLOW, "write to")

    def note_script(self, targets, text, state):
        """Remembers what a command writes to a file, in case it runs that file later."""
        for target in targets if text is not None and state.folders is not None else ():
            if isinstance(target, Field) and not target.has_glob() and not SAFE_DEVICES.match(target.text):
                for place in self.spots(target, state):
                    self.scripts[place] = text

    def script_in(self, target, state):
        """The text that this command wrote to a file, or None."""
        if not self.scripts or isinstance(target, Mystery) or target.has_glob() or (
                state.folders is None and not target.text.startswith("/")):
            return None
        return next((self.scripts[place] for place in self.spots(target, state) if place in self.scripts), None)

    def launch(self, args, state):
        """Follows one command, given as fields."""
        if not self.policy.loose:
            return self.launch_one(args, state)
        if time.monotonic() > self.until:
            raise Enough
        try:
            return self.launch_one(args, state)
        except Refuse as reason:
            if getattr(reason, "sure", False):
                raise
            return state, state

    def note_act(self, args):
        """Remembers if this command may change something."""
        name = plain_name(args[0].text) if isinstance(args[0], Field) else None
        texts = [arg.text if isinstance(arg, Field) else "?" for arg in args[1:]]
        if name == "git":
            words = [text for text in texts if not text.startswith("-")]
            reads = words[:1] == [] or words[0] in GIT_READS and not (
                words[0] in ("branch", "tag", "remote", "reflog") and len(words) + sum(t.startswith("-") for t in texts) > 1)
        elif name == "find":
            reads = not any(text in ACTIONS or text == "-delete" or text.startswith("-f") and text != "-follow" for text in texts)
        elif name == "sed":
            reads = not any(text.startswith(("-i", "--in-place", "-n -i", "-ni")) or re.match(r"-[nErsz]*i", text) for text in texts)
        elif name in ("xargs", "fd"):
            reads = True  # what they run is followed by itself
        else:
            reads = name in READERS and not (name == "sort" and any(text.startswith(("-o", "--output")) for text in texts))
        self.acts = self.acts or not reads

    def launch_one(self, args, state):
        self.calls += 1
        if self.calls > 20000:
            raise Refuse("This command can go too many ways for homebound to check. Split it up.")
        found = {kind: [] for kind in FOUND}
        args = unwrap(args, found)
        for target in found["writes"]:
            self.change(target, state, core.FOLLOW, "write to")
        for target in found["projects"]:
            self.touches(target, state, "prepare the project in")
        if not args:
            return state, state
        self.note_act(args)
        if found["writes"]:
            self.acts = True
        if found["folders"] or found["sets"]:
            inner = state.copy()
            for name, value in found["sets"]:
                inner.values[name] = None if isinstance(value, Mystery) else frozenset([value])
            for folder, sure in found["folders"]:  # `sure`: it certainly runs there
                there = self.run_cd([folder], inner)[0].folders
                inner.folders = there if sure else None if None in (there, inner.folders) else there | inner.folders
            self.launch(args, inner)
            return state, state
        if isinstance(args[0], Mystery):
            known = re.fullmatch(r"(?:\$\(|`)(?:command -v|which|type -[pP]) ([\w.+-]+)[)`]", args[0].source)
            if known:
                return self.launch([Field(known[1])] + args[1:], state)
            if self.risky & set(re.findall(r"\w+", args[0].source)):
                raise unknown_target(args[0], "do")
            return self.launch(args[1:], state) if len(args) > 1 else (state, state)  # `$SUDO rm x`
        name, args = "source" if args[0].text == "." else args[0].text, args[1:]
        if name.startswith("=") and len(name) > 1:  # zsh reads `=rm` as the path of rm
            name = name[1:]
        if name in self.aliases:
            return self.launch_alias(name, args, state)
        if name in state.functions:
            body = state.functions[name]
            inner = with_arguments(state.copy(), [Field(name)] + args)
            del inner.functions[name]  # a function that calls itself is followed once
            good, bad = self.script(body, inner)
            for end in (good, bad):
                if end is not None:
                    end.functions[name] = body
                    end.values.update({digit: state.values.get(digit) for digit in list("0123456789") + ["@[@]"]})
            return join(good, bad, state), join(good, bad, state)
        action = getattr(self, "run_" + plain_name(name).replace("-", "_"), None)
        if action is None:
            text = self.script_in(Field(name), state) if "/" in name else None
            if text is not None:
                self.follow_script(text, [Field(name)] + args, state)
                return state, state
            text = self.on_disk(Field(name), state) if "/" in name else None
            if text is not None:
                self.loosely(name, lambda: self.follow_script(text, [Field(name)] + args, state))
            action = lambda args, state: self.any_program(plain_name(name), args, state)
        try:
            return action(args, state) or (state, state)
        except Refuse as reason:
            raise self.explained(reason, action, args, state)

    def launch_alias(self, name, args, state):
        """Checks both ways, as a shell may or may not use an alias that the same command sets."""
        body = self.aliases.pop(name)
        rest = " ".join(arg.source if isinstance(arg, Mystery) else arg.text if arg.has_glob() else shlex.quote(arg.text)
                        for arg in args)
        ends = [end for end in self.nested(body + " " + rest, state) + self.launch([Field(name)] + args, state)]
        self.aliases[name] = body
        return join(*ends), join(*ends)

    def explained(self, reason, action, args, state):
        """If the command is only refused for a `cd` before it that may fail, says so."""
        sure = frozenset(state.folders or ()) - set(state.slips)
        if not sure or sure == state.folders or getattr(reason, "explained", False):
            return reason
        try:
            action(args, state.copy(folders=sure, slips={}))
        except Refuse:
            return reason
        better = Refuse("%s This is what happens if `cd %s` fails. Join the two with `&&`." % (
            reason, state.slips[min(set(state.slips) & state.folders)]))
        better.explained = True
        return better

    # ── Commands that change what is known ──

    def run_cd(self, args, state):
        args = [a for a in args if isinstance(a, Mystery) or a.text not in ("-L", "-P", "--", "-q")]
        unknown = state.copy(folders=None, back=state.folders)
        failed = state.copy()
        if not args:
            args = [f for f in self.value("HOME", state) or [Mystery("$HOME")]]
        elif isinstance(args[0], Field) and state.folders is not None:
            failed.slips = {folder: state.slips.get(folder, args[0].text) for folder in state.folders}
        if len(args) == 1 and isinstance(args[0], Field) and args[0].text == "-":
            return state.copy(folders=state.back, back=state.folders), state
        if len(args) != 1 or isinstance(args[0], Mystery) or args[0].text.startswith("-"):
            return unknown, failed
        try:
            args = self.now(args[0], state)
        except Refuse:
            return unknown, failed
        found, slips = set(), {}
        for target in args:
            text = target.text
            if not text.startswith("/") and (state.folders is None or (
                    not text.startswith(".") and (self.policy.environment.get("CDPATH") or "CDPATH" in state.values))):
                return unknown, failed
            for folder in ["/"] if text.startswith("/") else state.folders:
                try:  # as the shell reads it, and as the disk has it
                    ends = {os.path.normpath(os.path.join(folder, text)), show(self.place(text, folder, state, core.FOLLOW))}
                except core.Unclear:
                    return unknown, failed
                if folder in state.slips:
                    slips.update({end: state.slips[folder] for end in ends - found})
                else:
                    slips = {end: how for end, how in slips.items() if end not in ends}
                found |= ends
        if len(found) > MOST:
            return unknown, failed
        return state.copy(folders=frozenset(found), back=state.folders, slips=slips), failed

    def run_pushd(self, args, state):
        if not args or any(isinstance(arg, Field) and re.match(r"[-+]\d|-n", arg.text) for arg in args):
            return state.copy(folders=None, stack=None), state
        good, bad = self.run_cd(args, state)
        good.stack = None if state.stack is None or state.folders is None else state.stack + (state.folders,)
        return good, bad

    def run_popd(self, args, state):
        if args or not state.stack:
            return state.copy(folders=None, stack=None), state
        return state.copy(folders=state.stack[-1], stack=state.stack[:-1], back=state.folders, slips={}), state

    def run_exit(self, args, state):
        self.exits.append(state)
        return None, None

    run_return = run_exit

    def run_false(self, args, state):
        return None, state

    def run_true(self, args, state):
        return state, None

    def run_export(self, args, state):
        new = state.copy()
        for arg in args:
            if isinstance(arg, Mystery):
                name, value = arg.source.split("=", 1)[0], None
            elif "=" in arg.text:
                name, text = arg.text.split("=", 1)
                value = frozenset([arg.part(len(name) + 1)]) if arg.without is not None else (
                    None if arg.has_glob() else frozenset([Field(text)]))
            else:
                continue
            new.values[re.split(r"[\[+]", name)[0]] = None if name.endswith(("+", "]")) else value
        return new, new

    run_local = run_declare = run_typeset = run_readonly = run_export

    def run_read(self, args, state):
        found, rest = options(args, "-d", "-n", "-N", "-p", "-t", "-u", "-a", "-A", "-i")
        new, names = state.copy(), [arg.text for arg in rest if isinstance(arg, Field)]
        for name, value in found:
            if name in ("-a", "-A") and isinstance(value, Field):  # a whole array
                new.values[value.text] = None
        for name in names + ["REPLY"]:
            new.values[name] = None
        ended = new.copy()  # after the last line the variable is empty
        listed = self.listing(self.source, state, "lines") if len(names) == 1 else None
        if listed:
            new.values[names[0]] = frozenset(listed)
        return new, ended

    def run_unset(self, args, state):
        new = state.copy()
        for arg in args:
            new.values[(arg.text if isinstance(arg, Field) else arg.source).split("[")[0]] = None
        return new, new

    run_mapfile = run_readarray = run_getopts = run_unset

    def run_printf(self, args, state):
        return self.run_unset(args[1:2], state) if args and args[0] == Field("-v") else None

    def run_let(self, args, state):
        new = self.summed(" ; ".join(arg.text for arg in args if isinstance(arg, Field)), state)
        return new, new

    def run_set(self, args, state):
        given = list(args)
        while given and isinstance(given[0], Field) and re.match(r"[-+].", given[0].text) and given[0].text != "--":
            given = given[2 if re.fullmatch(r"[-+]\w*o", given[0].text) else 1 :]
        if given:
            given = given[1:] if given[0] == Field("--") else given
            new = with_arguments(state.copy(), [Mystery("$0")] + given)
            return new, new

    def run_shift(self, args, state):
        new, found = with_arguments(state.copy(), []), state.values.get("@[@]")
        count = args[0].text if args and isinstance(args[0], Field) else "" if args else "1"
        if found and count.isdigit():
            left = [fields[int(count) :] if int(count) <= len(fields) else fields for fields in found]  # too many: it fails
            new.values["@[@]"] = frozenset(left)
            for place in range(1, 10):
                if all(len(fields) >= place for fields in left):
                    new.values[str(place)] = frozenset(
                        f.one_at_a_time() if f.has_glob() else f for f in (fields[place - 1] for fields in left))
        return new, new

    def run_alias(self, args, state):
        for arg in args:
            name, sign, body = (arg.source if isinstance(arg, Mystery) else arg.text).partition("=")
            if sign:
                self.aliases[name] = body

    def run_eval(self, args, state):
        args = args[1:] if args and isinstance(args[0], Field) and args[0].text == "--" else args
        text = " ".join(a.source if isinstance(a, Mystery) else a.text for a in args)
        if any(isinstance(a, Mystery) for a in args):
            self.hidden(text)
            return state.copy(folders=None), state
        return self.nested(text, state)

    def run_trap(self, args, state):
        if args and isinstance(args[0], Field) and args[0].text not in ("-", "", "-l", "-p"):
            self.traps.append(args[0].text)
        elif args and isinstance(args[0], Mystery):
            self.hidden(args[0].source)

    def run_bash(self, args, state):
        """bash [options] [-c TEXT | FILE]. With neither, or with -s, it reads commands from its standard input."""
        args, runs_text = list(args), False
        while args and isinstance(args[0], Field) and re.match(r"[-+].", args[0].text):
            option = args.pop(0).text
            if option == "--":
                break
            runs_text = runs_text or bool(re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", option))
            if option == "-s":
                args = []
            elif re.fullmatch(r"[-+][a-zA-Z]*[oO]|--rcfile|--init-file", option):
                args = args[1:]
        if runs_text:
            for body in args[:1]:
                self.command_text(body, state, given=args[1:])
        elif args and isinstance(args[0], Mystery):
            self.hidden(args[0].source)  # `bash <(...)`
        elif args and self.script_in(args[0], state) is not None:
            self.command_text(self.script_in(args[0], state), state, given=args)
        elif not args or args[0].text in ("-", "/dev/stdin"):
            text = self.input(self.source, state)
            if text is not None:
                self.command_text(text, state)
        else:
            text = self.on_disk(args[0], state)
            if text is not None:
                self.loosely(args[0].text, lambda: self.command_text(text, state, given=args))

    def on_disk(self, target, state):
        """The text of a script that stands in the project already, or None."""
        if self.policy.loose or isinstance(target, Mystery) or target.has_glob() or (
                state.folders is None and not target.text.startswith("/")):
            return None
        for place in self.spots(target, state):
            if any(core.inside(folder, place) for folder in self.policy.folders):
                try:
                    if os.path.isfile(show(place)) and os.path.getsize(show(place)) < 200000:
                        with open(show(place), encoding="utf-8") as file:
                            text = file.read()
                        return None if "\0" in text else Field(text)
                except (OSError, ValueError):
                    pass
        return None

    def loosely(self, name, run):
        """Follows a script that was there before. It is refused only if it certainly deletes something outside.

        All else that homebound does not know or does not like is let through here: a project's own scripts often write to
        other folders on purpose, and what they need may only be set when they run.
        """
        self.policy.loose, HOPEFUL[0], self.until = True, True, time.monotonic() + 2
        try:
            run()
        except Refuse as reason:
            if getattr(reason, "sure", False):
                raise Refuse("The script %s does this: %s" % (shorten(name), reason))
        except (Enough, RecursionError, CannotRead):
            pass
        finally:
            self.policy.loose, HOPEFUL[0] = False, False

    run_sh = run_zsh = run_dash = run_ksh = run_ash = run_fish = run_csh = run_tcsh = run_bash

    def run_source(self, args, state):
        text = self.script_in(args[0], state) if args else None
        return self.nested(text.text, state) if isinstance(text, Field) else self.run_bash(args, state)

    def run_at(self, args, state):
        return self.run_bash([], state)

    run_batch = run_at

    def nested(self, text, state):
        try:
            script = read(text)
        except CannotRead:
            self.hidden(text, CHANGES)
            return state.copy(folders=None), state
        return self.script(script, state)

    # ── Commands that change files ──

    def run_rm(self, args, state):
        for target in options(args)[1]:
            self.change(target, state, core.STAY, "delete")

    run_unlink = run_trash = run_trash_put = run_srm = run_wipe = run_safe_rm = run_rm

    def run_rmdir(self, args, state):
        found, targets = options(args)
        for target in targets:
            self.change(target, state, core.STAY, "delete")
            if ("-p", None) in found or ("--parents", None) in found:
                text = target.text.strip("/") if isinstance(target, Field) else ""
                while "/" in text:
                    text = text.rsplit("/", 1)[0]
                    lead = "/" if target.text.startswith("/") else ""
                    self.change(Field(lead + text), state, core.STAY, "delete")

    def run_shred(self, args, state):
        for target in options(args, "-n", "-s", "--iterations", "--size", "--random-source")[1]:
            self.change(target, state, core.FOLLOW, "destroy")

    def run_truncate(self, args, state):
        for target in options(args, "-s", "-r", "-l", "-o", "--size", "--reference", "--length", "--offset")[1]:
            self.change(target, state, core.FOLLOW, "empty")

    run_fallocate = run_truncate

    def run_touch(self, args, state):
        for target in options(args, "-d", "-t", "-r", "-A", "--date", "--reference")[1]:
            self.change(target, state, core.FOLLOW, "change")

    def run_tee(self, args, state):
        for target in options(args)[1]:
            self.change(target, state, core.FOLLOW, "write to")
        self.note_script(options(args)[1], self.input(self.source, state), state)

    def run_mkdir(self, args, state):
        for target in options(args, "-m", "--mode")[1]:
            self.known(target, "make")
            # `mkdir -p a/b/..` makes a, then a/b. What is there already is left as it is.
            ends = [i for i, c in enumerate(target.text) if c == "/" and i] + [len(target.text)]
            for end in ends:
                part = Field(target.text[:end], (i for i in target.active if i < end))
                if not self.exists(part, state):
                    self.change(part, state, core.FOLLOW, "make")

    def run_dd(self, args, state):
        for arg in args:
            if isinstance(arg, Mystery) and "of=" in arg.source:
                self.change(arg, state, core.FOLLOW, "write to")
            elif isinstance(arg, Field) and arg.text.startswith("of="):
                self.change(Field(arg.text[3:]), state, core.FOLLOW, "write to")

    def run_chmod(self, args, state):
        found, targets = options(args, "--reference", "--from")
        # A mode such as -x or -rwx looks like an option.
        mode = any(re.fullmatch(r"-[rwxXstugo]+", name) for name, _ in found) or has(found, "--reference", "-N")
        for target in targets if mode else targets[1:]:
            self.change(target, state, core.FOLLOW, "change")
            if has(found, "-R", "--recursive") and has(found, "-L") and self.may_be_link(target, state):
                raise Refuse("`%s` is or holds a link, and -L follows it. Leave out -L." % target.text)

    def run_chown(self, args, state):
        """Like chmod, but the owner of a file is no part of the work in it, so this may go for .git too."""
        found, targets = options(args, "--reference", "--from")
        for target in targets if has(found, "--reference") else targets[1:]:
            self.known(target, "change")
            for one in self.now(target, state):
                for place in self.spots(one, state):
                    self.policy.ask_within(place, "change")
            if has(found, "-R", "--recursive") and has(found, "-L") and self.may_be_link(target, state):
                raise Refuse("`%s` is or holds a link, and -L follows it. Leave out -L." % target.text)

    run_chgrp = run_chown

    def run_sed(self, args, state):
        found, rest = options(args, "-e", "-f", "-l", "--expression", "--file", "--line-length")
        self.sed_script([value for name, value in found if name in ("-e", "--expression") and value]
                        or ([] if has(found, "-f", "--file") else rest[:1]), state)
        if not any(name.startswith(("-i", "-I", "--in")) for name, _ in found):
            return
        rest = [arg for arg in rest if isinstance(arg, Mystery) or arg.text]  # `sed -i ''` on a Mac
        if not has(found, "-e", "-f", "--expression", "--file"):
            rest = rest[1:]
        for target in rest:
            self.change(target, state, core.FOLLOW if has(found, "--follow-symlinks") else core.STAY, "edit")

    def run_mv(self, args, state):
        return self.copy(args, state, moves=True)

    def run_cp(self, args, state):
        return self.copy(args, state)

    def run_ln(self, args, state):
        found, rest = options(args, "-t", "-S", "--target-directory", "--suffix")
        if len(rest) == 1 and isinstance(rest[0], Field) and rest[0].has_glob():
            raise unknown_target(rest[0], "link")
        if len(rest) == 1 and not any(name in ("-t", "--target-directory") for name, _ in found):
            args = args + [Field(".")]  # `ln -s ../x` makes ./x
        return self.copy(args, state, links=True)

    def run_install(self, args, state):
        found, rest = options(args, "-m", "-o", "-g", "-t", "-S", "--mode", "--owner", "--group", "--target-directory")
        if any(name in ("-d", "--directory") for name, _ in found):
            return self.run_mkdir(rest, state)
        return self.copy(args, state, values=("-m", "-o", "-g", "--mode", "--owner", "--group"))

    def copy(self, args, state, moves=False, links=False, values=()):
        """mv, cp, ln and install: a list of sources, then where they go."""
        last = core.STAY if moves or links else core.FOLLOW
        found, rest = options(args, "-t", "-S", "--target-directory", "--suffix", *values)
        into = [value for name, value in found if name in ("-t", "--target-directory")]
        if into and into[-1] is not None:
            to, sources, folder = into[-1], rest, True
        elif len(rest) < 2:
            if any(isinstance(arg, Mystery) or arg.has_glob() for arg in rest):
                raise unknown_target(rest[0], "change")
            return None
        else:
            to, sources = rest[-1], rest[:-1]
            self.known(to, "write to")
            if to.has_glob() and to.without is None:
                raise unknown_target(to, "write to")  # the last match is where the others go
            # None: it may be a folder, or a file with a new name.
            folder = True if len(sources) > 1 else False if has(found, "-T", "--no-target-directory") else (
                None if to.has_glob() else self.is_folder(to, state))
            if links and has(found, "-n", "-h", "--no-dereference"):
                # `ln -sfn` replaces a link, where plain `ln -s` would put the new one into the folder behind it.
                self.change(to.part(0, len(to.text.rstrip("/"))), state, core.STAY, "write to")
        self.known(to, "write to")
        trees = has(found, "-r", "-R", "-a", "--recursive", "--archive") and not links
        places = []
        if not folder:
            places += self.change(to, state, last, "write to")
            if trees:
                self.through_links(sources[0], to, state)
            if trees or moves:
                self.note_git(sources[0], to, state)
        if folder is not False:
            for source in sources if to.has_glob() else self.named(sources, to, state):
                plain = "" if isinstance(source, Mystery) else source.text.rstrip("/")
                name = plain.rsplit("/", 1)[-1]
                if name in ("", ".", ".."):  # what is in a folder, or a name that depends on the disk
                    child = to
                    if plain and trees:  # through_links looks at each file in there
                        self.change_some(to, "*", state, "write to", whole=False)
                    else:
                        self.change(in_folder(to, pattern("*")), state, last, "write to")
                else:
                    child = in_folder(to, source.part(len(plain) - len(name), len(plain)))
                    places += self.change(child, state, last, "write to")
                if trees:
                    self.through_links(source, child, state)
                if trees or moves:
                    self.note_git(source, child, state)
        keeps_links = moves or trees or has(found, "-P", "-d", "--no-dereference", "--preserve")
        if links or has(found, "-l", "-s", "--link", "--symbolic-link") or keeps_links and any(
                self.may_be_link(source, state) for source in sources):
            globs = [i for i in to.active if to.text[i] in "*?["]
            folder = Field(to.text[: to.text.rfind("/", 0, min(globs)) + 1] or ".") if globs else to
            self.made.update(places or self.spots(folder, state))
        if moves:
            for source in sources:
                self.change(source, state, core.STAY, "move")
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
        if isinstance(source, Mystery):
            if any(self.may_be_link(one, state) for one in self.now(to, state)):
                raise unknown_target(source, "copy")
            return
        if source.has_glob() or to.has_glob():
            for one in self.now(source, state):
                for spot in self.now(to, state):
                    self.through_links(one, spot, state)
            return
        self.overlay(source, to, state)
        count = 0
        for folder in self.folders(source.text, state):
            try:
                top = show(self.place(source.text, folder, state, core.FOLLOW))
            except core.Unclear:
                raise unknown_target(source, "copy")
            for at, folders, files in os.walk(top):
                if not self.made and not any(os.path.isdir(os.path.join(base, to.text, os.path.relpath(at, top)))
                                             for base in self.folders(to.text, state)):
                    folders[:] = []  # not there yet, so no link stands in it
                    continue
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

    def run_rsync(self, args, state):
        found, rest = options(args, "-e", "--rsh", "--exclude", "--include", "--filter", "-f", "--exclude-from",
                              "--include-from", "--files-from", "--backup-dir", "--chmod", "--link-dest", "-T", "--log-file",
                              "--write-batch", "--partial-dir")
        if len(rest) < 2 or has(found, "-n", "--dry-run"):
            return
        for name, target in found:
            if target and name in ("--log-file", "--write-batch", "--backup-dir", "--partial-dir"):
                inside = name.endswith("-dir") and not target.text.startswith("/") and isinstance(rest[-1], Field)
                target = in_folder(rest[-1], target) if inside else target
                if ":" not in rest[-1].text.split("/")[0] or not name.endswith("-dir"):
                    self.change(target, state, core.FOLLOW, "write to")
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
        left_out = [value.text.strip("/") for name, value in found if name == "--exclude" and isinstance(value, Field)]
        for source in rest[:-1]:
            if isinstance(source, Mystery) or ":" in source.text.split("/")[0]:
                continue
            name = source.text.rsplit("/", 1)[-1]
            if name in ("", ".", ".."):
                self.overlay(source, to, state, left_out)
                self.note_git(source, to, state)
            else:
                self.note_git(source, in_folder(to, source.part(len(source.text) - len(name))), state)
                self.change(in_folder(to, source.part(len(source.text) - len(name))), state, core.STAY, "write to")
            if has(found, "-a", "-l", "--archive", "--links") and self.may_be_link(source, state):
                self.made.update(self.spots(to, state))

    def note_git(self, source, to, state):
        """If a folder that is copied or moved holds a .git, so will its new place."""
        if isinstance(source, Mystery):
            return
        for one in self.now(source, state):
            for place in self.spots(one, state):
                if os.path.lexists(show(place + (".git",))) or place + (".git",) in self.gits:
                    self.gits.update(spot + (".git",) for new in self.now(to, state) for spot in self.spots(new, state))

    def overlay(self, source, to, state, left_out=()):
        """`cp -r a/. b` also writes to what is guarded in b, if a has the same."""
        for one in self.now(source, state):
            for top in self.spots(one, state):
                for spot in self.now(to, state):
                    for place in self.spots(spot, state):
                        for guarded in self.policy.guarded:
                            rest = guarded[len(place) :]
                            if core.inside(folded(place), folded(guarded)) and not set(rest) & set(left_out) and (
                                    os.path.lexists(show(top + rest)) or any(core.under(g, top + rest) for g in self.gits)):
                                self.policy.ask(guarded, "write to")

    def run_find(self, args, state):
        starts, rest, options_given = [], list(args), ""
        while rest and isinstance(rest[0], Field) and re.fullmatch(r"-[HLPEXdsx]+|-O\d?|-[Df]", rest[0].text):
            option = rest.pop(0).text
            options_given += option
            if option in ("-D", "-f") and rest:
                starts += [rest.pop(0)][: option == "-f"]
        while rest and (isinstance(rest[0], Mystery) or not rest[0].text.startswith(("-", "(", "!"))):
            starts.append(rest.pop(0))
        starts = starts or [Field(".")]
        names = [arg.text if isinstance(arg, Field) else arg.source for arg in rest]
        tests = Tests(names, modern="E" in options_given)
        follows = "L" in options_given or "H" in options_given or "-follow" in tests.names

        def every_match(place):
            def ask(verb, trees=False, through=False):
                for start in starts:
                    self.known(start, verb)
                    if follows:
                        raise Refuse("homebound cannot tell which files this `find` would %s. Leave out -L and -H." % verb)
                    for one in self.now(start, state):
                        self.found(one, tests, place, state, verb, trees, through)

            return ask

        for place, name in enumerate(names):
            if name == "-delete":
                every_match(place)("delete")
            if name in ("-fprint", "-fprint0", "-fls", "-fprintf") and place + 1 < len(rest):
                self.change(rest[place + 1], state, core.FOLLOW, "write to")
            if name not in ACTIONS:
                continue
            end = next((i for i in range(place + 1, len(names)) if names[i] in (";", "+")), len(names))
            inner = state
            if name in ("-execdir", "-okdir") and all(isinstance(start, Field) for start in starts):
                spots = {spot for start in starts for one in self.now(start, state)
                         for spot in self.folders_of(one, tests, place, state)}
                inner = state.copy(folders=frozenset(spots) if len(spots) <= MOST else None)
            listed = None if any(isinstance(arg, Mystery) for arg in starts + rest[:place]) else self.list_find(
                starts + rest[:place], state)
            self.on_each(rest[place + 1 : end], inner, every_match(place), listed)

    def folders_of(self, start, tests, action, state):
        """The folders where `find START -execdir` may run something: START, the one that it is in, and guarded ones."""
        found = set()
        for top in self.spots(start, state, core.STAY):
            found.add(show(top))
            if tests.finds(file_at(start.text, top, top), action):
                found.add(show(top[:-1]))
            for guarded in self.policy.guarded:
                if core.inside(top, guarded[:-1]) and os.path.isdir(show(guarded[:-1])) and any(
                        tests.finds(file_at(start.text, top, guarded[:-1] + (name,)), action)
                        for name in os.listdir(show(guarded[:-1]))):
                    found.add(show(guarded[:-1]))
        return found

    def found(self, start, tests, action, state, verb, trees, through):
        """Asks about all that `find START TESTS` hands to one of its actions.

        `trees` says that the action also takes what is below a folder, and `through` that it follows a link.
        """
        for top in self.spots(start, state, core.STAY):
            root = file_at(start.text, top, top)
            if root.kind == "l" and not any(core.under(gone, top) for gone in self.removed | self.made):
                # Without -L, find does not go through a link that it starts at. /tmp is one on a Mac.
                tests.look(root)
                if action not in root.reached:
                    continue
            if verb in DESTROYS and not tests.narrow():
                self.policy.ask(top, verb)
            self.policy.ask_within(top, verb)
            if verb in ("delete", "destroy"):
                self.keep(top, verb, lambda names: any(
                    tests.finds(file_at(start.text, top, top + names[:end]), action)
                    for end in (range(len(names) + 1) if trees else [len(names)])))
            if verb in ("delete", "move"):
                self.removed.add(top)
            for guarded in self.policy.guarded:
                if core.under(folded(guarded), folded(top)):
                    self.policy.ask(top, verb)
                if core.under(folded(top), folded(guarded)) and os.path.lexists(show(guarded)):
                    self.guard(start.text, top, guarded, tests, action, verb, trees)
            tests.look(root)
            if action in root.reached and (trees or verb == "delete" and start.text not in (".", "./")):
                self.policy.ask(top, verb)
            if through and action in root.reached and root.kind == "l":
                self.change(start, state, core.FOLLOW, verb)
            if through:
                self.linked(start.text, top, tests, action, state, verb)

    def guard(self, start, top, guarded, tests, action, verb, trees):
        """Refuses if `find` hands over something guarded, or with `trees` a folder that holds it."""
        try:
            files = files_below(start, show(top), show(guarded), 200000)
        except OverflowError:
            raise Refuse("%s is too large to look through. Start from a folder further down." % show(guarded))
        handed, pruned, above = set(), set(), {full for full, _ in files if len(full) < len(show(guarded))}
        for full, file in files:
            if file.kind == "d":
                file.empty = frozenset([all(os.path.join(full, name) in handed for name in os.listdir(full))])
            elif file.kind == "f":
                file.empty = frozenset([os.path.getsize(full) == 0])
            tests.look(file)
            if action in file.reached:
                handed.add(full)
            if file.pruned:
                pruned.add(full)
        for full, file in files:
            if full not in handed or full in above and not trees or file.kind == "d" and verb in ("edit", "replace", "empty"):
                continue
            ways = [full[:i] for i, c in enumerate(full) if c == "/" and i >= len(show(top))]
            if not pruned & set(ways):
                raise Refuse("This would also %s %s, which %s. Leave it out with `-not -path '%s/%s*'`, or start from a folder "
                             "further down." % (verb, full, "holds guarded files" if full in above else "is guarded",
                                                start.rstrip("/"), guarded[len(top)]))

    def linked(self, start, top, tests, action, state, verb):
        """Asks about the places behind the links that `find` hands to a command that follows them."""
        if not tests.reaches_links(action):
            return
        count, top = 0, show(top)
        for at, folders, files in os.walk(top):
            for name in list(folders) + files:
                count += 1
                if count > 200000:
                    raise Refuse("%s is too large to look through. Add `-type f`, or start further down." % top)
                full = os.path.join(at, name)
                rest = os.path.relpath(full, top)
                link = os.path.islink(full)
                file = File(start.rstrip("/") + "/" + rest, name, rest.count("/") + 1, "l" if link else "d")
                if link or name in folders:
                    tests.look(file)
                    if link and action in file.reached:
                        self.change(Field(full), state, core.FOLLOW, verb)
                    if file.pruned and name in folders:
                        folders.remove(name)

    def on_each(self, args, state, every_match, listed=None):
        """A command that `find -exec` or `xargs` runs on files. {} stands for them, and `listed` tells what is known of them."""
        args = unwrap(args)
        plain = [arg for arg in args if isinstance(arg, Mystery) or arg.text != "{}"]
        if not plain or isinstance(plain[0], Mystery):
            return
        name = plain_name(plain[0].text)
        if name in ("sh", "bash", "zsh", "dash"):
            if not listed:
                self.hidden(" ".join(a.source if isinstance(a, Mystery) else a.text for a in plain))
            for field in listed or [Mystery("{}")]:
                try:
                    self.launch([fill(arg, "{}", field) for arg in args], state)
                except Refuse as reason:
                    if listed or not getattr(reason, "unsure", False):
                        raise
            return
        found = options([arg for arg in plain[1:] if isinstance(arg, Field)])[0]
        verbs = {"rm": "delete", "unlink": "delete", "rmdir": "delete", "shred": "destroy", "truncate": "empty",
                 "touch": "change", "chmod": "change", "chown": "change", "chgrp": "change", "tee": "write to"}
        verbs.update({name: "delete" for name in ("rimraf", "trash", "trash-put", "del-cli")})
        verbs.update({name: "replace" for name in ("gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "zstd")})
        inline = name == "sed" and any(option.startswith(("-i", "-I", "--in")) for option, _ in found)
        inline = inline or name in ("perl", "ruby") and any(
            isinstance(a, Field) and re.match(r"-[0-9acdlnpswtTuUWX]*i", a.text) for a in plain)
        if name in verbs or inline:
            verb = verbs.get(name, "edit")
            beyond = [arg.text for arg in plain if isinstance(arg, Field) and "{}/" in arg.text]
            if any(".." in text.split("/") for text in beyond):
                raise Refuse("homebound cannot tell where `%s` leads. Name the files without `..`." % beyond[0])
            if beyond:  # `rm -rf {}/x` goes through a link, where `rm -rf {}` stops at it
                every_match(verb, False, True)
            trees = has(found, "-r", "-R", "--recursive") or name in ("rimraf", "trash", "trash-put", "del-cli")
            through = verb in ("destroy", "empty", "change", "write to") and not has(found, "-h", "--no-dereference")
            every_match(verb, trees, through or verb == "replace" and has(found, "-f", "--force"))
            if len(plain) > 1:
                self.launch(plain, state)  # any files that are named beside {}
            return
        if name == "mv":
            every_match("move", True)
            args = [Field("cp") if arg is plain[0] else arg for arg in args]
        if listed:
            for field in listed:
                self.launch([fill(arg, "{}", field) for arg in args], state)
            return
        if len(args) == len(plain) and not any(isinstance(arg, Field) and re.search(r"\{\S*\}", arg.text) for arg in args):
            args = args + [Field("{}")]
        # The files are not known here, only what else is named.
        self.launch([Mystery(arg.text) if isinstance(arg, Field) and re.search(r"\{\S*\}", arg.text) else arg
                     for arg in args], state)

    def run_xargs(self, args, state):
        rest, slot, source = list(args), None, self.source
        valued = ("-n", "-P", "-I", "-L", "-s", "-d", "-a", "-E", "-J", "--max-args", "--max-procs", "--max-lines",
                  "--delimiter", "--arg-file", "--max-chars")
        while rest and isinstance(rest[0], Field) and rest[0].text.startswith("-"):
            option = rest.pop(0).text
            value = rest.pop(0) if option in valued and rest else None
            if option in ("-I", "-J") and isinstance(value, Field):
                slot = value.text
            elif re.match(r"-[IJ].|--replace=.", option):
                slot = option[2:] if option[1] != "-" else option.split("=", 1)[1]
            elif option in ("-i", "--replace"):
                slot = "{}"
            elif option.startswith(("-a", "--arg-file")):
                source = Simple([], [], [])  # a file
        find = self.find_of(source, state)
        listed = None if find is not None else self.listing(source, state)
        text = self.input(source, state) if listed is None and find is None and not isinstance(source, Simple) else None
        if isinstance(text, Field) and not re.search(r"[\"'\\]", text.text):  # `xargs rm <<< x`
            listed = [Field(word, (), ()) for word in (text.text.split("\n") if slot else text.text.split()) if word]
        if listed:
            for field in listed if slot else [None]:
                self.launch([fill(arg, slot, field) for arg in rest] if slot else rest + listed, state)
            return
        if slot:
            rest = [Field(arg.text.replace(slot, "{}")) if isinstance(arg, Field) and slot in arg.text else arg for arg in rest]
        if find is not None:
            self.run_find(find + [Field("-exec")] + rest + ([] if slot else [Field("{}")]) + [Field(";")], state)
            return

        def every_match(verb, *_):
            raise Refuse("`xargs` would %s files that homebound cannot see. Name them, or let `find`, `grep -l`, `rg -l` or "
                         "`git ls-files` list them." % verb)

        self.on_each(rest, state, every_match)

    def find_of(self, source, state):
        """The arguments of the `find` that `xargs` reads from, or None if it is something else."""
        if not isinstance(source, Simple) or not source.words or source.words[0].bare() != "find":
            return None
        ways = [self.expand(word, state) for word in source.words[1:]]
        fields = [field for way in ways for field in way[0]]
        if any(len(way) != 1 for way in ways) or any(isinstance(f, Field) and f.text in ACTIONS for f in fields):
            return None
        return [field for field in fields if not (isinstance(field, Field) and field.text in ("-print", "-print0"))]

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
        if isinstance(target, Mystery):
            return True
        for spot in [show(place) for one in self.now(target, state) for place in self.spots(one, state, core.STAY)]:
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
                         "or `cd folder && ...`, with brackets around it in a loop." % shorten(text))
        return sorted(state.folders)

    def place(self, text, folder, state, last):
        def disk(place):
            if any(core.under(made, place) for made in self.made):
                raise core.Unclear("this same command puts a link there first")
            target = core.read_link(place)
            if target is not None and any(core.under(gone, place) for gone in self.removed):
                raise core.Unclear("this same command removes a link there first")
            return target

        if len(text) > MANY:
            raise core.Unclear("it is too long")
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
            if verb in ("delete", "destroy"):
                self.keep(place, verb)
            places.append(place)
            if verb in ("delete", "move"):
                self.removed.add(place)
            if last == core.STAY and target.text.endswith("/"):
                for link in self.halfway(target.text.rstrip("/"), folder, state):
                    self.policy.ask(link, verb)
        return places

    def keep(self, place, verb, chosen=lambda names: True, inside_project=True):
        """With "keep_unsaved", raises Refuse if a folder, or what is chosen of it, holds work that git has not saved.

        A file that a command names by itself is not asked about: that is hardly ever a mistake.
        """
        folder = show(place)
        if not self.policy.keep_unsaved or inside_project and not core.under(self.policy.project, place):
            return
        if os.path.islink(folder) or not os.path.isdir(folder):
            return
        top, found = unsaved.below(folder)
        top = self.policy.locate(top) if top else ()
        names = [name for name in found if core.under(place, top + tuple(name.rstrip("/").split("/")))
                 and chosen((top + tuple(name.rstrip("/").split("/")))[len(place) :])]
        if names:
            unsaved.refuse(verb if verb.startswith("git") else "This command", [], names, folder)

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
        name = text[begin : end if end >= 0 else len(text)]
        if any(i not in target.active and text[i] in "*?[" for i in range(begin, begin + len(name))):
            raise unknown_target(target, verb)  # partly quoted
        if name == "**":
            rest, without = [piece for piece in text[begin:].split("/")[1:] if piece], target.without or ()
            if ".." in rest:
                raise unknown_target(target, verb)
            if target.without is None and rest:  # to a shell that does not know `**`, it is `*`
                self.change(target.part(0, glob) + target.part(glob + 1), state, last, verb)
            self.change_some(lead, rest[-1] if rest else "*", state, verb, whole=not rest and verb in DESTROYS, deep=True,
                             without=without)
            if last == core.FOLLOW or len(rest) > 1:
                for link in self.below_now(lead, rest[0] if rest else "*", state, without, only_links=True):
                    self.change(pattern("/".join([link.text] + rest[1:])), state, last, verb)
            return []
        if end < 0:
            self.change_some(lead, name, state, verb, whole=verb in DESTROYS)
        if end >= 0 or last == core.FOLLOW:
            for one in self.now(target, state):
                # `rm -rf */dist` leaves alone what has no `dist`.
                if verb not in DESTROYS or "homebound-new" in one.text or os.path.lexists(
                        os.path.join(min(state.folders or "/"), one.text)):
                    self.change(one, state, last, verb)
        return []

    def children(self, lead, name, state):
        """What stands in a folder now and matches a pattern, as full paths."""
        found = []
        for folder in self.folders(lead.text, state):
            try:
                place = self.place(lead.text, folder, state, core.FOLLOW)
                names = sorted(os.listdir(show(place)))
            except (core.Unclear, OSError):
                continue  # nothing there, so nothing matches
            for made in self.made:
                if core.inside(place, made) and matches(name, made[len(place)]):
                    raise unclear(lead.text + "/" + name, "this same command puts a link there first")
            found += [Field(show(place + (one,))) for one in names if matches(name, one)]
        return found

    def now(self, target, state):
        """The paths that a glob stands for at this moment, and one for a file that is not there yet."""
        text = target.text
        glob = min((i for i in target.active if text[i] in "*?["), default=None)
        if glob is None:
            return [target]
        begin, end = text.rfind("/", 0, glob) + 1, text.find("/", glob)
        lead, name = Field(text[:begin] or "."), text[begin : end if end >= 0 else len(text)]
        rest = target.part(end) if end >= 0 else None
        if name == "**":
            if rest and "/" in rest.text.strip("/"):
                raise unknown_target(target, "change")
            found, rest = self.below_now(lead, rest.text.strip("/") if rest else "*", state, target.without or ()), None
        else:
            found = self.children(lead, name, state)
        if len(found) > 20000:
            raise Refuse("`%s` stands for too many files for homebound to check." % shorten(text))
        found.append(Field(text[:begin] + "homebound-new"))
        if not rest:
            return found
        found = [one for one in found[:-1] if os.path.isdir(one.text)] + found[-1:]  # nothing stands below a file
        return [last for one in found for last in self.now(one + rest, state)]

    def below_now(self, lead, name, state, without, only_links=False):
        """All that stands anywhere below a folder now and matches a pattern."""
        found, count = [], 0
        for place in self.spots(lead, state):
            if any(core.inside(place, made) for made in self.made):
                raise unclear(lead.text, "this same command puts a link there first")
            for at, folders, files in os.walk(show(place)):
                folders[:] = [folder for folder in folders if folder not in without]
                count += len(folders) + len(files)
                if count > 200000:
                    raise Refuse("%s is too large to look through. Start from a folder further down." % show(place))
                found += [Field(os.path.join(at, one)) for one in folders + files if matches("_" + name, "_" + one)
                          and (not only_links or os.path.islink(os.path.join(at, one)))]
        return found

    def spots(self, target, state, last=core.FOLLOW):
        """The places that a path may lead to, one for each folder that the command may be in."""
        found = []
        for folder in self.folders(target.text, state):
            try:
                found.append(self.place(target.text, folder, state, last))
            except core.Unclear as error:
                raise unclear(target.text, error)
        return found

    def change_some(self, lead, pattern, state, verb, whole, deep=False, without=()):
        """Some of what stands in a folder: children that match a pattern, or if `deep`, anything below it.

        `whole` says that this may be all of it. All of the project is too much, some of it is not.
        """
        everything = whole and (pattern is None or not pattern.strip("*"))
        for one in self.now(lead, state):
            for place in self.spots(one, state, core.STAY if deep else core.FOLLOW):
                self.policy.ask_some(place, pattern, verb, everything, deep, without)
                if verb in ("delete", "destroy"):
                    self.keep(place, verb, lambda names: pattern is None or any(
                        matches(pattern, name) for name in (names if deep else names[:1])))
                if verb in ("delete", "move") and (deep or pattern is None):
                    self.removed.add(place)
                elif verb in ("delete", "move") and os.path.isdir(show(place)):
                    self.removed.update(place + (name,) for name in os.listdir(show(place)) if matches(pattern, name))

def matches(pattern, name):
    if name.startswith(".") and not pattern.startswith("."):
        return False
    return fnmatch.fnmatchcase(core.fold(name), core.fold(pattern).replace("[^", "[!"))


def folded(place):
    return tuple(map(core.fold, place))


def shorten(text):
    text = " ".join(text.split())
    return text if len(text) <= 80 else text[:77] + "..."


def unclear(text, error):
    return Refuse("homebound cannot tell where `%s` leads: %s." % (shorten(text), error))


def unknown_target(target, verb):
    text = target.source if isinstance(target, Mystery) else target.text
    reason = Refuse("homebound cannot tell what `%s` stands for, so it cannot tell what this command would %s. "
                    "Write the path out." % (shorten(text), verb))
    reason.unsure = True
    return reason
