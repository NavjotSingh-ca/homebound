"""The copies that homebound makes before each action, and what `undo` makes of them."""

import json
import os
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from homebound import undo as engine
from homebound.undo import Failed, Undo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROUNDS = int(os.environ.get("HOMEBOUND_ROUNDS", 100)) // 10
SEED = int(os.environ.get("HOMEBOUND_SEED", 1))


def look(project):
    """Every file and link, with its content and mode, and what git knows."""
    found = {}
    for at, folders, files in os.walk(project):
        folders[:] = [one for one in folders if one != ".git"]
        for name in files + [one for one in folders if os.path.islink(os.path.join(at, one))]:
            path = os.path.join(at, name)
            if os.path.islink(path):
                found[os.path.relpath(path, project)] = ("link", os.readlink(path))
            else:
                with open(path, "rb") as file:
                    found[os.path.relpath(path, project)] = (stat.S_IMODE(os.stat(path).st_mode), file.read())
    return found


def git_look(project):
    def git(*words):
        return subprocess.run(["git", *words], cwd=project, capture_output=True, text=True).stdout

    return {"head": git("symbolic-ref", "-q", "HEAD") or git("rev-parse", "HEAD"), "at": git("rev-parse", "HEAD"),
            "status": git("status", "--porcelain"), "staged": git("diff", "--cached")}


@unittest.skipUnless(shutil.which("git"), "needs git")
class UndoTest(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("HOMEBOUND_TEST_DIR") or os.path.expanduser("~")
        self.base = os.path.realpath(tempfile.mkdtemp(prefix=".homebound-test-", dir=base))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home = self.base + "/home"
        os.makedirs(self.home)
        self.fresh()

    def fresh(self, name="app", **environment):
        self.app = tempfile.mkdtemp(prefix=name, dir=self.base)
        self.environment = {"HOME": self.home, "PATH": os.environ["PATH"], "GIT_AUTHOR_NAME": "x", "GIT_AUTHOR_EMAIL": "x@x",
                            "GIT_COMMITTER_NAME": "x", "GIT_COMMITTER_EMAIL": "x@x", **environment}
        self.write("a.txt", "a\n")
        self.write("src/b.txt", "b\n")
        self.write("src/deep/c.txt", "c\n")
        self.write(".gitignore", "*.env\nnode_modules\n/data\n/dist\n")
        os.symlink("a.txt", self.app + "/link")
        self.sh("git init -q && git add . && git commit -qm one && git branch side")

    def write(self, name, text, mode=0o644):
        path = os.path.join(self.app, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as file:
            file.write(text if isinstance(text, bytes) else text.encode())
        os.chmod(path, mode)

    def sh(self, command, folder=None):
        return subprocess.run(["bash", "-c", command], cwd=folder or self.app, env=self.environment, capture_output=True, text=True)

    def homebound(self, *words, data=None, folder=None):
        return subprocess.run([sys.executable, ROOT + "/bin/homebound", *words], cwd=folder or self.app, env=self.environment,
                              capture_output=True, text=True, input=data)

    def ask(self, command, tool="Bash", **given):
        said = self.homebound("hook", data=json.dumps({"tool_name": tool, "cwd": self.app, "tool_input": given or {"command": command}}))
        self.assertEqual((said.returncode, said.stderr), (0, ""))
        return json.loads(said.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if said.stdout else None

    def act(self, command):
        """What an agent does: it asks first, and then runs the command."""
        self.assertIsNone(self.ask(command), command)
        self.sh(command)

    def act_fully(self, command, call=None):
        """The same with the hook that runs after the command."""
        event = {"tool_name": "Bash", "cwd": self.app, "tool_input": {"command": command}, **({"tool_use_id": call} if call else {})}
        self.assertEqual(self.homebound("hook", data=json.dumps(event)).stdout, "", command)
        self.sh(command)
        said = self.homebound("hook", "--after", data=json.dumps(event))
        self.assertEqual((said.returncode, said.stdout, said.stderr), (0, "", ""))

    def undo(self, *words):
        said = self.homebound("undo", *words)
        self.assertEqual((said.returncode, said.stderr), (0, ""), said.stdout + said.stderr)
        return said.stdout

    def test_all_that_a_command_deletes(self):
        self.write("a.txt", "not committed\r\n")
        self.write("new file.txt", "new")
        self.write("b\u00e9.txt", bytes(range(256)))
        self.write("run.sh", "#!/bin/sh\n", 0o755)
        self.write(".env", "KEY=1\n", 0o600)
        self.write("data/app.db", b"\0\1\2")
        self.write("node_modules/x/index.js", "x")
        before = look(self.app)
        self.act("rm -rf a.txt 'new file.txt' b*.txt run.sh .env data src link")
        self.assertEqual(set(look(self.app)), {".gitignore", "node_modules/x/index.js"})
        self.undo()
        self.assertEqual(look(self.app), before)
        self.assertIn("rm -rf", self.homebound("log").stdout)

    def test_what_a_script_does(self):
        """The command says nothing about the files. That is what a copy is for."""
        self.write("a.txt", "work")
        self.write("clean.py", "import shutil, os\nfor name in os.listdir('.'):\n    if name[0] != '.' and os.path.isdir(name): "
                               "shutil.rmtree(name)\nopen('a.txt', 'w').close()\n")
        before = look(self.app)
        self.act("python3 clean.py")
        self.assertNotEqual(look(self.app), before)
        self.undo()
        self.assertEqual(look(self.app), before)

    def test_git(self):
        for command in ("git reset -q --hard", "git checkout -q -f side", "git add -A && git commit -qm two", "git branch -D side",
                        "git stash -u", "git clean -fdxq", "git checkout -q --orphan z && git rm -rfq . ",
                        "git checkout -q -b other && git commit -qam x && git checkout -q master && git merge -q other",
                        "git update-ref -d HEAD", "git rm -q --cached a.txt", "git reset -q", "git tag -d v1", "git commit -q --amend -am y"):
            with self.subTest(command=command):
                self.fresh()
                self.sh("git branch -m master; git tag v1")
                self.write("a.txt", "staged")
                self.sh("git add a.txt")
                self.write("src/b.txt", "work")
                self.write("new.txt", "new")
                before, known, refs = look(self.app), git_look(self.app), self.sh("git for-each-ref refs/heads refs/tags").stdout
                self.act(command)
                self.undo()
                self.assertEqual(look(self.app), before)
                self.assertEqual(git_look(self.app), known)
                self.assertLessEqual(set(refs.splitlines()), set(self.sh("git for-each-ref").stdout.splitlines()))
                self.assertEqual(self.sh("git fsck --no-dangling").returncode, 0)

    def test_stashes(self):
        self.write("a.txt", "one")
        self.sh("git stash")
        self.write("a.txt", "two")
        self.sh("git stash")
        known = self.sh("git stash list --format=%H").stdout
        for command in ("git stash clear", "git stash drop", "git stash drop 'stash@{1}'"):
            self.act(command)
            self.undo()
            self.assertEqual(set(self.sh("git stash list --format=%H").stdout.split()), set(known.split()), command)

    def test_the_whole_project_is_gone(self):
        """No command that homebound sees does this, but a program can: .git, its history and all branches go too."""
        self.sh("git checkout -q side; echo s > s.txt; git add .; git commit -qm side; git checkout -q -; git config x.y z")
        self.write("a.txt", "work")
        self.write(".env", "KEY")
        before, known, history = look(self.app), git_look(self.app), self.sh("git log --all --oneline").stdout
        self.assertIsNone(self.ask("python3 anything.py"))
        shutil.rmtree(self.app)
        said = self.homebound("undo", "--project", self.app, folder=self.base)
        self.assertEqual(said.returncode, 0, said.stdout + said.stderr)
        self.assertEqual(look(self.app), before)
        self.assertEqual(git_look(self.app), known)
        self.assertEqual(self.sh("git log --all --oneline").stdout, history)
        self.assertEqual(self.sh("git config x.y").stdout, "z\n")
        self.assertEqual(self.sh("git fsck").returncode, 0)

    def test_large_files_and_what_is_too_large(self):
        self.addCleanup(setattr, engine, "BIG", engine.BIG)
        with open(self.app + "/big.bin", "wb") as file:
            file.write(b"x")
            file.truncate(60 * 2**20)
        self.write("data/x", "1" * 100)
        with open(self.app + "/data/large", "wb") as file:
            file.truncate(30 * 2**20)
        before = look(self.app)
        self.act("rm -rf big.bin data")
        self.undo()
        self.assertEqual(look(self.app), before)
        self.act("mv big.bin src/")
        self.act("rm src/big.bin")
        self.undo()
        self.assertTrue(os.path.exists(self.app + "/src/big.bin"))
        with open(self.app + "/data/huge", "wb") as file:
            file.truncate(11 * 2**30)
        self.assertIn("too large", self.ask("rm -rf data"))
        self.assertIsNone(self.ask("ls data"))
        self.write("node_modules/x", "x")
        self.assertIsNone(self.ask("rm -rf node_modules"))

    def test_undo_again_and_again(self):
        states = [look(self.app)]
        for command in ("echo 1 > one", "echo 2 > two", "true", "rm a.txt", "mkdir empty", "echo 3 >> one"):
            self.act(command)
            states.append(look(self.app))
        self.assertIn("echo 3", self.undo())
        self.assertEqual(look(self.app), states[5])
        self.assertIn("rm a.txt", self.undo())
        self.assertIn("echo 2", self.undo())
        self.assertEqual(look(self.app), states[1])
        self.assertEqual(self.homebound("redo").returncode, 0)
        self.assertEqual(look(self.app), states[3])
        self.assertIn("echo 2", self.undo())
        self.act("echo 4 > four")
        self.assertIn("no undo to take back", self.homebound("redo").stdout)
        self.assertIn("echo 4", self.undo())
        self.assertIn("echo 1", self.undo())
        self.assertEqual(look(self.app), states[0])
        self.assertEqual(self.homebound("undo").returncode, 1)
        self.assertEqual(look(self.app), states[0])

    def test_only_and_just(self):
        self.act("rm a.txt; echo x > src/b.txt; echo n > n")
        self.act("echo later > later.txt; echo y > src/deep/c.txt")
        self.undo("--only", "a.txt")
        self.assertEqual(sorted(look(self.app)), [".gitignore", "a.txt", "later.txt", "link", "n", "src/b.txt", "src/deep/c.txt"])
        number = next(line.split()[0] for line in self.homebound("log").stdout.splitlines() if "rm a.txt" in line)
        self.undo(number, "--just")
        found = look(self.app)
        self.assertEqual((found["src/b.txt"][1], found["src/deep/c.txt"][1], "n" in found, "later.txt" in found), (b"b\n", b"y\n", False, True))
        self.write("a.txt", "mine")
        self.act("echo agent > a.txt")
        self.act("echo z > z")
        self.write("a.txt", "mine again")
        number = next(line.split()[0] for line in self.homebound("log").stdout.splitlines() if "echo agent" in line)
        self.assertEqual(self.homebound("undo", number, "--just").returncode, 1)
        self.assertEqual(look(self.app)["a.txt"][1], b"mine again")

    def test_links_do_not_lead_out(self):
        os.makedirs(self.base + "/other/deep")
        self.assertIsNone(self.ask("python3 x.py"))
        shutil.rmtree(self.app + "/src")
        os.symlink(self.base + "/other", self.app + "/src")
        self.undo()
        self.assertEqual(os.listdir(self.base + "/other/deep") + os.listdir(self.base + "/other"), ["deep"])
        self.assertEqual(look(self.app)["src/deep/c.txt"][1], b"c\n")
        self.assertIsNone(self.ask("python3 y.py"))
        shutil.move(self.app + "/src", self.base + "/away")
        self.write("src", "a file now")
        self.undo()
        self.assertEqual(look(self.app)["src/deep/c.txt"][1], b"c\n")

    def test_repositories_inside(self):
        self.sh("git clone -q . inner && cd inner && echo w > a.txt && echo n > n.txt && git branch keep")
        self.sh("git worktree add -q tree side && echo t > tree/t.txt")
        before = look(self.app)
        self.act("python3 x.py; true")
        shutil.rmtree(self.app + "/inner")
        shutil.rmtree(self.app + "/tree")
        self.undo()
        self.assertEqual(look(self.app), before)
        self.assertIn("keep", self.sh("git branch", self.app + "/inner").stdout)
        self.assertIn("a.txt", self.sh("git status --porcelain", self.app + "/inner").stdout)
        self.act("cd inner && git reset -q --hard && git clean -fdq && git branch -D keep")
        self.undo()
        self.assertEqual(look(self.app), before)
        self.assertIn("keep", self.sh("git branch", self.app + "/inner").stdout)

    def test_worktrees_of_agents(self):
        self.write(".gitignore", ".claude/worktrees\n")
        self.sh("for i in 1 2 3; do git worktree add -q -b agent-$i .claude/worktrees/agent-$i; done")
        for command in ("rm -rf .claude/worktrees", "for t in .claude/worktrees/*; do git worktree remove --force $t; done"):
            with self.subTest(command=command):
                for number in "123":
                    self.write(".claude/worktrees/agent-%s/work.py" % number, "work")
                before = look(self.app)
                self.act(command)
                self.assertNotEqual(look(self.app), before)
                # Another agent commits in the meantime. Its branch must not go back.
                self.sh("git checkout -q side; echo $RANDOM > z; git add z; git commit -qm z; git checkout -q -; git clean -fq")
                commit = self.sh("git rev-parse side").stdout
                self.undo()
                self.assertEqual(look(self.app), before)
                self.assertEqual(self.sh("git rev-parse side").stdout, commit)
                self.assertEqual(self.sh("git status --porcelain", self.app + "/.claude/worktrees/agent-2").stdout, "?? work.py\n")
                self.assertNotIn("prunable", self.sh("git worktree list").stdout)

    def test_scripts_that_are_there_already(self):
        out = self.base + "/out"
        for name, text, refused in (
                ("a.sh", "rm -rf %s" % out, True), ("b.sh", "echo x > /etc/x; cd src\nif [ $1 ]; then rm -rf ~/x; fi", True),
                ("c.sh", "D=$1; rm -rf $D/x $UNKNOWN; cp a.txt /usr/local/bin/; rm -rf src", False),
                ("d.sh", "f() { T=$(mktemp -d); trap 'rm -rf \"$T\"' EXIT; }; f; T=$HOME", True),
                ("e.sh", "T=$(mktemp -d); trap 'rm -rf \"$T\"' EXIT", False), ("f.sh", "if then (", False),
                ("g.py", "import shutil\nshutil.rmtree('%s')" % out, True), ("h.py", "open('/etc/x', 'w')", False)):
            self.write(name, text, 0o755)
            for command in ("%s %s" % ("python3" if name.endswith("py") else "bash", name), "cd src && bash ../" + name)[: 1 + name.endswith("sh")]:
                with self.subTest(name=name, command=command):
                    self.assertEqual("The script" in (self.ask(command) or ""), refused, self.ask(command))

    def test_attributes_and_settings_of_git_change_nothing(self):
        self.write(".gitattributes", "* text=auto eol=crlf\n*.bin filter=lfs diff=lfs merge=lfs -text\n*.id ident\n")
        self.write("lf.txt", "1\n2\n")
        self.write("crlf.txt", "1\r\n2\r\n")
        self.write("x.bin", b"\0\r\n\n")
        self.write("x.id", "$Id$\n")
        with open(self.home + "/.gitconfig", "w") as file:
            file.write("[core]\n\tautocrlf = true\n\tfsmonitor = touch %s/fsmonitor\n[alias]\n\tstatus = x\n" % self.base)
        before = look(self.app)
        self.act("rm *.txt x.*")
        self.undo()
        self.assertEqual(look(self.app), before)

    def test_without_a_repository(self):
        shutil.rmtree(self.app + "/.git")
        self.write(".homebound.json", "{}")
        self.write("node_modules/x", "x")
        before = look(self.app)
        self.act("rm -rf src a.txt")
        self.undo()
        self.assertEqual(look(self.app), before)
        self.assertFalse(os.path.exists(self.app + "/.git"))

    def test_other_tools_and_folders(self):
        before = look(self.app)
        self.assertIsNone(self.ask("", tool="Write", file_path=self.app + "/a.txt"))
        self.write("a.txt", "x")
        self.undo()
        self.assertEqual(look(self.app), before)
        os.makedirs(self.base + "/shared/x")
        with open(self.base + "/shared/x/f", "w") as file:
            file.write("f")
        self.write(".homebound.json", json.dumps({"also_allow": [self.base + "/shared"]}))
        self.act("rm -rf %s/shared/x a.txt" % self.base)
        self.assertFalse(os.path.exists(self.base + "/shared/x"))
        self.undo()
        self.assertTrue(os.path.exists(self.base + "/shared/x/f"))

    def test_where_there_is_no_undo(self):
        self.write(".homebound.json", '{"undo": false}')
        self.act("rm -rf src")
        self.assertEqual(os.listdir(self.home), [])
        self.assertIsNotNone(Undo(self.base, {"HOME": self.home, "PATH": os.environ["PATH"]}).why_off())
        self.assertIsNotNone(Undo(self.app, {"HOME": self.home, "PATH": "/nowhere"}).why_off())

    def test_commands_that_only_read_leave_no_copy(self):
        for command in ("ls -la", "git status && git diff | head", "cat a.txt | grep a | wc -l", "find . -name '*.txt'", "sed -n 1p a.txt",
                        "cd src && ls 2>/dev/null", "git log --oneline 2>&1 | head -3"):
            self.assertIsNone(self.ask(command))
        self.assertFalse(os.path.exists(self.home + "/.homebound"))
        for command in ("echo x > y", "make", "sed -i s/a/b/ a.txt", "npm test", "git commit -m x", "find . -name x -delete", "sort -o a.txt a.txt"):
            before = len(self.homebound("log").stdout)
            self.assertIsNone(self.ask(command))
            self.assertNotEqual(len(self.homebound("log").stdout), before, command)

    def test_the_store_is_private_and_safe(self):
        self.write(".env", "KEY")
        self.act("rm .env")
        store = self.home + "/.homebound"
        self.assertEqual(stat.S_IMODE(os.stat(store).st_mode), 0o700)
        self.assertIsNotNone(self.ask("rm -rf " + store))
        self.assertIsNotNone(self.ask("homebound forget"))
        self.assertIsNotNone(self.ask("", tool="Write", file_path=store + "/undo/x"))
        self.assertIsNone(self.ask("homebound undo"))
        self.assertEqual(self.homebound("forget").returncode, 0)
        self.assertIn("Nothing was saved", self.homebound("log").stdout)

    def test_tidy(self):
        self.write("a.txt", "work")
        self.act("rm a.txt")
        undo = Undo(self.app, self.environment)
        self.sh("git gc -q --prune=now")
        undo.tidy()
        self.undo()
        self.assertEqual(look(self.app)["a.txt"][1], b"work")
        steps = undo.log()
        steps[0]["time"] -= engine.KEEP[0] + 10
        undo.write_log(steps)
        undo.tidy()
        self.assertEqual([one["id"] for one in undo.log()], [one["id"] for one in steps[1:]])
        self.assertEqual(sorted(int(one) for one in os.listdir(undo.at + "/git/refs/steps") if one.isdigit()), [one["id"] for one in steps[1:]])

    def test_a_copy_that_fails_means_no_to_what_loses_work(self):
        self.assertIsNone(self.ask("make"))
        undo = Undo(self.app, self.environment)
        with open(undo.at + "/git/index", "wb") as file:
            file.write(b"broken")
        self.write("n", "n")
        self.assertIn("could not make a copy", self.ask("rm -rf src"))
        self.assertIn("could not make a copy", self.ask("git reset --hard"))
        self.assertIsNone(self.ask("make"))
        self.assertIsNone(self.ask("ls"))

    def test_at_the_same_time(self):
        self.ask("make")
        event = json.dumps({"tool_name": "Bash", "cwd": self.app, "tool_input": {"command": "make"}})
        runs = [subprocess.Popen([sys.executable, ROOT + "/bin/homebound", "hook"], cwd=self.app, env=self.environment, text=True,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE) for _ in range(8)]
        for number, run in enumerate(runs):
            self.write("n%d" % number, "x")
            run.stdin.write(event)
            run.stdin.close()
        for run in runs:
            self.assertEqual(run.stdout.read(), "")
            run.stdout.close()
            run.wait()
        steps = [one["id"] for one in Undo(self.app, self.environment).log()]
        self.assertEqual(steps, sorted(set(steps)))
        self.assertGreaterEqual(len(steps), 9)

    def test_your_own_edits_stay(self):
        self.write("b.txt", "b")
        self.act_fully("rm a.txt; echo agent > src/b.txt; echo agent > b.txt; echo new > agent.txt", "call-1")
        self.write("src/deep/c.txt", "mine")
        self.write("mine.txt", "mine")
        self.write("b.txt", "mine, after the agent")
        said = self.undo()
        found = look(self.app)
        self.assertEqual([found[name][1] for name in ("a.txt", "src/b.txt", "src/deep/c.txt", "mine.txt", "b.txt")],
                         [b"a\n", b"b\n", b"mine", b"mine", b"mine, after the agent"])
        self.assertNotIn("agent.txt", found)
        self.assertIn("b.txt (you changed it after the agent did)", said)
        self.assertIn("mine.txt (you changed it)", said)
        self.homebound("redo")
        self.assertEqual(look(self.app)["src/b.txt"][1], b"agent\n")
        self.assertEqual(look(self.app)["mine.txt"][1], b"mine")
        self.undo("--all")
        found = look(self.app)
        self.assertEqual(found["b.txt"][1], b"b")
        self.assertNotIn("mine.txt", found)

    def test_your_own_work_that_the_agent_changed_later(self):
        """An undo of several actions gives your last version back, also if the agent deleted or changed it in a later one."""
        self.act_fully("echo agent > a.txt", "1")
        self.write("mine.txt", "mine", 0o600)
        self.write("edited.txt", "mine too")
        self.write("a.txt", "mine, after the agent")
        os.unlink(self.app + "/src/b.txt")
        self.act_fully("rm mine.txt; echo agent > edited.txt; echo agent > a.txt; echo agent > src/b.txt; echo x > agent.txt", "2")
        self.act_fully("echo again > edited.txt", "3")
        last = look(self.app)
        first = str(next(one["id"] for one in Undo(self.app, self.environment).log() if one["kind"] == "action"))
        said = self.undo(first)
        self.assertNotIn("NOT", said)
        found = look(self.app)
        self.assertEqual(found["mine.txt"], (0o600, b"mine"))
        self.assertEqual((found["edited.txt"][1], found["a.txt"][1]), (b"mine too", b"mine, after the agent"))
        self.assertNotIn("src/b.txt", found)
        self.assertNotIn("agent.txt", found)
        self.homebound("redo")
        self.assertEqual(look(self.app), last)
        self.undo(first, "--all")
        found = look(self.app)
        self.assertEqual((found["a.txt"][1], found["src/b.txt"][1]), (b"a\n", b"b\n"))
        self.assertNotIn("mine.txt", found)

    def test_your_own_commits_stay(self):
        self.act_fully("echo agent > a.txt; git commit -qam agent; git branch -D side")
        self.write("mine.txt", "mine")
        self.sh("git add mine.txt; git commit -qm mine")
        commit = self.sh("git rev-parse HEAD").stdout
        said = self.undo()
        self.assertEqual(self.sh("git rev-parse HEAD").stdout, commit)
        self.assertIn("on which you made a commit", said)
        self.assertIn("side", self.sh("git branch").stdout)
        self.assertEqual(look(self.app)["a.txt"][1], b"a\n")

    def test_your_own_commit_that_the_agent_threw_away(self):
        self.act_fully("echo agent > a.txt", "1")
        self.write("mine.txt", "mine")
        self.sh("git add mine.txt; git commit -qm mine")
        commit = self.sh("git rev-parse HEAD").stdout.strip()
        self.act_fully("git reset -q --hard HEAD~1", "2")
        first = str(next(one["id"] for one in Undo(self.app, self.environment).log() if one["kind"] == "action"))
        said = self.homebound("undo", first).stdout
        self.assertEqual(look(self.app)["mine.txt"][1], b"mine")
        self.assertIn("git branch saved " + commit[:8], said)
        self.sh("git branch saved " + commit)
        self.homebound("redo")
        self.assertNotIn("git branch saved", self.homebound("undo", first).stdout)

    def test_the_moment_after(self):
        """Only the call that was asked about last, and only if it is over."""
        self.act_fully("echo 1 > one", "x")
        undo = Undo(self.app, self.environment)
        self.assertIn("after", undo.log()[-1])
        for before, later in (({"tool_use_id": "1"}, {"tool_use_id": "2"}), ({"tool_input": {"command": "make &"}},) * 2,
                              ({"tool_input": {"command": "make", "run_in_background": True}},) * 2, ({}, {"tool_input": {"command": "other"}})):
            event = {"tool_name": "Bash", "cwd": self.app, "tool_input": {"command": "make"}}
            self.homebound("hook", data=json.dumps({**event, **before}))
            self.homebound("hook", "--after", data=json.dumps({**event, **later}))
            self.assertNotIn("after", undo.log()[-1], (before, later))
        for text in ("", "{", "[]", "null", '{"tool_name": 3}'):
            self.assertEqual(self.homebound("hook", "--after", data=text).returncode, 0)

    def test_random_with_your_edits(self):
        """As the next test, but the user is at work too. The user's last version of a file stays or comes back."""
        chance = random.Random(SEED)
        names = ["a.txt", "src/b.txt", "new/x", "y", "q.env", "mine/1", "mine/2"]
        for turn in range(ROUNDS):
            self.fresh()
            moments = []
            for step in range(chance.randint(1, 5)):
                command = chance.choice([
                    "rm -rf %s" % chance.choice(names), "echo %d > a.txt" % step, "mkdir -p new && echo %d > new/x" % step, "git add -A",
                    "git add -A && git commit -qm x", "git reset -q --hard", "git clean -fdxq", "git stash -qu", "rm -rf src mine", "rm -rf new src y",
                    "cp a.txt y", "sed -i s/a/z/ a.txt", "true > y; ls", "git checkout -q -f side"])
                before = look(self.app)
                self.act_fully(command)
                moments.append((before, look(self.app)))
                for name in chance.sample(names, chance.randint(0, 2)):
                    if not os.path.isfile(os.path.dirname(os.path.join(self.app, name))):
                        self.write(name, "user %d %d" % (turn, step))
            now, pick = look(self.app), chance.randrange(len(moments))
            steps = [one["id"] for one in Undo(self.app, self.environment).log() if one["kind"] == "action"]
            self.assertEqual(len(steps), len(moments))
            want = {path: one[1] for path, one in moments[pick][0].items()}
            for number in range(pick, len(moments)):
                later = moments[number][1]
                following = moments[number + 1][0] if number + 1 < len(moments) else now
                for path in set(later) | set(following):
                    if later.get(path, (0, 0))[1] != following.get(path, (0, 0))[1]:
                        want.pop(path, None)
                        want.update({path: following[path][1]} if path in following else {})
            said = self.homebound("undo", str(steps[pick]))
            with self.subTest(turn=turn, seed=SEED):
                self.assertNotIn("NOT", said.stdout + said.stderr)
                self.assertEqual({path: one[1] for path, one in look(self.app).items()}, want)

    def test_random(self):
        """Random work and random commands. An undo to any of them has to give exactly what was there, and a redo what came after."""
        chance = random.Random(SEED)
        names = ["a.txt", "src/b.txt", "src/deep/c.txt", "new/x", "y", "q.env", "data/d", "src/deep"]
        for turn in range(ROUNDS):
            self.fresh()
            states = []
            for step in range(chance.randint(2, 6)):
                for name in chance.sample(names[:-1], 2):
                    path = os.path.join(self.app, name)
                    if not os.path.isdir(path) and not any(
                            os.path.isfile(up) or os.path.islink(up) for up in [os.path.dirname(path), self.app + "/src"]):
                        self.write(name, "%d %d" % (turn, step), chance.choice([0o644, 0o755, 0o600]))
                one, two = chance.choice(names), chance.choice(names)
                command = chance.choice([
                    "rm -rf %s" % one, "rm -rf %s %s" % (one, two), "mv %s moved%d" % (one, step), "cp -r %s copy%d" % (one, step),
                    "git add -A", "git commit -qam x", "git add -A && git commit -qm y", "git reset -q --hard", "git checkout -q -f side",
                    "git checkout -q -b b%d" % step, "git clean -fdxq", "git stash -qu", "git stash pop -q", "git branch -D side",
                    "ln -sfn src l%d" % step, "chmod +x a.txt", "echo z > %s" % one, "python3 -c 'print(1)'", "git reset -q --soft HEAD~1",
                    "git merge -q side", "git rm -rfq src", "sed -i s/a/b/ a.txt", "rm -rf src && echo f > src", "git checkout -q master"])
                states.append((look(self.app), git_look(self.app), command))
                self.act(command)
            last = look(self.app), git_look(self.app)
            steps = [one["id"] for one in Undo(self.app, self.environment).log() if one["kind"] == "action"]
            if len(steps) != len(states):
                self.fail("%d steps for %d commands" % (len(steps), len(states)))
            pick = chance.randrange(len(steps))
            said = self.homebound("undo", str(steps[pick]))
            with self.subTest(turn=turn, seed=SEED, commands=[one[2] for one in states], pick=pick):
                self.assertNotIn("NOT", said.stdout + said.stderr)
                self.assertEqual(look(self.app), states[pick][0])
                self.assertEqual(git_look(self.app), states[pick][1])
                self.homebound("redo")
                self.assertEqual((look(self.app), git_look(self.app)), last)


if __name__ == "__main__":
    unittest.main()
