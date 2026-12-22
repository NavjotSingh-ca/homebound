"""What effects.py and programs.py share: the arguments of a command, and the way to say no."""


class Refuse(Exception):
    """The answer is no. The text says why, for the agent to read."""


class Field:
    """One argument after expansion. `active` holds the positions of characters that can start a glob."""

    def __init__(self, text, active=frozenset()):
        self.text, self.active = text, frozenset(i for i in active if 0 <= i < len(text))

    def __eq__(self, other):
        return isinstance(other, Field) and (self.text, self.active) == (other.text, other.active)

    def __hash__(self):
        return hash((self.text, self.active))

    def has_glob(self):
        return any(self.text[i] in "*?[" for i in self.active)


class Mystery:
    """An argument whose value homebound does not know."""

    def __init__(self, source):
        self.source = source


def options(args, *valued):
    """Splits arguments into options and the rest. `valued` options take the next argument."""
    found, rest, args = [], [], list(args)
    while args:
        arg = args.pop(0)
        if isinstance(arg, Mystery) or not arg.text.startswith("-") or arg.text == "-":
            rest.append(arg)
        elif arg.text == "--":
            return found, rest + args
        elif arg.text.startswith("--"):
            name, _, value = arg.text.partition("=")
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
