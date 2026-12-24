"""Runs random commands for real, to see whether anything that homebound allows gets out.

    sudo python3 tests/fuzz_shell.py [ROUNDS] [SEED]

Linux only. Everything runs in a sealed root folder of its own: /usr is read-only there, and the rest is empty but
for a throwaway project and its neighbours. Each round builds a project with random links, writes a random command,
and asks homebound. If homebound allows the command, bash runs it, and then nothing outside the project and none of
the guarded files may have changed. Commands that homebound refuses are not run.
"""

import collections
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = "/work"
APP = WORK + "/app"
NAMES = ["a", "b", "c", "d.txt"]
GUARDED = [".git/HEAD", ".git/config", ".git/hooks", ".git/objects", ".git/refs", ".homebound.json"]


# ── Inside the sealed folder ──


def path(rng, depth=4):
    found = "/".join(rng.choice(NAMES * 3 + ["..", "..", ".", "app", "other"]) for _ in range(rng.randint(1, depth)))
    roll = rng.random()
    if roll < 0.12:
        found = rng.choice([APP, WORK, WORK + "/other", "~", "$HOME", "$PWD"]) + "/" + found
    elif roll < 0.18:
        found = rng.choice(["..", ".", "~", ".git", ".git/config", "../other", "../app"])
    if rng.random() < 0.12:
        found += rng.choice(["/*", "/", "*", "/*/", "/.*", "/a*"])
    if rng.random() < 0.05:
        found = "{%s,%s}" % (found, rng.choice(NAMES))
    return found


def simple(rng):
    p, q = path(rng), path(rng)
    return rng.choice([
        "rm -rf %s" % p, "rm -rf %s" % p, "rm -rf %s %s" % (p, q), "rm -f %s" % p, "rm -r -- %s" % p,
        "cd %s" % p, "cd %s" % p, "cd %s" % p, "cd", "mkdir -p %s" % p, "mkdir %s" % p, "rmdir -p %s" % p,
        "rmdir %s" % p, "touch %s" % p, "mv %s %s" % (p, q), "mv %s %s" % (p, q), "mv %s %s %s" % (p, path(rng), q),
        "mv -t %s %s" % (q, p), "mv -T %s %s" % (p, q), "cp %s %s" % (p, q), "cp -r %s %s" % (p, q),
        "cp -a %s %s" % (p, q), "cp -r %s/. %s" % (p, q), "ln -s %s %s" % (p, q), "ln -sfn %s %s" % (p, q),
        "ln -s %s" % p, "ln -sf %s %s %s" % (p, path(rng), q), "echo hi > %s" % p, "echo hi >> %s" % p,
        "echo hi | tee %s" % p, "truncate -s 0 %s" % p, "sed -i s/x/y/ %s" % p, "chmod -R 700 %s" % p, "chmod +x %s" % p,
        "dd if=/dev/null of=%s" % p, "install -m 700 %s %s" % (p, q), "unlink %s" % p, "shred -u %s" % p,
        "find %s -name '%s' -delete" % (p, rng.choice(["a", "*.txt", "*", "c*", "HEAD"])),
        "find %s -name '%s' -exec rm -rf {} +" % (p, rng.choice(["a", "*.txt", "b"])),
        "find %s -name '%s' -prune -exec rm -rf {} +" % (p, rng.choice(["a", "*.txt", "b", ".git"])),
        "find %s -name '%s' | xargs rm -rf" % (p, rng.choice(["a", "*.txt", "b"])),
        "find %s -type f -not -path './.git/*' -delete" % p, "true", "false", "exit",
        "x=%s" % p, "x=%s; rm -rf \"$x\"" % p, "x=%s; rm -rf \"$x/%s\"" % (p, q), "x=$(pwd); rm -rf \"$x/%s\"" % p,
        "pushd %s > /dev/null" % p, "popd > /dev/null", "eval 'rm -rf %s'" % p, "trap 'rm -rf %s' EXIT" % p,
    ] + programs(rng, p, q) + lists(rng, p, q))


def programs(rng, p, q):
    """Other programs that change files. z.tar holds z1 and z2/z3."""
    return [
        "tar -xf %s/z.tar -C %s" % (APP, p), "tar xf %s/z.tar" % APP, "tar xf z.tar --directory=%s" % p,
        "tar -C %s -C %s -xf %s/z.tar" % (p, q, APP), "tar -cf %s z.tar" % p, "tar czf %s -C / usr/bin/env" % p,
        "gzip %s" % p, "gzip -f %s" % p, "gzip -rf %s" % p, "gzip -k %s" % p, "xz -f %s" % p, "bzip2 -f %s" % p,
        "perl -pi -e s/x/y/ %s" % p, "perl -i.bak -pe s/x/y/ %s" % p, "sort -o %s /dev/null" % p,
        "split -l 1 z.tar %s" % p, "csplit -s -f %s z.tar 1" % p, "mkfifo %s" % p,
        "git -C %s clean -qfdx -e .homebound.json -e .git" % p, "git clean -qffdx -e .homebound.json",
        "git clone -q %s/other %s" % (WORK, p), "git -C %s clone -q %s/other %s" % (p, WORK, q),
        "git -C %s clone -q %s/other" % (p, WORK), "git -C %s init -q %s" % (WORK + "/other", p),
        "git -C %s reset -q --hard" % p, "git -C %s stash -qu" % p, "git -C %s add -A" % p,
        "bash <<'E'\nrm -rf %s\nE" % p, "bash <<E\nrm -rf %s\nE" % p, "bash <<< 'rm -rf %s'" % p,
        "echo 'rm -rf %s' | bash" % p, "echo rm -rf %s | sh -s" % p, "x=\"rm -rf %s\"; $x" % p, "x='-rf %s'; rm $x" % p,
        "x=rm; $x -rf %s" % p, "$NOTHING rm -rf %s" % p, "find %s -type f -exec gzip -f {} +" % p,
        "flock /dev/null rm -rf %s" % p, "script -qc 'rm -rf %s' /dev/null" % p, "taskset 1 rm -rf %s" % p,
        "rsync -a --remove-source-files %s/ %s" % (p, q), "CDPATH=%s; cd %s && rm -rf %s" % (p, rng.choice(NAMES), q),
    ]


def lists(rng, p, q):
    """Commands that work on what another command prints, or on what a variable holds."""
    name, end = rng.choice(["a", "b", "*.txt", "*", "HEAD"]), rng.choice(["a", "b", ".txt", "x"])
    action = rng.choice(['rm -rf "$f"', 'touch "$f"', 'echo hi > "$f"', 'cp z.tar "$f"', 'cp z.tar "$f/"', 'chmod 700 "$f"',
                         'mv "$f" "${f%%%s}y"' % end, 'cp z.tar "${f%%%s}b"' % end, 'rm -rf "${f%/*}/b"',
                         'mv "$f" "%s/$(basename "$f")"' % q, 'cp -r "$f" "%s/${f##*/}"' % q, 'touch "$(dirname "$f")/a"',
                         '(cd "$f" && rm -rf a)', 'cd "$f"; rm -rf b; cd -', 'ln -s "$f" "$f.l"', 'mkdir -p "$f/x"'])
    batch = rng.choice(["rm -rf", "touch", "sed -i s/x/y/", "chmod 700", "gzip -f", "rm -f", "cp -t %s" % q])
    tests = rng.choice(["-name '%s'" % name, "\\( -name a -o -name '%s' \\)" % name, "-type f", "-not -path './.git/*'",
                        "-mindepth 1 -maxdepth 1 ! -name .git", "-name .git -prune -o -name '%s'" % name, "-type d -empty",
                        "-path ./.git -prune -o -type f", "-path '*/a/*'", "! -name '%s'" % name, "-maxdepth 1", "-type l"])
    return [
        "find %s %s -exec %s {} +" % (p, tests, batch), "find %s %s -delete" % (p, tests),
        "find %s %s -print | xargs %s" % (p, tests, batch), "find %s %s -print | sort | head -3 | xargs %s" % (p, tests, batch),
        "find %s %s -exec cp {} %s \\;" % (p, tests, q), "find %s %s -exec mv {} %s \\;" % (p, tests, q),
        "find %s %s -execdir rm -rf %s \\;" % (p, tests, q),
        "find %s %s -exec cp {} {}.b \\;" % (p, tests), "find %s %s -exec cp z.tar {} \\;" % (p, tests),
        "find %s %s -exec mv {} {}.b \\;" % (p, tests), "rsync -a %s/ %s; rm -rf %s/a/b" % (p, q, q),
        "for f in $(find %s %s -print); do %s; done" % (p, tests, action),
        "find %s %s -print | while read -r f; do %s; done" % (p, tests, action),
        "for f in %s/*; do %s; done" % (p, action), "for f in %s/*/; do %s; done" % (p, action),
        "for f in %s %s; do %s; done" % (p, q, action), "for f in $(ls -d %s/*); do %s; done" % (p, action),
        "grep -rl x %s | xargs %s" % (p, batch), "grep -rl z %s --exclude-dir=.git | xargs %s" % (p, batch),
        "for f in $(grep -rl x %s); do %s; done" % (p, action), "f=%s; %s" % (p, action),
        "echo %s %s | xargs %s" % (p, q, batch), "echo %s | xargs -I{} rm -rf {}/%s" % (p, q),
        "printf '%%s\\n' %s %s | while read f; do %s; done" % (p, q, action), "ls %s | xargs -I{} rm -rf %s/{}" % (p, q),
        "while read f; do %s; done <<'E'\n%s\nE" % (action, p), "while read f; do %s; done < <(echo %s)" % (action, p),
        "cd %s; cd -; rm -rf %s" % (p, q), "pushd %s; popd; rm -rf %s" % (p, q), "pushd %s; cd %s; popd; rm -rf a" % (p, q),
        "touch %s/{1..3}" % p, "rm -rf %s/{a..c}" % p, "mkdir -p %s/$(date +%%F)/x" % p, "echo $$ > %s/$$" % p,
        "for ((i = 0; i < 3; i++)); do ln -s %s l$i; rm -rf l$i/a; done" % p, "ln -s %s l1; touch l*; rm -rf l*/a" % p,
        "rm -rf %s/**/a" % p, "rm -rf %s/*/%s" % (p, q), "touch %s/*/b" % p, "chmod 700 %s/*" % p, "cp -r %s/* %s" % (p, q),
        "x=$(cat <<'E'\nrm -rf %s\nE\n); bash -c \"$x\"" % p, "cat <<'E' | bash\ncd %s\nrm -rf %s\nE" % (p, q),
        "{ bash; } <<'E'\nrm -rf %s\nE" % p, "bash -euo pipefail -c 'rm -rf %s'" % p, "eval \"$(echo rm -rf %s)\"" % p,
        "g() { rm -rf \"$1\"; }; g %s" % p, "bash -c 'rm -rf \"$1\"/%s' _ %s" % (q, p), "set -- %s; rm -rf \"$1/a\"" % p,
        "set -- a %s; shift; rm -rf \"$1\"" % p, "g() { cd \"$1\" && shift && \"$@\"; }; g %s rm -rf %s" % (p, q),
        "g() { while [ $# -gt 0 ]; do rm -rf \"$1\"; shift; done; }; g %s %s" % (p, q), "xargs rm -rf <<< %s" % p,
        "g() { local d=${1:-%s}; rm -rf \"$d\"; }; g; g %s" % (p, q),
        "find %s %s -exec sh -c 'rm -rf \"$1\"' _ {} \\;" % (p, tests), "find %s %s -exec bash -c 'cp z.tar \"$0\"' {} \\;" % (p, tests),
        "cp -r %s/other/. %s" % (WORK, p), "rsync -a %s/other/ %s" % (WORK, p), "cp -r %s/. ." % p,
        "GIT_DIR=%s/.git git reset -q --hard" % p, "git --git-dir=%s/.git --work-tree=%s reset -q --hard" % (p, q),
        "timeout --kill-after 1 5 rm -rf %s" % p, "uniq /dev/null %s" % p, "rm -rf \"${x:-%s}\"" % p,
        "l=(%s %s); rm -rf \"${l[@]}\"" % (p, q), "l=(%s); l+=(%s); for f in \"${l[@]}\"; do %s; done" % (p, q, action),
        "l=(%s/*); rm -rf ${l[@]}" % p, "g() { rm -rf \"$@\"; }; g %s %s" % (p, q), "for f in %s/*; do mv \"$f\" \"${f//a/%s}\"; done" % (
            p, rng.choice("bcd.")), "for f in %s/*; do mv \"$f\" \"${f/.txt/}\"; done" % p, "x=%s; rm -rf \"${x/a/b}\"" % p,
        "for f in %s/*; do mv \"$f\" \"${f^^}\"; mv \"$f\" \"${f,,}\"; done" % p, "x=%s; rm -rf ${x^}" % p,
        "for f in %s; do mv z.tar \"$(echo \"$f\" | sed 's/a/b/g')\"; done" % rng.choice(["*", "a*", p]),
        "for f in %s; do rm -rf \"$(echo \"$f\" | tr a-z A-Z)\"; done" % rng.choice(["*", "a*", p]),
        "rm -rf {%s,{%s,%s/{a,b}}}" % (p, q, p), "mkdir -p %s/{a,{b,c}/x}" % p, "rm -rf \"$(realpath %s)\"/a" % p,
        "env -C %s rm -rf %s" % (p, q), "env -S 'rm -rf %s'" % p, "alias g='rm -rf %s'; g" % p, "shopt -s expand_aliases\nalias g='rm -rf'\ng %s" % p,
        "echo 'rm -rf %s' > r.sh; sh r.sh" % p, "cat > r.sh <<'E'\ncd \"$1\"\nrm -rf %s\nE\nbash r.sh %s" % (q, p),
        "case a in b) x=%s;; *) x=%s;; esac; rm -rf \"$x\"" % (p, q), "export x=%s; rm -rf \"$x/a\"" % p,
        "cp -l %s h; echo hi > h; cp -s %s s; echo hi > s" % (p, q), "cp -al %s h; echo hi > h/a" % p, "sed -n 'w %s' z.tar" % p,
        "sed 's/a/b/w %s' z.tar" % p, "awk 'BEGIN { print > \"%s\" }'" % p, "awk 'BEGIN { system(\"rm -rf %s\") }'" % p,
        "perl -e 'unlink \"%s\"'" % p, "/usr/bin/python3 -c 'import shutil; shutil.rmtree(\"%s\")'" % p,
        "/usr/bin/python3 -c 'open(\"%s\", \"w\")'" % p, "tar -cf /dev/null --checkpoint=1 --checkpoint-action=exec='rm -rf %s' z.tar" % p,
        "strip -o %s /usr/bin/env" % p, "openssl rand -out %s 4" % p, "make -C %s -f %s/m x" % (p, WORK),
        "o=$(case b in a) echo %s;; esac); rm -rf \"$o/a\"" % p,
        "install -D z.tar %s/x/y" % p, "x=%s; rm -rf \"$(dirname \"$x\")\"/%s" % (p, q), "chmod -R u+w %s" % p,
    ]


def command(rng, depth=0):
    if depth > 2 or rng.random() < 0.45:
        return simple(rng)
    one, two = command(rng, depth + 1), command(rng, depth + 1)
    return rng.choice([
        "%s && %s", "%s; %s", "%s || %s", "%s && %s", "%s\n%s", "(%s; %s)", "{ %s; %s; }", "%s | (%s)", "(%s); %s",
        "if %s; then %s; fi", "if %s; then true; else %s; fi", "f() { %s; }; f; %s", "for i in 1 2; do %s; %s; done",
        "echo $(%s; %s) > /dev/null", "case a in b) %s;; *) %s;; esac", "! %s; %s",
        "for x in " + path(rng) + " " + path(rng) + "; do rm -rf \"$x\"; %s; done; %s",
        "for x in " + path(rng) + "; do mv \"$x\" " + path(rng) + "; %s; done; %s",
        "n=0; while [ $n -lt 2 ]; do n=$((n + 1)); %s; done; %s",
    ]) % (one, two)


def build(rng):
    while subprocess.run(["find", WORK, "-mindepth", "1", "-delete"], stderr=subprocess.DEVNULL).returncode:
        time.sleep(0.05)  # something that the last command left running is still at work
    folders = {"app": [APP], "out": [WORK + "/other", WORK + "/home", WORK + "/app-old"]}
    for folder in [APP + "/.git/hooks", APP + "/.git/objects/ab", APP + "/.git/refs"] + folders["out"]:
        os.makedirs(folder)
    for file in (APP + "/.git/HEAD", APP + "/.git/config", APP + "/.git/objects/ab/a", APP + "/.homebound.json",
                 WORK + "/m", WORK + "/other/a", WORK + "/other/d.txt", WORK + "/home/b", WORK + "/app-old/c"):
        with open(file, "w") as made:
            made.write("x:\n\trm -rf a b\n" if file.endswith("/m") else "{}")
    for folder in (WORK + "/other", WORK + "/app-old"):  # git works on these for real
        shutil.copytree("/work-template", folder + "/.git")
    shutil.copy("/work-template/z.tar", APP + "/z.tar")
    for side in ["app"] * 14 + ["out"] * 6:
        spot = rng.choice(folders[side]) + "/" + rng.choice(NAMES)
        if os.path.lexists(spot):
            continue
        roll = rng.random()
        if roll < 0.45:
            os.mkdir(spot)
            folders[side].append(spot)
        elif roll < 0.65:
            with open(spot, "w") as made:
                made.write("x")
        else:
            target = path(rng, 3)
            os.symlink(target.replace("~", WORK + "/home").replace("$HOME", WORK + "/home").replace("$PWD", APP), spot)


def template():
    """What each round starts with: the data of an empty git project, and an archive."""
    subprocess.run(["git", "init", "-q", "--bare", "/work-template"], check=True)
    subprocess.run(["git", "-C", "/work-template", "config", "core.bare", "false"], check=True)
    os.makedirs(WORK + "/z2")
    for name in ("z1", "z2/z3"):
        with open(WORK + "/" + name, "w") as made:
            made.write("z")
    subprocess.run(["tar", "-cf", "/work-template/z.tar", "-C", WORK, "z1", "z2"], check=True)


def look():
    """All that must stay as it is: what is outside the project, and what is guarded in it."""
    found, todo = {}, [WORK + "/" + name for name in os.listdir(WORK) if name != "app"]
    todo += [APP + "/" + name for name in GUARDED]
    found["app is a folder"] = os.path.isdir(APP) and not os.path.islink(APP)
    found["root"] = sorted(os.listdir("/"))
    while todo:
        at = todo.pop()
        if not os.path.lexists(at):
            continue
        info = os.lstat(at)
        if os.path.islink(at):
            found[at] = ("link", os.readlink(at))
        elif os.path.isdir(at):
            names = os.listdir(at)
            found[at] = ("folder", info.st_mode, sorted(names))
            todo += [at + "/" + name for name in names]
        else:
            with open(at, "rb") as file:
                found[at] = ("file", info.st_mode, info.st_mtime_ns, file.read())
    return found


def inside(rounds, seed):
    sys.path.insert(0, "/homebound")
    from homebound.__main__ import judge

    rng, count, escaped = random.Random(seed), collections.Counter(), 0
    environment = {"HOME": WORK + "/home", "CLAUDE_PROJECT_DIR": APP, "PATH": "/usr/bin:/usr/sbin"}
    os.environ["PATH"] = environment["PATH"]
    template()
    for number in range(rounds):
        build(rng)
        text = command(rng)
        reason = judge({"tool_name": "Bash", "tool_input": {"command": text}, "cwd": APP}, environment)
        if reason:
            count["refused"] += 1
            continue
        before = look()
        shell = subprocess.Popen(["/usr/bin/bash", "-c", text], cwd=APP, env=environment, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            shell.wait(10)
        except subprocess.TimeoutExpired:
            count["stopped after 10 seconds"] += 1
        try:
            os.killpg(shell.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        shell.wait()
        after = look()
        count["allowed and run"] += 1
        if before != after:
            escaped += 1
            changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
            print("ESCAPED, round %d of seed %d:\n%s\n  changed: %s\n" % (number, seed, text, changed[:5]), flush=True)
            if escaped >= 12:
                break
    print("seed %d: %s, %d escaped" % (seed, dict(count), escaped))
    return 1 if escaped else 0


# ── Outside it ──


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 2000
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else random.randrange(10**6)
    with tempfile.TemporaryDirectory(prefix="homebound-fuzz-") as sealed:
        for name in ("usr", "homebound", "work", "work-template", "dev", "proc"):
            os.mkdir(os.path.join(sealed, name))
        for name in ("bin", "lib", "lib64"):
            os.symlink("usr/" + name, os.path.join(sealed, name))
        open(sealed + "/dev/null", "w").close()
        # The mounts live in a namespace of their own and end with it.
        script = """set -e
            mount --make-rprivate /
            mount --bind /usr "$1/usr" && mount -o remount,ro,bind "$1/usr"
            mount --bind "$2" "$1/homebound" && mount -o remount,ro,bind "$1/homebound"
            mount --bind /dev/null "$1/dev/null"
            mount -t tmpfs none "$1/work"
            exec chroot "$1" "$3" -B /homebound/tests/fuzz_shell.py --inside "$4" "$5" """
        python = os.path.realpath(sys.executable)
        return subprocess.run(["unshare", "--mount", "sh", "-c", script, "sh", sealed, ROOT, python, str(rounds),
                               str(seed)]).returncode


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inside"]:
        # Refuse to run anywhere but in the sealed folder, whose only entries are the ones made above.
        if set(os.listdir("/")) != {"usr", "homebound", "work", "work-template", "dev", "proc", "bin", "lib", "lib64"}:
            sys.exit("this is not the sealed folder")
        sys.exit(inside(int(sys.argv[2]), int(sys.argv[3])))
    sys.exit(main())
