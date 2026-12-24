"""What a word of a command stands for: variables, $(...), and the files that `find`, `grep -l` or `git ls-files` list.

Values that differ from run to run, such as a date, are kept as a glob for one name. See parts.Field.
"""

import fnmatch
import itertools
import os
import re

from .find import File, Tests
from . import core
from .parts import NUMBER, Field, Mystery, Refuse, options, pattern
from .syntax import Array, CannotRead, Pipe, Simple, Sub, Unknown

NUMBERS = {"RANDOM", "SECONDS", "EPOCHSECONDS", "UID", "EUID", "PPID", "BASHPID"}
FILTERS = {"sort", "uniq", "head", "tail", "cat", "tac", "shuf", "tee", "grep", "egrep", "fgrep"}  # print a part
HIDDEN = (".git", ".claude", ".homebound.json")  # what `rg` and `fd` leave out, like all names with a dot
DATE = {"F": "[0-9]*", "T": "[0-9]*", "R": "[0-9]*", "a": "*", "A": "*", "b": "*", "B": "*", "h": "*", "p": "*", "Z": "*",
        "%": "%"}
DATE.update({letter: "[0-9]*" for letter in "CdegGHIjklmMNqsSuUVwWyY"})


def numbers(first, last, step=1, most=256):
    """The numbers of `seq` or {1..9} as texts, or None if there are too many."""
    count = abs(last - first) // (abs(step) or 1) + 1
    if count > most:
        return None
    sign = abs(step) or 1
    return [first + n * (sign if last >= first else -sign) for n in range(count)]


def cut(field, op, piece):
    """${x%piece} and the like for one value of x. None if homebound cannot tell."""
    text, literal = field.text, not any(c in "*?[" for c in piece)
    if not field.has_glob():
        spots = range(len(text) + 1) if op in ("#", "%%") else range(len(text), -1, -1)
        for i in spots:
            if fnmatch.fnmatchcase(text[:i] if op in ("#", "##") else text[i:], piece.replace("[^", "[!")):
                return field.part(i) if op in ("#", "##") else field.part(0, i)
        return field
    globs = sorted(i for i in field.active if text[i] in "*?[")
    tail = text[text.find("]", globs[-1]) + 1 if text[globs[-1]] == "[" else globs[-1] + 1 :]  # what is known of the end
    if op == "##" and piece == "*/":
        name = field.part(text.rfind("/") + 1)
        return pattern("*", field.without) if name.text == "**" else name
    if op in ("#", "##"):
        if not literal or globs[0] < len(piece):
            return None
        return field.part(len(piece)) if text.startswith(piece) else field
    if op == "%" and piece == "/*":
        return field.part(0, text.rfind("/")) if "/" in text else field
    if literal:
        if tail.endswith(piece):
            return field.part(0, len(text) - len(piece))
        return field if len(tail) >= len(piece) or not tail and text.endswith("*") else None
    if piece == ".*" and op == "%" and "." in tail:
        return field.part(0, text.rfind("."))
    if piece == ".*" and "." not in text[: globs[0]]:
        return field.part(0, globs[0]) + pattern("*")
    return None


CASES = {"^^": str.upper, ",,": str.lower, "^": lambda text: text[:1].upper() + text[1:],
         ",": lambda text: text[:1].lower() + text[1:]}


def renamed(field, change, ends):
    """What a field may become if its letters are changed by `change`, as a list, or None if homebound cannot tell.

    A glob stays one name. `ends` gives the patterns that a changed name may have, from what is known of its end.
    """
    if not field.has_glob():
        return [Field(change(field.text), (), field.without)]
    glob = min(i for i in field.active if field.text[i] in "*?[")
    begin = field.text.rfind("/", 0, glob) + 1
    lead, rest = change(field.text[:begin]), field.text[begin:]
    names = ends(re.search(r"[^]*?[/]*$", rest)[0])
    if names is None or lead.count("/") != field.text.count("/", 0, begin) or set(lead) & set("*?[") or (
            "/" in rest and not rest.startswith("**/")):
        return None
    deep = "**/" if "/" in rest or rest == "**" else ""
    return [pattern(lead + deep + name, field.without or ()) for name in names]


def recased(field, change):
    return renamed(field, change, lambda end: ["*" + change(end), "*" + end])


def swapped(field, old, new, every):
    """${x/old/new}, or ${x//old/new} if `every`, for plain texts."""
    def ends(end):
        touching = any(old.endswith(end[:n]) or old.startswith(end[-n:]) for n in range(1, len(end) + 1))
        if set(new) - {"."}:  # a changed name holds this, and any other is as it was
            return ["*" + end, "*" + new + "*" + ("" if touching or old in end else end)]
        # Without that, what is left must not be empty, `.` or `..`.
        return ["*" + end] if set(end) - {"."} and not touching and old not in end else None

    if field.has_glob() and "/" in old + new or not old:
        return None
    return renamed(field, lambda text: text.replace(old, new, -1 if every else 1), ends)


class Values:
    def value(self, name, state):
        if name in state.values:
            return state.values[name]
        if name == "PWD":
            return None if state.folders is None else frozenset(map(Field, state.folders))
        if name == "OLDPWD":
            return None if state.back is None else frozenset(map(Field, state.back))
        if name in NUMBERS:
            return frozenset([NUMBER])
        known = self.policy.environment.get(name)
        return frozenset([Field(known)]) if known else None

    def part_value(self, part, state):
        """The Fields that $x, ${x%.js}, $(...) or $$ may stand for, or None."""
        if isinstance(part, Unknown):
            return frozenset([NUMBER]) if part.source in ("$$", "$!", "$?", "$#") or part.source.startswith(
                ("$((", "${#")) else None
        if isinstance(part, Array):
            return None
        if isinstance(part, Sub):
            found = [Field("/dev/fd/63")] if part.sign == ">" else None if part.sign else self.output(
                part.script, state, "text" if part.quoted else "words")
            return None if found is None or not part.quoted and len(found) != 1 else frozenset(found)
        found = self.value(part.name, state)
        if part.name.endswith("[@]"):  # one of them; zsh counts from 1, so any
            return found and part.op and frozenset(
                field.one_at_a_time() if field.has_glob() else field for fields in found for field in fields)
        if part.op is None:
            return found
        if part.op in CASES or part.op in ("/", "//"):
            if found is None:
                return None
            found = [recased(f, CASES[part.op]) if part.op in CASES else swapped(f, *part.word, part.op == "//") for f in found]
            return None if None in found else frozenset(field for fields in found for field in fields)
        if part.op in ("?", ":?"):  # the shell stops here if there is no value
            return None if found is None else frozenset(f for f in found if f.text) or None
        words = self.expand(part.word, state)
        if any(len(way) > 1 or any(isinstance(f, Mystery) for f in way) for way in words):
            return None
        words = [way[0] if way else Field("") for way in words]
        if part.op in ("=", ":=") and part.name in state.values:
            state.values[part.name] = None  # it may have a new value from here on
        if part.op in ("-", ":-", "=", ":="):
            given = state.values.get("@[@]") if found is None and part.name in "123456789" else None
            if given is not None:  # it is known which of $1, $2 and so on there are
                place = int(part.name)
                found = frozenset(one.one_at_a_time() if one.has_glob() else one for one in (
                    fields[place - 1] if len(fields) >= place else Field("") for fields in given))
            if found is None:
                # Not set by this command. If it is not set around homebound either, the shell takes the word.
                return frozenset(words) if part.name not in state.values and part.name not in self.policy.names else None
            return frozenset(f for f in found if f.text) | (frozenset() if all(f.text for f in found) else frozenset(words))
        if found is None or len(words) != 1:
            return None
        found = [cut(f, part.op, words[0].text) for f in found]
        return None if None in found else frozenset(found)

    # ── What commands print ──

    def output(self, script, state, shape="words"):
        """The words that $(...) prints, or None if homebound does not know. See `listing`."""
        if len(script.items) != 1:
            return None
        if isinstance(script.items[0][1], Pipe):
            found = self.rewritten(script.items[0][1].stages, state)
            if found:
                return found
        node = self.last_of(script.items[0][1])
        if not isinstance(node, Simple) or not node.words or node.sets or any(
                redirect.op in (">", ">>") and redirect.target.bare() != "/dev/null" for redirect in node.redirects):
            return None
        name, ways = node.words[0].bare(), [self.expand(word, state) for word in node.words[1:]]
        form = ways[0][0][0] if name == "printf" and ways and len(ways[0]) == 1 and len(ways[0][0]) == 1 else None
        if isinstance(form, Field) and re.fullmatch(r"[^%\\*?\[]*(%0?\d*d[^%\\*?\[]*)+", form.text):
            return [pattern(re.sub(r"%0?\d*d", NUMBER.text, form.text))]
        if any(isinstance(arg, Mystery) for choices in ways for way in choices for arg in way):
            return None
        if name in ("basename", "dirname") and len(ways) < 3 and all(len(choices) < 17 for choices in ways):
            found = [self.piece_of_path(name, [arg for way in chosen for arg in way]) for chosen in itertools.product(*ways)]
            return None if None in found else found
        if any(len(choices) != 1 for choices in ways):
            return None
        args = [arg for choices in ways for arg in choices[0]]
        texts = [arg.text for arg in args]
        if name == "pwd":
            found = self.value("PWD", state)
            return None if found is None else list(found)
        if name == "mktemp":
            return self.scratch(args)
        if name == "date":
            form = [text[1:] for text in texts if text.startswith("+")]
            if len(form) != 1 or any(letter not in DATE for letter in re.findall(r"%[-_0^]?(.)", form[0])):
                return None
            return [pattern(re.sub(r"%[-_0^]?(.)", lambda match: DATE[match[1]], form[0]))]
        if name in ("uname", "whoami", "hostname", "arch") and not {"-a", "-o", "-v"} & set(texts):
            return [pattern("*")]
        if name == "nproc":
            return [NUMBER]
        if name == "realpath" and len(texts) == 1 or name == "readlink" and len(texts) == 2 and texts[0] == "-f":
            return self.real(args[-1], state)
        if name == "git" and texts[:1] == ["rev-parse"]:
            if texts[1:] == ["--show-toplevel"] and state.folders and len(state.folders) == 1:
                folder = next(iter(state.folders))
                while folder != "/":
                    if os.path.lexists(folder + "/.git"):
                        return [Field(os.path.realpath(folder))]
                    folder = os.path.dirname(folder)
            elif texts[1:] and all(re.fullmatch(r"--short(=\d+)?|HEAD", text) for text in texts[1:]):
                return [pattern("[0-9a-f]*")]
            return None
        return self.listing(node, state, shape)

    def real(self, arg, state):
        """What `realpath` prints for something that is there. For anything else it may print nothing."""
        if arg.has_glob() or arg.text.startswith("-") or not state.folders:
            return None
        found = []
        for folder in state.folders:
            try:
                place = self.place(arg.text, folder, state, core.FOLLOW)
            except core.Unclear:
                return None
            if not os.path.exists("/" + "/".join(place)) or any(core.under(gone, place) for gone in self.removed):
                return None
            found.append(Field("/" + "/".join(place)))
        return found

    def rewritten(self, stages, state):
        """What $(echo "$x" | tr A-Z a-z) and $(echo "$x" | sed 's/ /_/g') print, or None."""
        if len(stages) != 2 or not all(isinstance(stage, Simple) and stage.words and not stage.redirects for stage in stages):
            return None
        given, tool = ([word for way in stage.words for word in [self.expand(way, state)]] for stage in stages)
        if any(len(ways) != 1 or len(ways[0]) != 1 or isinstance(ways[0][0], Mystery) for ways in tool) or any(
                len(way) != 1 or isinstance(way[0], Mystery) for ways in given for way in ways):
            return None
        texts = [ways[0][0].text for ways in tool]
        if [way[0].text for way in given[0]] != ["echo"] or len(given) != 2:
            return None
        cases = {("A-Z", "a-z"): str.lower, ("[:upper:]", "[:lower:]"): str.lower,
                 ("a-z", "A-Z"): str.upper, ("[:lower:]", "[:upper:]"): str.upper}
        sets = r"(\[:(upper|lower|space):\]|[A-Za-z0-9_-]| (?!-))+"
        swap = re.fullmatch(r"s([/|,#])([\w -]+)\1([\w -]*)\1(g?)", texts[1]) if len(texts) == 2 and texts[0] == "sed" else None
        found = []
        for way in given[1]:
            if swap:
                found.append(swapped(way[0], swap[2], swap[3], bool(swap[4])))
            elif texts[0] == "tr" and tuple(texts[1:]) in cases:
                found.append(recased(way[0], cases[tuple(texts[1:])]))
            elif texts[0] == "tr" and len(texts) == 3 and "/" not in way[0].text and all(
                    re.fullmatch(sets, text) and text[0] != "-" and "--" not in text for text in texts[1:]):
                found.append([pattern("*")])
            else:
                return None
        return None if None in found else [field for fields in found for field in fields]

    @staticmethod
    def piece_of_path(name, args):
        rest = [arg for arg in args if not arg.text.startswith("-")]
        if len(rest) != len(args) or not 0 < len(rest) < 3 or not rest[0].text.rstrip("/"):
            return None
        whole = rest[0].part(0, len(rest[0].text.rstrip("/")))
        if name == "basename":
            found = cut(whole, "##", "*/")
            if len(rest) > 1 and not rest[1].has_glob():
                found = cut(found, "%", rest[1].text)
        elif "/" in whole.text:
            found = whole.part(0, whole.text.rfind("/") or 1)
        else:
            found = Field(".")
        return found

    def scratch(self, args):
        """What `mktemp` prints, with a name in place of the X's."""
        found, rest = options(args, "-p", "--suffix")
        name = rest[0].text if rest else "tmp.XXXX"
        if len(rest) > 1 or any(name not in ("-d", "-q", "-t", "-p", "--directory", "--tmpdir", "--suffix", "-dt", "-qd", "-dq")
                                for name, _ in found):
            return None
        folder = next((value.text for name, value in found if name in ("-p", "--tmpdir") and value), None)
        if folder or not rest or any(name in ("-t", "--tmpdir") for name, _ in found):
            name = (folder or self.policy.temporary) + "/" + name
        return [Field(re.sub(r"X{3,}(?!.*X{3})", "homebound", name))]

    def last_of(self, node):
        """The command whose output comes out of a pipe, if the others only sort it or leave some of it out."""
        if not isinstance(node, Pipe):
            return node
        last = None
        for stage in node.stages:
            if last is None or not self.is_filter(stage):
                last = stage
        return last

    @staticmethod
    def is_filter(node):
        words = [word.bare() or "a word" for word in node.words] if isinstance(node, Simple) else []
        if not words or words[0] not in FILTERS or any(r.op not in (">", ">&") or r.target.bare() not in ("/dev/null", "1", "2")
                                                       for r in node.redirects):
            return False
        rest = [word for word in words[1:] if not word.startswith("-")]
        if words[0].endswith("grep"):
            return len(rest) == 1 and not any(re.match(r"-[a-zA-Z]*[clLonHbrR]|--[^iv]", word) for word in words[1:])
        return words[0] == "tee" or all(re.fullmatch(r"[+-]?\d+", word) for word in rest)

    def listing(self, node, state, shape="words"):
        """The files that a command prints, as Fields for one at a time. None if homebound does not know.

        What `echo` and `cat` print is cut into "words" or "lines", or left as one "text".
        """
        if not isinstance(node, Simple) or not node.words:
            return None
        ways = [self.expand(word, state) for word in node.words]
        if any(len(way) != 1 for way in ways):
            return None
        args = [field for way in ways for field in way[0]]
        if any(isinstance(arg, Mystery) for arg in args) or not args:
            return None
        name, args = args[0].text.rsplit("/", 1)[-1], args[1:]
        if name in ("echo", "printf", "cat"):
            text = self.input(node, state)
            if not isinstance(text, Field) or shape == "words" and re.search(r"[\"'\\]", text.text):
                return None
            if shape == "text":
                return [Field(text.text.rstrip("\n"))]
            return [Field(word, (), ()) for word in (text.text.split("\n") if shape == "lines" else text.text.split()) if word]
        find = getattr(self, "list_" + name.replace("-", "_"), None)
        try:
            found = find(args, state) if find else None
        except Refuse:
            return None
        return None if found is None or len(found) > 256 else [field.one_at_a_time() for field in found]

    @staticmethod
    def below(starts, names, without=()):
        return [start.part(0, len(start.text.rstrip("/"))) + "/" + pattern("**/" + name, without)
                for start in starts or [Field(".")] for name in names]

    def list_seq(self, args, state):
        texts = [arg.text for arg in args if arg.text != "-w"]
        if not 0 < len(texts) < 4 or not all(re.fullmatch(r"-?[\d.]+", text) or text == NUMBER.text for text in texts):
            return None
        if not all(re.fullmatch(r"-?\d+", text) for text in texts):
            return [NUMBER]
        found = numbers(int(texts[0]) if len(texts) > 1 else 1, int(texts[-1]), int(texts[1]) if len(texts) == 3 else 1)
        width = max(map(len, texts)) if len(texts) < len(args) else 0
        return [NUMBER] if found is None else [Field(str(number).zfill(width)) for number in found]

    def list_find(self, args, state):
        starts, rest = [], list(args)
        while rest and not rest[0].text.startswith(("-", "(", "!")):
            starts.append(rest.pop(0))
        tests = Tests(arg.text for arg in rest)
        if (tests.names & {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-ls", "-printf", "-follow"}
                or rest and rest[0].text in ("-L", "-H", "-P", "-f")):
            return None
        found = []
        for start in starts or [Field(".")]:
            name = start.text.rstrip("/").rsplit("/", 1)[-1]
            if start.has_glob() or tests.finds(File(start.text, name, 0, None)):
                found.append(start)
            found += self.below([start], tests.patterns(), tests.left_out(start.text.rstrip("/")))
        return found

    def list_ls(self, args, state):
        found, rest = options(args)
        if any(name not in ("-1", "-d", "-t", "-r", "-S", "-v") for name, _ in found if len(name) == 2):
            return None
        if ("-d", None) in found:
            return rest or [Field(".")]
        if rest and all(arg.has_glob() for arg in rest) and not any(
                self.is_folder(one, state) for arg in rest for one in self.now(arg, state)):
            return rest
        return [pattern("*")] if len(rest) < 2 and not any(arg.has_glob() for arg in rest) else None

    def list_grep(self, args, state):
        found, rest = options(args, "-e", "-f", "-m", "-A", "-B", "-C", "-d", "-D", "--include", "--exclude", "--exclude-dir",
                              "--regexp", "--file", "--max-count", "--color")
        names = {name for name, _ in found}
        if not names & {"-l", "-L", "--files-with-matches", "--files-without-match"} or names & {
                "-R", "--dereference-recursive", "-c"}:
            return None
        starts = rest if names & {"-e", "-f", "--regexp", "--file"} else rest[1:]
        if not names & {"-r", "--recursive"}:
            return starts or None
        left_out = tuple(value.text.strip("/") for name, value in found if name == "--exclude-dir" and value)
        left_out += self.without_text(rest[0]) if starts != rest else ()
        return self.below(starts, [value.text for name, value in found if name == "--include" and value] or ["*"], left_out)

    list_egrep = list_fgrep = list_grep

    def list_rg(self, args, state):
        found, rest = options(args, "-e", "-f", "-g", "-t", "-T", "-m", "-A", "-B", "-C", "-j", "-M", "-d", "-E", "--glob",
                              "--iglob", "--type", "--type-not", "--regexp", "--file", "--max-count", "--max-depth", "--sort",
                              "--color")
        names = {name for name, _ in found}
        if names & {"-L", "--follow"} or not names & {"-l", "--files", "--files-with-matches", "--files-without-match"}:
            return None
        starts = rest if names & {"-e", "-f", "--regexp", "--file", "--files"} else rest[1:]
        hidden = "--hidden" in names or "-." in names or sum(name in ("-u", "--unrestricted") for name, _ in found) > 1
        globs = [value.text for name, value in found if name in ("-g", "--glob") and value]
        names = globs if globs and not any(re.search(r"[!/{]", glob) for glob in globs) else ["*"]
        left_out = self.without_text(rest[0]) if starts != rest else ()
        return self.below(starts, names, left_out if hidden else HIDDEN)

    def without_text(self, wanted):
        """Guarded settings files that do not hold this text, so `grep -l` does not list them."""
        found = []
        if re.fullmatch(r"[\w /:@#,=<>-]+", wanted.text):  # anything else may be a regular expression
            for guarded in self.policy.guarded:
                try:
                    with open("/" + "/".join(guarded), encoding="utf-8", errors="replace") as file:
                        if ".git" not in guarded and wanted.text.lower() not in file.read(10**6).lower():
                            found.append(guarded[-1])
                except OSError:
                    continue
        return tuple(found)

    def list_fd(self, args, state):
        found = self.fd_files(args)
        return found and self.below(found[0], [name or "*" for name in found[1]], found[3])

    list_fdfind = list_fd

    def list_git(self, args, state):
        """Paths that git prints. It never lists its own .git."""
        while len(args) > 1 and args[0].text in ("--no-pager", "-c"):
            args = args[2 if args[0].text == "-c" else 1 :]
        what, kept = args[0].text if args else None, ()
        after = next((args[i + 1 :] for i, arg in enumerate(args) if arg.text == "--"), None)
        found, rest = options(args[1:], "-x", "-X", "-e", "-f", "--exclude", "--exclude-from")
        names = {name for name, _ in found}
        if what == "ls-files" and not names & {"-s", "--stage", "-t", "-v", "--format", "-u", "--unmerged", "--eol"}:
            paths, whole = rest, not names & {"-m", "-d", "-o", "-i", "--modified", "--deleted", "--others", "--ignored"}
        elif what in ("diff", "show", "log", "diff-tree") and "--name-only" in names and "--no-index" not in names:
            paths, whole = after or [], False
        elif what == "grep" and names & {"-l", "-L", "--files-with-matches", "--name-only"}:
            paths, whole = after or [], False
            kept = self.without_text(rest[0]) if rest else ()
        else:
            return None
        without, listed = (".git",) + kept, []
        for path in paths:
            if path.text.startswith(":"):
                paths = []
                break
            glob = re.search(r"[*?\[]", path.text)
            lead = path.text[: path.text.rfind("/", 0, glob.start()) + 1] if glob else path.text  # `*` matches a `/` here
            listed += self.below([Field(lead or ".")], [path.text.rsplit("/", 1)[-1] if glob else "*"], without)
        return listed if paths else [pattern("./**" if whole else "./**/*", without)]

    # ── What a command reads ──

    def feed(self, node, before):
        """Where the standard input of a command comes from: another command, a redirect, or None."""
        for redirect in reversed(node.redirects):
            if redirect.op in ("<<", "<<-", "<<<"):
                return redirect
            if redirect.op == "<":
                part = redirect.target.parts[0] if len(redirect.target.parts) == 1 else None
                if isinstance(part, Sub) and part.sign == "<" and len(part.script.items) == 1:
                    return self.last_of(part.script.items[0][1])
                return Simple([], [], [])  # a file
        return before or self.around

    def input(self, source, state):
        """The text that comes from there, if a heredoc, a here-string, `echo` or `cat` shows it."""
        if source is None:
            return None
        if not isinstance(source, Simple):
            if getattr(source, "plain", None) is not None:
                return Field(source.plain)
            if getattr(source, "op", None) not in ("<<", "<<-", "<<<"):
                return None
            ways = self.expand(source.target, state)
            return ways[0][0] if len(ways) == 1 and len(ways[0]) == 1 else Mystery(source.target.source)
        name = source.words[0].bare() if source.words else None
        if name == "cat" and len(source.words) == 1 and source.redirects:
            return self.input(self.feed(source, None), state)
        if name not in ("echo", "printf"):
            return None
        ways = [self.expand(word, state) for word in source.words[1:]]
        fields = [field for way in ways for field in way[0]] if all(ways) else []
        if any(len(way) > 1 for way in ways) or any(isinstance(f, Mystery) or f.has_glob() for f in fields):
            return Mystery(" ".join(word.source for word in source.words[1:]))
        texts = [field.text for field in fields if field.text not in ("-n", "-e")]
        if name == "printf" and texts and re.fullmatch(r"(%s|\\n|\\0|\n|\0)+", texts[0]):
            return Field("\n".join(texts[1:]))  # `printf '%s\n' a b`
        if name == "printf" and texts and "%" in texts[0]:
            return Mystery(" ".join(word.source for word in source.words[1:]))
        return Field(re.sub(r"\\n|\\0", "\n", " ".join(texts)))
