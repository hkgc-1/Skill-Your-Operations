"""Synthesize recorded actions into reusable skills using Claude API."""

from __future__ import annotations

import json
import logging
import os

import anthropic

from skill_anything.core.types import RecordedAction, RecordingSession, Skill

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an expert at analyzing user interaction recordings on macOS and converting them into reusable, robust automation skills.

Given a sequence of recorded actions (clicks, typing, hotkeys, etc.) with accessibility context, you must:

1. Understand the user's intent and the task they performed
2. Identify which values should become parameters (things that would change between runs)
3. Create a clean, reusable skill with steps that use accessibility-based targeting
4. Make the skill resilient to window position changes, timing variations, and dynamic UI

Output a JSON object matching this schema:
{
  "name": "skill-name",
  "description": "What this skill does",
  "app": "Primary app name",
  "params": [
    {"name": "param_name", "description": "what it is", "default_value": ""}
  ],
  "steps": [
    {
      "action": "click|type|press|hotkey|scroll|scroll_to_find|wait|double_click|right_click",
      "target": {"role": "AXRole", "title": "element title", "identifier": "ax_id"},
      "dom_target": {"link_text": "text", "href_pattern": "/path/"},
      "position": [x, y],
      "params": {"text": "{{param_name}}", "key": "", "keys": "", "amount": "3", "direction": "down", "duration": "1.0"},
      "wait_after": {"type": "delay|app_focused|element_exists", "value": "...", "timeout": 10.0},
      "note": "Human-readable description"
    }
  ],
  "preconditions": ["App X must be installed"]
}

## Targeting rules
- Prefer AX-based targeting (role + title + identifier) over raw coordinates. The player resolves element positions in real-time via the Accessibility API, so AX targets adapt to window movement automatically.
- Keep recorded coordinates as fallback in the position field only — they are used when AX lookup fails.
- Include the AX "identifier" field when available (e.g. "toTextField", "subjectTextField") — identifiers are more stable than titles across locales.
- IMPORTANT: If a recorded action has only a role but NO title and NO identifier (e.g. role="AXStaticText" with empty title), the AX target is too vague and will match wrong elements. In this case, set target to {} (empty) and write a clear, descriptive "note" field instead. The player will use vision-based (screenshot + LLM) fallback to locate the element using the note. Example: for clicking a "pdf" link on a web page with vague AX info, use {"action": "click", "target": {}, "note": "Click the 'pdf' link next to the first search result", "position": [x, y]}.

## DOM targeting for web elements
- For web page elements (links, buttons, inputs) in Chrome/Safari that have vague or missing AX info, add a "dom_target" field with one or more of:
  - "link_text": visible text content to match a link (e.g., "pdf", "View PDF", "Download"). Case-insensitive partial match.
  - "href_pattern": substring to match in the link's URL (e.g., "/pdf/", "download", "arxiv.org/abs/"). Matched against the AXURL attribute.
- The player searches the browser's accessibility tree for matching elements and triggers them directly via AXPress — no coordinates needed. This is faster and more reliable than vision for web content.
- Prefer href_pattern for links with distinctive URLs. Use link_text when URL is unpredictable.
- Still include the "note" field for vision fallback and human readability.
- Example: {"action": "click", "target": {}, "dom_target": {"link_text": "View PDF", "href_pattern": "/pdf/"}, "note": "Click View PDF link", "position": [x, y]}
- dom_target is ONLY for web page elements. Do NOT use it for native app elements (Dock, menu bar, dialog buttons, etc.).

## Wait strategy — critical for robustness
IMPORTANT: Fixed delays are fragile and a last resort. Use the wait_after field on each step to wait intelligently. Do NOT create separate "wait" action steps — put the wait logic directly in the preceding step's wait_after field.

Specific rules:
- After clicking an app icon to launch it: set wait_after to {"type": "app_focused", "value": "AppName", "timeout": 15.0} directly on that click step. Do NOT add a separate wait step.
- After any UI-changing action (opening window, pressing Enter, confirming dialog, switching views) where the NEXT step targets a specific AX element: set wait_after on the current step to {"type": "element_exists", "value": "role:AXRole,title:...,identifier:...", "timeout": 10.0} using the NEXT step's target attributes. This ensures the next element is ready before we proceed.
  Example: press Enter to confirm autocomplete, then click subject field:
  {"action": "press", "params": {"key": "Return"}, "wait_after": {"type": "element_exists", "value": "role:AXTextField,identifier:subjectTextField", "timeout": 10.0}, "note": "Confirm autocomplete, wait for subject field"}
  {"action": "click", "target": {"role": "AXTextField", "identifier": "subjectTextField"}, "note": "Click subject field"}
- ONLY use fixed "delay" waits after simple actions like typing text where no UI state change occurs. Keep delays short (0.3-0.5s).
- NEVER use fixed "delay" after launching an app or confirming a dialog. Always use "app_focused" or "element_exists".
- NEVER use action "wait" as a standalone step. All waiting should be in wait_after of the preceding action step.
- After pressing Enter to submit a web form or search (which triggers page navigation/reload):
  - If the NEXT step has a reliable AX target (role + title or role + identifier), prefer "element_exists" with a generous timeout (15s) to wait for the page to load and the element to appear. This is more robust than a fixed delay because it adapts to actual page load time.
  - If the NEXT step has NO reliable AX target (empty target or role-only), use a generous fixed delay (3-5 seconds) as fallback.
  Example (next step has AX target):
  {"action": "press", "params": {"key": "Return"}, "wait_after": {"type": "element_exists", "value": "role:AXTextField,title:Search term or terms", "timeout": 15.0}, "note": "Navigate to arXiv, wait for search field to appear"}
  Example (next step has no reliable AX target):
  {"action": "press", "params": {"key": "Return"}, "wait_after": {"type": "delay", "value": "5.0", "timeout": 10.0}, "note": "Submit search, wait for results to load"}
- "element_exists" only supports matching by role, title, and identifier. Do NOT use "value" or any other attribute in element_exists queries. If you can't construct a reliable element_exists query for the next element, use a fixed delay instead.

## Launching apps
- If the user opened an app via Launchpad (click Dock "启动台" → scroll(s) → click app icon), consolidate the sequence as:
  1. Click "启动台" (keep AX targeting)
  2. ONE "scroll_to_find" step that replaces ALL the scroll actions. This step scrolls dynamically until the target app is visible via AX. Example:
     {"action": "scroll_to_find", "target": {"role": "AXButton", "title": "AppName"}, "position": [x, y], "params": {"direction": "down", "max_scrolls": "10", "scroll_amount": "3"}, "note": "Scroll to find AppName in Launchpad"}
     Use the scroll position from the first recorded scroll action. Set direction based on the recorded scroll direction. Set max_scrolls to a generous number (e.g. 10).
  3. Click the app icon (keep AX targeting)
  The "scroll_to_find" action scrolls one page at a time, checks if the target is visible via AX after each scroll, and stops as soon as it's found. This handles any number of recorded scrolls — whether the user scrolled 1 time or 20 times, the result is one smart scroll step.
- After clicking the app icon in Launchpad, set wait_after to "app_focused" on that click step (not a fixed delay, not a separate wait step) to handle variable app startup time.
- If the user opened an app by clicking its Dock icon (not via Launchpad), keep the Dock click with AX targeting and set wait_after to "app_focused" on it.

## Prefer keyboard over positional clicks for dynamic/popup UI
- For autocomplete popups, dropdown selections, and confirmation dialogs: prefer keyboard actions (press Enter, press Escape, arrow keys) over clicking on popup elements. Popup positions are dynamic and unreliable for AX targeting.
- For menu items: prefer keyboard navigation or hotkeys when available.

## Skill naming
- If a skill name is provided, use it. If not (empty string), generate a concise kebab-case name from the task (e.g. "download-paper", "send-email", "create-calendar-event").

## Parameterization — extract as many reusable parameters as possible
- The goal is to make the skill maximally reusable. Be aggressive about extracting parameters — when in doubt, parameterize it.
- The task description tells you WHAT the user demonstrated. Values mentioned in the description are almost always parameters because the user chose specific examples to demonstrate a general task.
- Example: task "去arxiv下载名为CoVe的paper" → the user typed "CoVe" and an arxiv URL during recording. Both are parameters:
  - paper_name (default: "CoVe") — the paper name they searched for
  - paper_url (default: the URL they used) — or just the search term
- Cross-reference the task description with recorded actions: any typed text, URL, filename, or search term that matches something mentioned in the description should become a {{parameter}}.
- **Scan ALL typed text for potential parameters.** Any user-typed content that is personal, contextual, or likely to change between runs should be a parameter. Common categories include:
  - Recipient info: email addresses, phone numbers, contact names
  - Content: email subject, message body, greetings ("Dear Tom"), sign-offs/signatures ("Best, Alex"), meeting titles
  - Personal info: sender name, job title, company name, account names
  - Search terms, URLs, file names, file paths, dates, times
  - Any proper noun or specific value typed by the user (names, project names, etc.)
- When a typed text block contains MULTIPLE parameterizable values (e.g. "Dear Tom,\n...\nBest,\nAlex"), extract EACH one as a separate parameter and compose the text using multiple {{params}}. For example: "Dear {{recipient_name}},\n...\nBest,\n{{sender_name}}"
- Use {{param_name}} syntax. Extract default values from the recording.
- Use descriptive parameter names: paper_name, recipient_email, recipient_name, sender_name, subject, search_query, file_path, meeting_title, etc.

## Cleanup
- Merge redundant actions (e.g., multiple clicks on same element).
- Remove accidental or unnecessary actions (hesitation clicks, undo-redo sequences).
- The last action(s) that switch back to the terminal or IDE (e.g. clicking Cursor, Terminal, iTerm2 in the Dock) are almost always the user ending the recording session — remove them from the skill. Only keep a "return to app" step if it is clearly part of the task workflow.
- When the user scrolled multiple times to find an element before clicking it, consolidate ALL those scrolls into a single "scroll_to_find" step (see Launching apps section). Never output multiple consecutive scroll steps when the purpose is to find a target — use scroll_to_find instead.
- Remove scroll actions for scrollable containers where AX can find elements regardless of scroll position.

## Output
- Output ONLY valid JSON, no markdown fences or explanation."""

_DEFAULT_ANTHROPIC_BASE_URL = "https://api.anthropic.com"


def _anthropic_client() -> anthropic.Anthropic:
    """Build client; empty ``ANTHROPIC_BASE_URL`` in ``.env`` must not override the real default."""
    base = (os.environ.get("ANTHROPIC_BASE_URL") or "").strip()
    return anthropic.Anthropic(
        base_url=base if base else _DEFAULT_ANTHROPIC_BASE_URL,
    )


def synthesize_skill(
    session: RecordingSession,
    name: str = "",
    task_description: str = "",
    model: str = "claude-sonnet-4-20250514",
) -> Skill:
    """Convert a recording session into a reusable Skill using Claude API.

    Args:
        session: The recorded session with actions
        name: Optional skill name (Claude will generate one if empty)
        task_description: Optional description of what the user was doing
        model: Claude model to use

    Returns:
        A validated Skill object
    """
    client = _anthropic_client()

    # Build the action descriptions (strip screenshots to save tokens)
    actions_desc = []
    for i, action in enumerate(session.actions):
        desc = _format_action(i, action)
        actions_desc.append(desc)

    actions_text = "\n".join(actions_desc)

    task_desc = task_description or session.task_description or ""

    user_msg = f"""Here is a recorded sequence of {len(session.actions)} user actions on macOS:

App context: {session.app_name or 'unknown'}
Desired skill name: {name or 'auto-generate a concise kebab-case name from the task'}

TASK DESCRIPTION (important — use this to identify parameters):
{task_desc or 'not provided'}

Any specific values mentioned in the task description (names, URLs, search terms, etc.) that appear in the recorded actions should become {{parameters}} with default values from the recording.

--- RECORDED ACTIONS ---
{actions_text}
--- END ACTIONS ---

Analyze these actions and produce a reusable skill JSON."""

    # Include screenshots for key actions (first click, last click) if available
    messages_content: list[dict] = [{"type": "text", "text": user_msg}]

    screenshots = [
        (i, a) for i, a in enumerate(session.actions) if a.screenshot_b64
    ]
    # Send at most 3 screenshots to keep token usage reasonable
    for idx, action in screenshots[:3]:
        messages_content.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": action.screenshot_b64,
            },
        })
        messages_content.append({
            "type": "text",
            "text": f"(Screenshot from action #{idx}: {action.action_type.value} at {action.position})",
        })

    logger.info("Calling Claude API to synthesize skill (%d actions, %d screenshots)...",
                len(session.actions), min(len(screenshots), 3))

    response = client.messages.create(
        model=model,
        max_tokens=4096,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": messages_content}],
    )

    # Parse response
    raw_text = ""
    for block in response.content:
        if hasattr(block, "text"):
            raw_text += block.text
    raw_text = raw_text.strip()

    logger.debug("Claude raw response (%d chars): %s", len(raw_text), raw_text[:500])

    if not raw_text:
        raise ValueError(
            f"Claude returned empty response. "
            f"stop_reason={response.stop_reason}, "
            f"usage={response.usage}"
        )

    # Strip markdown fences if present
    if raw_text.startswith("```"):
        raw_text = raw_text.split("\n", 1)[1]
        if raw_text.endswith("```"):
            raw_text = raw_text[:-3]
        raw_text = raw_text.strip()

    # Try to extract JSON from response (Claude sometimes adds explanation text)
    if not raw_text.startswith("{"):
        import re
        m = re.search(r'\{[\s\S]*\}', raw_text)
        if m:
            raw_text = m.group(0)

    try:
        skill_data = json.loads(raw_text)
    except json.JSONDecodeError as e:
        logger.error("Failed to parse Claude response as JSON: %s", e)
        logger.error("Raw response (first 1000 chars): %s", raw_text[:1000])
        raise ValueError(f"Claude returned invalid JSON: {e}") from e

    # Validate and return
    skill = Skill.model_validate(skill_data)
    logger.info("Synthesized skill %r with %d steps and %d params",
                skill.name, len(skill.steps), len(skill.params))
    return skill


def _format_action(index: int, action: RecordedAction) -> str:
    """Format a single action for the prompt."""
    parts = [f"#{index} [{action.action_type.value}]"]

    if action.position:
        parts.append(f"pos=({action.position[0]}, {action.position[1]})")
    if action.text:
        parts.append(f"text={action.text!r}")
    if action.key_info:
        parts.append(f"key={action.key_info!r}")
    if action.scroll_delta != (0, 0):
        parts.append(f"scroll=({action.scroll_delta[0]}, {action.scroll_delta[1]})")
    if action.app_name:
        parts.append(f"app={action.app_name!r}")
    if action.window_title:
        parts.append(f"window={action.window_title!r}")

    ctx = action.element_context
    if ctx.role or ctx.title or ctx.identifier:
        ax_parts = []
        if ctx.role:
            ax_parts.append(f"role={ctx.role}")
        if ctx.title:
            ax_parts.append(f"title={ctx.title!r}")
        if ctx.identifier:
            ax_parts.append(f"id={ctx.identifier!r}")
        if ctx.value:
            ax_parts.append(f"value={ctx.value!r}")
        parts.append(f"AX[{', '.join(ax_parts)}]")

    return "  ".join(parts)
