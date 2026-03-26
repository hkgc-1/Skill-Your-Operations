"""CRUD for skill JSON files: repository ``skills/`` when running from a checkout, else ``~/.skill-anything/skills/``."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from skill_anything.core.types import Skill

logger = logging.getLogger(__name__)

_PACKAGE_ROOT = Path(__file__).resolve().parent.parent
_REPO_ROOT = _PACKAGE_ROOT.parent


def _default_store_dir() -> Path:
    """Prefer ``<repo>/skills`` when this package lives next to ``pyproject.toml``."""
    if (_REPO_ROOT / "pyproject.toml").is_file() and (_REPO_ROOT / "skill_anything").is_dir():
        return _REPO_ROOT / "skills"
    return Path.home() / ".skill-anything" / "skills"


DEFAULT_STORE_DIR = _default_store_dir()


class SkillStore:
    """Manages skill persistence as JSON files."""

    def __init__(self, store_dir: Path | None = None):
        self.store_dir = store_dir or DEFAULT_STORE_DIR
        self.store_dir.mkdir(parents=True, exist_ok=True)

    def _skill_path(self, name: str) -> Path:
        safe_name = name.replace(" ", "-").replace("/", "_")
        return self.store_dir / f"{safe_name}.json"

    def save(self, skill: Skill) -> Path:
        """Save a skill to disk. Returns the file path."""
        path = self._skill_path(skill.name)
        data = skill.model_dump()
        # Strip screenshot data from any embedded actions to save space
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False))
        logger.info("Saved skill %r to %s", skill.name, path)
        return path

    def load(self, name: str) -> Skill:
        """Load a skill by name. Raises FileNotFoundError if not found."""
        path = self._skill_path(name)
        if not path.exists():
            raise FileNotFoundError(f"Skill {name!r} not found at {path}")
        data = json.loads(path.read_text())
        return Skill.model_validate(data)

    def list_skills(self) -> list[dict[str, str]]:
        """List all saved skills. Returns list of {name, description, app}."""
        skills = []
        for path in sorted(self.store_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text())
                skills.append({
                    "name": data.get("name", path.stem),
                    "description": data.get("description", ""),
                    "app": data.get("app", ""),
                })
            except (json.JSONDecodeError, KeyError) as e:
                logger.warning("Skipping invalid skill file %s: %s", path, e)
        return skills

    def delete(self, name: str) -> bool:
        """Delete a skill by name. Returns True if deleted."""
        path = self._skill_path(name)
        if path.exists():
            path.unlink()
            logger.info("Deleted skill %r", name)
            return True
        return False

    def exists(self, name: str) -> bool:
        """Check if a skill exists."""
        return self._skill_path(name).exists()
