"""What the other files share: the arguments of a command, and the way to say no."""

import re


class Refuse(Exception):
    """The answer is no. The text says why, for the agent to read."""


class Field:
    """One argument after expansion. `active` holds the positions of characters that can start a glob.

    A glob in a loop variable, or in what a command such as `find` or `date` prints, stands for one name at a time.
    Then `without` is not None, and holds names that are not part of any of those paths, such as `.git`.
    """

    def __init__(self, text, active=frozenset(), without=None):
        self.text, self.active = text, frozenset(i for i in active if 0 <= i < len(text))
        self.without = without

    def __eq__(self, other):
        return isinstance(other, Field) and self.key() == other.key()

    def __hash__(self):
        return hash(self.key())

    def key(self):
        return self.text, self.active, self.without

    def __add__(self, more):
        more = more if isinstance(more, Field) else Field(more)
        without = self.without if more.without is None else (self.without or ()) + more.without
        return Field(self.text + more.text, self.active | {i + len(self.text) for i in more.active}, without)

    def part(self, start=0, end=None):
        """A piece of the text, with its globs."""
        return Field(self.text[start:end], (i - start for i in self.active), self.without)

    def has_glob(self):
        return any(self.text[i] in "*?[" for i in self.active)

    def one_at_a_time(self):
        return Field(self.text, self.active, self.without or ())


def pattern(text, without=()):
    """A glob that stands for one name at a time."""
    return Field(text, (i for i, c in enumerate(text) if c in "*?["), without)


NUMBER = pattern("[0-9-]*")


class Mystery:
    """An argument whose value homebound does not know."""

    def __init__(self, source):
        self.source = source


def unknown_option(arg, valued=()):
    """`--output=$X` and `-o$X` are options too: the name and what is unknown. None for anything else."""
    given = re.match(r"(--[\w-]+)=(.+)|(-\w)(.+)", arg.source, re.S) if isinstance(arg, Mystery) else None
    if given and given[1]:
        return given[1], Mystery(given[2])
    return (given[3], Mystery(given[4])) if given and given[3] in valued else None


def options(args, *valued):
    """Splits arguments into options and the rest. `valued` options take the next argument."""
    found, rest, args = [], [], list(args)
    while args:
        arg = args.pop(0)
        known = unknown_option(arg, valued)
        if known:
            found.append(known)
        elif isinstance(arg, Mystery) or not arg.text.startswith("-") or arg.text == "-":
            rest.append(arg)
        elif arg.text == "--":
            return found, rest + args
        elif arg.text.startswith("--"):
            name, _, value = arg.text.partition("=")
            if len(name) > 4 and name not in valued:  # GNU programs take `--target` for --target-directory
                name = min((whole for whole in valued if whole.startswith(name)), key=len, default=name)
            if value:
                found.append((name, Field(value)))
            else:
                found.append((name, args.pop(0) if name in valued and args else None))
        else:
            letters = arg.text[1:]
            for place, letter in enumerate(letters):
                if "-" + letter in valued:
                    after = letters[place + 1 :]
                    found.append(("-" + letter, Field(after) if after else args.pop(0) if args else None))
                    break
                found.append(("-" + letter, None))
            if len(letters) > 1:
                found.append((arg.text, None))
    return found, rest


def options_first(args, *valued):
    """As `options`, for a program that runs another command: the options end at the first plain argument."""
    end = 0
    while end < len(args) and isinstance(args[end], Field) and args[end].text.startswith("-") and args[end].text != "-":
        text, end = args[end].text, end + 1
        if text == "--":
            break
        end += text in valued
    return options(args[:end], *valued)[0], list(args[end:])


def in_folder(folder, name):
    return folder.part(0, len(folder.text.rstrip("/"))) + "/" + name


def fill(arg, slot, field):
    """What `xargs -I slot` makes of an argument."""
    if isinstance(arg, Mystery) or slot not in arg.text:
        return arg
    if isinstance(field, Mystery):
        return Mystery(arg.text)
    pieces, found = arg.text.split(slot), Field("")
    for piece in pieces[:-1]:
        found = found + piece + field
    return found + pieces[-1]


class Known(dict):
    """Variable -> the Fields it may hold, or None if unknown. `NAME[@]` holds a whole array, as a tuple of Fields.

    A new value for NAME makes the array of that name unknown, until it is set as well.
    """

    def __setitem__(self, name, value):
        super().__setitem__(name, value)
        if name + "[@]" in self:
            super().__setitem__(name + "[@]", None)


def with_arguments(state, given):
    """Sets $0, $1, "$@" and so on. Those that are not given are unknown."""
    state.values["@[@]"] = frozenset([tuple(given[1:])]) if given and all(isinstance(arg, Field) for arg in given[1:]) else None
    for place in range(10):
        known = place < len(given) and isinstance(given[place], Field)
        state.values[str(place)] = frozenset([given[place].one_at_a_time() if given[place].has_glob() else given[place]]
                                             ) if known else None
    return state
