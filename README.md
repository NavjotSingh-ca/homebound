# homebound

[![tests](https://github.com/NavjotSingh-ca/homebound/actions/workflows/tests.yml/badge.svg)](https://github.com/NavjotSingh-ca/homebound/actions/workflows/tests.yml) [![proof](https://github.com/NavjotSingh-ca/homebound/actions/workflows/proof.yml/badge.svg)](https://github.com/NavjotSingh-ca/homebound/actions/workflows/proof.yml)

**Your AI agent stays in your project folder, and there is a proof you can check.**

AI coding agents delete the wrong files. The usual fix is a list of scary-looking commands to block. homebound does something else: it works out where each path *really* ends up, through `..`, links, `cd`, variables, loops and globs, and says no if that is outside your project.

```console
$ homebound check 'rm -rf build'
yes
$ homebound check 'rm -rf assets'
yes
$ homebound check 'rm -rf assets/'
no: This would delete /home/ann/photos, which is outside the project folder, /home/ann/app. [...]
$ homebound check 'cd build && rm -rf *'
yes
$ homebound check 'cd build; rm -rf *'
no: This would delete the whole project folder, /home/ann/app. This is what happens if `cd build` fails. Join the two with `&&`.
$ homebound check 'rm -rf $BUILD_DIR/'
no: homebound cannot tell what `$BUILD_DIR/` stands for, so it cannot tell what this command would delete. Write the path out.
$ homebound check 'for d in build ../photos; do rm -rf "$d"; done'
no: This would delete /home/ann/photos, which is outside the project folder, /home/ann/app. [...]
$ homebound check "find . -name '*.idx' -delete"
no: This would also delete /home/ann/app/.git/objects/pack/pack-1.idx, which is guarded. [...]
$ homebound check 'npm --prefix ../web install'
no: This would run `npm install` in /home/ann/web, which is outside the project folder, /home/ann/app. [...]
```

Look closely at two of those:

- `assets` is a link to your photos. Without the slash, `rm` removes the link. With the slash, it goes for the photos.
- `cd build; rm -rf *` is fine until `build` does not exist. Then the `cd` fails, and the `rm` runs in your project instead.

## Install

For Claude Code, on Linux, macOS or WSL, with Python 3.9 or later:

```
claude plugin marketplace add NavjotSingh-ca/homebound
claude plugin install homebound@homebound
```

That is all. homebound now checks every command that Claude gives to Bash and every file that it edits, before it happens, also under `--dangerously-skip-permissions`. When it says no, Claude is told why, and usually finds a safe way by itself. If homebound fails, or needs more than 10 seconds, the answer is no.

If homebound cannot start at all, for example because `python3` is missing, only Claude Code 2.1.295 and later stop the call. Older versions go on without it.

homebound only ever says no. It never approves anything for you.

To try it without an agent:

```
git clone https://github.com/NavjotSingh-ca/homebound
homebound/bin/homebound check 'rm -rf ../somewhere'
```

Nothing is run. `homebound where PATH` shows where a path really leads, and `homebound doctor` shows which folders and files count in your project, and whether homebound works.

### Codex, Cursor and Gemini CLI

These are new and follow what each agent's documentation says. They are tested with calls in that form, but not yet inside the agents themselves, so try one command that has to be refused before you rely on it.

```
git clone https://github.com/NavjotSingh-ca/homebound
homebound/bin/homebound setup codex     # or cursor, or gemini
```

This adds homebound to your own settings of that agent, for all projects, and leaves the rest of them alone. `--remove` takes it out again. Keep the folder where it is, since the settings point to it.

- **Codex** goes on without homebound until you open `/hooks` and trust it. It may also go on if homebound cannot start.
- **Cursor** is told to stop if homebound fails.
- **Gemini CLI** goes on if homebound cannot start.

## What an agent may change

- Anything inside the project folder, and in `/tmp`, `/var/tmp` and `$TMPDIR`.
- But not what Git cannot do without (`HEAD`, `config`, `hooks`, `objects`, `refs` and `packed-refs` in `.git`), nor `.claude/settings.json`, `.claude/settings.local.json`, the hook settings of Codex, Cursor and Gemini CLI, or `.homebound.json`. `git` itself may change `.git`, and `chown` may change its owner.

To change that, put a `.homebound.json` in your project:

```json
{
  "also_allow": ["../shared-library"],
  "guard": ["data", "migrations"]
}
```

### Keep work that is not saved yet

`git reset --hard` stays in your project, so homebound allows it. It can still cost you a day of work. This setting makes homebound look first:

```json
{
  "keep_unsaved": true
}
```

If you have changed `notes.txt` and not committed it, `git reset --hard` now gets a no that names `notes.txt` and tells the agent to run `git stash -u` first. If everything is committed or stashed, the same command gets a yes.

The same goes for `rm -rf src`, `rm -rf src/*` or `find src -delete` if files in `src` are not committed. What `.gitignore` names, such as a build folder, does not count. Nor does a file that is named by itself: `rm notes.txt` is allowed.

Of the `git` commands, it looks at `git reset --hard`, `clean`, `checkout`, `restore`, `switch` and `rm -f`, `git stash drop` and `clear`, and `git worktree remove --force`. To find out what is unsaved, it runs `git status` and `git clean -n`, which change nothing. `git clean -x` may still delete `node_modules`, `__pycache__` and a few more that programs make again.

It does not look at files that are written over, as by `>`, `cp` or `mv`, and it needs a Git repository. Versions of homebound without this setting refuse everything when they find it.

## What is proved, and what is not

The rule that says yes or no is about 40 lines. It is written twice: in Python, which runs, and in [AnTT](https://github.com/anthropics/rattle/tree/main/antt), the proof language of Anthropic's Rattle. Two theorems are proved about it, with no axioms:

1. **Yes means inside.** If the rule says yes to a path, and the system walks that path, then everything at or below the place where it ends is inside an allowed folder, and none of it is guarded.
2. **No means something.** If a path does end in an allowed place, away from guarded files and within 40 links, the rule says yes. So it cannot cheat by refusing everything.

You can read [what is assumed about the system](proof/src/Kernel.antt) in 63 lines, and [check the proof yourself](proof/README.md).

The proof covers the rule. The rest is tested, not proved:

| Part | How it is checked |
|---|---|
| Is the Python the same rule as the proved one? | Both answer 5,000 random cases, and AnTT has to accept that every answer agrees |
| Does the system really walk paths like that? | Compared with real Linux and macOS on tens of thousands of random paths through random links |
| Does homebound read shell commands right? | Random commands are written, homebound is asked, and the ones it allows are really run in a sealed folder. Nothing outside the project may change. For this version: 40,000 commands, 13,252 of them allowed and run, none got out |

That last test found twenty holes so far, some only after tens of thousands of commands. Trying commands by hand found more: before 0.2.0, homebound did not see that `git -C ../other clean -fdx`, `tar -C`, `curl -o` or `npx rimraf` change files, and a review of 0.2.0 found 233 commands that it should have refused, such as `sudo -nu ann rm -rf ../other` and `bash -o pipefail -c 'rm -rf ../other'`. They are now [tests](tests/holes.txt). On 23 December 2026 a public test on a Mac found one more: `rm around/` could be allowed although a link in the middle of the chain stood outside the project. Version 0.3.2 fixes that, and every public run now also tries new random folders. A last review the same day added 844 commands to the list, such as `make -C ../other clean`, `docker run -v /:/x alpine rm -rf /x` and `cd ../other && npm install`. Version 0.3.3 refuses them. On 31 December 2026, 533 more commands that reach outside were tried by hand. 0.3.3 allowed about 60 that it should have refused, such as `find . -exec rm -rf {}/x \;` through a link, and `git config core.fsmonitor 'rm -rf ../other'`. All are fixed, but expect that a few rare ones are left. Run it yourself with `sudo python3 tests/fuzz_shell.py`.

The setting `keep_unsaved` is tested the same way: random work, random `git` commands, and the allowed ones are really run. No line of work may be gone afterwards.

The other mistake is to refuse what is harmless. homebound is tested on [2,716 everyday commands](tests/everyday.txt) that it has to allow. 0.2.0 refused 191 of the first 1,801, and 0.3.2 refused 33 of the 802 that came later.

## What it does not do

homebound is for accidents. It does not stop an agent, or anyone, who is trying to get around it.

- **It does not look inside programs.** `python cleanup.py`, `make clean`, `make install` and `npm run reset` can change whatever they like, and so can a script that stands in a file. For about 300 programs, such as `git`, `tar`, `curl`, `npm`, `cargo`, `gcc`, `docker` and `ffmpeg`, homebound knows which arguments name the folder that they work in or the files that they change. The lists are in [`programs.py`](homebound/programs.py) and [`tools.py`](homebound/tools.py). For any other program it only knows options that speak for themselves, such as `--output`. So `sometool ../other` is allowed. Tests, such as `npm test` and `pytest`, may run in another folder too.
- **It reads other languages only a little.** In `python3 -c`, `node -e`, `perl -e`, `awk`, `sed` and a few more, it sees `os.remove("../x")`, with the name written out, `os.path.join("..", "x")`, a name that is set once, and not much else. Most names that are put together get by.
- **It does not see text that is made on the way.** In `curl https://x | sh`, `base64 -d x | sh` or `bash -c "$X"`, it does not know what the shell will be told, and lets it pass. If the same command writes a script and then runs it, homebound does read the script.
- **It does not follow settings.** `EDITOR`, `GIT_PAGER`, `MAKEFLAGS`, `curl -K`, a Makefile, a compose file or your own aliases can make a program do something else.
- **Programs have places of their own.** `pip install`, `npm install -g`, `brew install`, `npm config set`, `defaults write` and `systemctl enable` change your computer outside the project, and are allowed. So are caches.
- **`git` can still change guarded files in a roundabout way.** `git rm .homebound.json` is refused, but switching to a commit without that file also removes it, and so may a list, as in `git ls-files | xargs git rm`.
- **It does not stop all of `git` elsewhere.** `git fetch` and `git push` in another project are allowed, since nothing is lost there. If your project folder is a part of a larger Git repository, `git` may work on all of that repository.
- **If it cannot tell the folder, it lets builds and commits pass.** `cd "$REPO" && npm ci` and `cd "$REPO" && git commit` are allowed. `cd "$REPO" && rm -rf build` and `cd "$REPO" && make clean` are not.
- **It does not follow commands to other places.** What `ssh`, `docker` or `adb` run on another computer or in a container is up to them. homebound only asks which of your folders `docker run -v` or `--mount` hands over to be changed. A container with `--privileged`, or with the socket of Docker, can do more.
- **Hard links and mounts look like any other file.** If a file in the project is a hard link to one elsewhere, a change to it changes both.
- **It does not know what an archive or a clone brings.** In `tar xf a.tar && rm -rf x/y/`, `x/y` may be a link that came out of the archive. In a command of its own, homebound would see it.
- **It checks only some tools of Claude Code**: Bash, Monitor, Write, Edit, MultiEdit and NotebookEdit. MCP servers, the PowerShell tool and commands inside a skill are not checked.
- **It does not judge what happens inside the project.** `git reset --hard`, `git clean -fdx` and `rm -rf src` are allowed. So is unpacking an archive over your files. Commit often. For `git` there is [a setting](#keep-work-that-is-not-saved-yet) that helps.
- **It does not guard reading.** An agent can still read files elsewhere.
- **Things can change in between.** The proof assumes that nobody moves a folder between the check and the command.
- **It is new.** Rattle and AnTT are a research preview that has not been audited, and nor has homebound.

For code that you do not trust, use a real sandbox, such as the one built into Claude Code. The two work well together. For blocking risky commands of other kinds, such as force pushes or dropped databases, see [destructive_command_guard](https://github.com/Dicklesworthstone/destructive_command_guard) and [cc-safety-net](https://github.com/kenryu42/cc-safety-net).

## Works well with

Four tools for AI agents, for four different moments. Each works alone.

| Tool | When | What it does |
| --- | --- | --- |
| [Said OK](https://github.com/NavjotSingh-ca/said-ok) | after a command said OK | It knows which commands say OK when the job was not done, and what to check. |
| [Halfway](https://github.com/NavjotSingh-ca/halfway) | after a command was killed | It says what is left behind, and which cleanup was tested. |
| [Real Limits](https://github.com/NavjotSingh-ca/real-limits) | while you design or debug | It knows the sizes and times at which 112 programs really stop. |

In Claude Code you get them from the same list:

```
claude plugin install said-ok@homebound
claude plugin install halfway@homebound
claude plugin install real-limits@homebound
```

## Found a hole?

Please [open an issue](https://github.com/NavjotSingh-ca/homebound/issues) with the command. A command that homebound allows and that changes something outside the project is a bug, unless it is on the list above. So is a harmless everyday command that it refuses.

## How it is put together

| File | What it does |
|---|---|
| [`homebound/core.py`](homebound/core.py) | The rule that is proved, and one small helper that is not |
| [`homebound/policy.py`](homebound/policy.py) | Which folders are allowed, and the reasons in words |
| [`homebound/effects.py`](homebound/effects.py) | Works out what a command would change |
| [`homebound/programs.py`](homebound/programs.py) | Which files `git`, `tar`, `curl` and other programs change |
| [`homebound/agents.py`](homebound/agents.py) | Codex, Cursor and Gemini CLI |
| [`homebound/unsaved.py`](homebound/unsaved.py) | Asks `git` what is saved nowhere, if you switch that on |
| [`homebound/tools.py`](homebound/tools.py) | Where build tools, compilers, converters and containers work, and what they write |
| [`homebound/find.py`](homebound/find.py) | Which files a `find` comes to |
| [`homebound/values.py`](homebound/values.py) | What variables, `$(...)` and lists of files stand for |
| [`homebound/wrappers.py`](homebound/wrappers.py) | Commands that run another command, such as `sudo` and `npx` |
| [`homebound/parts.py`](homebound/parts.py) | What the others share |
| [`homebound/syntax.py`](homebound/syntax.py) | Reads shell commands |
| [`proof/src/`](proof/src) | The proof |

No dependencies, no network, no telemetry. Built with Claude Opus 5.6. Not affiliated with Anthropic.

MIT licensed.
