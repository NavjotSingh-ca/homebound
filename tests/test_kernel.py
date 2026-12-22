"""Does homebound's idea of where a path ends match the operating system's?

Each round builds a small folder full of random links on the real disk, then asks both about random paths.
The system's answer is the file it opens, known by its inode number.
"""

import os
import random
import tempfile
import unittest

from homebound import core

ROUNDS = int(os.environ.get("HOMEBOUND_ROUNDS", "150"))
NAMES = ["a", "b", "c", "d"]


def random_path(rng, top, depth=4):
    text = "/".join(rng.choice(NAMES + NAMES + ["..", ".", ""]) for _ in range(rng.randint(1, depth))) or "a"
    text += rng.choice(["", "", "", "/"])
    if rng.random() < 0.15:
        return top + "/" + text
    return text.lstrip("/") or "."


def build(rng, top):
    folders = [top]
    for _ in range(rng.randint(4, 14)):
        spot = os.path.join(rng.choice(folders), rng.choice(NAMES))
        if os.path.lexists(spot):
            continue
        kind = rng.random()
        if kind < 0.45:
            os.mkdir(spot)
            folders.append(spot)
        elif kind < 0.6:
            open(spot, "w").close()
        else:
            os.symlink(random_path(rng, top), spot)
    return folders


class KernelTest(unittest.TestCase):
    def test_same_place_as_the_system(self):
        rng = random.Random(20261221)
        compared = followed = 0
        with tempfile.TemporaryDirectory() as base:
            base = os.path.realpath(base)
            home = os.getcwd()
            try:
                for number in range(ROUNDS):
                    top = os.path.join(base, str(number))
                    os.mkdir(top)
                    folders = build(rng, top)
                    for _ in range(60):
                        start, text = rng.choice(folders), random_path(rng, top, 6)
                        os.chdir(start)
                        for last, look in ((core.FOLLOW, os.stat), (core.STAY, os.lstat)):
                            try:
                                real = look(text)
                            except OSError:
                                continue  # the system refuses this walk, so nothing can be changed by it
                            place = () if text.startswith("/") else tuple(start.split("/")[1:])
                            try:
                                mine = core.resolve(core.MAX_LINKS, core.read_link, last, place, core.pieces(text))
                            except core.Unclear:
                                self.fail("no answer for %r from %s, but the system opened it" % (text, start))
                            try:
                                found = os.lstat("/" + "/".join(mine))
                            except OSError as error:
                                links = {f: os.readlink(f) for d, ds, fs in os.walk(top) for f in
                                         (os.path.join(d, n) for n in ds + fs) if os.path.islink(f)}
                                self.fail("%s: %r from %s, last piece: %s\nlinks: %r" % (error, text, start, last, links))
                            self.assertEqual(
                                (real.st_dev, real.st_ino), (found.st_dev, found.st_ino), (start, text, last, mine)
                            )
                            compared += 1
                            followed += os.path.normpath(os.path.join(start, text)) != "/" + "/".join(mine)
            finally:
                os.chdir(home)
        self.assertGreater(compared, ROUNDS * 10)
        self.assertGreater(followed, ROUNDS)
        print("\n%d paths compared with the system; for %d, reading the text alone gives the wrong place"
              % (compared, followed))


if __name__ == "__main__":
    unittest.main()
