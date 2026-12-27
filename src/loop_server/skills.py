"""Skills: instructions for one kind of work, written once and shared by several agents.

Each is a folder with a SKILL.md, as described on agentskills.io, on the server's disk. Only whoever
runs the server can change them, so they are trusted like loop's own instructions. An agent is told
the names and descriptions of its skills with each message, and opens one when the work calls for
it. A skill never brings tools or access: what its header says about those is ignored.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from deepagents.backends import StateBackend
from langchain_core.tools import BaseTool, tool

from loop_server.config import Settings
from loop_server.guard import Access
from loop_server.sandbox import safe_path

log = logging.getLogger(__name__)

ACCESS = {"list_skills": Access.ALLOW, "open_skill": Access.ALLOW}

NAME = r"[a-z0-9]+(-[a-z0-9]+)*"
MAX_NAME = 64
MAX_DESCRIPTION = 1_024
MAX_TEXT = 40_000
MAX_FILES = 30
MAX_FILE_CHARACTERS = 500_000

INSTRUCTIONS = """

A message may also end with your skills: instructions for one kind of work each. When the work fits
one, open it with open_skill before you begin, and follow it. Do not open one that does not fit. A
skill gives you no new tools. If it calls for something you cannot do, do the rest and say what is
missing."""

# For the assistant.
ABOUT = """

There are skills: instructions for one kind of work, which several agents can share. list_skills
shows them. When you make or change an agent and one fits its job, give it that skill in save_agent
instead of repeating the text in its instructions. You cannot write or change skills: whoever runs
the server does that, in its folder of skills."""


class BadSkill(Exception):
    """The message says what is wrong with it, for people and agents."""


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    text: str
    # By their path inside the skill's folder.
    files: dict[str, str] = field(default_factory=dict)
    left_out: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Skills:
    """The folder. It is read each time, so a change counts from the next message on."""

    folder: Path

    def names(self) -> list[str]:
        try:
            return sorted(path.parent.name for path in self.folder.glob("[!.]*/SKILL.md"))
        except OSError as error:
            log.warning("could not read the folder of skills: %s", error)
            return []

    def load(self, name: str) -> Skill:
        if not re.fullmatch(NAME, name) or len(name) > MAX_NAME:
            raise BadSkill(
                f"The folder's name has to be lower-case letters, digits and single dashes, up to "
                f"{MAX_NAME} characters."
            )
        folder = self.folder / name
        text = _read(folder / "SKILL.md")
        if text is None:
            raise BadSkill("There is no SKILL.md that can be read as text.")
        description, text = _parse(name, text)
        files, left_out = _files(folder)
        return Skill(name, description, text, files, left_out)

    def problem(self, name: str) -> str | None:
        try:
            self.load(name)
        except BadSkill as error:
            return str(error)
        return None

    def as_text(self, names: Sequence[str]) -> str:
        """What an agent with these skills is told with each message, or nothing."""
        lines = []
        for name in names:
            try:
                lines.append(f"- {name}: {self.load(name).description}")
            except BadSkill as error:
                log.warning("skill %s cannot be used: %s", name, error)
                lines.append(f"- {name}: cannot be used right now. If it is needed, say so.")
        return "\n\nYour skills:\n" + "\n".join(lines) if lines else ""


def make_skills(settings: Settings) -> Skills | None:
    return Skills(settings.skills_path) if settings.skills_path.is_dir() else None


def _read(path: Path) -> str | None:
    # A link could lead to the server's secrets, and a skill may have been downloaded.
    if path.is_symlink() or not path.is_file():
        return None
    try:
        # No character takes more than four bytes.
        if path.stat().st_size > MAX_FILE_CHARACTERS * 4:
            return None
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    return None if "\0" in text else text


def _parse(name: str, text: str) -> tuple[str, str]:
    """The description, and the text below the header."""
    found = re.match(r"---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", text, re.S)
    try:
        header = yaml.safe_load(found[1]) if found else None
    except (yaml.YAMLError, ValueError):
        header = None
    if not isinstance(header, dict):
        raise BadSkill(
            'SKILL.md has to begin with a header between two lines of "---", with a name and a '
            "description. Put a description that has a colon in quotes."
        )
    if header.get("name") != name:
        raise BadSkill(f'The name in SKILL.md has to be that of its folder, "{name}".')
    description = header.get("description")
    # On one line, so that it cannot pass for another skill, or for something else in the message.
    description = " ".join(description.split()) if isinstance(description, str) else ""
    if not 1 <= len(description) <= MAX_DESCRIPTION:
        raise BadSkill(f"The description has to have 1 to {MAX_DESCRIPTION} characters.")
    body = text[found.end() :].strip()
    if not 1 <= len(body) <= MAX_TEXT:
        raise BadSkill(
            f"The text below the header has to have 1 to {MAX_TEXT} characters. Move the rest to "
            "other files in the folder."
        )
    return description, body


def _files(folder: Path) -> tuple[dict[str, str], list[str]]:
    """What else is in the folder, and the names of what cannot be used."""
    files, left_out, room = {}, [], MAX_FILE_CHARACTERS
    for path in sorted(folder.rglob("*")):
        inside = path.relative_to(folder)
        hidden = any(part.startswith(".") or part == "__pycache__" for part in inside.parts)
        if hidden or str(inside) == "SKILL.md" or (path.is_dir() and not path.is_symlink()):
            continue
        text = _read(path)
        if (
            text is None
            or len(text) > room
            or len(files) >= MAX_FILES
            or not safe_path(str(inside))
        ):
            left_out.append(str(inside))
        else:
            files[str(inside)] = text
            room -= len(text)
    return files, left_out


def list_tool(skills: Skills) -> BaseTool:
    """For the assistant, which gives skills to agents."""

    @tool
    async def list_skills(name: str | None = None) -> str:
        """List the skills that agents can be given, or show the whole text of one.

        Args:
            name: The skill to show. Leave it out to list them all.
        """
        if name:
            try:
                return _shown(skills.load(name))
            except BadSkill as error:
                return f"This skill cannot be used: {error}"
        lines = []
        for found in skills.names():
            try:
                lines.append(f"- {found}: {skills.load(found).description}")
            except BadSkill as error:
                lines.append(f"- {found!r} cannot be used: {error}")
        return "\n".join(lines) or "There are none."

    return list_skills


def open_tool(skills: Skills, names: Sequence[str]) -> BaseTool:
    """For an agent that has these skills. It can open no others."""

    @tool
    async def open_skill(name: str) -> str:
        """Get the instructions of one of your skills. Its other files become yours as well.

        Args:
            name: As under "Your skills".
        """
        if name not in names:
            return f"You do not have this skill. Yours are: {', '.join(names)}."
        try:
            skill = skills.load(name)
        except BadSkill as error:
            return f"This skill cannot be used right now. Say so if it is needed. {error}"
        if skill.files:
            saved = [(_place(skill, file), text.encode()) for file, text in skill.files.items()]
            StateBackend().upload_files(saved)
        return _shown(skill, opened=True)

    return open_skill


def _place(skill: Skill, file: str) -> str:
    return f"/skills/{skill.name}/{file}"


def _shown(skill: Skill, opened: bool = False) -> str:
    parts = [skill.text]
    if skill.files:
        names = [_place(skill, file) if opened else file for file in skill.files]
        title = "Files of this skill, now among yours" if opened else "Its other files"
        parts.append(f"[{title}: {', '.join(names)}]")
    if skill.left_out:
        names = ", ".join(repr(name[:200]) for name in skill.left_out[:MAX_FILES])
        parts.append(f"[Left out, as they are not text or too large: {names}]")
    return "\n\n".join(parts)
