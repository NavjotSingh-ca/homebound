"""Build tools, compilers, converters and the like: where they work, and which of their arguments name what they change.

programs.py follows the programs whose arguments need more thought. Most of this file is tables. Here, a target that
homebound cannot work out is refused only if the program is known to write to it.
"""

import os
import re

from . import core
from .parts import Field, Mystery, Refuse, unknown_option
from .programs import git_at, plain
from .wrappers import take_options

# Build tools change things in one folder: the current one, or the one that an option names. After the options come the
# first words with which they only read, or work somewhere of their own. "none" stands for no word at all, and a list
# that starts with "only" holds the words with which they do change something there.
NODE = ("none ls list ll la view v info show outdated audit why explain help root bin prefix ping whoami search doctor fund query "
        "sbom docs repo bugs config login logout cache licenses store test t run_test run_lint run_typecheck -g --global")
WORKERS = {
    "npm": ("--prefix -C", NODE), "pnpm": ("-C --dir --prefix", NODE), "yarn": ("--cwd", NODE[5:] + " versions global"),
    "bun": ("--cwd", "only install i ci add a remove rm update build link unlink patch run"),
    "make": ("-C --directory", "-n --just-print --recon -q --question help"), "ninja": ("-C", "-n -h"),
    "cargo": ("-C --manifest-path", "none tree metadata search locate-project read-manifest pkgid info help install uninstall "
                                    "login logout owner yank --list -V"),
    "go": ("-C", "only build get mod work fmt generate fix clean"),
    "uv": ("--directory --project", "none tree help python cache tool auth self pip_list pip_show pip_freeze pip_check pip_tree"),
    "poetry": ("-C --directory -P --project", "none show check config about help search self cache debug env_info env_list"),
    "pdm": ("-p --project", "none list show info config search cache self outdated"),
    "hatch": ("-p --project", "none status version env_show env_find dep_show config python self"),
    "pipenv": ("", "none graph check verify requirements --venv --where --py"),
    "composer": ("-d --working-dir", "none show info outdated why why-not depends prohibits licenses validate audit status search "
                                     "diagnose about help list global"),
    "bundle": ("--gemfile", "list show info outdated check platform licenses doctor env help"),
    "mvn": ("-f --file", "none dependency:tree help:effective-pom -v"),
    "gradle": ("-p --project-dir -b --build-file", "none tasks projects properties dependencies help -m -v"),
    "meson": ("-C", "none introspect -v"), "rake": ("-C --directory", "-T -P -D -n --tasks"),
    "just": ("-d --working-directory", "-l -n --summary --show --dump --evaluate --variables"),
    "task": ("-d --dir", "-l -a --list-all"), "ant": ("-f -file -buildfile", "-p -projecthelp"),
    "swift": ("--package-path -C --chdir", "only build run test package"),
    "xcodebuild": ("-project -workspace", "-list -version -showsdks -showBuildSettings"),
    "pod": ("--project-directory", "none search list env repo"), "flutter": ("", "none doctor devices config channel analyze"),
    "terraform": ("-chdir", "none plan validate show output providers graph version console state_list state_show workspace_list"),
    "turbo": ("--cwd", "none ls query"), "nx": ("", "none graph show report list"), "lerna": ("", "none ls list changed diff"),
    "deno": ("", "only install add remove compile bundle fmt"), "mix": ("", "none help deps.tree"),
    "stack": ("", "none ls path query"), "cabal": ("", "none list info"), "sbt": ("", "none about"), "zig": ("", "only build"),
    "next": ("", "only build"), "vite": ("", "only build"), "astro": ("", "only build"), "nuxt": ("", "only build generate"),
    "tsc": ("-p --project -b --build", "--noEmit --showConfig --listFilesOnly -v -h"), "cmake": ("-B --build --install", ""),
    "webpack": ("--context", "-v -h"), "rollup": ("", "-v -h"), "parcel": ("", "only build"), "gulp": ("--cwd", "-T --tasks"),
    "grunt": ("--base", "-h"), "scons": ("-C --directory", "-n -h"), "waf": ("-t --top", "-h"),
    "bazel": ("", "none query cquery aquery info version help"), "buck2": ("", "none query cquery targets audit help"),
    "tox": ("--root", "-l"), "nox": ("", "-l"), "pre-commit": ("", "only install run autoupdate uninstall"),
    "husky": ("", "only init install"), "prisma": ("", "only migrate generate"),
    "rails": ("", "only db:drop db:reset db:migrate db:rollback db:seed db:setup db:create generate g destroy d"),
    "dotnet": ("", "only build clean restore publish pack add remove format"),
    "hg": ("-R --repository --cwd", "none status st log diff cat annotate blame heads branches tags id identify summary paths "
                                   "files manifest root help incoming outgoing"),
    "hugo": ("-s --source", "version env list config help"),
}
GOES = {"terraform", "go", "hugo"}  # to these, all other paths start from that folder
SAME = {"gmake": "make", "mvnw": "mvn", "gradlew": "gradle", "tofu": "terraform", "pip3": "pip", "g++": "gcc", "c++": "gcc",
        "cc": "gcc", "clang": "gcc", "clang++": "gcc", "youtube-dl": "yt-dlp", "mamba": "conda", "micromamba": "conda",
        "python3": "python", "pypy": "python", "nodejs": "node", "mariadb-dump": "mysqldump", "xelatex": "pdflatex", "buck": "buck2", "bazelisk": "bazel",
        "lualatex": "pdflatex", "latexmk": "pdflatex", "goimports": "gofmt", "gofumpt": "gofmt", "shfmt": "gofmt",
        "podman": "docker", "nerdctl": "docker", "finch": "docker", "docker-compose": "docker", "oc": "kubectl",
        "apptainer": "singularity", "tsx": "node", "ts-node": "node", "c8": "nyc", "magick": "convert", "unix2dos": "dos2unix", "tiged": "degit"}
READS = {"--dry-run", "--dry_run", "--help", "--version", "--list"}

# Options that name a file or folder to write. `-o`, `--output` and other names that say so count for every program
# that is not in OTHER_O, but only the ones here have to be clear.
OUTPUTS = {
    "mypy": "--html-report --cache-dir --txt-report --xml-report", "nyc": "--report-dir --reports-dir --temp-dir", "gcc": "-o", "ld": "-o", "as": "-o", "strip": "-o", "rustc": "-o --out-dir", "swiftc": "-o", "ghc": "-o -outputdir", "nasm": "-o",
    "cargo": "--target-dir --root", "go": "-o -coverprofile -cpuprofile -memprofile", "javac": "-d -s -h", "kotlinc": "-d",
    "scalac": "-d", "uv": "-t --target --prefix -o --output-file", "gem": "-i --install-dir -n --bindir",
    "pip": "-t --target --prefix --root -d --dest --src -w --wheel-dir --log --report",
    "conda": "-p --prefix", "npm": "--pack-destination", "pnpm": "--pack-destination --modules-dir", "yarn": "--modules-folder",
    "bundle": "--path", "cmake": "--prefix", "meson": "--destdir", "dotnet": "-o --output",
    "tsc": "--outDir --outFile --declarationDir --tsBuildInfoFile", "esbuild": "--outfile --outdir", "vite": "--outDir",
    "webpack": "-o --output-path", "rollup": "-o -d --file --dir", "parcel": "--dist-dir", "babel": "-o -d --out-dir --out-file",
    "swc": "-o -d --out-dir --out-file", "postcss": "-o -d --output --dir", "tailwindcss": "-o --output", "sass": "",
    "pandoc": "-o --output --extract-media", "rsvg-convert": "-o --output", "mmdc": "-o --output", "dot": "-o", "cwebp": "-o",
    "gs": "-o -sOutputFile", "pdflatex": "-outdir -output-directory -auxdir", "pg_dump": "-f --file", "pg_dumpall": "-f --file",
    "mysqldump": "-r --result-file -T --tab", "mongodump": "-o --out", "openssl": "-out -keyout",
    "terraform": "-out -state-out -backup", "yt-dlp": "-o -P --output --paths", "gpg": "-o --output", "age": "-o --output",
    "mkcert": "-cert-file -key-file -p12-file", "pytest": "--junitxml --junit-xml --basetemp --html", "coverage": "-d -o --directory",
    "mkdocs": "-d --site-dir", "hugo": "-d --destination", "jekyll": "-d --destination", "helm": "-d --destination --output-dir",
    "xcodebuild": "-derivedDataPath -archivePath -exportPath -resultBundlePath", "unar": "-o", "http": "-o --output",
    "bazel": "--output_base --output_user_root",
    "docker": "-o --iidfile --cidfile --metadata-file", "sphinx-build": "-d", "redis-cli": "--rdb", "pg_restore": "-f --file", "hf": "--local-dir --cache-dir",
    "huggingface-cli": "--local-dir --cache-dir", "gdown": "-O --output", "gifsicle": "-o --output",
}
GUESSED = set("-o -out -outdir -output -output-directory --output --out --outfile --outFile --out-file --output-file --outputFile "
              "--outdir --outDir --out-dir --output-dir --outputDir --output-directory --output-path --dist-dir --dest-dir "
              "--site-dir --target-dir --destination --export-filename --log-file --logfile --junitxml --coverageDirectory "
              "--basetemp --result-file --save-dir".split())
OTHER_O = {"grep", "egrep", "fgrep", "zgrep", "rg", "ag", "ack", "ssh", "sshfs", "ls", "od", "nm", "hexdump", "test", "[", "ps", "mount",
           "lsof", "set", "kubectl", "aws", "gcloud", "az", "pip", "docker"}

# What these are told is for another computer or a container, so an `--output /x` in there means nothing here.
ELSEWHERE = {"ssh", "mosh", "heroku", "fly", "flyctl", "vagrant", "multipass", "lxc", "incus", "minikube", "limactl", "ansible"}
AWAY = {"exec", "shell", "ssh", "-H", "--host"}  # the same for a program that homebound does not know, as in `adb shell rm x`
DELETERS = {"rm", "rmdir", "unlink", "shred", "rimraf"}
TALKS = {"echo", "printf", "print", "man", "tldr", "info", "cheat", "which", "type", "whereis", "whence", "where", "hash", "apropos",
         "whatis", "say", "figlet", "cowsay", "logger", "notify-send", "test", "[", "expr", "basename", "dirname", "seq", "jq", "ls",
         "cat", "head", "tail", "wc", "diff", "stat", "file", "brew", "apt", "apt-get", "dnf", "pacman", "apk", "grep", "egrep", "fgrep",
         "zgrep", "rg", "ag", "ack", "pgrep", "pkill", "killall", "complete", "compgen", "claude", "codex", "gemini", "llm"}

# Programs that change the files or folders they are given, with the options that make them do so, if they need one, and
# after a "/" the ones that stop them.
EDITS = {
    "black": "/ --check --diff", "isort": "/ --check --check-only -c --diff --show-files", "rustfmt": "/ --check",
    "autopep8": "-i --in-place",
    "yapf": "-i --in-place", "autoflake": "-i --in-place / --check", "pyupgrade": "", "gofmt": "-w", "clang-format": "-i",
    "prettier": "-w --write", "eslint": "--fix", "oxlint": "--fix", "standard": "--fix", "stylelint": "--fix", "markdownlint": "--fix",
    "biome": "--write --apply --fix", "rubocop": "-a -A -x --autocorrect --auto-correct --autocorrect-all",
    "ruff": "--fix format / --check --diff",
    "yq": "-i --inplace", "dos2unix": "", "mogrify": "", "strip": "/ -o", "jpegoptim": "", "optipng": "", "tidy": "-m -modify",
    "ed": "", "ex": "", "mdformat": "/ --check", "swiftformat": "/ --lint", "ktlint": "-F --format", "phpcbf": "",
    "exiftool": "-overwrite_original -overwrite_original_in_place -delete_original",
    "sips": "-z -Z -s -r -c -f / --out -o",
    "plutil": "-convert -replace -insert -remove / -o", "detox": "/ -n", "wipefs": "", "mkswap": "",
}
SETTINGS = {"--config", "-c", "--config-path", "--ignore-path", "--rulesdir", "--resolve-plugins-relative-to", "--cache-location",
            "--settings-path", "--settings-file", "--sp", "--config-file", "--configuration", "--plugin", "--ignore-file", "--exclude",
            "--extend-exclude", "--ignore", "--stdin-filename"}
LAST = {"convert", "montage", "composite", "wkhtmltopdf", "wkhtmltoimage", "qpdf", "pdftotext", "pdftoppm", "pdfunite", "lessc", "sass",
        "objcopy", "textutil", "lz4", "zmv", "screencapture", "lame"}  # the last argument is the file that they make

# Programs that make a folder: which of their plain arguments names it.
MAKES = {"cargo new": 1, "cargo init": 1, "npm create": 2, "npm init": 2, "pnpm create": 2, "yarn create": 2, "bun create": 2,
         "django-admin startproject": 2, "rails new": 1, "uv init": 1, "uv venv": 1, "poetry new": 1, "flutter create": 1,
         "meson setup": 1, "composer create-project": 2, "helm create": 1, "jekyll new": 1, "hugo new": 2, "mix new": 1,
         "dart create": 1, "npx degit": 1, "virtualenv": 0, "venv": 0, "degit": 1, "sphinx-build": 1, "mksquashfs": 1, "xxd": 1,
         "svn checkout": 2, "svn co": 2, "svn export": 2, "hg clone": 2, "copier copy": 2}

# Variables that move what a program changes to another place, for the names of the programs that read them.
STEERS = {"GIT_DIR": "git", "GIT_WORK_TREE": "git", "CARGO_TARGET_DIR": "cargo", "GOBIN": "go", "PIP_TARGET": "pip",
          "PIP_PREFIX": "pip", "npm_config_prefix": "npm", "NPM_CONFIG_PREFIX": "npm"}

TEXT = r"""(?:[rbu]{0,2}(?:'(?P<a%s>[^'\\\n$]*)'|"(?P<b%s>[^"\\\n$]*)"|`(?P<c%s>[^`\\\n$]*)`))"""  # a plain text in code


def code(form):
    """A pattern for source code, in which each @ stands for a plain text."""
    parts = form.split("@")
    return re.compile("".join(part + (TEXT % (n, n, n) if n < len(parts) - 1 else "") for n, part in enumerate(parts)))


# What the simplest programs in Python, JavaScript, Ruby, Perl and PHP use to change a file whose name they spell out.
REMOVES = code(r"\b(?:rmtree|unlink|unlinkSync|os\.remove|fs\.remove|removeSync|removedirs|rmdir|rmdirSync|rmSync|promises\.rm|fs\.rm"
               r"|rm_rf!?|rm_r|rm_f|File\.delete|File\.rm!?|Deno\.remove|file\.remove|(?<![\w.])rm(?=\())"
               r"\s*\(?\s*@")
WRITES = [code(form) for form in (
    r"\b(?:writeFile|writeFileSync|appendFile|appendFileSync|truncate|truncateSync|mkdir|mkdirSync|makedirs|mkdir_p|mkpath"
    r"|file_put_contents|createWriteStream|writeTextFile|writeTextFileSync|File\.write|IO\.write|FileUtils\.touch"
    r"|extractall|emptyDirSync|ensureDirSync|outputFileSync|to_(?:csv|json|excel|parquet)|savefig|\.save)\s*\(?\s*@",
    r"\b(?:open|fopen|openSync|File\.new|ZipFile)\s*\(\s*@\s*,\s*(?:mode\s*=\s*)?['\"][rbt]*[wax+]",
    r"\bPath\(\s*@\s*\)\s*\.\s*(?:write_text|write_bytes|touch|mkdir|open\(\s*['\"][rbt]*[wax+])",
    r"\bopen\s*\(?[^;,()]*,\s*['\"]\+?>>?['\"]\s*,\s*@")]
REMOVES_PATH = code(r"\bPath\(\s*@\s*\)\s*\.\s*(?:unlink|rmdir)\b")
MOVES = code(r"\b(rename|renames|renameSync|move|copy|copy2|copyfile|copytree|copyFile|copyFileSync|cpSync|symlink|symlinkSync"
             r"|urlretrieve)"
             r"\s*\(?\s*@\s*,\s*@")
RUNS = code(r"\b(?:system|os\.execute|popen|execSync|child_process\.exec|shell_exec|getoutput|Popen|check_call|check_output|(?:subprocess|sp)\.\w+)\s*\(?\s*@")
RUNS_LIST = re.compile(r"\b(?:run|call|Popen|check_call|check_output)\(\s*\[([^][()]*)\]|\b(?:spawnSync|spawn|execFileSync|execFile)\(\s*(['\"][^)]*)\)")
ONE = code("@")
# What `settled` works out before any of these is asked.
CONSTANT = code(r"(?:^|(?<=[;\n{]))[ \t]*(?:const |let |var |my )?(?P<name>\$?[A-Za-z_]\w*)[ \t]*=[ \t]*@[ \t]*(?=[;\n]|$)")
HOME = code(r"\b(?:os\.path\.)?expanduser\(\s*@\s*\)")
JOIN = code(r"\b(?:os\.)?path\.(?:join|resolve)\(\s*@\s*,\s*@\s*(?P<more>,|\))")
JOIN_ANY = code(r"\b(?:os\.)?path\.(?:join|resolve)\(\s*@\s*,\s*[\w.\[\]]+\s*\)")  # `os.path.join("../x", name)`
SLASH = code(r"\bPath\(\s*@\s*\)\)?\s*/\s*@")
SLASH_ANY = code(r"\bPath\(\s*@\s*\)\s*/\s*[A-Za-z_]\w*")
WRAPPED = code(r"\(\s*Path\(\s*@\s*\)\s*\)")
PLACEHOLDER = re.compile(r"""\bf(['"])([^'"{}\n]*/[^'"{}\n]*)\{[^{}'"\n]*\}([^'"\n]*)\1""")  # f"../x/{name}"
CHDIR = code(r"\bchdir\(?\s*@\s*\)?")
SQL_WRITES = re.compile(r"\b(insert\s+(or|into)|update\s+\w|delete\s+from|drop\s|create\s|alter\s|replace\s+into|vacuum"
                        r"|reindex)|\.(import|restore|read)\b", re.I)

# The commands of sqlite3 and psql, inside their own text, that write a file or run a shell command.
SQL_FILES = re.compile(r"""(?:^|[\n;]|\\\\)\s*(?:\.(?:output|once|backup|save|log|clone|trace)(?:\s+(?:main|--?\w+))*|\\(?:o|out|g|w|write|log))
                       \s+(['"]?)([^'"\s|;][^'"\n;]*)\1|\bvacuum\s+(?:\w+\s+)?into\s+(['"])([^'"]+)\3
                       |\\copy\b[^\n]*?\bto\s+(['"])([^'"]+)\5""", re.I | re.X)
SQL_RUNS = re.compile(r"(?:^|[\n;])\s*(?:\.(?:shell|system)\s+|\\!\s*|(?:\.(?:output|once)|\\(?:o|g))\s+\|)([^\n]+)", re.I)

ADDRESS = r"(?:.*[;{}])?\s*(?:(?:\d+|\$|/(?:\\.|[^/\\])*/I?)(?:,(?:\d+|\$|/(?:\\.|[^/\\])*/I?))?)?\s*!?\s*"
SED_WRITES = re.compile(ADDRESS + r"(?:[wW]\s+|s([^\w\s\\])(?:\\.|(?!\1)[^\\])*\1(?:\\.|(?!\1)[^\\])*\1[gpiIeEmM0-9]*w\s+)(\S.*)")
SED_RUNS = re.compile(ADDRESS + r"e\s+(\S.*)")


def spelled(match, number=0):
    return next((match.group(letter + str(number)) for letter in "abc" if match.group(letter + str(number)) is not None), "")


def quoted(text):
    return '"%s"' % text


def settled(text, home):
    """Source code with the simplest names, joins and f-strings worked out, so that a path stands in full."""
    if len(text) > 100000:
        return text
    names = {}
    for found in CONSTANT.finditer(text):
        names.setdefault(found["name"], []).append(spelled(found))
    for name, given in names.items():
        # Only a name that gets one value, and no other one anywhere.
        if len(given) == 1 and len(re.findall(r"(?<![\w$.])%s\s*(?:[-+*/|]|\*\*|//)?=(?!=)" % re.escape(name), text)) == 1:
            text = re.sub(r"(?<=[(,\[/+ ])%s(?=\s*[),\]/+;\n]|\.(?:unlink|rmdir|write))" % re.escape(name),
                          lambda _, value=given[0]: quoted(value), text)
    if home:
        text = HOME.sub(lambda found: quoted(home + spelled(found)[1:] if spelled(found)[:2] in ("~", "~/") else spelled(found)), text)
    text = PLACEHOLDER.sub(lambda found: quoted(found[2] + "_" + re.sub(r"\{[^{}]*\}", "_", found[3])), text)
    for _ in range(8):
        before = text
        text = JOIN.sub(lambda found: (quoted(os.path.join(spelled(found), spelled(found, 1))) if found["more"] == ")" else
                                       "os.path.join(" + quoted(os.path.join(spelled(found), spelled(found, 1))) + ","), text)
        text = JOIN_ANY.sub(lambda found: quoted(os.path.join(spelled(found), "_")), text)
        text = SLASH.sub(lambda found: "Path(%s)" % quoted(os.path.join(spelled(found), spelled(found, 1))), text)
        text = SLASH_ANY.sub(lambda found: "Path(%s)" % quoted(os.path.join(spelled(found), "_")), text)
        text = WRAPPED.sub(lambda found: "Path(%s)" % quoted(spelled(found)), text)
        if text == before:
            break
    return text


def tool_name(name):
    """`python3.12`, `clang-format-15` and `x86_64-linux-gnu-gcc` without their versions."""
    if name in EDITS or name in OUTPUTS or name in ("sqlite3", "buck2"):
        return SAME.get(name, name)
    name = re.sub(r"^.+-(?=(?:gcc|g\+\+|ld|as|strip|objcopy)$)", "", re.sub(r"(?<=[a-z+])-?\d+(?:\.\d+)*$", "", name))
    return SAME.get(name, name)


def named(args, names):
    """The values of the options with these names: `-o x`, `-ox`, `-o=x`, `--out x`, `--out=x`, and `-so x`."""
    found = []
    for place, arg in enumerate(args):
        following = args[place + 1] if place + 1 < len(args) else None
        if isinstance(arg, Mystery):
            option = unknown_option(arg, names)
            if option and option[0] in names:
                found.append(option[1])
            continue
        text = arg.text
        if not re.match(r"-.", text):
            continue
        name = text.split("=", 1)[0]
        if text in names or re.fullmatch(r"-[a-zA-Z]{2}", text) and "-" + text[2] in names and text not in ("-no", "-io"):
            if following is not None and not (isinstance(following, Field) and re.match(r"-.", following.text)):
                found.append(following)
        elif name in names and "=" in text:
            found.append(arg.part(len(name) + 1))
        elif text[1] != "-" and text[:2] in names and len(text) > 2:
            found.append(arg.part(2))
    return found


def words_in(args, valued=()):
    """The plain arguments, without the values of these options."""
    found, skip = [], False
    for arg in args:
        text = arg.text if isinstance(arg, Field) else ""
        if not skip and not text.startswith("-"):
            found.append(arg)
        skip = text in valued and not skip
    return found


class Tools:
    def any_program(self, name, args, state):
        """Any program that has no method of its own."""
        name, args = tool_name(name), list(args)
        method = getattr(self, "tool_" + name.replace("-", "_"), None)
        if name in ELSEWHERE or method and method(args, state):
            return
        if name not in WORKERS and name not in OUTPUTS and name not in TALKS:
            self.runs_deleter(args, state)
        first = words_in(args, OUTPUTS.get(name, "").split() + WORKERS.get(name, ("",))[0].split())
        if name in WORKERS:
            self.works(name, args, first, state)
        base = named(args, set(WORKERS[name][0].split()))[:1] if name in GOES else []
        for variable, reader in STEERS.items():
            if reader == name and state.values.get(variable):
                for value in state.values[variable]:
                    self.writes(value, state)
        sure = set(OUTPUTS.get(name, "").split())
        for target in named(args, sure):
            self.writes(git_at(target, base[0]) if base else target, state, sure=True)
        for target in named(args, GUESSED - sure - ({"-o", "--output"} if name in OTHER_O else set())):
            if isinstance(target, Field) and (re.search(r"[/.]", target.text) or self.there(target, state)):
                self.writes(target, state)  # `-o json` is no file, unless there is one
        if name in EDITS:
            self.edits(name, args, state)
        if name in LAST and len(first) > 1 and isinstance(first[-1], Field) and not (name == "convert" and first[0] == Field("identify")):
            self.writes(first[-1], state)
        place = MAKES.get(name, MAKES.get(" ".join([name] + [arg.text for arg in first[:1] if isinstance(arg, Field)])))
        if place is None and name.startswith("create-"):
            place = 0
        if place is not None and len(first) > place:
            self.writes(first[place], state)

    def runs_deleter(self, args, state):
        """An unknown program may run what it is given: `somewrapper --fast rm -rf ../x`."""
        for place, arg in enumerate(args):
            if isinstance(arg, Field) and arg.text in AWAY:
                return
            if isinstance(arg, Field) and arg.text.rsplit("/", 1)[-1] in DELETERS:
                self.launch(args[place:], state)
                return

    # ── Helpers ──

    def writes(self, target, state, sure=False):
        """A file or folder that a program writes, or writes into."""
        if isinstance(target, Mystery):
            if sure:
                self.known(target, "write to")
            return
        target = self.from_home(target)
        if target.text not in ("", "-") and (state.folders is not None or target.text.startswith("/")) and not re.match(r"\w+://", target.text):
            self.arrive(target, state)

    def from_home(self, target):
        """The shell leaves `--prefix=~/x` as it is, but some programs then read `~` themselves."""
        home = self.policy.environment.get("HOME")
        return Field(home) + target.part(1) if target.text.startswith("~/") and home else target

    def there(self, target, state):
        """Does this name stand for something that is there, or that this command makes a link of?"""
        if state.folders is None or target.has_glob():
            return False
        return any(os.path.lexists("/" + "/".join(place)) or place in self.made for place in self.spots(target, state, core.STAY))

    def touches(self, target, state, verb, folders=False):
        """A file or folder in which a program may change anything, but not a guarded file that is named.

        `folders` says that the program goes to the folders that a glob stands for, also through a link.
        """
        if isinstance(target, Mystery) or not target.text or state.folders is None and not target.text.startswith("/"):
            return
        target = self.from_home(target)
        if target.has_glob() and folders and "**" not in target.text:
            for one in self.now(target, state):
                self.touches(one, state, verb)
            return
        if target.has_glob():
            lead = target.text[: min(i for i in target.active if target.text[i] in "*?[")]
            if ".." in target.text[len(lead) :].split("/"):
                self.known(Mystery(target.text), verb)
            target = Field(lead[: lead.rfind("/") + 1] or ".")
        for place in self.spots(target, state):
            self.policy.ask_within(place, verb)
            if any(core.under(guarded, place) for guarded in self.policy.guarded):
                self.policy.ask(place, verb)

    def works(self, name, args, words, state):
        """A build tool that works in a folder has to stay in the project, unless it only reads."""
        options, reads = (text.split() for text in WORKERS[name])
        texts = [arg.text if isinstance(arg, Field) else "" for arg in args]
        said = [arg.text if isinstance(arg, Field) else "" for arg in words] or ["none"]
        if set(texts) & READS or name in ("ruff", "cargo", "terraform") and {"--check", "-check"} & set(texts):
            return
        known = {said[0], "_".join(said[:2])} | {text for text in texts if text.startswith("-")}
        if reads[:1] == ["only"]:
            if said[0] not in reads or said[:2] in (["mod", "graph"], ["mod", "why"], ["mod", "verify"], ["mod", "download"]):
                return
        elif known & set(reads) - ({"-g", "--global"} if named(args, set(options)) else set()) and not {"fix", "--fix"} & set(texts):
            return
        verb = "run `%s` in" % " ".join([name] + [word for word in said[:1] if word not in ("", "none") and len(word) < 30])
        places = named(args, set(options)) + (words if name == "tsc" else words[1:2] if name in ("next", "vite", "astro") else [])
        if name in ("make", "ninja"):
            places += self.last_flag(args, "C")  # `make -wkC FOLDER`
        loses = any(re.search(r"clean|prune|purge|destroy|remove|uninstall", word) for word in said)
        if any(isinstance(place, Mystery) for place in places):
            if loses:
                self.known(next(place for place in places if isinstance(place, Mystery)), verb.replace(" in", " on"))
            return
        if not places and state.folders is None and loses:
            self.folders(".", state)
        if not places:  # where a `cd` before it has failed, there is most likely nothing to build
            sure = frozenset(state.folders or ()) - set(state.slips)
            if sure:
                self.touches(Field("."), state.copy(folders=sure), verb)
        for place in places:
            self.touches(place, state, verb, folders=True)

    def edits(self, name, args, state):
        needed, _, stops = EDITS[name].partition("/")
        texts = {arg.text.split("=")[0] for arg in args if isinstance(arg, Field)}
        if needed.split() and not texts & set(needed.split()) or texts & set(stops.split()) or texts & READS:
            return
        for target in words_in(args, SETTINGS):
            self.touches(target, state, "edit files in" if self.is_folder(target, state) else "edit")

    # ── Programs that need a closer look ──

    def tool_ffmpeg(self, args, state):
        while args and isinstance(args[-1], Field) and args[-1].text in ("-y", "-n", "-hide_banner", "-nostdin", "-nostats", "-stats"):
            args.pop()
        if len(args) > 1 and args[-2] != Field("-i") and not (isinstance(args[-1], Field) and args[-1].text.startswith("-")):
            self.writes(args[-1], state)
        return True

    def tool_sox(self, args, state):
        for target in words_in(args)[1:2]:
            self.writes(target, state)

    def tool_cmake(self, args, state):
        words = [arg.text if isinstance(arg, Field) else "" for arg in args]
        if words[:1] == ["-E"] and len(args) > 1:
            if words[1] == "chdir":
                self.launch([Field("env"), Field("-C")] + args[2:], state)
            else:
                same = {"rm": "rm", "remove": "rm", "remove_directory": "rm", "copy": "cp", "copy_directory": "cp", "rename": "mv",
                        "copy_if_different": "cp", "touch": "touch", "make_directory": "mkdir", "create_symlink": "ln", "tar": "tar",
                        "env": "env", "time": "env"}.get(words[1])
                extra = {"copy_directory": [Field("-r")], "create_symlink": [Field("-s")]}.get(words[1], [])
                if same:
                    self.launch([Field(same)] + extra + args[2:], state)
            return True

    def tool_dotnet(self, args, state):
        for target in words_in(args, ("-o", "--output", "-c", "-f", "-r", "-v"))[1:2]:
            if isinstance(target, Field) and re.search(r"[/.]", target.text):
                self.touches(target, state, "run `dotnet` on")

    def tool_ssh_keygen(self, args, state):
        texts = {arg.text for arg in args if isinstance(arg, Field)}
        if not any(re.match(r"-[a-zA-Z]*[lyFBLHRQ]", text) for text in texts):
            for target in named(args, {"-f"}):
                self.writes(target, state)

    def tool_vim(self, args, state):
        """`vim -c wq FILE` and `vim -es FILE`."""
        texts = [re.sub(r"((?:^|\|)\+?)\s*:+", r"\1", arg.text) for arg in args if isinstance(arg, Field)]
        for text in texts:
            for found in re.finditer(r"(?:^|\|)\+?\s*!(.+)", text):
                self.command_text(Field(found[1]), state)
            for found in re.finditer(r"(?:^|\|)\+?\s*w(?:rite)?!?\s+(\S+)", text):
                self.writes(Field(found[1]), state)
        if any(re.match(r"-\w*[eE]s", text) or re.search(r"(^|\|)\s*(\+|%?)(w|wq|x|wa|wqa|up|update|argdo|bufdo)!?(\s|$|\|)", text)
               for text in texts):
            for target in words_in(args, ("-c", "--cmd", "-u", "-S", "-i")):
                if not (isinstance(target, Field) and target.text.startswith("+")):
                    self.writes(target, state)

    tool_nvim = tool_vi = tool_vim

    def tool_sd(self, args, state):
        for target in words_in(args)[2:]:
            self.touches(target, state, "edit")

    def tool_sqlite3(self, args, state):
        """Asks about the database if what it is told may change it. What comes from a file, homebound does not read."""
        rest = words_in(args, ("-cmd", "-init", "-separator", "-newline", "-nullvalue"))
        told = [arg.source if isinstance(arg, Mystery) else arg.text for arg in rest[1:]]
        text = self.input(self.source, state) if not told else None
        told += [text.text if isinstance(text, Field) else text.source] if text else [".read"] if self.source and not told else []
        for one in told:
            self.sql_leaves(one, state)
        if rest and SQL_WRITES.search(" ".join(told)):
            self.writes(rest[0], state)

    def sql_leaves(self, text, state):
        for found in SQL_FILES.finditer(text):
            target = (found[2] or found[4] or found[6]).strip()
            if target.lower() not in ("stdout", "stderr", "off", "on"):
                self.writes(Field(target), state)
        for found in SQL_RUNS.finditer(text):
            self.command_text(Field(found[1]), state)

    def tool_psql(self, args, state):
        text = self.input(self.source, state) if self.source else None
        told = [value for value in named(args, {"-c", "--command"})] + ([text] if text else [])
        for one in told:
            self.sql_leaves(one.source if isinstance(one, Mystery) else one.text, state)

    def tool_expect(self, args, state):
        for body in named(args, {"-c"}):
            for spawned in re.findall(r"\bspawn\s+([^\n;]+)", plain(body) or ""):
                self.command_text(Field(spawned), state)

    def tool_qemu_img(self, args, state):
        rest = words_in(args, ("-f", "-O", "-o", "-b", "-F", "-m", "-l", "-S", "-t", "-T"))
        what = plain(rest[0]) if rest else None
        if what in ("convert", "dd") and len(rest) > 1:
            self.writes(rest[-1], state)
        elif what in ("create", "resize", "commit", "rebase", "amend") and len(rest) > 1:
            self.writes(rest[1], state)

    def tool_az(self, args, state):
        words = [plain(arg) for arg in args]
        if "download" in words or "download-batch" in words:
            for target in named(args, {"-f", "--file", "-d", "--destination"}):
                self.writes(target, state)

    def tool_svn(self, args, state):
        rest = words_in(args, ("-m", "-r", "-F", "--depth", "--username", "--password", "--message", "--revision"))
        reads = "checkout co export log info status st stat diff di cat ls list blame praise annotate help propget proplist pget"
        if rest and isinstance(rest[0], Field) and rest[0].text not in reads.split():
            for target in rest[1:] or [Field(".")]:
                if not re.match(r"\w+://", plain(target) or ""):
                    self.touches(target, state, "run `svn %s` on" % rest[0].text)

    def tool_PlistBuddy(self, args, state):
        writes = re.compile(r"\s*(set|add|delete|clear|copy|import|merge|save|revert)", re.I)
        if any(writes.match(plain(body) or "") for body in named(args, {"-c"})):
            for target in words_in(args, ("-c",)):
                self.writes(target, state)

    def tool_defaults(self, args, state):
        if args and isinstance(args[0], Field) and args[0].text in ("write", "delete", "import", "rename"):
            for target in args[1:2]:
                if isinstance(target, Field) and "/" in target.text:
                    self.writes(target, state)

    def tool_protoc(self, args, state):
        for arg in args:
            found = re.match(r"--\w+_out=(?:.*:)?", arg.text) if isinstance(arg, Field) else None
            if found:
                self.writes(arg.part(found.end()), state)

    def tool_nix_shell(self, args, state):
        for body in named(args, {"--run", "--command"}):
            self.command_text(body, state)

    def tool_nix(self, args, state):
        for place, arg in enumerate(args):
            if arg in (Field("-c"), Field("--command")):
                self.launch(args[place + 1 :], state)
                break

    def tool_screen(self, args, state):
        found, rest = take_options("screen", args, ("-S", "-t", "-c", "-e", "-h", "-p", "-s", "-T"))
        if rest and ("-X", None) not in found:
            self.launch(rest, state)

    # ── Archives ──

    def tool_cpio(self, args, state):
        flags = [arg.text for arg in args if isinstance(arg, Field) and arg.text.startswith("-")]
        through = any(re.match(r"-[a-zA-Z]*p|--pass-through", flag) for flag in flags)
        if (through or any(re.match(r"-[a-zA-Z]*i|--extract", flag) for flag in flags)) and not {"-t", "-it", "--list"} & set(flags):
            place = named(args, {"-D", "--directory"}) or (words_in(args, ("-F", "-I", "-H", "-E"))[-1:] if through else [])
            self.into(place[-1] if place else Field("."), state)
        for target in named(args, {"-O"}):
            self.writes(target, state)

    def tool_pax(self, args, state):
        flags = "".join(arg.text for arg in args if isinstance(arg, Field) and re.match(r"-\w", arg.text))
        if "r" in flags:
            self.into(words_in(args)[-1] if "w" in flags and words_in(args) else Field("."), state)

    def tool_ar(self, args, state):
        what = args[0].text.lstrip("-") if args and isinstance(args[0], Field) else ""
        if what[:1] == "x":
            self.into(Field("."), state)
        elif what[:1] and what[0] in "rqdms":
            for target in args[1:2]:
                self.writes(target, state)

    def tool_jar(self, args, state):
        what = args[0].text if args and isinstance(args[0], Field) else ""
        if re.match(r"-?-?(x|extract)", what):
            self.into((named(args, {"-C", "--dir"}) or [Field(".")])[-1], state)
        elif re.match(r"-?-?[cu]\w*f|--(create|update)", what):
            for target in named(args, {"-f", "--file"}) or args[1:2]:
                self.writes(target, state)

    def tool_unrar(self, args, state):
        rest = words_in(args)
        if rest and rest[0] in (Field("x"), Field("e")):
            self.into(rest[-1] if len(rest) > 2 and str(getattr(rest[-1], "text", "")).endswith("/") else Field("."), state)

    # ── Containers and other computers ──

    def tool_docker(self, args, state):
        """What runs in a container is up to it, but a folder of this computer that it may write to is not."""
        words = [arg.text for arg in words_in(args, ("-c", "--context", "-H", "--host", "-l", "--log-level", "-f", "--file", "-p",
                                                     "--project-name", "--profile", "--env-file")) if isinstance(arg, Field)]
        what = next((word for word in words if word not in ("container", "image", "compose", "buildx", "builder", "service")), None)
        if what in ("run", "create"):
            for value in named(args, {"-v", "--volume"} | {"-" + letter + "v" for letter in "dit"}) + self.last_flag(args, "v"):
                self.mount(value, state)
            for value in named(args, {"--mount"}):
                text = value.source if isinstance(value, Mystery) else value.text
                source = re.search(r"(?:^|,)(?:source|src)=([^,]*)", text)
                if source and "type=bind" in text and not re.search(r",(ro|readonly)(=true|=1)?(,|$)", text):
                    self.mount(Mystery(text) if isinstance(value, Mystery) else Field(source[1] + ":/"), state)
            for target in named(args, {"--cidfile"}):
                self.writes(target, state)
            return True
        elif what == "exec":
            return True
        elif what == "cp":
            rest = words_in(args)
            if len(rest) > 2 and isinstance(rest[-1], Field) and rest[-1].text != "-" and ":" not in rest[-1].text.split("/")[0]:
                self.arrive(rest[-1], state)
        elif what in ("build", "bake", "b"):
            for value in named(args, {"-o", "--output"}):
                if isinstance(value, Field):
                    place = re.search(r"(?:^|,)dest=([^,]*)", value.text)
                    self.writes(Field(place[1]) if place else value, state)
            return True

    def tool_singularity(self, args, state):
        for value in named(args, {"-B", "--bind"}):
            for one in [value] if isinstance(value, Mystery) else [Field(text) for text in value.text.split(",")]:
                self.mount(one if isinstance(one, Mystery) or ":" in one.text else one + ":/", state)
        return True

    def tool_adb(self, args, state):
        rest = words_in(args, ("-s", "-t", "-H", "-P"))
        if rest[:1] == [Field("pull")] and len(rest) > 2:
            self.writes(rest[-1], state)
        return True

    @staticmethod
    def last_flag(args, letter):
        """What follows `-itv`, where the last of several letters takes a value."""
        return [args[i + 1] for i, arg in enumerate(args[:-1]) if isinstance(arg, Field)
                and re.fullmatch(r"-[a-zA-Z]{3,}", arg.text) and arg.text.endswith(letter)]

    def mount(self, value, state):
        text = value.source if isinstance(value, Mystery) else value.text
        if ":" not in text or re.search(r":[^/]*\bro\b[^/]*$", text):
            return
        verb = "give a container write access to"
        try:
            self.known(value, verb)
            source = value.part(0, value.text.index(":", 1) if value.text[1:].find(":") >= 0 else None)
            if re.fullmatch(r"[\w.-]*[\w-][\w.-]*", source.text) and not source.text.startswith(".") or source.text.endswith(".sock"):
                return  # a volume that has a name, or a socket
            for one in self.now(source, state):
                for place in self.spots(one, state):
                    self.policy.ask_within(place, verb)
        except Refuse as reason:
            raise Refuse("%s If it only has to read there, end the mount with `:ro` or `,readonly`." % reason)

    def tool_kubectl(self, args, state):
        rest = words_in(args, ("-n", "-c", "--namespace", "--container", "--context"))
        if rest and rest[0] in (Field("exec"), Field("run"), Field("debug")):
            return True
        if rest and rest[0] == Field("cp") and len(rest) > 2 and isinstance(rest[2], Field) and ":" not in rest[2].text:
            self.arrive(rest[2], state)

    def tool_aws(self, args, state):
        rest = words_in(args, ("--profile", "--region", "--exclude", "--include", "--acl", "--endpoint-url", "--storage-class",
                               "--content-type", "--cache-control", "--output", "--query", "--metadata"))
        if rest[:1] == [Field("s3")]:
            self.transfer(rest[1:], state, Field("--delete") in args, r"s3://")

    def tool_gsutil(self, args, state):
        self.transfer(words_in(args, ("-h", "-o", "-x")), state, Field("-d") in args or "--delete-unmatched-destination-objects" in
                      [arg.text for arg in args if isinstance(arg, Field)], r"\w+://")

    def tool_gcloud(self, args, state):
        if args[:1] == [Field("storage")]:
            self.tool_gsutil(args[1:], state)

    def tool_rclone(self, args, state):
        rest = words_in(args, ("--exclude", "--include", "--filter", "--transfers", "--checkers", "--config", "--log-file", "--bwlimit"))
        self.transfer(rest, state, rest[:1] == [Field("sync")], r"[\w.-]+:")
        if rest and isinstance(rest[0], Field) and rest[0].text in ("delete", "purge", "rmdir", "rmdirs", "deletefile"):
            for target in rest[1:2]:
                if isinstance(target, Field) and not re.match(r"[\w.-]+:", target.text):
                    self.change(target, state, core.FOLLOW, "delete")

    def transfer(self, rest, state, mirrors, elsewhere):
        """`cp`, `mv` or `sync` between this computer and another place."""
        if len(rest) < 3 or not isinstance(rest[0], Field) or rest[0].text not in ("cp", "mv", "sync", "rsync", "copy", "move", "copyto",
                                                                                  "moveto"):
            return
        near = [isinstance(arg, Field) and arg.text != "-" and not re.match(elsewhere, arg.text) for arg in rest]
        if near[-1]:
            if mirrors:
                self.change(rest[-1], state, core.FOLLOW, "replace")
            else:
                self.arrive(rest[-1], state)
        if rest[0].text.startswith("m"):
            for source, here in zip(rest[1:-1], near[1:-1]):
                if here:
                    self.change(source, state, core.STAY, "move")

    # ── Small programs that are written in the command itself ──

    def tool_python(self, args, state):
        while args and isinstance(args[0], Field) and args[0].text.startswith("-") and args[0].text != "-":
            option = args.pop(0).text
            if option in ("-W", "-X"):
                args = args[1:]
            elif re.match(r"-[bBdEiIqsSuvOP]*c", option):
                rest = option.partition("c")[2]
                return self.source_code([Field(rest)] if rest else args[:1], state)
            elif re.fullmatch(r"-[bBdEiIqsSuvOP]*m", option) and args and isinstance(args[0], Field):
                self.any_program(args[0].text, args[1:], state)
                return True
        if args and (plain(args[0]) or "").rsplit("/", 1)[-1] == "homebound":
            return self.launch(args, state)
        self.code_in_file(args, state)
        if any(plain(arg) == "install" for arg in args):  # setup.py
            for target in named(args, {"--prefix", "--root", "--home", "--install-lib"}):
                self.writes(target, state)

    def tool_make(self, args, state):
        for arg in args:
            if (plain(arg) or "").startswith("DESTDIR="):
                self.writes(arg.part(8), state)

    def tool_zipfile(self, args, state):
        """`python3 -m zipfile -e a.zip FOLDER`"""
        if args and args[0] in (Field("-e"), Field("--extract")):
            self.into((args[2:3] or [Field(".")])[0], state)

    tool_tarfile = tool_zipfile

    def tool_node(self, args, state):
        self.source_code(named(args, {"-e", "-p", "--eval", "--print", "-pe"}), state)
        self.code_in_file(words_in(args, ("-r", "--require", "--import", "-e", "-p", "-pe", "--eval", "--print")) if not named(
            args, {"-e", "-p", "--eval", "--print", "-pe"}) else [Field("x")], state)

    def tool_deno(self, args, state):
        if args[:1] == [Field("eval")]:
            self.source_code(words_in(args)[1:], state)

    def tool_bun(self, args, state):
        self.source_code(named(args, {"-e", "--eval"}), state)

    def tool_php(self, args, state):
        self.source_code(named(args, {"-r"}), state)

    def tool_brew(self, args, state):
        if "dump" in map(plain, args):
            for target in named(args, {"--file"}):
                self.writes(target, state)

    def tool_lua(self, args, state):
        self.source_code(named(args, {"-e"}), state)

    tool_luajit = tool_Rscript = tool_julia = tool_elixir = tool_lua

    def tool_nu(self, args, state):
        for body in named(args, {"-c", "--commands"}):
            self.command_text(body, state)

    def tool_pwsh(self, args, state):
        """Only the ways in which PowerShell deletes."""
        for body in named(args, {"-c", "-Command", "-command"}):
            for found in re.finditer(r"(?:^|[;|{(\n])\s*(?:Remove-Item|ri|rm|del|erase|rd|rmdir)\b([^;|}\n]*)", plain(body) or "", re.I):
                for word in re.findall(r"""(?:^|\s)(?!-)['"]?([^\s'",$]+)""", found[1]):
                    self.change(Field(word), state, core.STAY, "delete")

    tool_powershell = tool_pwsh

    def tool_duckdb(self, args, state):
        rest = words_in(args, ("-cmd", "-init", "-separator", "-c", "-s"))
        told = [plain(arg) or "" for arg in rest[1:] + named(args, {"-c", "-s", "-cmd"})]
        for one in told:
            self.sql_leaves(one, state)
            for found in re.finditer(r"\bto\s+(['\"])([^'\"]+)\1", one, re.I):
                self.writes(Field(found[2]), state)
        if rest and SQL_WRITES.search(" ".join(told)):
            self.writes(rest[0], state)

    def tool_osascript(self, args, state):
        for body in named(args, {"-e"}):
            for found in re.finditer(r'do shell script "((?:[^"\\]|\\.)*)"', body.text if isinstance(body, Field) else ""):
                self.command_text(Field(found[1].replace('\\"', '"')), state)

    def code_in_file(self, args, state):
        """The code that comes from the standard input, or from a file that this same command wrote."""
        if not args or args[0] in (Field("-"), Field("/dev/stdin")):
            self.source_code([self.input(self.source, state)], state)
        else:
            text = self.script_in(args[0], state)
            if text is not None:
                self.source_code([text], state)
                return
            text = self.on_disk(args[0], state)
            if text is not None:
                self.loosely(args[0].text, lambda: self.source_code([text], state))

    def source_code(self, texts, state):
        """Checks the file names that stand in full in calls that write or delete. This finds only the simplest cases."""
        for text in texts:
            text = text.text if isinstance(text, Field) else text.source if isinstance(text, Mystery) else ""
            text = settled(text, self.policy.environment.get("HOME"))
            step = CHDIR.search(text)
            if step and spelled(step) and state.folders is not None:  # what comes after it runs there
                there = self.run_cd([Field(spelled(step))], state)[0]
                self.source_code([Field(text[: step.start()])], state)
                self.source_code([Field(text[step.end() :])], there if there is not None else state)
                continue
            moves = "chdir" in text  # then other paths than full ones say nothing

            def ask(target, last, verb):
                if target and (target.startswith("/") or not moves and state.folders is not None):
                    self.change(Field(target), state, last, verb)

            for form in (REMOVES, REMOVES_PATH):
                for found in form.finditer(text):
                    ask(spelled(found), core.STAY, "delete")
            for form in WRITES:
                for found in form.finditer(text):
                    ask(spelled(found), core.FOLLOW, "write to")
            for found in MOVES.finditer(text):
                ask(spelled(found, 1), core.STAY, "write to")
                if found[1].startswith(("rename", "move")):
                    ask(spelled(found), core.STAY, "move")
            for found in RUNS.finditer(text):
                if spelled(found):
                    self.command_text(Field(spelled(found)), state)
            for found in RUNS_LIST.finditer(text):
                words = [Field(spelled(one)) for one in ONE.finditer(found[1] or found[2])]
                if words:
                    self.launch(words, state)
        return True

    def follow_script(self, text, given, state):
        """A file that this command wrote, and now runs."""
        first = (text.source if isinstance(text, Mystery) else text.text).split("\n", 1)[0]
        if first.startswith("#!") and re.search(r"python|node|ruby|perl|php", first):
            self.source_code([text], state)
        else:
            self.command_text(text, state, given=given)

    def sed_script(self, texts, state):
        """`w FILE`, `s/a/b/w FILE` and `e COMMAND` in what `sed` is told to do."""
        for text in texts:
            for line in text.text.split("\n") if isinstance(text, Field) else ():
                found = SED_WRITES.fullmatch(line)
                if found:
                    self.writes(Field(found[2].strip()), state)
                found = SED_RUNS.fullmatch(line)
                if found:
                    self.command_text(Field(found[1]), state)

    def awk_script(self, text, state):
        """`print > "FILE"`, `print | "COMMAND"` and `system("COMMAND")` in what `awk` is told to do."""
        for sign, body in re.findall(r'(>>?|\||\bsystem\()\s*"([^"\\\n]*)"\s*(?=[;}\n)]|$)', text.text if isinstance(text, Field) else ""):
            if sign.startswith(">"):
                self.writes(Field(body), state)
            else:
                self.command_text(Field(body), state)
