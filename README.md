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

That is all. homebound now checks every shell command and file edit before it happens, also under `--dangerously-skip-permissions`. When it says no, Claude is told why, and usually finds a safe way by itself.

homebound only ever says no. It never approves anything for you.

To try it without an agent:

```
git clone https://github.com/NavjotSingh-ca/homebound
homebound/bin/homebound check 'rm -rf ../somewhere'
```

Nothing is run. `homebound where PATH` shows where a path really leads.

## What an agent may change

- Anything inside the project folder, and in `/tmp`, `/var/tmp` and `$TMPDIR`.
- But not Git's own data in `.git`, nor `.claude/settings.json`, `.claude/settings.local.json` or `.homebound.json`.

To change that, put a `.homebound.json` in your project:

```json
{
  "also_allow": ["../shared-library"],
  "guard": ["data", "migrations"]
}
```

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
| Does homebound read shell commands right? | Random commands are written, homebound is asked, and the ones it allows are really run in a sealed folder. Nothing outside the project may change. For 0.2.0: 90,000 commands, 33,836 of them allowed and run, none got out |

That last test found fifteen holes so far, some only after tens of thousands of commands. Trying everyday commands by hand found more: before 0.2.0, homebound did not see that `git -C ../other clean -fdx`, `tar -C`, `curl -o` or `npx rimraf` change files. All are fixed, but expect that a few rare ones are left. Run it yourself with `sudo python3 tests/fuzz_shell.py`.

## What it does not do

homebound is for accidents. It does not stop an agent, or anyone, who is trying to get around it.

- **It does not look inside programs.** `python cleanup.py`, `make clean` and `npm run reset` can delete whatever they like. For some everyday programs, such as `git`, `tar`, `unzip`, `curl`, `wget`, `gzip`, `perl -i`, `rsync` and `fd -x`, homebound knows which arguments name the files that they change. For the rest it does not: `ffmpeg -i a.mov ../b.mp4` is allowed. The list is in [`programs.py`](homebound/programs.py).
- **It does not follow commands to other places.** What `ssh`, `docker` or `adb` run on another computer or in a container is up to them.
- **It does not judge what happens inside the project.** `git reset --hard`, `git clean -fdx` and `rm -rf src` are allowed. So is unpacking an archive over your files. Commit often.
- **It does not guard reading.** An agent can still read files elsewhere.
- **Things can change in between.** The proof assumes that nobody moves a folder between the check and the command.
- **It is new.** Rattle and AnTT are a research preview that has not been audited, and nor has homebound.

For code that you do not trust, use a real sandbox, such as the one built into Claude Code. The two work well together. For blocking risky commands of other kinds, such as force pushes or dropped databases, see [destructive_command_guard](https://github.com/Dicklesworthstone/destructive_command_guard) and [cc-safety-net](https://github.com/kenryu42/cc-safety-net).

## Found a hole?

Please [open an issue](https://github.com/NavjotSingh-ca/homebound/issues) with the command. A command that homebound allows and that changes something outside the project is a bug, unless it is on the list above. So is a harmless everyday command that it refuses.

## How it is put together

| File | Lines | What it does |
|---|---|---|
| [`homebound/core.py`](homebound/core.py) | 112 | The rule that is proved, and one small helper that is not |
| [`homebound/policy.py`](homebound/policy.py) | 134 | Which folders are allowed, and the reasons in words |
| [`homebound/effects.py`](homebound/effects.py) | 1059 | Works out what a command would change |
| [`homebound/programs.py`](homebound/programs.py) | 444 | Which files `git`, `tar`, `curl` and other programs change |
| [`homebound/parts.py`](homebound/parts.py) | 67 | What those two share |
| [`homebound/syntax.py`](homebound/syntax.py) | 601 | Reads shell commands |
| [`proof/src/`](proof/src) | 465 | The proof |

No dependencies, no network, no telemetry. Built with Claude Opus 5.6. Not affiliated with Anthropic.

MIT licensed.
