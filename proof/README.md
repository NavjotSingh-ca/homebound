# The proof

| File | What it holds |
|---|---|
| [`src/Kernel.antt`](src/Kernel.antt) | What the operating system does with a path. This is what you have to believe |
| [`src/Guard.antt`](src/Guard.antt) | The rule, as a program. `homebound/core.py` is the same program in Python |
| [`src/Proof.antt`](src/Proof.antt) | The proof. The two theorems, `yes-means-inside` and `no-means-something`, are at the end |

You do not have to read the proof itself. AnTT has. To know what it says, read `Kernel.antt`, and then the two theorems.

## Checking it

You need [AnTT](https://github.com/anthropics/rattle/tree/main/antt), which has to be built from source: about 15 minutes, and 9 GB of memory with its normal settings. Put it next to homebound:

```sh
git clone https://github.com/anthropics/rattle
git clone https://github.com/NavjotSingh-ca/homebound
cd rattle && git checkout 3237c1496bb7566637d2bacf51c67d8c984d4e56 && cd antt
cargo build --release -p antt -p antt-core
export PATH="$PWD/target/release:$PATH"
cd ../../homebound
proof/check.sh
```

`check.sh` takes a few seconds. It checks the proof with AnTT, and then again with `antt-core`, a separate and slower checker. The last lines should be:

```
-- it rests on 286 other items; items that took an answer from native code: 16; axioms: none
passed
```

With less memory, set `CARGO_PROFILE_RELEASE_LTO=off CARGO_PROFILE_RELEASE_CODEGEN_UNITS=16`. That is how it was built for homebound, in under 8 GB. If it cannot fetch the Rust version that it asks for, a recent stable Rust works too: move `rust-toolchain.toml` out of the way.

To compare the proved rule with the Python that runs:

```sh
HOMEBOUND_CASES=5000 python3 -m unittest -v tests.test_model
```

## What it rests on

- **The rules in `Kernel.antt` describe your system.** They say how names, `.`, `..` and links are followed. `tests/test_kernel.py` compares them with the real thing, by way of `core.py`.
- **The disk does not change** between the check and the command, except as homebound can see in the command itself.
- **`rm -r` and the like do not follow links that they find on the way down.** That is how GNU and BSD tools behave.
- **Mounts and hard links are left out.** If another disk or folder is mounted inside your project, it counts as inside.
- **AnTT is right.** It is a research preview with known holes. Its second checker helps, but the two were not written independently.

The theorems are about paths. Which paths a shell command would change is worked out by `effects.py`, which is tested but not proved.
