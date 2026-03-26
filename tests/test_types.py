"""Tests for data models."""

from skill_anything.core.types import (
    ActionType,
    ElementContext,
    RecordedAction,
    RecordingSession,
    Skill,
    SkillParam,
    SkillStep,
    WaitCondition,
)


def test_element_context_summary():
    ctx = ElementContext(role="AXButton", title="Save", identifier="save-btn")
    s = ctx.summary()
    assert "AXButton" in s
    assert "Save" in s
    assert "save-btn" in s


def test_element_context_empty():
    ctx = ElementContext()
    assert ctx.summary() == "(no context)"


def test_recorded_action_defaults():
    action = RecordedAction(action_type=ActionType.CLICK, position=(100, 200))
    assert action.action_type == ActionType.CLICK
    assert action.position == (100, 200)
    assert action.text == ""
    assert action.app_name == ""
    assert action.timestamp > 0


def test_skill_roundtrip():
    skill = Skill(
        name="test-skill",
        description="A test skill",
        app="Finder",
        params=[SkillParam(name="folder", description="Folder name", default_value="New Folder")],
        steps=[
            SkillStep(
                action="click",
                target={"role": "AXButton", "title": "New Folder"},
                position=(500, 300),
                params={},
                wait_after=WaitCondition(type="delay", value="0.5"),
                note="Click New Folder button",
            )
        ],
        preconditions=["Finder must be open"],
    )

    # Serialize and deserialize
    data = skill.model_dump()
    restored = Skill.model_validate(data)

    assert restored.name == "test-skill"
    assert len(restored.steps) == 1
    assert restored.steps[0].target["role"] == "AXButton"
    assert restored.params[0].name == "folder"
    assert restored.preconditions == ["Finder must be open"]


def test_skill_json_roundtrip():
    skill = Skill(name="json-test", steps=[
        SkillStep(action="type", params={"text": "{{name}}"}, note="Type name"),
    ])
    json_str = skill.model_dump_json()
    restored = Skill.model_validate_json(json_str)
    assert restored.name == "json-test"
    assert restored.steps[0].params["text"] == "{{name}}"


def test_recording_session():
    session = RecordingSession(task_description="Test task")
    session.actions.append(
        RecordedAction(action_type=ActionType.CLICK, position=(10, 20))
    )
    session.actions.append(
        RecordedAction(action_type=ActionType.TYPE, text="hello")
    )
    assert len(session.actions) == 2
    assert session.task_description == "Test task"
