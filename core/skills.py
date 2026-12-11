"""Реестр скиллов: единая точка запуска действий агентов MATIN.

Скилл — именованная операция с описанием и обработчиком. Обработчик получает
``target`` (обычно имя репозитория) и возвращает :class:`SkillResult`.
Реестр никогда не бросает исключений наружу: любой сбой превращается в
``SkillResult(success=False)`` с текстом для человека.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("MATIN.SKILLS")


@dataclass
class SkillResult:
    skill: str
    success: bool
    summary: str
    target: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    elapsed: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill": self.skill,
            "success": self.success,
            "summary": self.summary,
            "target": self.target,
            "data": self.data,
            "elapsed": round(self.elapsed, 3),
        }


@dataclass
class Skill:
    name: str
    title: str
    description: str
    handler: Callable[..., SkillResult]
    target_required: bool = True
    permissions: tuple = ("github.read",)


class SkillRegistry:
    def __init__(self) -> None:
        self._skills: dict[str, Skill] = {}

    def register(self, skill: Skill) -> Skill:
        if not skill.name:
            raise ValueError("У скилла нет name")
        self._skills[skill.name] = skill
        return skill

    def get(self, name: str) -> Skill | None:
        return self._skills.get((name or "").strip())

    def names(self) -> list[str]:
        return list(self._skills.keys())

    def list_skills(self) -> list[Skill]:
        return list(self._skills.values())

    def find(self, query: str) -> Skill | None:
        q = (query or "").strip().lower()
        if not q:
            return None
        if q in self._skills:
            return self._skills[q]
        for skill in self._skills.values():
            haystack = f"{skill.name} {skill.title} {skill.description}".lower()
            if q in haystack:
                return skill
        return None

    def run(self, name: str, target: str = "", **kwargs: Any) -> SkillResult:
        """Запускает скилл. Никогда не бросает исключений."""
        skill = self.get(name) or self.find(name)
        if skill is None:
            return SkillResult(
                skill=name or "?",
                success=False,
                summary=f"Скилла «{name}» нет в реестре.",
                target=target,
            )
        if skill.target_required and not (target or "").strip():
            return SkillResult(
                skill=skill.name,
                success=False,
                summary=f"Скиллу «{skill.title}» нужен репозиторий.",
                target=target,
            )

        started = time.time()
        try:
            result = skill.handler(target=target, **kwargs)
        except Exception as exc:
            logger.exception("[SKILLS] Скилл %s упал", skill.name)
            return SkillResult(
                skill=skill.name,
                success=False,
                summary=f"Скилл «{skill.title}» упал: {exc}",
                target=target,
                elapsed=time.time() - started,
            )

        if not isinstance(result, SkillResult):
            result = SkillResult(
                skill=skill.name,
                success=True,
                summary=str(result),
                target=target,
            )
        if not result.skill:
            result.skill = skill.name
        if not result.target:
            result.target = target
        if not result.elapsed:
            result.elapsed = time.time() - started
        return result


skill_registry = SkillRegistry()
