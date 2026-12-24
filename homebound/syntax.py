"""Reads shell commands. Covers what bash and zsh have in common; anything else raises CannotRead."""

import re


class CannotRead(Exception):
    """This is shell that homebound does not understand."""


class Text:
    """Literal characters. `quoted` ones are never a glob, a brace, or a tilde."""

    def __init__(self, text, quoted):
        self.text, self.quoted = text, quoted


class Var:
    """$NAME, $1, ${NAME}, or with an operator and a word after it, ${NAME%.js}.

    `NAME[@]` is a whole array, and `@[@]` is what "$@" holds. For ${NAME/a/b} the word is the pair of plain texts.
    """

    def __init__(self, name, quoted, op=None, word=None):
        self.name, self.quoted, self.op, self.word = name, quoted, op, word


class Sub:
    """$(...), `...`, <(...) or >(...). `script` is the list inside. `sign` is "<" or ">" for the last two."""

    def __init__(self, script, quoted, sign=None):
        self.script, self.quoted, self.sign = script, quoted, sign


class Array:
    """What stands between the brackets of NAME=(...), or of NAME+=(...) if `more`."""

    def __init__(self, words, more):
        self.words, self.more = words, more


class Unknown:
    """An expansion that homebound does not work out, such as ${x//a/b} or $((1 + 1))."""

    def __init__(self, source):
        self.source = source


class Word:
    def __init__(self, parts, source):
        self.parts, self.source = parts, source

    def bare(self):
        """The text, if it is one plain unquoted run, as every keyword is."""
        if len(self.parts) == 1 and isinstance(self.parts[0], Text) and not self.parts[0].quoted:
            return self.parts[0].text
        return None


class Redirect:
    def __init__(self, op, target):
        self.op, self.target = op, target
        self.plain = None  # the text of a heredoc in which nothing is expanded


class Simple:
    def __init__(self, sets, words, redirects):
        self.sets, self.words, self.redirects = sets, words, redirects  # sets: [(name, Word or None)]


class Pipe:
    def __init__(self, stages):
        self.stages = stages


class Script:
    """Commands with what stands before each: ";", "&&" or "||". `apart` holds the ones ended by "&"."""

    def __init__(self, items):
        self.items = items  # [(join, node, in_background)]


class Shape:
    """if, while, for, case, ( ), (( )), { }, ! and functions. A `case` with a branch for all else has a name."""

    def __init__(self, kind, scripts, redirects=(), name=None, words=()):
        self.kind, self.scripts, self.redirects, self.name, self.words = kind, scripts, list(redirects), name, words


OPERATORS = ["<<<", "&>>", "<<-", ";;&", "&&", "||", ";;", ";&", "|&", "&>", ">>", ">&", ">|", "<<", "<&", "<>",
             ";", "&", "|", "(", ")", "<", ">", "\n"]
REDIRECTS = {"<<<", "&>>", "<<-", "&>", ">>", ">&", ">|", "<<", "<&", "<>", "<", ">"}
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b", "E": "\x1b", "f": "\f", "v": "\v",
           "\\": "\\", "'": "'", '"': '"', "?": "?"}
ENDS = {"then", "do", "done", "fi", "elif", "else", "esac", "}"}
PLAIN = re.compile(r"[^\s;&|()<>'\"\\$`]+")  # in a word, these mean nothing special
QUOTED = re.compile(r"[^\"\\$`]+")  # the same between double quotes
NAME = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


def is_name(text):
    return bool(text) and set(text) <= NAME and not text[0].isdigit()


class Reader:
    def __init__(self, source, depth=0):
        if depth > 20:
            raise CannotRead("it is nested too deeply")
        if "\0" in source:
            raise CannotRead("it holds a zero byte")
        self.s, self.i, self.depth = source.replace("\\\n", ""), 0, depth
        self.heredocs = []

    # ── Characters ──

    def at(self, text):
        return self.s.startswith(text, self.i)

    def blanks(self):
        while self.i < len(self.s):
            if self.s[self.i] in " \t\r":
                self.i += 1
            elif self.s[self.i] == "#":
                while self.i < len(self.s) and self.s[self.i] != "\n":
                    self.i += 1
            else:
                return

    def operator(self):
        """The operator that stands here, if one does. It is not taken."""
        self.blanks()
        for op in OPERATORS:
            if self.at(op):
                if op in ("<", ">") and self.s[self.i + 1 : self.i + 2] == "(":
                    return None
                return op
        return None

    def take(self, op):
        self.i += len(op)
        if op == "\n":
            self.read_heredocs()

    def lines(self):
        while self.operator() == "\n":
            self.take("\n")

    # ── Words ──

    def inside(self, script_end):
        """The script from here to a closing `)`, read in place so that quotes and nesting count."""
        inner = Reader("", self.depth + 1)
        inner.s, inner.i = self.s, self.i
        script = inner.script({script_end})
        inner.blanks()
        if not inner.at(script_end):
            raise CannotRead("a `%s` is missing" % script_end)
        self.i = inner.i + len(script_end)
        return script

    def balanced(self, opening, closing):
        """Skips to the closing bracket. For parts whose meaning does not matter, only their length."""
        start, level = self.i, 1
        while self.i < len(self.s):
            c = self.s[self.i]
            if c == "\\":
                self.i += 1
            elif c == "'":
                self.i = self.s.find("'", self.i + 1)
                if self.i < 0:
                    raise CannotRead("a quote is not closed")
            elif c == opening:
                level += 1
            elif c == closing:
                level -= 1
                if level == 0:
                    self.i += 1
                    return self.s[start : self.i - 1]
            self.i += 1
        raise CannotRead("a `%s` is missing" % closing)

    def sum(self):
        """Reads `(( ... ))`. If the brackets do not close together, they are subshells: goes back and gives None."""
        back = self.i
        self.i += 2
        try:
            text = self.balanced("(", ")")
        except CannotRead:
            text = None
        if text is None or not self.at(")"):
            self.i = back
            return None
        self.i += 1
        return text

    def dollar(self, quoted):
        start = self.i
        self.i += 1
        if self.at("((") and self.sum() is not None:
            return Unknown(self.s[start : self.i])
        if self.at("("):
            self.i += 1
            return Sub(self.inside(")"), quoted)
        if self.at("{"):
            self.i += 1
            body = self.balanced("{", "}")
            return self.operation(body, quoted) or Unknown(self.s[start : self.i])
        if self.at("'") and not quoted:
            return self.escaped()
        end = self.i
        if end < len(self.s) and self.s[end] in "@*#?$!-0123456789":
            self.i += 1
            if self.s[end] == "@" or self.s[end] == "*" and not quoted:
                return Var("@[@]", quoted)
            return Var(self.s[end], quoted) if self.s[end].isdigit() else Unknown(self.s[start : self.i])
        while end < len(self.s) and self.s[end] in NAME:
            end += 1
        if end == self.i:
            return Text("$", True)
        name, self.i = self.s[self.i : end], end
        return Var(name, quoted)

    def operation(self, body, quoted):
        """${NAME}, ${NAME:-word}, ${NAME%word} and the like, or None for anything harder."""
        if is_name(body) or body.isdigit():
            return Var(body, quoted)
        if body == "@":
            return Var("@[@]", quoted)
        found = re.fullmatch(r"([A-Za-z_]\w*)\[(@|\*|\d+)\]", body)
        if found and not (quoted and found[2] == "*"):
            return Var(found[1] + "[@]", quoted, "[" if found[2].isdigit() else None)
        found = re.fullmatch(r"([A-Za-z_]\w*|\d+)(\^\^?|,,?)", body)
        if found:
            return Var(found[1], quoted, found[2])
        found = re.fullmatch(r"([A-Za-z_]\w*|\d+)(//?)([^][/#%*?$`'\"\\][^][/*?$`'\"\\]*)(?:/([^/$`'\"\\&~]*))?", body)
        if found:
            return Var(found[1], quoted, found[2], (found[3], found[4] or ""))
        found = re.fullmatch(r"([A-Za-z_]\w*|\d+)(:?[-=?]|%%?|##?)(.*)", body, re.S)
        if not found or "$(" in body or "`" in body:
            return None
        inner = Reader(found[3], self.depth + 1)
        if re.search(r"[\s#;&|()<>]", found[3]):
            return None if re.search(r"[$'\"\\]", found[3]) else Var(
                found[1], quoted, found[2], Word([Text(found[3], False)], found[3]))
        try:
            return Var(found[1], quoted, found[2], inner.word() or Word([], ""))
        except CannotRead:
            return None

    def escaped(self):
        """$'...'"""
        found = re.compile(r"'((?:[^'\\]|\\.)*)'", re.S).match(self.s, self.i)
        if not found:
            raise CannotRead("a quote is not closed")
        self.i = found.end()

        def one(match):
            code = match[1]
            if code in ESCAPES:
                return ESCAPES[code]
            if code[0] in "01234567":
                return chr(int(code, 8))
            if code[0] in "xuU" and len(code) > 1:
                return chr(int(code[1:], 16))
            raise CannotRead("it uses an escape that it does not know")

        code = r"\\([0-7]{1,3}|x[0-9a-fA-F]{1,2}|u[0-9a-fA-F]{1,4}|.)"
        return Text(re.sub(code, one, found[1], flags=re.S), True)

    def backticks(self, quoted):
        end = self.i + 1
        body = ""
        while end < len(self.s) and self.s[end] != "`":
            if self.s[end] == "\\" and self.s[end + 1 : end + 2] in ("`", "\\", "$"):
                end += 1
            body += self.s[end : end + 1]
            end += 1
        if end >= len(self.s):
            raise CannotRead("a backtick is not closed")
        self.i = end + 1
        return Sub(Reader(body, self.depth + 1).whole(), quoted)

    def double(self, closing='"'):
        """The inside of double quotes, or of a heredoc if `closing` is None."""
        parts, text = [], []
        while True:
            if self.i >= len(self.s):
                if closing is None:
                    break
                raise CannotRead("a quote is not closed")
            c = self.s[self.i]
            if c == closing:
                self.i += 1
                break
            if c == "\\" and self.s[self.i + 1 : self.i + 2] in ("$", "`", '"', "\\"):
                text.append(self.s[self.i + 1])
                self.i += 2
            elif c in "$`":
                parts.append(Text("".join(text), True))
                text = []
                parts.append(self.dollar(True) if c == "$" else self.backticks(True))
            else:
                run = QUOTED.match(self.s, self.i)
                text.append(run[0] if run else c)
                self.i += len(text[-1])
        parts.append(Text("".join(text), True))
        return parts

    def word(self):
        """The word that starts here, or None if none does."""
        self.blanks()
        start, parts, text = self.i, [], []

        def flush():
            if text:
                parts.append(Text("".join(text), False))
            text.clear()

        while self.i < len(self.s):
            c = self.s[self.i]
            if c in " \t\r\n;&|)":
                break
            if c in "<>":
                if self.s[self.i + 1 : self.i + 2] == "(" and self.i == start:
                    self.i += 2
                    parts.append(Sub(self.inside(")"), False, c))
                    continue
                break
            if c == "(":
                if self.i == start:
                    break
                name = "".join(text)
                if name.endswith("=") and not parts and is_name(name[:-1].rstrip("+")):
                    self.i += 1  # name=(an array)
                    flush()
                    parts.append(self.array(name.endswith("+=")))
                    continue
                break
            if c == "'":
                end = self.s.find("'", self.i + 1)
                if end < 0:
                    raise CannotRead("a quote is not closed")
                flush()
                parts.append(Text(self.s[self.i + 1 : end], True))
                self.i = end + 1
            elif c == '"':
                flush()
                self.i += 1
                parts += self.double()
            elif c == "\\":
                flush()
                parts.append(Text(self.s[self.i + 1 : self.i + 2], True))
                self.i += 2
            elif c == "$":
                flush()
                parts.append(self.dollar(False))
            elif c == "`":
                flush()
                parts.append(self.backticks(False))
            else:
                run = PLAIN.match(self.s, self.i)
                text.append(run[0] if run else c)
                self.i += len(text[-1])
        flush()
        if self.i == start:
            return None
        return Word(parts, self.s[start : self.i])

    def array(self, more):
        """What stands between the brackets of an array, up to the closing one."""
        back, words = self.i, []
        try:
            while True:
                self.lines()
                if self.at(")"):
                    self.i += 1
                    return Array(words, more)
                word = self.word()
                if word is None or word.source.startswith("["):  # `[name]=value`
                    break
                words.append(word)
        except CannotRead:
            pass
        self.i = back
        return Unknown("(" + self.balanced("(", ")") + ")")

    def read_heredocs(self):
        waiting, self.heredocs = self.heredocs, []
        for redirect, mark, tabs, plain in waiting:
            body = []
            while True:
                if self.i >= len(self.s):
                    break
                end = self.s.find("\n", self.i)
                line = self.s[self.i : end if end >= 0 else len(self.s)]
                self.i = end + 1 if end >= 0 else len(self.s)
                if (line.lstrip("\t") if tabs else line) == mark:
                    break
                body.append(line)
            if plain:
                redirect.plain = "\n".join(body)
            else:
                redirect.target = Word(Reader("\n".join(body), self.depth + 1).double(None), "\n".join(body))

    # ── Commands ──

    def redirect(self):
        """A redirect, if one stands here, with the number before it."""
        self.blanks()
        back, end = self.i, self.i
        while end < len(self.s) and self.s[end].isdigit():
            end += 1
        if end > self.i and self.s[end : end + 1] in ("<", ">"):
            self.i = end
        op = self.operator()
        if op not in REDIRECTS:
            self.i = back
            return None
        self.i += len(op)
        if op.endswith(">") and self.at("!"):
            self.i += 1  # to zsh, `>!` is `>|`
        target = self.word()
        if target is None:
            raise CannotRead("a redirect has no target")
        found = Redirect(op, target)
        if op in ("<<", "<<-"):
            if not all(isinstance(part, Text) for part in target.parts):
                raise CannotRead("a heredoc has an odd end mark")
            mark = "".join(part.text for part in target.parts)
            found.target = Word([], "a heredoc")
            self.heredocs.append((found, mark, op == "<<-", any(part.quoted for part in target.parts)))
        return found

    def redirects(self):
        found = []
        while True:
            one = self.redirect()
            if one is None:
                return found
            found.append(one)

    def peek(self):
        back = self.i
        word = self.word() if self.operator() is None else None
        self.i = back
        return word.bare() if word else None

    def need(self, keyword):
        self.lines()
        if self.peek() != keyword:
            raise CannotRead("`%s` is missing" % keyword)
        self.word()

    def shape(self, keyword):
        self.word()
        if keyword == "{":
            body = self.script({"}"})
            self.need("}")
            return Shape("group", [body], self.redirects())
        if keyword == "if":
            scripts = []
            while True:
                scripts.append(self.script({"then"}))
                self.need("then")
                scripts.append(self.script({"elif", "else", "fi"}))
                following = self.peek()
                if following != "elif":
                    break
                self.word()
            if following == "else":
                self.word()
                scripts.append(self.script({"fi"}))
            self.need("fi")
            return Shape("if", scripts, self.redirects())
        if keyword in ("while", "until"):
            test = self.script({"do"})
            self.need("do")
            body = self.script({"done"})
            self.need("done")
            return Shape("while", [test, body], self.redirects())
        if keyword in ("for", "select"):
            if self.operator() == "(":
                name, words = self.sum(), None
                if name is None:
                    raise CannotRead("a `for` has no name")
            else:
                word = self.word()
                name, words = word.bare() if word else None, None
                if not is_name(name or ""):
                    raise CannotRead("a `for` has no name")
                self.lines()
                if self.peek() == "in":
                    self.word()
                    words = []
                    while self.operator() is None:
                        word = self.word()
                        if word is None:
                            break
                        words.append(word)
            if self.operator() == ";":
                self.take(";")
            self.need("do")
            body = self.script({"done"})
            self.need("done")
            return Shape("for", [body], self.redirects(), name, words)
        if keyword == "case":
            words = [self.word()]
            self.need("in")
            scripts, every = [], None
            self.lines()
            while self.peek() != "esac":
                if self.operator() == "(":
                    self.take("(")
                while self.operator() != ")":
                    if self.operator() == "|":
                        self.take("|")
                        continue
                    word = self.word()
                    if word is None:
                        raise CannotRead("a `case` is not closed")
                    every = "every" if word.bare() == "*" else every
                self.take(")")
                scripts.append(self.script({";;", ";&", ";;&", "esac"}))
                if self.operator() in (";;", ";&", ";;&"):
                    self.take(self.operator())
                self.lines()
            self.need("esac")
            return Shape("case", scripts, self.redirects(), every, words)
        if keyword == "function":
            word = self.word()
            if self.operator() == "(":
                self.take("(")
                if self.operator() != ")":
                    raise CannotRead("a function is written in a way it does not know")
                self.take(")")
            return self.function(word.bare() if word else None)
        raise CannotRead("it uses `%s`" % keyword)

    def function(self, name):
        if not name:
            raise CannotRead("a function has no name")
        self.lines()
        return Shape("function", [Script([(";", self.command(), False)])], (), name)

    def command(self):
        op = self.operator()
        if op == "(":
            text = self.sum() if self.at("((") else None
            if text is not None:
                return Shape("sum", [], self.redirects(), text)
            self.take("(")
            return Shape("subshell", [self.inside(")")], self.redirects())
        keyword = self.peek()
        if keyword == "[[":
            self.word()
            words = []
            while not self.at("]]"):
                self.blanks()
                if self.i >= len(self.s):
                    raise CannotRead("`]]` is missing")
                if self.s[self.i] in "()<>&|!;\n":
                    self.i += 1
                elif not self.at("]]"):
                    words.append(self.word())
            self.i += 2
            return Shape("group", [], self.redirects(), None, words)
        if keyword in ("{", "if", "while", "until", "for", "case", "function", "select", "coproc"):
            return self.shape(keyword)
        if keyword in ENDS:
            raise CannotRead("`%s` stands in an odd place" % keyword)
        sets, words, redirects = [], [], []
        while True:
            found = self.redirect()
            if found:
                redirects.append(found)
                continue
            if self.operator() is not None:
                if self.operator() == "(" and len(words) == 1 and not sets and not redirects:
                    self.take("(")
                    if self.operator() == ")":
                        self.take(")")
                        return self.function(words[0].bare())
                if self.operator() == "(":
                    raise CannotRead("a bracket stands in an odd place")
                break
            word = self.word()
            if word is None:
                break
            if not words:
                made = self.assignment(word)
                if made:
                    sets.append(made)
                    continue
            words.append(word)
        if not (sets or words or redirects):
            raise CannotRead("a command is missing")
        return Simple(sets, words, redirects)

    @staticmethod
    def assignment(word):
        head = word.parts[0] if word.parts else None
        if not isinstance(head, Text) or head.quoted or "=" not in head.text:
            return None
        name, value = head.text.split("=", 1)
        plain = name[:-1] if name.endswith("+") else name
        if "[" in plain and is_name(plain.split("[")[0]):
            return plain.split("[")[0], None
        if not is_name(plain):
            return None
        if name.endswith("+") and not isinstance(word.parts[-1], Array):
            return plain, None
        return plain, Word(([Text(value, False)] if value else []) + word.parts[1:], word.source)

    def pipe(self):
        negated = False
        while self.peek() in ("!", "time"):
            negated ^= self.word().bare() == "!"
            if self.peek() == "-p":
                self.word()
        stages = [self.command()]
        while self.operator() in ("|", "|&"):
            self.take(self.operator())
            self.lines()
            stages.append(self.command())
        node = stages[0] if len(stages) == 1 else Pipe(stages)
        return Shape("not", [Script([(";", node, False)])]) if negated else node

    def script(self, until=()):
        """Commands up to the end, or to one of `until`, which is left in place."""
        items, join = [], ";"
        while True:
            self.lines()
            op = self.operator()
            if op in until or (op is None and self.peek() in until):
                break
            self.blanks()
            if self.i >= len(self.s):
                if join != ";":
                    raise CannotRead("a command is missing")
                break
            node = self.pipe()
            op = self.operator()
            items.append((join, node, op == "&"))
            join = ";"
            if op in ("&&", "||"):
                self.take(op)
                join = op
            elif op in (";", "&", "\n"):
                self.take(op)
            elif op in until or self.i >= len(self.s) or (op is None and self.peek() in until):
                break
            else:
                raise CannotRead("`%s` stands in an odd place" % (op or self.s[self.i : self.i + 10]))
        return Script(items)

    def whole(self):
        found = self.script()
        self.blanks()
        if self.i < len(self.s):
            raise CannotRead("`%s` stands in an odd place" % self.s[self.i])
        if self.heredocs:
            self.read_heredocs()
        return found


def read(source):
    return Reader(source).whole()
