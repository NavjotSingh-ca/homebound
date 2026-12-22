"""Commands that run another command: `sudo -u ann env A=1 rm x` is `rm x`."""

import re
import shlex

from .parts import Field, Mystery, Refuse

WRAPPERS = {  # with their options that take a value
    "sudo": ("-u", "-g", "-h", "-p", "-C", "-T", "-U", "-D", "-R", "-r", "-t", "--user", "--group", "--prompt", "--host",
             "--close-from", "--chdir"),
    "doas": ("-u", "-C"), "pkexec": ("--user",), "command": (), "builtin": (), "exec": ("-a",), "nohup": (), "setsid": (),
    "caffeinate": ("-t", "-w"), "nice": ("-n", "--adjustment"), "ionice": ("-c", "-n", "-p", "--class", "--classdata"),
    "stdbuf": ("-i", "-o", "-e", "--input", "--output", "--error"), "time": ("-f", "-o", "--format", "--output"),
    "busybox": (), "toybox": (), "chronic": (), "unbuffer": (), "arch": ("-arch",), "fakeroot": ("-l", "-s", "-i", "-b"),
    "strace": ("-o", "-e", "-p", "-s", "-a", "-u", "-E", "-P", "-I", "-O", "-S", "--output"),
    "ltrace": ("-o", "-e", "-p", "-s", "-a", "-u", "--output"), "valgrind": (), "firejail": (),
    "unshare": ("-S", "-G", "-R", "-w", "--root", "--wd"), "numactl": ("-N", "-m", "-C", "-i", "-p"), "prlimit": (),
    "chrt": ("-T", "-P", "-D"), "taskset": ("-c", "--cpu-list"), "xvfb-run": ("-e", "-f", "-n", "-p", "-s"),
    "systemd-run": ("-p", "-u", "-E", "-H", "-M", "--unit", "--property", "--setenv", "--description", "--slice"),
    "entr": (), "watchexec": ("-w", "-e", "-i", "-s", "-d", "--watch", "--exts", "--ignore", "--signal", "--debounce"),
    "npx": ("-p", "--package"), "bunx": ("-p", "--package"), "pnpx": (), "shx": (), "cross-env": (), "cross-env-shell": (),
    "dotenv": ("-e", "-v", "-f"),
    "timeout": ("-s", "-k", "--signal", "--kill-after"), "gtimeout": ("-s", "-k", "--signal", "--kill-after"),
    "env": ("-u", "--unset"),
}
OUTPUTS = {"time": ("-o", "--output"), "strace": ("-o", "--output"), "ltrace": ("-o", "--output"), "perf": ("-o", "--output")}
RUNS = {  # the same for wrappers of two words
    ("npm", "exec"): ("-w", "--workspace", "--package"), ("npm", "x"): ("-w", "--workspace", "--package"),
    ("pnpm", "exec"): (), ("pnpm", "dlx"): ("--package",), ("yarn", "exec"): (), ("yarn", "dlx"): ("-p", "--package"),
    ("bun", "x"): (), ("uv", "run"): ("--with", "-p", "--python", "--extra", "--group", "--package", "--project",
                                      "--env-file", "-m", "--module"),
    ("poetry", "run"): (), ("pipenv", "run"): (), ("pdm", "run"): (), ("bundle", "exec"): (), ("rbenv", "exec"): (),
    ("pyenv", "exec"): (), ("asdf", "exec"): (), ("conda", "run"): ("-n", "-p", "--name", "--prefix"),
    ("mamba", "run"): ("-n", "-p", "--name", "--prefix"), ("perf", "stat"): ("-e", "-o", "-r", "--output"),
    ("perf", "record"): ("-e", "-o", "-F", "--output"), ("direnv", "exec"): (), ("op", "run"): (), ("doppler", "run"): (),
    ("mise", "exec"): (), ("aws-vault", "exec"): (),
}
FETCHED = ("npx", "bunx", "pnpx", "npm", "pnpm", "yarn", "bun")  # these may name a version: `npx rimraf@5`
PACKAGED = {"rimraf", "del", "del-cli", "trash", "shx", "cross-env"}  # `yarn rimraf x` runs these without a word between
MANAGERS = {"npm": ("--prefix", "-C", "-w", "--workspace"), "pnpm": ("-C", "--dir", "--filter", "-F"), "yarn": ("--cwd",),
            "bun": ("--cwd", "--filter")}
GNU = set("rm mv cp ln find sed awk tar sort split csplit truncate touch chmod chown chgrp mkdir rmdir tee dd shred install "
          "unlink xargs mkfifo mknod nice env stdbuf timeout uniq".split())  # Homebrew installs these as `grm` and so on


def plain_name(text):
    name = text.rsplit("/", 1)[-1]
    return name[1:] if name[:1] == "g" and name[1:] in GNU else name


def texts(args):
    return [arg.text if isinstance(arg, Field) else None for arg in args]


def take_options(name, rest, valued):
    """The options at the front, as pairs, and what comes after them. `-nu ann` is `-n -u ann`."""
    found = []
    while rest and isinstance(rest[0], Field) and rest[0].text.startswith("-"):
        option, rest = rest[0].text, rest[1:]
        if option == "--":
            break
        if option.startswith("--") or option in valued:
            option, given, value = option.partition("=")
            value = Field(value) if given else None
            if not given and option in valued and rest:
                value, rest = rest[0], rest[1:]
            found.append((option, value))
            continue
        for place, letter in enumerate(option[1:], 2):
            if "-" + letter not in valued:
                found.append(("-" + letter, None))
                continue
            value = Field(option[place:]) if option[place:] else rest[0] if rest else None
            rest = rest if option[place:] else rest[1:]
            found.append(("-" + letter, value))
            break
    return found, rest


def manager(name, args):
    """`pnpm --filter web exec` is `pnpm exec`, and `yarn rimraf` is `yarn exec rimraf`."""
    found, rest = take_options(name, args[1:], MANAGERS[name])
    word = texts(rest[:1])
    if word == ["run"] and texts(rest[1:2])[:1] and texts(rest[1:2])[0] in PACKAGED:
        rest = rest[1:]
    elif not word or (name, word[0]) not in RUNS and not (word[0] in PACKAGED and name != "npm"):
        return args
    if any(option in ("-C", "--dir", "--cwd", "--prefix") for option, _ in found):
        raise Refuse("homebound does not follow `%s` with another folder. Use `cd folder && ...`." % name)
    return [args[0]] + ([] if (name, word[0]) in RUNS else [Field("exec")]) + rest


def unwrap(args, writes=None):
    """The command inside. The files that the wrappers write, as in `time -o FILE`, are added to `writes`."""
    args = list(args)
    while args and isinstance(args[0], Field):
        name = plain_name(args[0].text)
        if name in MANAGERS:
            args = manager(name, args)
        two = (name, texts(args[1:2])[0]) if len(args) > 1 else None
        if two in RUNS:
            valued, rest = RUNS[two], args[2:]
            if name in ("mise", "aws-vault", "op", "doppler") and "--" in texts(rest):
                rest = rest[texts(rest).index("--") :]
            elif name == "direnv":
                rest = rest[1:]
        elif name in WRAPPERS:
            valued, rest = WRAPPERS[name], args[1:]
        else:
            break
        found, rest = take_options(name, rest, valued)
        given = {option for option, _ in found}
        if name in ("sudo", "env") and given & {"-D", "--chdir", "-C"} and not (name == "sudo" and "-C" in given) or (
                name == "env" and given & {"-S", "--split-string"}):
            raise Refuse("homebound does not follow `%s %s`. Use `cd folder && ...`." % (name, " ".join(sorted(given))))
        if writes is not None:
            writes += [value for option, value in found if option in OUTPUTS.get(name, ()) and value]
        if name in ("env", "sudo", "cross-env", "cross-env-shell"):
            while rest and (isinstance(rest[0], Field) and re.match(r"\w+=", rest[0].text)
                            or isinstance(rest[0], Mystery) and re.match(r"\w+=", rest[0].source)):
                rest = rest[1:]
        if name == "sudo" and given & {"-s", "-i", "--shell", "--login"}:
            login = [Field("-l")] if given & {"-i", "--login"} else []
            if not rest:
                return [Field("bash")]
            if any(isinstance(arg, Mystery) for arg in rest):
                body = Mystery(" ".join(arg.source if isinstance(arg, Mystery) else arg.text for arg in rest))
            else:
                body = Field(" ".join(map(shlex.quote, texts(rest))))
            return [Field("su")] + login + [Field("-c"), body]
        if name in ("timeout", "gtimeout", "chrt") or name == "taskset" and not given & {"-c", "--cpu-list"}:
            rest = rest[1:]
        if name in FETCHED:
            call = [value for option, value in found if option in ("-c", "--call")]
            if call:
                return [Field("bash"), Field("-c"), call[-1] or (rest or [Field("")])[0]]
            if rest and isinstance(rest[0], Field):
                rest[0] = Field(re.sub(r"(?<=.)@.*", "", rest[0].text))
        args = rest
    return args
