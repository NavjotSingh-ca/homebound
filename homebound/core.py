"""The rule that decides. proof/src/Guard.antt is the same rule in AnTT, where two theorems are proved about it.

Everything else in homebound works out which paths a tool call would change. This file says yes or no to each.
If you change it, change Guard.antt too; tests/test_model.py compares the two.

A place is a tuple of names from the root folder down: /home/ann is ("home", "ann"). The root folder is ().
(In the proof a place is written the other way round, innermost name first.)
"""

import errno
import os
import unicodedata

MAX_LINKS = 40  # Linux gives up after 40 links. macOS gives up after 32.

FOLLOW = "follow"  # the last piece of the path is followed if it is a link, as when a file is written
STAY = "stay"  # the last piece is left alone if it is a link, as `rm` and `mv` do


class Unclear(Exception):
    """homebound cannot tell where a path ends. That counts as a no."""


def pieces(text):
    """The pieces of a path. `a//b` and a trailing slash give ".", because the system follows a link before a slash."""
    return [piece or "." for piece in text.split("/")]


def read_link(place):
    """The text of the link at a place, or None if something else stands there, or nothing."""
    if place[:1] == ("proc",):
        # Links in /proc lead to places that their text does not name.
        raise Unclear("it goes through /proc")
    try:
        return os.readlink("/" + "/".join(place))
    except OSError as error:
        if error.errno in (errno.EINVAL, errno.ENOENT, errno.ENOTDIR):
            return None
        raise Unclear(error.strerror or "it cannot be read")
    except ValueError:
        raise Unclear("it is not a valid path")


def resolve(links, disk, last, place, path):
    """Where the system ends up if it walks `path` from `place`. `disk` is read_link, or a stand-in for tests."""
    place, todo = tuple(place), list(path)
    while todo:
        piece, rest = todo[0], todo[1:]
        if piece == ".":
            todo = rest
        elif piece == "..":
            place, todo = place[:-1], rest
        elif last == STAY and not rest:
            return place + (piece,)
        else:
            target = disk(place + (piece,))
            if target is None:
                place, todo = place + (piece,), rest
            elif links == 0:
                raise Unclear("it follows too many links")
            else:
                links -= 1
                if target.startswith("/"):
                    place = ()
                todo = pieces(target) + rest
    return place


def fold(name):
    """Most Macs treat `.GIT` and `.git` as one name. So does homebound, for the files it guards."""
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def under(folder, place):
    return place[: len(folder)] == folder


def inside(folder, place):
    return under(folder, place) and place != folder


def apart(guarded, place):
    guarded, place = tuple(map(fold, guarded)), tuple(map(fold, place))
    return not under(guarded, place) and not under(place, guarded)


def judge(folders, guarded, place):
    return any(inside(f, place) for f in folders) and all(apart(g, place) for g in guarded)


def allowed(links, disk, folders, guarded, last, place, path):
    """Yes only if the path ends inside one of `folders`, apart from everything in `guarded`."""
    try:
        return judge(folders, guarded, resolve(links, disk, last, place, path))
    except Unclear:
        return False


# ── Not part of the proved rule ──


def links_behind(place):
    """If a link at `place` leads to another link, and so on, the places of all of those.

    A link's own text may end with a slash. A Mac can still stop at the link that such a text names,
    so the slash is left out here and no link of the chain is skipped.
    """
    found = []
    while len(found) < MAX_LINKS:
        target = read_link(place)
        if target is None:
            break
        place = resolve(MAX_LINKS, read_link, STAY, () if target.startswith("/") else place[:-1], pieces(target.rstrip("/")))
        if read_link(place) is not None:
            found.append(place)
    return found
