"""The examples in README.md are real: homebound has to give the answers that are printed there."""

import os
import re
import shutil
import tempfile
import unittest

from homebound.effects import Refuse, Shell
from homebound.policy import Policy

README = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "README.md")


class ReadmeTest(unittest.TestCase):
    def test_examples(self):
        base = os.environ.get("HOMEBOUND_TEST_DIR") or os.path.expanduser("~")
        ann = os.path.realpath(tempfile.mkdtemp(prefix=".homebound-test-", dir=base))
        self.addCleanup(shutil.rmtree, ann)
        for folder in ("app/build", "app/.git/objects/pack", "photos"):
            os.makedirs(os.path.join(ann, folder))
        open(ann + "/app/.git/objects/pack/pack-1.idx", "w").close()
        os.symlink("../photos", ann + "/app/assets")
        with open(README, encoding="utf-8") as file:
            examples = re.findall(r"^\$ homebound check (['\"])(.*)\1\n(.*)$", file.read(), re.M)
        self.assertEqual(len(examples), 8)
        for _, command, printed in examples:
            with self.subTest(command=command):
                try:
                    Shell(Policy(ann + "/app", {"HOME": ann}), ann + "/app").check(command)
                    answer = "yes"
                except Refuse as reason:
                    answer = "no: %s" % reason
                answer = answer.replace(ann, "/home/ann")
                if printed.endswith(" [...]"):
                    self.assertTrue(answer.startswith(printed[:-6]) and answer != printed[:-6], answer)
                else:
                    self.assertEqual(answer, printed)


if __name__ == "__main__":
    unittest.main()
