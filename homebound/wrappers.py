"""Commands that run another command: `sudo -u ann env A=1 rm x` is `rm x`."""

import re
import shlex

from .parts import Field, Mystery, Refuse

WRAPPERS = {  # with their options that take a value
    "noglob": (), "repeat": (), "nocorrect": (), "eatmydata": (), "rlwrap": (), "sshpass": ("-p", "-f", "-d", "-P"),
    "linux32": (), "linux64": (), "setarch": (), "torsocks": (), "torify": (), "dbus-run-session": (),
    "proxychains": ("-f",), "proxychains4": ("-f",), "ssh-agent": ("-a", "-E", "-t"), "xcrun": ("--sdk", "--toolchain"),
    "systemd-inhibit": (), "faketime": ("-f",), "chroot": ("--userspec", "--groups"), "dotenvx": ("-f", "--env-file"),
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
    "systemd-run": ("-p", "-u", "-E", "-H", "-M", "--unit", "--property", "--setenv", "--description", "--slice",
                    "--working-directory"),
    "watchexec": ("-w", "-e", "-i", "-s", "-d", "--watch", "--exts", "--ignore", "--signal", "--debounce"),
    "npx": ("-p", "--package", "--prefix", "--cache", "-w", "--workspace"), "bunx": ("-p", "--package"),
    "pnpx": (), "shx": (), "cross-env": (), "cross-env-shell": (),
    "dotenv": ("-e", "-v", "-f"), "ts": ("-L", "-N", "-D", "-W"), "nsenter": ("-t", "-S", "-G", "--target", "--setuid", "--setgid"),
    "retry": ("-t", "-d", "-m", "-s", "--times", "--delay", "--until", "--while"), "sem": ("-j", "--id", "--jobs"),
    "timeout": ("-s", "-k", "--signal", "--kill-after"), "gtimeout": ("-s", "-k", "--signal", "--kill-after"),
    "env": ("-u", "--unset", "-C", "--chdir", "-S", "--split-string"),
}
FOLDERS = {  # their options that name the folder to run in. Those of package managers may or may not do that.
    "env": ("-C", "--chdir"), "sudo": ("-D", "--chdir"), "systemd-run": ("--working-directory",), "unshare": ("--wd",),
    "uv": ("--directory",), "poetry": ("-C", "--directory"), "conda": ("--cwd",), "mamba": ("--cwd",)}
FOUND = ("writes", "folders", "sets", "projects")  # what `unwrap` finds on the way
OUTPUTS = {"time": ("-o", "--output"), "strace": ("-o", "--output"), "ltrace": ("-o", "--output"), "perf": ("-o", "--output")}
RUNS = {  # the same for wrappers of two words
    ("npm", "exec"): ("-w", "--workspace", "--package"), ("npm", "x"): ("-w", "--workspace", "--package"),
    ("pnpm", "exec"): (), ("pnpm", "dlx"): ("--package",), ("yarn", "exec"): (), ("yarn", "dlx"): ("-p", "--package"),
    ("bun", "x"): (), ("uv", "run"): ("--with", "-p", "--python", "--extra", "--group", "--package", "--project",
                                      "--env-file", "-m", "--module", "--directory"),
    ("poetry", "run"): (), ("pipenv", "run"): (), ("pdm", "run"): (), ("bundle", "exec"): (), ("rbenv", "exec"): (),
    ("pyenv", "exec"): (), ("asdf", "exec"): (), ("conda", "run"): ("-n", "-p", "--name", "--prefix", "--cwd"),
    ("mamba", "run"): ("-n", "-p", "--name", "--prefix", "--cwd"), ("perf", "stat"): ("-e", "-o", "-r", "--output"),
    ("perf", "record"): ("-e", "-o", "-F", "--output"), ("direnv", "exec"): (), ("op", "run"): (), ("doppler", "run"): (),
    ("mise", "exec"): (), ("aws-vault", "exec"): (), ("hatch", "run"): (), ("pixi", "run"): ("-e", "--environment"),
    ("rye", "run"): (), ("dotenvx", "run"): ("-f", "--env-file", "-e", "--env"), ("volta", "run"): ("--node", "--npm", "--yarn"), ("fnm", "exec"): ("--using",), ("infisical", "run"): (),
}
FETCHED = ("npx", "bunx", "pnpx", "npm", "pnpm", "yarn", "bun")  # these may name a version: `npx rimraf@5`
PACKAGED = {"rimraf", "del", "del-cli", "trash", "shx", "cross-env"}  # `yarn rimraf x` runs these without a word between
MANAGERS = {"npm": ("--prefix", "-C", "-w", "--workspace"), "pnpm": ("-C", "--dir", "--filter", "-F"), "yarn": ("--cwd",),
            "bun": ("--cwd", "--filter"), "uv": ("--directory", "--project", "--config-file"),
            "poetry": ("-C", "--directory", "-P", "--project"), "pdm": ("-p", "--project"), "bundle": ("--gemfile",),
            "hatch": ("-p", "--project", "-e", "--env")}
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


def manager(name, args, seen):
    """`pnpm --filter web exec` is `pnpm exec`, and `yarn rimraf` is `yarn exec rimraf`."""
    found, rest = take_options(name, args[1:], MANAGERS[name])
    word = texts(rest[:1])
    if name in FETCHED and word == ["run"] and texts(rest[1:2])[:1] and texts(rest[1:2])[0] in PACKAGED:
        rest = rest[1:]
    elif not word or (name, word[0]) not in RUNS and not (word[0] in PACKAGED and name in FETCHED and name != "npm"):
        return args
    for option, value in found:
        if value and option in FOLDERS.get(name, ("-C", "--dir", "--cwd", "--prefix")):
            seen["folders"].append((value, name in FOLDERS))
        elif value and option == "--project":
            seen["projects"].append(value)
    return [args[0]] + ([] if (name, word[0]) in RUNS else [Field("exec")]) + rest


def unwrap(args, seen=None):
    """The command inside. What the wrappers do beside running it is added to `seen`, a list for each name in FOUND:
    the files that they write, as in `time -o FILE`, the folders that they go to, the variables that they set, and the
    projects that they prepare first, as `uv run --project FOLDER` does."""
    args, given_seen = list(args), seen is not None
    seen = seen if given_seen else {kind: [] for kind in FOUND}
    while args and isinstance(args[0], Field):
        name = plain_name(args[0].text)
        if name in MANAGERS:
            args = manager(name, args, seen)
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
        seen["folders"] += [(value, True) for option, value in found if option in FOLDERS.get(name, ()) and value]
        seen["projects"] += [value for option, value in found if name == "uv" and option == "--project" and value]
        seen["writes"] += [value for option, value in found if option in OUTPUTS.get(name, ()) and value]
        split = [value for option, value in found if name == "env" and option in ("-S", "--split-string") and value]
        if split:  # env cuts this text into words, much as a shell does
            words = split + rest
            body = " ".join(arg.source if isinstance(arg, Mystery) else arg.text if arg is split[0] else shlex.quote(arg.text)
                            for arg in words)
            args = [Field("bash"), Field("-c"), Mystery(body) if any(isinstance(arg, Mystery) for arg in words) else Field(body)]
            break
        if name in ("env", "sudo", "cross-env", "cross-env-shell", "doas"):
            while rest and re.match(r"\w+=", rest[0].source if isinstance(rest[0], Mystery) else rest[0].text):
                variable, value = (rest[0].source if isinstance(rest[0], Mystery) else rest[0].text).split("=", 1)
                seen["sets"].append((variable, Mystery(value) if isinstance(rest[0], Mystery) else Field(value)))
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
        if name in ("timeout", "gtimeout", "chrt", "faketime", "chroot", "repeat", "setarch") or (
                name == "taskset" and not given & {"-c", "--cpu-list"}):
            rest = rest[1:]
        if name in FETCHED:
            call = [value for option, value in found if option in ("-c", "--call")]
            if call:
                return [Field("bash"), Field("-c"), call[-1] or (rest or [Field("")])[0]]
            if rest and isinstance(rest[0], Field):
                rest[0] = Field(re.sub(r"(?<=.)@.*", "", rest[0].text))
        args = rest
    if seen["folders"] and not given_seen:
        raise Refuse("homebound does not follow a command that goes to another folder here. Use `cd folder && ...`.")
    return args
