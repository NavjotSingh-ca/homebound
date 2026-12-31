"""Which folders may be changed, and which files inside them are guarded."""

import itertools
import json
import os
import tempfile

from . import core, undo
from .effects import Refuse, matches, show

SETTINGS = ".homebound.json"

# In the project, an agent may not change these. Losing .git loses the way back from every other mistake, and the
# settings files are what switches homebound on.
GUARDED = [".git/HEAD", ".git/config", ".git/hooks", ".git/objects", ".git/refs", ".git/packed-refs",
           ".claude/settings.json", ".claude/settings.local.json", ".cursor/hooks.json", ".codex/hooks.json",
           ".codex/config.toml", ".gemini/settings.json", SETTINGS]


class Policy:
    def __init__(self, project, environment=None, extra=()):
        environment = os.environ if environment is None else environment
        self.environment = {name: environment[name] for name in ("HOME", "TMPDIR", "CLAUDE_PROJECT_DIR", "CDPATH")
                            if environment.get(name)}
        self.names = set(environment)
        self.temporary = (environment.get("TMPDIR") or tempfile.gettempdir()).rstrip("/") or "/tmp"
        self.project = self.locate(project)
        settings = self.settings()
        self.folders = [self.project]
        self.kept = [self.project]  # the folders that homebound can put back
        for text in list(settings["also_allow"]) + [self.temporary, "/tmp", "/var/tmp"] + list(extra):
            place = self.locate(self.full(text))
            if not place:
                raise Refuse("%s allows the root folder. That would switch homebound off." % SETTINGS)
            if place not in self.folders:
                self.folders.append(place)
                if text in settings["also_allow"]:
                    self.kept.append(place)
        self.keep_unsaved = settings["keep_unsaved"]
        self.undo = settings["undo"]
        self.asked = []  # what was allowed: pairs of a place and what a command does there
        self.loose = False  # set while a script that stands on the disk is read: see Shell.loosely
        self.risky = False  # may what was allowed lose work inside the project?
        self.guarded = []
        for text in GUARDED + list(settings["guard"]):
            for place in (self.project + tuple(p for p in text.split("/") if p), self.locate(self.full(text))):
                if place not in self.guarded:
                    self.guarded.append(place)
        self.guarded.append(self.locate(undo.store_folder(environment)))  # the copies that undo needs

    def full(self, text):
        return os.path.join(show(self.project), os.path.expanduser(text))

    @staticmethod
    def locate(text):
        try:
            return core.resolve(core.MAX_LINKS, core.read_link, core.FOLLOW, (), core.pieces(text))
        except core.Unclear as error:
            raise Refuse("homebound cannot tell where %s leads: %s." % (text, error))

    def settings(self):
        found = {"also_allow": [], "guard": [], "keep_unsaved": False, "undo": True}
        path = os.path.join(show(self.project), SETTINGS)
        try:
            with open(path, encoding="utf-8") as file:
                given = json.load(file)
        except FileNotFoundError:
            return found
        except (OSError, ValueError) as error:
            raise Refuse("homebound cannot read %s: %s" % (path, error))
        if not isinstance(given, dict):
            raise Refuse("%s should hold a JSON object." % path)
        for name, value in given.items():
            if name not in found:
                raise Refuse('%s has an unknown setting, "%s". It knows "also_allow", "guard", "undo" and "keep_unsaved".'
                             % (path, name))
            if name in ("keep_unsaved", "undo"):
                if not isinstance(value, bool):
                    raise Refuse('In %s, "%s" should be true or false.' % (path, name))
                found[name] = value
                continue
            if not isinstance(value, list) or not all(isinstance(text, str) and text for text in value):
                raise Refuse('In %s, "%s" should be a list of paths.' % (path, name))
            found[name] = value
        return found

    # ── Questions ──

    def ask(self, place, verb):
        """Raises Refuse unless the rule in core.py allows a change to this place."""
        if core.judge(self.folders, self.guarded, place):
            self.note(place, verb)
            return
        if self.loose and verb not in ("delete", "destroy", "empty"):
            return
        for guarded in self.guarded:
            if core.under(tuple(map(core.fold, guarded)), tuple(map(core.fold, place))):
                raise Refuse("This would %s %s, which is guarded. The user can do it themselves."
                             % (verb, show(place)))
        if place == self.project:
            raise Refuse("This would %s the whole project folder, %s." % (verb, show(place)))
        for guarded in self.guarded:
            if not core.apart(guarded, place) and any(core.inside(f, place) for f in self.folders):
                raise Refuse("This would %s %s, which holds %s, and that is guarded. The user can do it themselves."
                             % (verb, show(place), show(guarded)))
        if place in self.folders:
            raise Refuse("This would %s all of %s." % (verb, show(place)))
        reason = Refuse("This would %s %s, which is outside the project folder, %s. If the user wants this, they can "
                        "do it themselves, or list the folder under \"also_allow\" in %s."
                        % (verb, show(place), show(self.project), SETTINGS))
        reason.sure = True
        raise reason

    def note(self, place, verb):
        """Remembers what was allowed, so that it can be kept before it happens."""
        if any(core.under(folder, place) for folder in self.kept):
            self.asked.append((place, verb))
            self.risky = self.risky or verb in ("delete", "destroy", "empty", "replace", "perhaps")

    def ask_within(self, place, verb):
        """Raises Refuse unless this place is an allowed folder, or stands in one."""
        if not any(core.under(folder, place) for folder in self.folders):
            self.ask(place, verb)
        elif verb in ("delete", "move", "destroy", "empty", "replace"):
            self.note(place, "perhaps")

    def ask_some(self, place, pattern, verb, everything, deep, without=()):
        """As `ask`, for things in a folder: children that match a pattern, or anything below it if `deep`.

        `without` holds the names of folders that the command leaves out.
        """
        if everything or not any(core.under(folder, place) for folder in self.folders):
            self.ask(place, verb)
        if deep:
            self.note(place, "perhaps")
        elif os.path.isdir(show(place)):
            for name in os.listdir(show(place)):
                if pattern is None or matches(pattern, name):
                    self.note(place + (name,), verb)
        folded = tuple(map(core.fold, place))
        for guarded in self.guarded:
            below = tuple(map(core.fold, guarded))
            if core.under(below, folded):
                self.ask(place, verb)
            names = guarded[len(place) :]
            if not core.under(folded, below) or any(name in names for name in without):
                continue
            if not deep:
                if matches(pattern, names[0]):
                    self.ask(guarded, verb)
            elif not os.path.lexists(show(guarded)):
                continue
            elif pattern is None or any(found_by(pattern, name) for name in itertools.chain(names, names_in(guarded))):
                raise Refuse("This would also %s files in %s, which is guarded. Leave out %s, or start from a folder "
                             "further down." % (verb, show(guarded), names[0]))


def found_by(pattern, name):
    """Unlike the shell, `find -name` lets `*` match a leading dot."""
    return matches("_" + pattern, "_" + name)


def names_in(place):
    """The names below a guarded folder. Raises Refuse if there are too many to look through."""
    count = 0
    for _, folders, files in os.walk(show(place)):
        for name in folders + files:
            count += 1
            if count > 200000:
                raise Refuse("%s is too large to look through. Start from a folder further down." % show(place))
            yield name
