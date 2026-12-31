"""Load cocoloop-style skills: skills/<name>/SKILL.md (frontmatter + body)."""
from __future__ import annotations

import os
import re
from typing import Dict, Optional


class SkillNotFoundError(FileNotFoundError):
    pass


def _parse_frontmatter(text: str) -> Dict[str, str]:
    meta: Dict[str, str] = {}
    if not text.startswith("---"):
        return meta
    end = text.find("\n---", 3)
    if end < 0:
        return meta
    block = text[3:end]
    for line in block.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta


class SkillLoader:
    def __init__(self, skills_dir: str) -> None:
        self.skills_dir = os.path.abspath(skills_dir)
        self._cache: Dict[str, Dict[str, object]] = {}

    def list_skills(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        if not os.path.isdir(self.skills_dir):
            return out
        for name in sorted(os.listdir(self.skills_dir)):
            path = os.path.join(self.skills_dir, name, "SKILL.md")
            if os.path.isfile(path):
                out[name] = path
        return out

    def load(self, name: str) -> Dict[str, object]:
        """Return {'name', 'description', 'body', 'path'}; cached by mtime."""
        path = os.path.join(self.skills_dir, name, "SKILL.md")
        if not os.path.isfile(path):
            raise SkillNotFoundError(f"SKILL.md not found for skill '{name}' at {path}")
        mtime = os.path.getmtime(path)
        cached = self._cache.get(name)
        if cached and cached.get("mtime") == mtime:
            return cached
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        meta = _parse_frontmatter(text)
        body = text
        if text.startswith("---"):
            end = text.find("\n---", 3)
            if end >= 0:
                body = text[end + 4:].lstrip("\n")
        entry = {
            "name": meta.get("name", name),
            "description": meta.get("description", ""),
            "body": body,
            "path": path,
            "mtime": mtime,
        }
        self._cache[name] = entry
        return entry

    def body(self, name: str) -> str:
        return str(self.load(name)["body"])

    def description(self, name: str) -> str:
        return str(self.load(name)["description"])

    def names(self) -> list:
        return list(self.list_skills().keys())
