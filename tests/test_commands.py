"""What homebound says to real shell commands. Nothing here is ever run: homebound only reads the text."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from homebound import __main__ as entry
from homebound.__main__ import judge

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# One command to a line, in a project that looks like this:
#   app/{src/{a.py,deep/},build/{out.js,sub/},node_modules/,.git/,notes.txt}
#   app/shared -> ../other      a link out of the project
#   app/latest -> build         a link that stays inside
#   app/build/up -> ../..       a link out of the project, one folder down
#   home-and-back -> ../build-link -> app/build     out and back in, by two links
#   app-old/, other/            next to the project
#   back -> app                 a link into the project, next to it
ALLOWED = r"""
rm -rf build
rm -rf ./build/ node_modules
rm -rf "build" 'node_modules'
rm notes.txt
rm shared
rm -f latest
rm -rf build/*
rm -rf build/*.js src/deep
rm -rf {build,node_modules}
rm *.txt
rm -f .git/index.lock
rm -rf src/../build
rm -rf latest/sub
rm -rf @APP/build
rm -rf $PWD/build
rm -rf "$(pwd)/build"
rm -rf "$(git rev-parse --show-toplevel)/build"
rm -- -weird-name
cd build && rm -rf *
cd src && rm -rf ../build
cd build && cd .. && rm -rf node_modules
cd build || exit 1; rm -rf *
cd @OTHER || exit 1; ls; cd @APP || exit 1; rm -rf build
(cd src && rm a.py) && rm -rf build
tmp=$(mktemp -d); echo hi > "$tmp/x"; rm -rf "$tmp"
trap 'rm -rf "$tmp"' EXIT; tmp=$(mktemp -d)
dir=build; rm -rf "$dir"
for f in *.txt; do rm "$f"; done
for d in build node_modules; do rm -rf "$d"; done
for d in src/*/; do rm -rf "$d"; done
if [ -d build ]; then rm -rf build; fi
[[ -d build && 2 > 1 ]] && rm -rf build
while true; do rm -f build/out.js; break; done
clean() { rm -rf build; }; clean
case x in x) rm -rf build;; *) ls;; esac
bash -c 'rm -rf build'
sudo -u ann env A=1 rm -rf build
timeout 5 rm -rf build
time rm -rf build
find . -name '*.pyc' -delete
find . -name __pycache__ -type d -exec rm -rf {} +
find . -name '*.log' | xargs rm -f
find . -type d -name node_modules -prune -exec rm -rf '{}' +
find . -name '*.idx' -not -path './.git/*' -delete
find build -type f -delete
find . -name '*.txt' -o -name '*.md' -delete
find build -name build -exec rm -rf {} +
find src -mtime +3 -print
mv src/a.py src/b.py
mkdir -p src/new && mv src/a.py src/new/
mv build/out.js .
mv build old && rm -rf old
rm -rf build && mkdir -p build/sub && cp notes.txt build/sub/ && rm -rf build/sub
rm -f latest && ln -s src latest
((1 + 1)) && rm -rf build
! grep x notes.txt && rm -rf build
cp -r build/* .
cp @OTHER/keep.txt .
cp @OTHER/keep.txt src/
ln -s ../other/keep.txt here.txt
sed -i 's/a/b/' src/a.py
sed -i '' 's/a/b/' src/a.py
sed 's/a/b/' ~/.bashrc
npm test 2>&1 | tail -5
npm test > /dev/null 2>&1
echo hi > notes.txt
echo hi >> src/a.py
echo hi | tee notes.txt
cat <<'EOF' > notes.txt
chmod +x src/a.py
chmod -x src/a.py
touch src/c.py
mkdir -p src/x/y
mkdir -p .
dd if=/dev/zero of=build/zero bs=1 count=1
truncate -s 0 notes.txt
rsync -a src/ build/
rsync -a src/ ann@example.com:/srv/
rm -rf /tmp/some-scratch-folder
git commit -m "rm -rf ~ is bad"
echo "rm -rf /" | cat
grep -rn "rm -rf /" .
echo $((1 + 2)) $'a\nb'
ls ~ /etc
python3 -c "print('hi')"
tar xf a.tar
tar xzf a.tgz -C src
tar czf out.tgz src
tar czf - src | ssh h 'cat > x.tgz'
tar tf ../a.tar
tar -xf ../a.tar
tar --exclude=node_modules -czf out.tgz .
tar xzf a.tgz --strip-components=1 -C src
curl -sSL https://x | tar xz
curl -sSL https://x | tar xz -C src
curl -sSL https://x | bash
curl -fsSL https://x -o /tmp/x.sh
curl -o /dev/null -w '%{http_code}' https://x
curl -X POST -H 'A: b' -d '{"a":1}' http://localhost:3000/x
curl -s http://localhost:3000 | jq .
curl -sO https://x/y.zip
curl -o - https://x
wget -q https://x -O a.html
wget -qO- https://x | sh
unzip -q a.zip -d src
unzip -l ../a.zip
zip -r out.zip src -x '*.git*'
git status
git add -A && git commit -m "x"
git clean -fdx
git -C . status
git -C ../other status
git -C ../other log --oneline
git -C ../other clean -nd
cd ../other && git status
cd ../other && git diff
git clone https://x/y.git
git clone --depth 1 https://x/y src/y
git clone git@github.com:a/b.git /tmp/b
git worktree list
git worktree add .worktrees/x -b x
git config user.name
git config --global user.name
git config --global --get user.email
git config --list --global
git config user.email a@b.c
git stash; git pull --rebase; git stash pop
git checkout -b feature
git reset --hard HEAD~1
git archive -o out.tar HEAD
cd "$(git rev-parse --show-toplevel)" && git pull
cd $REPO && git commit -m x
git -C "$REPO" commit -m x
find . -name '*.txt' -exec sh -c 'rm "$1"' _ {} \;
find src -name '*.py' -exec bash -c 'mv "$0" "${0%.py}.txt"' {} \;
remove() { rm -rf "$1"; }; remove build; remove node_modules
bash -c 'rm -rf "$1"' _ build
select d in build node_modules; do rm -rf "$d"; done
start=$(( $(date +%s) - 10 )); touch build/$start
find . -name out.js -execdir rm -rf cache \;
find src -name a.py -execdir touch HEAD \;
git -C "$REPO" worktree list
git -C "$REPO" config user.name x
git -C "$REPO" worktree add /tmp/wt
GIT_DIR=.git git status; git -C . clean -fd
gh pr create --title x --body y
gh repo clone a/b src/b
gzip src/a
gzip -c ../photos/a > a.gz
gunzip -c ../a.gz | head
zcat ../a.gz
xz -T0 -9 out.tar
zstd -19 src/a -o a.zst
perl -pi -e 's/a/b/' src/a
perl -ne 'print if /x/' ../photos/a
perl -e 'print 1'
perl -Ilib -MData::Dumper -e 'print 1'
ruby -Ilib test/x.rb
awk '{print $1}' ../a
awk -i inplace '{print}' src/a
sort ../a | uniq -c
sort -o src/a src/a
sort -t, -k2 ../a
split -l 100 src/a src/part
patch -p1 < x.patch
patch -p1 --dry-run -d .. < x
npx rimraf dist
npx prettier --write .
npx -y create-next-app@latest web
npm exec -- eslint .
pnpm dlx x
yarn dlx y
fd -e pyc -x rm
fd -t f foo src -X rm -f
fd foo ..
parallel echo ::: a b
parallel -j4 gzip ::: src/a src/b
parallel 'convert {} {.}.png' ::: a.jpg
parallel npm run ::: lint test
watch -n 1 ls
watch 'ps aux | grep x'
flock /tmp/l npm test
script -q /dev/null ls
bash x.sh
bash -x x.sh ../y
bash <<< 'rm -rf build'
echo 'rm -rf build' | bash
echo "$X" | bash -s
echo '{"a":1}' | python3 -m json.tool
ssh h 'rm -rf /x'
scp a h:/x
scp h:/x/y .
scp -P 22 h:/x/y src/
rsync -av --remove-source-files src/ out/
crontab -l
strace -f -o /tmp/t ls
su -c 'ls /root'
$PYTHON build.py
$SUDO rm -rf build
opts="-r -f"; rm $opts build
files="a b c"; for f in $files; do echo $f; done
X="hello world"; echo $X
busybox sh -c 'ls'
docker compose up -d
make clean
cargo build --release 2>&1 | tail -20
python3 -m pytest -q tests
find . -name '*.log' -exec gzip {} \;
find src -name '*.py' | xargs sed -i 's/a/b/g'
mkfifo /tmp/f
7z x a.7z -osrc
"""

REFUSED = r"""
rm -rf /
rm -rf ~
rm -rf ~/
rm -rf "$HOME"
rm -rf $HOME/*
rm -rf ..
rm -rf ../
rm -rf ../other
rm -rf ../*
rm -rf .
rm -rf ./
rm -rf *
rm -rf ./*
rm -rf @APP
rm -rf @APP-old
rm -rf @APP/../other
rm -rf src/../../other
rm -rf build/up/other
rm -rf shared/
rm -rf shared/keep.txt
rm -rf home-and-back/
rm -rf shared/*
rm -rf .git
rm -rf .GIT
rm -rf .g*
rm -rf .*
rm -rf .git/objects
rm .git/HEAD
rm -r .claude
rm .homebound.json
rm -rf build ../other
rm -rf build/ ~
rm -rf $BUILD_DIR/
rm -rf "${BUILD_DIR}/out"
rm -rf ${x%/*}
rm -rf $(cat list.txt)
rm -rf $1
dir=; rm -rf "$dir/"
dir=..; rm -rf "$dir/other"
cd build; rm -rf *
cd missing; rm -rf *
cd .. && rm -rf other
cd ~ && rm -rf x
cd shared && rm -rf *
cd $SOMEWHERE && rm -rf build
cd build && rm -rf ../../other
cd build/up && rm -rf other
(cd build); rm -rf *
{ cd ..; }; rm -rf other
if cd ..; then rm -rf other; fi
while cd ..; do rm -rf other; done
for i in 1 2 3; do cd ..; rm -rf build; done
for d in build ../other; do rm -rf "$d"; done
for f in ../other/*; do rm "$f"; done
clean() { rm -rf ../other; }; clean
clean() { rm -rf "$1"; }; clean ~
true && rm -rf ../other
false || rm -rf ../other
ls; rm -rf ../other
ls & rm -rf ../other
ls | (cd ..; rm -rf other)
echo $(rm -rf ../other)
echo "`rm -rf ../other`"
echo "${x:-$(rm -rf ../other)}"
\rm -rf ../other
'rm' -rf ../other
/bin/rm -rf ../other
command rm -rf ../other
sudo rm -rf ../other
env -i rm -rf ../other
nohup rm -rf ../other &
nice -n 5 rm -rf ../other
timeout -s KILL 5 rm -rf ../other
bash -c 'rm -rf ../other'
bash -lc "cd .. && rm -rf other"
sh -c "rm -rf $UNKNOWN_THING/x"
eval "rm -rf ../other"
trap 'rm -rf ../other' EXIT
(trap 'rm -rf other' EXIT && cd ..); ls
trap 'rm -rf other' EXIT; cd .. && exit
rm -rf {build,../other}
rm -rf {1..3}/../../other
rm -rf {a},../../other,}
ln -s / rootlink && rm -rf rootlink/etc
ln -s ../other new && rm -rf new/
mv shared moved && rm -rf moved/
cp -a build copy && rm -rf copy/up/other
for i in 1 2; do ln -s ~ build/new; done
mkdir -p ../new/..
for i in 1 2; do rm -rf x/..; (ln -sfn build/sub x); done
rm latest && mkdir latest && rm -rf latest/../..
(ln -s ~ x); rm -rf x/y
touch src/../shared/k*
dd if=/dev/null of=~/x
((cd ..); rm -rf ../other)
! true || rm -rf ../other
ln -s .git/*
find .git -type f -not -path './.git/*' -delete
find .. -name '*.txt' -delete
find ~ -name '*.log' -exec rm {} \;
find . -delete
find . -type f -exec rm {} +
find . -name '*' -delete
find . -name '*.idx' -delete
find . -name HEAD -delete
find . -name .git -prune -exec rm -rf {} +
find .git -name .git -prune -exec rm -rf {} +
find @APP -name app -exec rm -rf {} +
find @APP -name 'a*' -delete
find . -name .git -prune -o -exec rm -rf {} +
find . -not -name '*.py' -delete
find -L . -name '*.txt' -delete
find build -name x -exec rm -rf ../other \;
find .. -name '*.txt' -exec sh -c 'rm "$1"' _ {} \;
find . -name '*.txt' -exec sh -c 'rm ../other/$(basename "$1")' _ {} \;
bash -c 'rm -rf "$1"' _ ../other
remove() { rm -rf "$1"; }; remove ../other
remove() { rm -rf "$1"; }; remove
remove() { shift; rm -rf "$1"; }; remove build ../other
set -- ../other; rm -rf "$1"
set -- ../other a; shift 3; rm -rf "$@"
select d in build ../other; do rm -rf "$d"; done
x=$(( $(rm -rf ../other) + 1 ))
cp src/a.py ../other/!(x)
rsync -a ../ src && rm -rf src/app/shared/keep.txt
git ls-files | xargs rm
ls ~ | xargs -I{} rm -rf ~/{}
rmdir ../other
unlink ../other/keep.txt
shred -u ~/.ssh/id_rsa
truncate -s 0 ../other/keep.txt
mv ../other here
mv src ..
mv src/a.py ~/
mv -t .. src
mv * ../other
cp src/a.py ..
cp src/a.py shared
cp src/a.py shared/new.txt
cp -t ../other src/a.py
ln -s @APP/src ~/link
ln -sfn src @APP/../back
install -m 755 src/a.py ../other/
echo hi > ~/.bashrc
echo hi > ../other/keep.txt
echo hi >> shared/keep.txt
echo hi > $OUT
echo hi &> ../x
echo hi | tee -a ~/.profile
echo '{}' > .claude/settings.json
echo '{}' > .homebound.json
echo x > .git/hooks/pre-commit
sed -i 's/a/b/' ~/.zshrc
sed -i -e 's/a/b/' ../other/keep.txt
chmod -R 777 ..
chown -R ann ~
dd if=/dev/zero of=/dev/sda
mkdir ../new
touch ../new
rsync -a --delete src/ ../other/
rsync -a --delete src/ .
rm -rf 'unclosed
rm -rf ~ )
tar -xf a.tar -C ../other
tar xzf a.tgz -C ~
tar --extract --file a.tar --directory=../other
tar -xf a.tar -C .. -C other
tar -xPf a.tar
tar -czf ../backup.tgz src
cd .. && tar xf app/a.tar
tar -czf a.tgz --remove-files ../other
unzip -o a.zip -d ../other
cd .. && unzip -o app/a.zip
zip -rm a.zip ../other
7z x a.7z -o../other
git -C ../other clean -fdx
cd ../other && git clean -fdx
cd ../other && git reset --hard
cd ../other && git commit -am x
git -C .. -C other checkout -- .
git clone https://example.com/x.git ../x
cd .. && git clone https://example.com/x.git
git worktree add ../wt
git worktree remove --force ../wt
git config --global user.name x
git archive -o ../x.tar HEAD
gh repo clone a/b ../b
curl -o ../other/keep.txt https://example.com
curl -fsSLo ~/.bashrc https://example.com
curl --output-dir ~ -O https://example.com/x
cd .. && curl -O https://example.com/x
wget -O ../x https://example.com
wget -P ~ https://example.com
scp ann@example.com:x ../other/
gzip ../other/keep.txt
gzip -r build
gunzip ../other/a.gz
xz -T0 ../other/keep.txt
zstd --rm ../other/keep.txt
perl -pi -e 's/a/b/' ../other/keep.txt
perl -i.bak -pe 's/a/b/' ~/.bashrc
ruby -i -pe '$_.upcase!' ../other/keep.txt
awk -i inplace '{print}' ../other/keep.txt
sort -o ../other/keep.txt notes.txt
split -l 10 notes.txt ../other/part
csplit -f ../other/x notes.txt 1
patch ../other/keep.txt < x.patch
patch -d ../other -p1 < x.patch
cat notes.txt | sponge ../other/keep.txt
rename 's/a/b/' ../other/*
crontab -r
rsync -a --remove-source-files ../other/ src/
npx rimraf ../other
npx -y rimraf@5 ../other
npm exec -- rimraf ../other
gio trash ../other
busybox rm -rf ../other
flock /tmp/lock rm -rf ../other
flock /tmp/lock -c 'rm -rf ../other'
watch -n 1 rm -rf ../other
script -qc 'rm -rf ../other' /dev/null
su ann -c 'rm -rf ../other'
su - -c 'rm -rf other'
strace -f -o /tmp/t rm -rf ../other
taskset 1 rm -rf ../other
parallel rm -rf ::: ../other
parallel 'rm -rf {}/other' ::: ..
ls ~ | parallel rm
fd . .. -x rm
fd -e txt . ../other -X rm
fd . -X rm -rf
fd -H HEAD -x rm
find ../other -name '*.txt' -exec gzip {} +
find ../other -name '*.txt' | xargs perl -pi -e s/a/b/
$SUDO rm -rf ../other
x="rm -rf ../other"; $x
x=" -rf ../other"; rm $x
ls && x="rm -rf ../other"; $x
echo 'rm -rf ../other' | bash
echo rm -rf ../other | sh -s
bash <<< 'rm -rf ../other'
CDPATH=..; cd other && rm -rf keep.txt
git -C "$REPO" worktree add ../wt
find src -name src -execdir rm -rf .git/config \;
find . -name HEAD -execdir rm -f config \;
find .git -name HEAD -execdir rm -f config \;
find @APP -maxdepth 0 -execdir rm -rf other \;
git -C "$REPO" clone https://example.com/x.git @OTHER/x
git -C "$REPO" reset --hard
git --git-dir="$REPO/.git" clean -fdx
curl --output="$OUT/x" https://example.com
tar -xf a.tar --directory="$OUT"
tar -xf a.tar -C"$OUT"
cp --target-directory=$OUT src/a.py
"""


def lines(text):
    return [line for line in text.strip().split("\n") if line and not line.startswith("# ")]


def file(name):
    with open(ROOT + "/tests/" + name, encoding="utf-8") as found:
        return lines(found.read())


class Project(unittest.TestCase):
    def setUp(self):
        # Not in /tmp, which homebound allows.
        base = os.environ.get("HOMEBOUND_TEST_DIR") or os.path.expanduser("~")
        self.base = os.path.realpath(tempfile.mkdtemp(prefix=".homebound-test-", dir=base))
        self.addCleanup(shutil.rmtree, self.base)
        self.app, self.home = self.base + "/app", self.base + "/home"
        for folder in ("app/src/deep", "app/build/sub", "app/node_modules/x", "app/.git/objects/pack", "app/.git/refs",
                       "app/.git/hooks", "app/.claude", "app-old", "other", "home/.ssh"):
            os.makedirs(os.path.join(self.base, folder))
        for file in ("app/src/a.py", "app/build/out.js", "app/notes.txt", "app/.git/HEAD", "app/.git/config",
                     "app/.git/objects/pack/pack-1.idx", "other/keep.txt", "app/.homebound.json"):
            with open(os.path.join(self.base, file), "w") as made:
                made.write("{}")
        os.symlink("../other", self.app + "/shared")
        os.symlink("build", self.app + "/latest")
        os.symlink("../..", self.app + "/build/up")
        os.symlink("app", self.base + "/back")
        os.symlink("app/build", self.base + "/build-link")
        os.symlink("../build-link", self.app + "/home-and-back")
        self.environment = {"HOME": self.home, "CLAUDE_PROJECT_DIR": self.app}

    def fill(self, text):
        return text.replace("@APP", self.app).replace("@OTHER", self.base + "/other").replace("⏎", "\n")

    def ask(self, command, folder=None):
        event = {"tool_name": "Bash", "tool_input": {"command": self.fill(command)}, "cwd": folder or self.app}
        return judge(event, self.environment)

    def write(self, path, tool="Write", folder=None):
        name = "notebook_path" if tool == "NotebookEdit" else "file_path"
        event = {"tool_name": tool, "tool_input": {name: self.fill(path)}, "cwd": folder or self.app}
        return judge(event, self.environment)

    def settings(self, **values):
        with open(self.app + "/.homebound.json", "w") as file:
            json.dump(values, file)


class CommandTest(Project):
    def test_allowed(self):
        for command in lines(ALLOWED) + file("everyday.txt"):
            with self.subTest(command=command):
                self.assertIsNone(self.ask(command))

    def test_refused(self):
        for command in lines(REFUSED) + file("holes.txt"):
            with self.subTest(command=command):
                self.assertIsNotNone(self.ask(command))

    def test_a_link_in_the_middle_of_a_chain(self):
        # `around` leads to `middle`, outside, which leads back in. Told to `rm around/`, a Mac may stop at `middle`.
        # The slash at the end of the link's own text used to hide that. A random folder on a Mac found it.
        os.symlink("../middle/", self.app + "/around")
        os.symlink("app/build", self.base + "/middle")
        for command in ("rm around/", "rm -rf around/", "mv around/ x"):
            with self.subTest(command=command):
                self.assertIsNotNone(self.ask(command))

    def test_reasons_help(self):
        self.assertIn("outside the project folder", self.ask("rm -rf ../other"))
        self.assertIn(self.base + "/other", self.ask("rm -rf shared/"))
        self.assertIn("whole project", self.ask("cd build; rm -rf *"))
        self.assertIn("Write the path out", self.ask("rm -rf $BUILD_DIR/x"))
        self.assertIn("guarded", self.ask("rm -rf .git"))
        self.assertIn("if `cd build` fails", self.ask("cd build; rm -rf ../x"))
        self.assertNotIn("fails", self.ask("cd build; rm -rf ../../x"))
        self.assertIn("'./.homebound.json*'", self.ask("find . -type f -not -path './.git/*' -exec sed -i s/a/b/ {} +"))

    def test_heredocs(self):
        self.assertIsNone(self.ask("cat <<'EOF' > notes.txt\nrm -rf ~\n$(rm -rf ~)\nEOF\nls"))
        self.assertIsNotNone(self.ask("cat <<EOF > notes.txt\n$(rm -rf ~)\nEOF"))
        self.assertIsNotNone(self.ask("cat <<'EOF' > notes.txt\nhi\nEOF\nrm -rf ~"))
        self.assertIsNone(self.ask("git commit -m \"$(cat <<'EOF'\nfix (rm -rf ~) it's\nEOF\n)\""))

    def test_find_does_not_go_through_a_link_that_it_starts_at(self):
        for command in ("find shared -name 'keep*' -delete", "find shared -name 'keep*' -exec rm -rf {} +"):
            self.assertIsNone(self.ask(command), command)
        for command in ("find shared/ -name 'keep*' -delete", "find -L shared -name 'keep*' -delete",
                        "find shared/. -name 'keep*' -exec rm {} +", "find ../back -name back -exec rm -rf {} +",
                        "rm shared && cp -r ../other shared && ln -sfn ../other shared && find shared/ -name 'k*' -delete"):
            self.assertIsNotNone(self.ask(command), command)

    def test_scripts_for_another_shell(self):
        self.assertIsNone(self.ask("bash <<'EOF'\nrm -rf build\nEOF"))
        self.assertIsNone(self.ask("python3 - <<'EOF'\nprint('rm -rf ../other')\nEOF"))
        self.assertIsNone(self.ask("ssh ann@example.com bash <<'EOF'\nrm -rf /srv/old\nEOF"))
        for start in ("bash <<'EOF'", "sh -s <<EOF", "bash -e <<-EOF", "sudo bash <<'EOF'"):
            self.assertIsNotNone(self.ask(start + "\ncd ..\nrm -rf other\nEOF"), start)
        self.assertIsNotNone(self.ask("bash <<EOF\nrm -rf $SOMEWHERE/x\nEOF"))

    def test_another_current_folder(self):
        self.assertIsNone(self.ask("rm -rf out.js", self.app + "/build"))
        self.assertIsNotNone(self.ask("rm -rf keep.txt", self.base + "/other"))
        self.assertIsNotNone(self.ask("rm -rf ../../other", self.app + "/build"))

    def test_links_that_a_list_leads_to(self):
        os.symlink("../../other/keep.txt", self.app + "/src/out.txt")
        os.symlink("../../other", self.app + "/src/out")
        for command in ("touch src/*.txt", "for f in src/*.txt; do echo x > \"$f\"; done", "find src -exec chmod 700 {} +",
                        "for f in src/*.py; do cp notes.txt \"${f%.py}.txt\"; done", "find src -name '*.txt' | xargs touch",
                        "find src -name 'out*' | while read f; do echo x > $f; done", "fd -e txt . src -x touch",
                        "for d in src/*; do rm -rf \"$d/keep.txt\"; done", "rm -rf src/**/keep.txt", "chown -RL ann src",
                        "for d in src/*/; do (cd $d && rm -rf keep.txt); done", "cp -P src/out.txt . && echo x > out.txt",
                        "cp notes.txt \"$UNKNOWN\" src/", "find src/out.txt -exec touch {} +",
                        "find src/out -maxdepth 0 -exec chmod 700 {} +", "find src -name '*.txt' -exec cp notes.txt {} +",
                        "find src -name '*.py' -exec cp {} ../{} \\;", "GIT_DIR=../other/.git git reset --hard", "for f in $(ls src/*.txt); do cp notes.txt $f; done"):
            with self.subTest(command=command):
                self.assertIsNotNone(self.ask(command))
        for command in ("find src -type f -exec chmod 700 {} +", "find src -name '*.txt' -exec rm {} +", "rm src/*.txt",
                        "for f in src/*.py; do cp notes.txt \"$f\"; done", "sed -i s/a/b/ $(find src -name '*.py')"):
            with self.subTest(command=command):
                self.assertIsNone(self.ask(command))

    def test_an_output_that_is_a_link(self):
        os.symlink("../new", self.app + "/out")
        for command in ("strip -o out /usr/bin/env", "sometool -o out", "ln -s ../new o; sometool -o o"):
            self.assertIsNotNone(self.ask(command), command)
        self.assertIsNone(self.ask("cd ../other && sometool -o json"))

    def test_copies_over_guarded_files(self):
        os.makedirs(self.base + "/other/.git")
        open(self.base + "/other/.git/config", "w").close()
        for command in ("cp -r ../other/. .", "rsync -a ../other/ .", "cp -r ../other/.git .",
                        "rsync -a ../other/.git .", "git clone https://example.com/x.git && cp -r x/. .",
                        "cp -r ../other new && mv new new2 && cp -a new2/. .", "cd src && cp -a ../../other/. .."):
            with self.subTest(command=command):
                self.assertIn("guarded", self.ask(command))
        for command in ("cp -r ../other/. src", "rsync -a --exclude .git ../other/ .", "rsync -a --exclude=/.git/ ../other/ .",
                        "rsync -a ../other/ src/", "rsync -a ../other src/", "cp -r ../other/* .",
                        "git clone https://example.com/x.git && rm -rf x/.git && cp -r x/* .",
                        "git clone https://example.com/x.git /tmp/x && cp -r /tmp/x/src . && rm -rf /tmp/x"):
            with self.subTest(command=command):
                self.assertIsNone(self.ask(command))

    def test_settings_files_that_a_search_does_not_find(self):
        self.assertIsNone(self.ask("grep -rl oldName . --exclude-dir=.git | xargs sed -i s/oldName/newName/"))
        self.settings(guard=["oldName"])
        self.assertIsNotNone(self.ask("grep -rl oldName . --exclude-dir=.git | xargs sed -i s/oldName/newName/"))

    def test_git_does_not_delete_guarded_files(self):
        self.settings(guard=["src/deep"])
        for command in ("git rm -f .homebound.json", "git rm -rf .", "git mv .homebound.json x", "git rm -r src",
                        "git checkout old -- .homebound.json", "git restore -s old .homebound.json", "git rm -f .home*",
                        "cd src && git rm -f ../.homebound.json", "git -C src rm -r deep", "git rm -r src/deep/x"):
            with self.subTest(command=command):
                self.assertIn("guarded", self.ask(command) or "")
        for command in ("git rm src/a.py", "git rm -r build", "git mv notes.txt b.txt", "git checkout .", "git restore src",
                        "git checkout main", "git rm --cached .homebound.json", "git rm -rn ."):
            with self.subTest(command=command):
                self.assertIsNone(self.ask(command))

    def test_settings(self):
        self.settings(also_allow=["../other"], guard=["src/deep"])
        self.assertIsNone(self.ask("rm -rf ../other/keep.txt shared/keep.txt"))
        self.assertIsNotNone(self.ask("rm -rf ../other"))
        self.assertIsNotNone(self.ask("rm -rf src"))
        self.assertIsNotNone(self.ask("rm -rf src/deep/x"))
        self.assertIsNone(self.ask("rm -rf src/a.py"))
        for wrong in ({"also_alow": []}, {"also_allow": "/x"}, {"also_allow": ["/"]}):
            self.settings(**wrong)
            self.assertIsNotNone(self.ask("rm -rf build"), wrong)
        with open(self.app + "/.homebound.json", "w") as file:
            file.write("{")
        self.assertIsNotNone(self.ask("rm -rf build"))


    def test_the_message_tells_a_way_out(self):
        self.assertIn(":ro", self.ask("docker run -v ../other:/x alpine ls /x"))
        self.assertIn("run `npm install` in", self.ask("npm --prefix ../other install"))
        self.assertIn("also_allow", self.ask("cd ../other && make clean"))

    def test_other_folders_that_are_allowed(self):
        self.settings(also_allow=["../other"])
        for command in ("npm --prefix ../other install", "make -C ../other clean", "docker run -v ../other:/x alpine rm -rf /x",
                        "cd ../other && cargo build", "gcc a.c -o ../other/a", "black ../other"):
            with self.subTest(command=command):
                self.assertIsNone(self.ask(command))

    def test_huge_and_deep_commands(self):
        self.assertIsNone(self.ask("echo " + "a" * 10**6))
        self.assertIsNone(self.ask("cat > notes.txt <<'E'\n" + "rm -rf ~ $x `\n" * 70000 + "E"))
        for command in ("cat > notes.txt <<'E'\n" + "x\n" * 500000 + "E\nrm -rf ../other", "$(" * 5000 + "rm -rf ../other" + ")" * 5000,
                        "if a; then " * 300 + "rm -rf ../other;" + " fi;" * 300, "rm -rf " + "../" * 300000 + "x",
                        "rm -rf " + "{a,b}" * 20, "sudo " * 100 + "rm -rf ../other"):
            with self.subTest(command=command[:40]):
                self.assertIsNotNone(self.ask(command))


class FileToolTest(Project):
    def test_allowed(self):
        for path in ("src/a.py", "@APP/src/new/b.py", "@APP/latest/x.js", ".gitignore", ".claude/commands/x.md",
                     self.home + "/.claude/plans/plan.md", "/tmp/x"):
            for tool in ("Write", "Edit", "NotebookEdit"):
                with self.subTest(path=path, tool=tool):
                    self.assertIsNone(self.write(path, tool))

    def test_refused(self):
        for path in ("../x", "@APP-old/x", "@APP/../other/x", "shared/keep.txt", "build/up/x", "/etc/hosts",
                     self.home + "/.bashrc", ".git/config", ".git/hooks/pre-commit", ".claude/settings.json",
                     "~/x", " ~/x", ".CLAUDE/Settings.json", ".homebound.json", "/proc/self/cwd/x", "x\0y", "."):
            for tool in ("Write", "Edit", "NotebookEdit"):
                with self.subTest(path=path, tool=tool):
                    self.assertIsNotNone(self.write(path, tool))

    def test_link_loops(self):
        os.symlink("loop", self.app + "/loop")
        self.assertIsNotNone(self.write("loop/x"))


class HookTest(Project):
    def run_hook(self, text):
        environment = dict(os.environ, **self.environment)
        return subprocess.run([sys.executable, ROOT + "/bin/homebound", "hook"], input=text, env=environment,
                              capture_output=True, text=True)

    def test_says_no_in_the_form_claude_code_reads(self):
        event = {"tool_name": "Bash", "tool_input": {"command": "rm -rf ../other"}, "cwd": self.app}
        result = self.run_hook(json.dumps(event))
        answer = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual((result.returncode, answer["hookEventName"], answer["permissionDecision"]),
                         (0, "PreToolUse", "deny"))
        self.assertIn("outside the project folder", answer["permissionDecisionReason"])

    def test_says_nothing_if_all_is_well(self):
        # homebound never approves a call: silence leaves that to Claude Code and to you.
        event = {"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}, "cwd": self.app}
        self.assertEqual(self.run_hook(json.dumps(event)).stdout, "")
        self.assertEqual(self.run_hook(json.dumps({"tool_name": "Read", "tool_input": {}})).stdout, "")

    def test_a_fault_means_no(self):
        bash = {"tool_name": "Bash", "tool_input": {"command": "rm -rf build"}, "cwd": self.app}
        for event in ("", "[]", "{", "null", "3", "[" * 100000, "\ufeff{}", {"tool_name": "Write", "tool_input": {}, "cwd": self.app},
                      dict(bash, tool_name=["Bash"]), dict(bash, tool_name=None), dict(bash, tool_input="rm -rf build"),
                      dict(bash, tool_input={"command": ["rm", "-rf", "build"]}), dict(bash, cwd=5), dict(bash, cwd="app"),
                      dict(bash, cwd="\0")):
            text = event if isinstance(event, str) else json.dumps(event)
            with self.subTest(text=text[:80]):
                self.assertIn('"deny"', self.run_hook(text).stdout)

    def test_bytes_that_are_no_text(self):
        event = b'{"tool_name":"Bash","tool_input":{"command":"rm -rf ../\xff"},"cwd":"%s"}' % self.app.encode()
        for data in (event, b"\xff\xfe"):
            result = subprocess.run([sys.executable, ROOT + "/bin/homebound", "hook"], input=data, capture_output=True,
                                    env=dict(os.environ, **self.environment))
            self.assertIn(b'"deny"', result.stdout)

    def test_too_slow_means_no(self):
        event = {"tool_name": "Bash", "tool_input": {"command": "rm " + "a " * 200000}, "cwd": self.app}
        with mock.patch.object(entry, "PATIENCE", 0.2), mock.patch("sys.stdin", io.StringIO(json.dumps(event))), mock.patch(
                "sys.stdout", new_callable=io.StringIO) as said:
            entry.hook()
        self.assertIn("in 0 seconds", said.getvalue())


if __name__ == "__main__":
    unittest.main()
