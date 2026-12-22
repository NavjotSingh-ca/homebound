"""Reads the tests of a `find` command, to see for which files it comes to its -exec or -delete.

The answer to a test is a set: {True}, {False}, or both for a test that homebound does not work out.
"""

import fnmatch
import os
import re

NO, YES, PERHAPS = frozenset([False]), frozenset([True]), frozenset([False, True])
ACTIONS = ("-exec", "-execdir", "-ok", "-okdir")
ONE = {"-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex", "-type", "-xtype", "-mtime",
       "-mmin", "-atime", "-amin", "-ctime", "-cmin", "-size", "-anewer", "-cnewer", "-user", "-group", "-perm", "-maxdepth",
       "-mindepth", "-printf", "-fprint", "-fprint0", "-fls", "-links", "-inum", "-samefile", "-uid", "-gid", "-fstype",
       "-regextype", "-lname", "-ilname", "-used", "-context", "-flags"}
# These say little about which files are found, so a command with no other test is meant for all of them.
WIDE = {"-type", "-maxdepth", "-mindepth", "-depth", "-d", "-print", "-print0", "-delete", "-xdev", "-mount", "-ls", "-true",
        "-prune", "-regextype", "-daystart", "-noleaf", "-warn", "-nowarn", "-printf", "-fprint", "-fprintf"} | set(ACTIONS)


class File:
    """One file that `find` may come to. `path` is written as `find` prints it."""

    def __init__(self, path, name, depth, kind, empty=PERHAPS):
        self.path, self.name, self.depth, self.kind, self.empty = path, name, depth, kind, empty
        self.reached, self.pruned = set(), False


class Tests:
    """The tests and actions of one `find`, as a tree: (kind, parts) or ("test", name, value, place)."""

    def __init__(self, texts, modern=False):
        self.texts, self.at, self.names, self.modern = list(texts), 0, set(), modern  # `modern`: how -regex is written
        self.limits = {"-mindepth": 0, "-maxdepth": 10**9}
        self.tree = self.either()
        while self.at < len(self.texts):  # a `,` or something odd: what comes after it is looked at as well
            self.at += 1
            self.tree = ("all", [self.tree, self.either()])
        self.deep = bool({"-delete", "-depth", "-d"} & self.names)

    def peek(self):
        return self.texts[self.at] if self.at < len(self.texts) else None

    def take(self):
        self.at += 1
        return self.texts[self.at - 1] if self.at <= len(self.texts) else ""

    def either(self):
        parts = [self.both()]
        while self.peek() in ("-o", "-or"):
            self.take()
            parts.append(self.both())
        return parts[0] if len(parts) == 1 else ("or", parts)

    def both(self):
        parts = []
        while self.peek() not in (None, "-o", "-or", ",", ")"):
            if self.peek() in ("-a", "-and"):
                self.take()
            else:
                parts.append(self.one())
        return ("and", parts)

    def one(self):
        place, name = self.at, self.take()
        if name in ("!", "-not"):
            return ("not", [self.one()])
        if name == "(":
            inner = self.either()
            while self.peek() == ",":
                self.take()
                inner = ("all", [inner, self.either()])
            self.take()
            return inner
        self.names.add(name)
        value = None
        if name in ACTIONS:
            while self.peek() is not None and self.take() != ";":
                if self.texts[self.at - 2 : self.at] == ["{}", "+"]:
                    break
        elif name in ONE or name.startswith("-newer") or name == "-depth" and (self.peek() or "").isdigit():
            value = self.take()
        elif name == "-fprintf":
            self.at += 2
        if name in self.limits and (value or "").isdigit():
            self.limits[name] = int(value)
        return ("test", name, value, place)

    # ── Questions ──

    def narrow(self):
        return bool(self.names - WIDE)

    def look(self, file):
        """Fills in file.reached, the places of the actions that find may come to for this file, and file.pruned."""
        if self.limits["-mindepth"] <= file.depth <= self.limits["-maxdepth"]:
            self.ask(self.tree, file, True)
        file.pruned = file.pruned and not self.deep or file.depth >= self.limits["-maxdepth"]

    def finds(self, file, action=None):
        """May this file be found, or come to this action?"""
        if not self.limits["-mindepth"] <= file.depth <= self.limits["-maxdepth"]:
            return False
        answers = self.ask(self.tree, file, True)
        return True in answers if action is None else action in file.reached

    def reaches_links(self, action):
        """Can this action be handed a link at all?"""
        link = File(None, None, 1, "l")
        self.ask(self.tree, link, True)
        return action in link.reached

    def ask(self, node, file, sure):
        """What this part of the tree answers. `sure` says that find certainly comes to it."""
        if node[0] == "test":
            return self.test(node, file, sure)
        if node[0] == "not":
            return frozenset(not answer for answer in self.ask(node[1][0], file, sure))
        answers = NO if node[0] == "or" else YES
        for part in node[1]:
            if node[0] == "all":
                answers = self.ask(part, file, sure)
            elif node[0] == "or" and False in answers:
                more = self.ask(part, file, sure and answers == NO)
                answers = answers - NO | more
            elif node[0] == "and" and True in answers:
                more = self.ask(part, file, sure and answers == YES)
                answers = answers - YES | more
        return answers

    def test(self, node, file, sure):
        _, name, value, place = node
        if name == "-delete" or name in ACTIONS or name.startswith("-print") or name.startswith("-fprint"):
            file.reached.add(place)
            return PERHAPS if name == "-delete" or name in ACTIONS else YES
        if name == "-prune":
            file.pruned = file.pruned or sure
            return YES
        if name in self.limits or name in ("-true", "-depth", "-d", "-xdev", "-mount", "-noleaf", "-warn", "-nowarn",
                                           "-daystart", "-regextype"):
            return YES
        if name == "-false":
            return NO
        if name == "-empty":
            return file.empty
        if name == "-type" and file.kind:
            return YES if file.kind in value.split(",") else NO
        if name in ("-name", "-iname") and file.name is not None:
            return like(file.name, value, name == "-iname")
        if name in ("-path", "-ipath", "-wholename", "-iwholename") and file.path is not None:
            return like(file.path, value, name.startswith("-i"))
        if name in ("-regex", "-iregex") and file.path is not None:
            return self.regex(file.path, value, name == "-iregex")
        return PERHAPS

    def regex(self, path, value, any_case):
        if "-regextype" not in self.names and not self.modern:  # the old way, in which `\(` groups and `(` does not
            value = re.sub(r"\\?[()|]", lambda match: match[0][1:] or "\\" + match[0], value)
        try:
            return YES if re.fullmatch(value, path, re.I if any_case else 0) else NO
        except re.error:
            return PERHAPS

    # ── The files that it finds, as patterns ──

    def patterns(self):
        """Patterns for the names of what is found. They may stand for more than that, never for less."""
        for part in self.tree[1] if self.tree[0] == "and" else [self.tree]:
            tests = part[1] if part[0] == "or" else [part]
            tests = [test[1][0] if test[0] == "and" and len(test[1]) == 1 else test for test in tests]
            if all(test[0] == "test" and test[1] == "-name" for test in tests):
                return [plain_glob(test[2]) for test in tests]
        return ["*"]

    def left_out(self, start):
        """Names of folders that `-not -path './NAME/*'` keeps out."""
        found = []
        for part in self.tree[1] if self.tree[0] == "and" else [self.tree]:
            test = part[1][0] if part[0] == "not" else ("",)
            if test[0] == "test" and test[1] in ("-path", "-wholename"):
                name = plain_glob(test[2])[:-2].rsplit("/", 1)[-1]
                if plain_glob(test[2]) in ("*/%s/*" % name, "%s/%s/*" % (start, name)) and not set("*?[") & set(name):
                    found.append(name)
        return tuple(found)


def plain_glob(pattern):
    """`\\.git` is `.git`."""
    return re.sub(r"\\(.)", lambda match: "[%s]" % match[1] if match[1] in "*?[" else match[1], pattern)


def like(text, pattern, any_case):
    pattern = plain_glob(pattern).replace("[^", "[!")
    if any_case:
        text, pattern = text.lower(), pattern.lower()
    return YES if fnmatch.fnmatchcase(text, pattern) else NO


def file_at(start, top, place):
    """The File at a place, for a `find START` that starts at the place `top`."""
    full, rest = "/" + "/".join(place), place[len(top) :]
    kind = "l" if os.path.islink(full) else "d" if os.path.isdir(full) else "f" if os.path.exists(full) else None
    path = start.rstrip("/") + "/" + "/".join(rest) if rest else start
    return File(path, rest[-1] if rest else os.path.basename(start.rstrip("/")) or start, len(rest), kind)


def files_below(start, top, spot, limit):
    """The file at `spot`, all below it, and the folders between it and `top`, where `find START` starts: each as a
    File, the deepest first. Raises OverflowError if there are too many."""
    found = []

    def add(full, kind):
        rest = os.path.relpath(full, top)
        path = start if rest == "." else start.rstrip("/") + "/" + rest
        name = os.path.basename(start.rstrip("/")) or start if rest == "." else os.path.basename(rest)
        found.append((full, File(path, name, 0 if rest == "." else rest.count("/") + 1, kind)))
        if len(found) > limit:
            raise OverflowError

    if os.path.isdir(spot) and not os.path.islink(spot):
        for at, folders, files in os.walk(spot, topdown=False):
            for name in files + [name for name in folders if os.path.islink(os.path.join(at, name))]:
                add(os.path.join(at, name), "l" if os.path.islink(os.path.join(at, name)) else "f")
            add(at, "d")
    else:
        add(spot, "l" if os.path.islink(spot) else "f")
    while spot != top:
        spot = os.path.dirname(spot)
        add(spot, "d")
    return found
