"""Does core.py give the same answers as the rule that was proved?

Python makes random disks, policies and paths and writes down its answers. AnTT then evaluates the proved rule
on the same cases and has to accept a one-line theorem saying that every answer agrees.

This needs AnTT (see proof/README.md). Without it the test is skipped.
"""

import json
import os
import random
import shutil
import subprocess
import tempfile
import unittest

from homebound import core

CASES = int(os.environ.get("HOMEBOUND_CASES", "400"))
ANTT = shutil.which("antt")
PROOF = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "proof")

HEAD = """from Prim.Native.Nat use ℕ, ◌-◌
from homebound.Guard use
    above, allowed, apart?, clear-of, in-a-folder, inside?, judge, left-alone, pass, resolve, start, under?
from homebound.Kernel use Entry, Last, Piece, Place, dot, follow, link, name, plain, stay, up
from native.Bool use leb
from native.Decide use ℕ_discrete
from std.Bool use Bool, Bool-discrete, cond, false, true
from std.List use List, List-discrete, [], ◌∷◌
from std.Logic use ite
from std.Option use Option, none, some
from std.Path use refl, ◌≡◌

-- Names are numbers. 10 + n is the capital of n.
small : ℕ → ℕ
small n = cond (leb 10 n) (n - 10) n

find : List (Place ℕ × Entry ℕ) → Place ℕ → Entry ℕ
find [] p = plain
find (e ∷ l) p = ite (List-discrete ℕ_discrete e.0 p) e.1 (find l p)

agree : Option (Place ℕ) → Option (Place ℕ) → Bool
agree none none = true
agree none (some q) = false
agree (some p) none = false
agree (some p) (some q) = ite (List-discrete ℕ_discrete p q) true false

record Case : Type 0 where
  links : ℕ
  disk : List (Place ℕ × Entry ℕ)
  folders : List (Place ℕ)
  guarded : List (Place ℕ)
  last : Last
  from-place : Place ℕ
  path : List (Piece ℕ)
  ends : Option (Place ℕ)
  answer : Bool

right : Case → Bool
right c =
  cond (agree (resolve c.links (find c.disk) c.last c.from-place c.path) c.ends)
    (ite (Bool-discrete (allowed ℕ_discrete small c.links (find c.disk) c.folders c.guarded c.last c.from-place c.path) c.answer) true false)
    false

all-right : List Case → Bool
all-right [] = true
all-right (c ∷ l) = cond (right c) (all-right l) false
"""


def number(name):
    return int(name) if name.isdigit() else 10 + ord(name) - ord("A")


def antt_list(items):
    return "[ " + ", ".join(items) + " ]" if items else "[]"


def antt_place(place):
    return antt_list([str(number(n)) for n in reversed(place)])


def antt_path(path):
    return antt_list([{".": "dot", "..": "up"}.get(p) or "name %d" % number(p) for p in path])


def make_case(rng):
    # Digits are small letters here, and A, B, C are the capitals of 0, 1, 2 under `fold`.
    names = ["0", "1", "2", "A", "B"]
    place = lambda least, most: tuple(rng.choice(names) for _ in range(rng.randint(least, most)))
    path = lambda most: [rng.choice(names * 2 + [".", ".."]) for _ in range(rng.randint(0, most))]
    disk = {}
    for _ in range(rng.randint(0, 8)):
        disk[place(1, 3)] = rng.choice(["", "", "/"]) + "/".join(path(3) or ["."])
    return dict(links=rng.choice([0, 1, 2, 3, 8]), disk=disk, folders=[place(0, 2) for _ in range(rng.randint(0, 3))],
                guarded=[place(1, 4) for _ in range(rng.choice([0, 0, 1, 2]))],
                last=rng.choice([core.FOLLOW, core.STAY]), place=place(0, 3), path=path(5))


def capitals(name):
    return {"A": "0", "B": "1", "C": "2"}.get(name, name)


def write_case(case):
    try:
        end = core.resolve(case["links"], case["disk"].get, case["last"], case["place"], case["path"])
    except core.Unclear:
        end = None
    answer = core.allowed(case["links"], case["disk"].get, case["folders"], case["guarded"], case["last"],
                          case["place"], case["path"])
    disk = []
    for spot, target in case["disk"].items():
        full = target.startswith("/")
        disk.append("(%s, link %s %s)" % (antt_place(spot), str(full).lower(), antt_path(core.pieces(target))))
    text = ("record { links = %d; disk = %s; folders = %s; guarded = %s; last = %s; from-place = %s; path = %s; "
            "ends = %s; answer = %s }") % (
        case["links"], antt_list(disk), antt_list([antt_place(f) for f in case["folders"]]),
        antt_list([antt_place(g) for g in case["guarded"]]), case["last"], antt_place(case["place"]),
        antt_path(case["path"]), "none" if end is None else "some %s" % antt_place(end), str(answer).lower())
    return text, end is None, answer


@unittest.skipUnless(ANTT, "AnTT is not installed")
class ModelTest(unittest.TestCase):
    def setUp(self):
        self.fold, core.fold = core.fold, capitals

    def tearDown(self):
        core.fold = self.fold

    def check(self, cases):
        with open(os.path.join(PROOF, "antt-project.json")) as file:
            project = json.load(file)
        with tempfile.TemporaryDirectory() as folder:
            os.mkdir(os.path.join(folder, "src"))
            project["name"] = "cases"
            project["mounts"] = {name: os.path.join(PROOF, path) for name, path in project["mounts"].items()}
            project["mounts"]["homebound"] = PROOF
            with open(os.path.join(folder, "antt-project.json"), "w") as file:
                json.dump(project, file)
            with open(os.path.join(folder, "src", "Lib.antt"), "w") as file:
                file.write(HEAD)
                for start in range(0, len(cases), 20):
                    part = cases[start : start + 20]
                    file.write("\ncases-%d : List Case\ncases-%d =\n    " % (start, start))
                    file.write("\n    ∷ ".join(part) + "\n    ∷ []\n")
                    file.write("\nproof-%d : all-right cases-%d ≡ true\nunfolding "
                               "all-right right agree find small cases-%d resolve allowed pass left-alone List-discrete "
                               "ℕ_discrete judge in-a-folder inside? under? clear-of apart? above start\n"
                               "proof-%d = refl\n" % (start, start, start, start))
            return subprocess.run([ANTT, "check", "--step-limit", "2000000000", os.path.join(folder, "src")],
                                  capture_output=True, text=True)

    def test_python_agrees_with_the_proved_rule(self):
        rng = random.Random(1717)
        made = [write_case(make_case(rng)) for _ in range(CASES)]
        yes, unclear = sum(a for _, _, a in made), sum(u for _, u, _ in made)
        self.assertGreater(yes, CASES // 20)
        self.assertGreater(unclear, CASES // 50)
        result = self.check([text for text, _, _ in made])
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-3000:])
        print("\nAnTT agrees with Python on %d cases: %d yes, %d no, of which %d without an end"
              % (CASES, yes, CASES - yes, unclear))

    def test_a_wrong_answer_is_caught(self):
        text, _, answer = write_case(make_case(random.Random(5)))
        self.assertEqual(self.check([text]).returncode, 0)
        flipped = text.replace("answer = %s" % str(answer).lower(), "answer = %s" % str(not answer).lower())
        self.assertNotEqual(self.check([flipped]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
