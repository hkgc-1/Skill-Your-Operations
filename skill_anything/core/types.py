"""Data models for Skill Anything."""

from __future__ import annotations

import time
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ActionType(str, Enum):
    """Types of recorded user actions."""

    CLICK = "click"
    DOUBLE_CLICK = "double_click"
    RIGHT_CLICK = "right_click"
    TYPE = "type"
    PRESS = "press"
    HOTKEY = "hotkey"
    SCROLL = "scroll"
    DRAG = "drag"


class ElementContext(BaseModel):
    """Accessibility context for a UI element."""

    role: str = ""
    title: str = ""
    identifier: str = ""
    value: str = ""

    def summary(self) -> str:
        parts = []
        if self.role:
            parts.append(f"role={self.role}")
        if self.title:
            parts.append(f"title={self.title!r}")
        if self.identifier:
            parts.append(f"id={self.identifier!r}")
        if self.value:
            parts.append(f"value={self.value!r}")
        return ", ".join(parts) if parts else "(no context)"


class RecordedAction(BaseModel):
    """A single recorded user action with context."""

    timestamp: float = Field(default_factory=time.time)
    action_type: ActionType
    position: tuple[int, int] | None = None
    key_info: str = ""
    text: str = ""
    scroll_delta: tuple[int, int] = (0, 0)
    app_name: str = ""
    window_title: str = ""
    element_context: ElementContext = Field(default_factory=ElementContext)
    screenshot_b64: str = ""


class SkillParam(BaseModel):
    """A parameter that a skill accepts."""

    name: str
    description: str = ""
    default_value: str = ""


class WaitCondition(BaseModel):
    """A condition to wait for before proceeding."""

    type: str = "delay"  # delay, element_exists, app_focused
    value: str = "0.5"  # seconds for delay, AX query for element_exists, app name for app_focused
    timeout: float = 10.0


class SkillStep(BaseModel):
    """A single step in a skill."""

    action: str  # click, type, press, hotkey, scroll, wait
    target: dict[str, str] = Field(default_factory=dict)  # role, title, identifier for AX lookup
    dom_target: dict[str, str] = Field(default_factory=dict)  # css_selector, link_text, href_pattern for web elements
    position: tuple[int, int] | None = None  # fallback coordinates
    params: dict[str, Any] = Field(default_factory=dict)  # action-specific params (text, key, etc.)
    wait_after: WaitCondition = Field(default_factory=WaitCondition)
    note: str = ""  # human-readable description of what this step does


class Skill(BaseModel):
    """A reusable automation skill."""

    name: str
    description: str = ""
    app: str = ""  # primary application this skill targets
    params: list[SkillParam] = Field(default_factory=list)
    steps: list[SkillStep] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    created_at: float = Field(default_factory=time.time)
    version: str = "1"


class RecordingSession(BaseModel):
    """A complete recording session."""

    task_description: str = ""
    actions: list[RecordedAction] = Field(default_factory=list)
    started_at: float = Field(default_factory=time.time)
    ended_at: float = 0.0
    app_name: str = ""
