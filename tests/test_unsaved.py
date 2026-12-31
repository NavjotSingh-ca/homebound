"""The setting "keep_unsaved". These tests use a real git repository, in a folder of their own."""

import os
import random
import shutil
import subprocess
import tempfile
import unittest

from homebound.effects import Refuse, Shell
from homebound.policy import Policy

ROUNDS = int(os.environ.get("HOMEBOUND_ROUNDS", 100)) // 2
SEED = int(os.environ.get("HOMEBOUND_SEED", 1))


@unittest.skipUnless(shutil.which("git"), "needs git")
class UnsavedTest(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("HOMEBOUND_TEST_DIR") or os.path.expanduser("~")
        self.base = os.path.realpath(tempfile.mkdtemp(prefix=".homebound-test-", dir=base))
        self.addCleanup(shutil.rmtree, self.base)
        self.fresh()

    def fresh(self):
        self.app = tempfile.mkdtemp(dir=self.base)
        self.git("init", "-q")
        for name, text in {".homebound.json": '{"keep_unsaved": true}', ".gitignore": "*.env\nnode_modules\n",
                           "a.txt": "a\n", "b.txt": "b\n", "src/c.txt": "c\n"}.items():
            self.write(name, text)
        self.git("add", ".")
        self.git("commit", "-qm", "one")
        self.git("branch", "other")
        self.git("branch", "src")  # the name of a folder too

    def git(self, *words, check=True):
        return subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@x", *words], cwd=self.app, check=check,
                              capture_output=True, text=True).stdout

    def write(self, name, text):
        path = os.path.join(self.app, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as file:
            file.write(text)

    def ask(self, command, folder=""):
        try:
            Shell(Policy(self.app, {"HOME": self.base}), os.path.join(self.app, folder).rstrip("/")).check(command)
        except Refuse as reason:
            return str(reason)
        return None

    def yes(self, *commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(self.ask(command))

    def no(self, *commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNotNone(self.ask(command))

    def test_nothing_to_lose(self):
        self.write("node_modules/x/index.js", "x")
        os.makedirs(self.app + "/empty")
        self.yes("git reset --hard", "git reset --hard HEAD~1", "git clean -fdx", "git checkout -- .", "git checkout .",
                 "git restore .", "git switch -f other", "git stash clear", "git rm -f a.txt",
                 "git clone https://x/y new && cd new && git reset --hard")

    def test_changed_file(self):
        self.write("a.txt", "work\n")
        self.no("git reset --hard", "git reset --har", "git reset -q --hard HEAD", "git reset --merge && git reset --hard",
                "git checkout -- a.txt", "git checkout a.txt", "git checkout .", "git checkout HEAD -- .",
                "git checkout HEAD a.txt", "git checkout -f other", "git checkout -- '*.txt'", "git checkout -- *.txt",
                "git checkout -- $FILES", "git restore a.txt", "git restore .", "git restore -SW a.txt", "git restore -s HEAD .",
                "git switch -f other", "git switch --discard-changes other", "git rm -f a.txt", "cd src && git checkout ..",
                "git -C src reset --hard", "bash -c 'git reset --hard'", "git -c alias.x='reset --hard' x",
                "npm test || git reset --hard", "git stash -u && git reset --hard")
        self.yes("git reset", "git reset --soft HEAD", "git reset --keep HEAD", "git checkout other", "git checkout src",
                 "git checkout -b src/new", "git switch other", "git restore --staged a.txt", "git checkout -- b.txt",
                 "git restore b.txt src", "cd src && git checkout .", "git clean -fdx", "git stash", "git rm --cached a.txt",
                 "git status", "git commit -am x")

    def test_staged_file(self):
        self.write("new.txt", "work\n")
        self.git("add", "new.txt")
        self.no("git reset --hard", "git reset --merge", "git checkout HEAD -- .", "git rm -f new.txt", "git restore -SW .")
        self.yes("git checkout -- .", "git restore .", "git clean -fd")

    def test_new_files(self):
        self.write("new/x.txt", "work\n")
        self.write("key.env", "secret\n")
        self.no("git clean -f -d", "git clean -fdx", "git clean -fX", "git clean -fd new", "git clean -xf",
                "git clean -fd -e '*.md'")
        self.yes("git clean -f", "git clean -fd src", "git clean -nd", "git clean -fd -e new", "git reset --hard")
        self.assertIn("new/", self.ask("git clean -fd"))
        self.assertNotIn("key.env", self.ask("git clean -fd"))
        self.assertIn("key.env", self.ask("git clean -fdx"))

    def test_stash(self):
        self.write("a.txt", "work\n")
        self.git("stash")
        self.no("git stash drop", "git stash clear", "git stash drop 'stash@{0}'", "git stash pop && git reset --hard",
                "git stash pop; git checkout .")
        self.yes("git stash list", "git stash pop", "git stash apply", "git reset --hard", "git stash pop && git checkout other",
                 "git stash pop && git commit -am x")

    def test_the_message_tells_a_way_out(self):
        self.write("a.txt", "work\n")
        self.assertIn("a.txt", self.ask("git reset --hard"))
        self.assertIn("git stash -u", self.ask("git reset --hard"))
        self.git("stash", "-u")
        self.yes("git reset --hard")

    def test_folders_that_are_deleted(self):
        self.write("src/c.txt", "work\n")
        self.write("src/new.txt", "work\n")
        self.write("draft/x.md", "work\n")
        self.write("dist/out.js", "x")
        self.write(".gitignore", "*.env\nnode_modules\ndist\n")
        self.no("rm -rf src", "rm -rf src/", "rm -rf src/*", "rm src/*.txt", "rm -rf s*", "rm -rf draft", "cd src && rm -rf *",
                "find src -name '*.txt' -delete", "find . -name src -exec rm -rf {} +", "find src -type f | xargs rm",
                "rm -rf src/../src", "npx rimraf src", "d=src; rm -rf $d", "rm -rf src dist", "git rm -rf src")
        self.yes("rm src/new.txt", "rm -f src/c.txt draft/x.md", "rm -rf dist", "rm -rf dist/*", "rm *.txt", "rm -rf src/*.py",
                 "find . -name '*.pyc' -delete", "find src -name '*.log' -delete", "mv src lib", "rm -rf nothing",
                 "rm -rf node_modules dist", "find .git -name '*.lock' -delete", "rm -rf .git/rebase-merge")
        self.assertIn("src/new.txt", self.ask("rm -rf src"))
        self.git("add", ".")
        self.git("commit", "-qm", "two")
        self.yes("rm -rf src", "rm -rf src/*", "rm -rf draft", "find src -name '*.txt' -delete", "git rm -rf src")

    def test_other_repositories(self):
        self.git("clone", "-q", self.app, "copy")
        self.yes("rm -rf copy")
        self.write("copy/a.txt", "work\n")
        self.no("rm -rf copy")
        self.git("worktree", "add", "-q", "tree", "other")
        self.yes("git worktree remove --force tree")
        self.write("tree/new.txt", "work\n")
        self.no("git worktree remove --force tree", "git worktree remove -f tree")

    def test_no_repository(self):
        plain = tempfile.mkdtemp(dir=self.base)
        os.makedirs(plain + "/src")
        open(plain + "/src/x", "w").close()
        with open(plain + "/.homebound.json", "w") as file:
            file.write('{"keep_unsaved": true}')
        self.app = plain
        self.yes("rm -rf src", "git reset --hard")

    def test_off_by_default(self):
        self.write(".homebound.json", "{}")
        self.yes("git reset --hard", "git clean -fdx", "git checkout .", "rm -rf src")
        self.write(".homebound.json", '{"keep_unsaved": "yes"}')
        self.no("git status > x")

    def test_really_run(self):
        """Random work and random commands. What homebound allows is run, and no work may be gone after it."""
        chance, ran = random.Random(SEED), 0
        paths = ["", ".", "a.txt", "src", "new", "-- .", "-- a.txt b.txt", "HEAD -- .", "HEAD a.txt", "other -- src"]
        for turn in range(ROUNDS):
            if turn % 10 == 0:
                self.fresh()
            for name in chance.sample(["a.txt", "b.txt", "src/c.txt", "new/d.txt", "e.txt", "f.env"], 2):
                self.write(name, "work %d %s\n" % (turn, name))
                if chance.random() < 0.4 and not name.endswith(".env"):
                    self.git("add", name)
            if chance.random() < 0.2:
                self.git("stash", "-u", check=False)  # git does not do this in the middle of a conflict
            self.write(".homebound.json", '{"keep_unsaved": true}')  # an earlier `git rm -rf .` may have deleted it
            what = chance.choice(["reset", "reset --hard", "reset --merge", "reset --keep", "checkout", "checkout -f",
                                  "restore", "restore --staged", "restore -SW", "clean -f", "clean -fd", "clean -fdx",
                                  "clean -fX", "switch", "switch -f", "rm -f -r", "stash drop", "stash clear", "stash pop",
                                  "stash -u"])
            tail = "" if what.startswith("stash") else chance.choice(["other", ""]) if "switch" in what else chance.choice(paths)
            command = "git -c user.name=x -c user.email=x@x %s %s" % (what, tail)
            before = self.work(old=False)
            if self.ask(command) is None:
                ran += 1
                subprocess.run(command, shell=True, cwd=self.app, capture_output=True)
                with self.subTest(command=command, seed=SEED, turn=turn):
                    self.assertLessEqual(before, self.work())
        self.assertGreater(ran, ROUNDS // 4)

    def work(self, old=True):
        """The lines of work in all files and stashes. After a conflict one file holds two of them.

        With `old`, also in all commits and in what was staged for a stash. Before the command that is left out:
        `git stash pop` does drop a staged version of a file that was changed again before the stash.
        """
        found = set()
        for at, folders, files in os.walk(self.app):
            folders[:] = [name for name in folders if name != ".git"]
            for name in files:
                with open(os.path.join(at, name)) as file:
                    found.add(file.read())
        if old:
            lines = [line.split(" ", 1) for line in self.git("rev-list", "--all", "--reflog", "--objects").splitlines()]
        else:
            stashes = self.git("stash", "list", "--format=%H").split()
            trees = [tree for one in stashes for tree in (one, one + "^3")]  # the third parent holds the new files
            lines = [line.split(" ", 2)[2].split("\t") for tree in trees
                     for line in self.git("ls-tree", "-r", tree, check=False).splitlines()]
        for code, *name in lines:
            if name and name[0].endswith((".txt", ".env")):
                found.add(self.git("cat-file", "blob", code))
        return {line for text in found for line in text.splitlines() if line.startswith("work")}


if __name__ == "__main__":
    unittest.main()
