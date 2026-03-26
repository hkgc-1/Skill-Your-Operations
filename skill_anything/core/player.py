"""Execute skill steps using pyautogui with AX-based element targeting."""

from __future__ import annotations

import logging
import os
import re
import time
from typing import NamedTuple

import pyautogui

from skill_anything.accessibility.ax_bridge import (
    activate_app,
    find_all_elements_by_attributes,
    find_element_by_attributes,
    find_web_element_position,
    get_element_center_at_position,
    get_focused_app,
    pid_for_app_name_match,
    pid_for_bundle_id,
)
from skill_anything.core.types import Skill, SkillStep

logger = logging.getLogger(__name__)

# Safety: move mouse to top-left corner to abort (unless explicitly disabled)
pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.03
if os.environ.get("SKILL_ANYTHING_DISABLE_FAILSAFE", "").lower() in ("1", "true", "yes"):
    pyautogui.FAILSAFE = False
    logger.warning(
        "SKILL_ANYTHING_DISABLE_FAILSAFE is set — PyAutoGUI corner fail-safe is OFF "
        "(use only if automation keeps tripping it accidentally)."
    )


class _TargetResolution(NamedTuple):
    """Where a step will click / scroll / type-at."""

    x: int | None
    y: int | None
    source: str  # accessibility | recorded_position | none
    detail: str


class Player:
    """Plays back a skill by executing its steps."""

    # Seconds to poll for an AX element before falling back to recorded position.
    # Applied automatically for click / double_click / right_click actions that
    # have AX targeting, so the player adapts to variable app/UI load times.
    _AX_WAIT_TIMEOUT: float = 5.0

    def __init__(self, skill: Skill, params: dict[str, str] | None = None):
        self.skill = skill
        self.params = params or {}
        # Tracks the currently active app — updated by app_focused wait conditions
        # so multi-app workflows (e.g. Tencent Meeting → Outlook) bring the right
        # window to front.
        self._current_app: str = skill.app
        self._vision_server_down: bool = False  # cached ShowUI server status
        self._in_launchpad: bool = False  # True after clicking 启动台, cleared on next non-Dock click

    def play(self) -> None:
        """Execute all steps in the skill."""
        logger.info("Playing skill %r (%d steps)", self.skill.name, len(self.skill.steps))
        try:
            w, h = pyautogui.size()
            logger.info("Display (pyautogui): %dx%d — coordinates outside this box are off-screen or on another display", w, h)
        except Exception as e:
            logger.info("Could not read display size: %s", e)

        # Check preconditions
        for pre in self.skill.preconditions:
            resolved = self._resolve_params(pre)
            logger.info("Precondition: %s", resolved)

        for i, step in enumerate(self.skill.steps):
            logger.info(
                "Step %d/%d: %s (%s)",
                i + 1,
                len(self.skill.steps),
                step.note or step.action,
                step.action,
            )
            self._execute_step(step)
            self._wait(step)

        logger.info("Skill %r completed.", self.skill.name)

    def _execute_step(self, step: SkillStep) -> None:
        """Execute a single skill step."""
        action = step.action.lower()
        params = {k: self._resolve_params(str(v)) for k, v in step.params.items()}

        role_for_target = self._resolve_params(step.target.get("role", ""))
        is_dock_target = role_for_target == "AXDockItem"

        # Track Launchpad state: set when clicking 启动台
        if action == "click" and is_dock_target:
            title_for_target = self._resolve_params(step.target.get("title", ""))
            if "启动台" in title_for_target or "launchpad" in title_for_target.lower():
                self._in_launchpad = True
            self._reveal_auto_hidden_dock()

        # If Launchpad is open and clicking an app icon (AXButton), use
        # scroll_to_find directly instead of the expensive _resolve_target
        # polling (which wastes 5s and may cause Launchpad to become stale).
        if (
            action == "click"
            and self._in_launchpad
            and role_for_target == "AXButton"
        ):
            title_q = self._resolve_params(step.target.get("title", ""))
            if title_q:
                logger.info("  └─ Launchpad: scroll_to_find for %r", title_q)
                from skill_anything.core.types import SkillStep as _SS
                scroll_step = _SS(
                    action="scroll_to_find",
                    target=step.target,
                    position=step.position,
                    params={"direction": "up", "max_scrolls": "5", "scroll_amount": "1"},
                )

                # Quick check: verify Launchpad is actually open before scrolling.
                # Poll for ANY AXButton in the Dock process (Launchpad app icons
                # appear as AXButtons; Dock items are AXDockItem, not AXButton).
                # If none found within 2s, Launchpad likely didn't stay open
                # (e.g. another app stole focus) — skip straight to retry.
                _lp_ready = False
                from skill_anything.accessibility.ax_bridge import find_element_by_attributes as _find_ax, pid_for_bundle_id as _pid_for
                _dock_pid = _pid_for("com.apple.dock")
                if _dock_pid:
                    _lp_deadline = time.time() + 2.0
                    while time.time() < _lp_deadline:
                        try:
                            _any_btn = _find_ax(_dock_pid, role="AXButton", title="", max_depth=11)
                        except (ValueError, TypeError):
                            _any_btn = None
                        if _any_btn:
                            _lp_ready = True
                            break
                        time.sleep(0.3)

                if _lp_ready:
                    self._scroll_to_find(scroll_step, scroll_step.params)
                else:
                    logger.info("  └─ Launchpad: no AXButton found in Dock — Launchpad likely not open")

                # Check if found
                resolved = self._resolve_target(step, wait_for_ax=False)
                if resolved.source != "accessibility":
                    # Launchpad likely didn't open — force Dock reveal and retry
                    logger.info("  └─ Launchpad: not found, force-revealing Dock and retrying")
                    pyautogui.press("escape")
                    time.sleep(0.3)
                    # Aggressively push mouse to bottom edge to trigger Dock
                    try:
                        w, h = pyautogui.size()
                    except Exception:
                        w, h = 1470, 956
                    for _ in range(3):
                        pyautogui.moveTo(w // 2, h, duration=0.02)
                        time.sleep(0.2)
                    # Click Launchpad via AX — try localized title variants
                    from skill_anything.accessibility.ax_bridge import find_element_by_attributes, pid_for_bundle_id
                    dock_pid = pid_for_bundle_id("com.apple.dock")
                    if dock_pid:
                        lp_pos = None
                        for _lp_title in ("Launchpad", "启动台", "程式庫"):
                            lp_pos = find_element_by_attributes(dock_pid, role="AXDockItem", title=_lp_title, max_depth=9)
                            if lp_pos:
                                break
                        if lp_pos:
                            self._move_click(lp_pos[0], lp_pos[1], clicks=1)
                            # Wait for Launchpad to actually open before scrolling
                            _lp_retry_ready = False
                            _lp_retry_deadline = time.time() + 2.5
                            while time.time() < _lp_retry_deadline:
                                try:
                                    _retry_btn = _find_ax(dock_pid, role="AXButton", title="", max_depth=11)
                                except (ValueError, TypeError):
                                    _retry_btn = None
                                if _retry_btn:
                                    _lp_retry_ready = True
                                    break
                                time.sleep(0.3)
                            if _lp_retry_ready:
                                self._scroll_to_find(scroll_step, scroll_step.params)
                            resolved = self._resolve_target(step, wait_for_ax=True)
                x, y = resolved.x, resolved.y
            else:
                resolved = self._resolve_target(step, wait_for_ax=False)
                x, y = resolved.x, resolved.y
        else:
            # For click-like actions with AX targeting on non-Dock elements, poll
            # until the element appears so the player adapts to variable app/UI
            # load times.  Dock items are always present — no polling needed.
            # scroll_to_find does its own AX polling internally, so skip here.
            wait_for_ax = (
                action in ("click", "double_click", "right_click")
                and not is_dock_target
            )
            resolved = self._resolve_target(step, wait_for_ax=wait_for_ax)
            x, y = resolved.x, resolved.y

        # Clear Launchpad state after handling — clicking an app icon
        # in Launchpad means we're leaving it.
        if action == "click" and not is_dock_target:
            self._in_launchpad = False

        logger.info(
            "  └─ pointer (%s, %s) ← [%s] %s",
            x if x is not None else "—",
            y if y is not None else "—",
            resolved.source,
            resolved.detail,
        )

        # Ensure the skill's target app is in front before clicking/typing.
        # Without this, clicks land on whatever window is on top (e.g. the
        # terminal) instead of the intended app window.
        # Skip for Dock/Launchpad interactions (the element lives in the Dock
        # process, not in the target app).
        target_is_in_dock = is_dock_target or "Dock" in resolved.detail
        if (
            action in ("click", "double_click", "right_click", "type", "scroll")
            and not target_is_in_dock
            and self._current_app
        ):
            self._ensure_app_in_front(self._current_app)

        if action == "click":
            if x is not None and y is not None:
                self._move_click(x, y, clicks=1)
            else:
                logger.warning("Click step has no target position, skipping")

        elif action == "double_click":
            if x is not None and y is not None:
                self._move_click(x, y, clicks=2)

        elif action == "right_click":
            if x is not None and y is not None:
                pyautogui.moveTo(x, y, duration=self._pointer_move_duration())
                pyautogui.rightClick()

        elif action == "type":
            text = params.get("text", "")
            if text:
                preview = text if len(text) <= 60 else text[:57] + "..."
                logger.info("  └─ typing %d chars: %r", len(text), preview)
                # Click target first if available
                if x is not None and y is not None:
                    self._move_click(x, y, clicks=1)
                    time.sleep(0.1)
                pyautogui.typewrite(text, interval=0.02) if text.isascii() else _type_unicode(text)

        elif action == "press":
            key = params.get("key", "")
            if key:
                pyautogui.press(key)

        elif action == "hotkey":
            keys_str = params.get("keys", "") or params.get("key", "")
            if keys_str:
                keys = [k.strip() for k in keys_str.split("+")]
                # Map common names to pyautogui names
                key_map = {"cmd": "command", "ctrl": "ctrl", "alt": "option", "shift": "shift"}
                mapped = [key_map.get(k, k) for k in keys]
                pyautogui.hotkey(*mapped)

        elif action == "scroll":
            amount = int(params.get("amount", "3"))
            direction = params.get("direction", "down")
            clicks = amount if direction == "up" else -amount
            logger.info("  └─ scroll clicks=%s direction=%s (at pointer if set)", clicks, direction)
            if x is not None and y is not None:
                pyautogui.moveTo(x, y, duration=self._pointer_move_duration())
                pyautogui.scroll(clicks)
            else:
                pyautogui.scroll(clicks)

        elif action == "scroll_to_find":
            self._scroll_to_find(step, params)

        elif action == "wait":
            # Skip fixed sleep if wait_after has a smart wait (element_exists/app_focused)
            if not (step.wait_after and step.wait_after.type in ("element_exists", "app_focused")):
                duration = float(params.get("duration", "1.0"))
                time.sleep(duration)

        else:
            logger.warning("Unknown action: %s", action)

    def _resolve_target(self, step: SkillStep, wait_for_ax: bool = False) -> _TargetResolution:
        """Resolve step target to screen coordinates; source explains AX vs JSON fallback.

        Args:
            wait_for_ax: If True, poll for the AX element to appear (up to
                ``_AX_WAIT_TIMEOUT`` seconds) before falling back to position.
                Enabled automatically for click-like actions so that the player
                adapts to variable app/UI load times.
        """
        target = step.target
        role_q = self._resolve_params(target.get("role", ""))
        title_q = self._resolve_params(target.get("title", ""))
        ident_q = self._resolve_params(target.get("identifier", ""))
        has_ax = any((role_q, title_q, ident_q))

        def _from_position(reason: str) -> _TargetResolution:
            if step.position:
                px, py = step.position
                return _TargetResolution(int(px), int(py), "recorded_position", reason)
            return _TargetResolution(None, None, "none", reason + "; no JSON position")

        # scroll_to_find does its own AX polling internally — just use
        # the recorded position as the scroll center, skip expensive lookups.
        if step.action.lower() == "scroll_to_find":
            return _from_position("scroll_to_find uses internal AX search")

        if not has_ax:
            action = step.action.lower()
            if action in ("click", "double_click", "right_click"):
                # Try web element search via AXURL/text (for browser dom_target)
                if step.dom_target:
                    web_pos = self._resolve_web_target(step)
                    if web_pos:
                        return _TargetResolution(
                            web_pos[0], web_pos[1], "web_ax",
                            f"AX tree web search found element"
                        )
                # Try vision fallback
                if step.note:
                    vision_pos = self._vision_locate(step.note, step)
                    if vision_pos:
                        return _TargetResolution(
                            vision_pos[0], vision_pos[1], "vision",
                            f"LLM located '{step.note}' via screenshot (no AX target)"
                        )
            return _from_position("step has no AX role/title/identifier; JSON coords only")

        # Detect if AX target is too vague to trust (e.g. role only, no title/id).
        # Web page elements often have generic AX attributes that match wrong elements.
        ax_is_vague = not title_q and not ident_q

        # Use a shorter timeout for targets containing runtime/dynamic values
        # (memory addresses, meeting numbers, email addresses, AppKit IDs) that
        # change every launch and will never match — avoids long stalls.
        ax_timeout = self._AX_WAIT_TIMEOUT
        if wait_for_ax and self._has_dynamic_target(title_q, ident_q):
            ax_timeout = 1.0
            logger.debug("Dynamic target detected (title=%r, id=%r), using short AX timeout %.1fs", title_q, ident_q, ax_timeout)

        deadline = time.time() + (ax_timeout if wait_for_ax else 0)
        last_tried: list[str] = []
        ax_result: _TargetResolution | None = None

        while True:
            tried: list[str] = []
            title_variants = self._ax_title_variants(role_q, title_q)
            candidates = self._iter_ax_search_pids(role_q)
            logger.debug(
                "AX resolve: role=%r title=%r id=%r → %d pid candidates: %s",
                role_q, title_q, ident_q, len(candidates),
                [(pid, lbl) for pid, lbl in candidates],
            )
            for pid, label in candidates:
                for title_try in title_variants:
                    # Find ALL matches and pick closest to recorded position
                    try:
                        all_positions = find_all_elements_by_attributes(
                            pid,
                            role=role_q,
                            title=title_try,
                            identifier=ident_q,
                            max_depth=self._ax_max_depth_for_label(label),
                        )
                    except (ValueError, TypeError):
                        all_positions = []

                    if all_positions:
                        # Pick the match closest to the recorded position
                        if step.position and len(all_positions) > 1:
                            rec_x, rec_y = step.position
                            best = min(
                                all_positions,
                                key=lambda p: (p[0] - rec_x) ** 2 + (p[1] - rec_y) ** 2,
                            )
                            logger.debug(
                                "AX found %d matches, picked (%d, %d) closest to recorded (%d, %d)",
                                len(all_positions), best[0], best[1], rec_x, rec_y,
                            )
                        else:
                            best = all_positions[0]

                        rx, ry = int(best[0]), int(best[1])
                        detail = (
                            f"AX hit in {label} pid={pid} "
                            f"query role={role_q!r} title={title_try!r} id={ident_q!r}"
                            f" (best of {len(all_positions)} matches)"
                        )
                        ax_result = _TargetResolution(rx, ry, "accessibility", detail)
                        if not ax_is_vague:
                            return ax_result
                        logger.info(
                            "  └─ AX target is vague (no title/id), will try vision first"
                        )
                        break
                if ax_result:
                    break
                tried.append(f"{label}[pid={pid}]")
            last_tried = tried or last_tried

            if ax_result or time.time() >= deadline:
                break

            logger.debug("AX element not found yet, retrying in 0.3s …")
            time.sleep(0.3)

        # Try vision-based fallback: always for vague AX, or when AX failed entirely
        description = step.note or title_q or role_q
        if description and (ax_is_vague or ax_result is None):
            vision_pos = self._vision_locate(description, step)
            if vision_pos:
                return _TargetResolution(
                    vision_pos[0], vision_pos[1], "vision",
                    f"LLM located '{description}' via screenshot"
                )

        # Return AX result if we had one (even if vague)
        if ax_result:
            return ax_result

        if not last_tried:
            return _from_position(
                f"no process candidates for AX (is the target app running?); "
                f"query role={role_q!r} title={title_q!r} id={ident_q!r}"
            )
        return _from_position(
            f"AX miss in {', '.join(last_tried)}; query role={role_q!r} title={title_q!r} id={ident_q!r}"
        )

    # ShowUI server URL — override with env var SHOWUI_SERVER
    _SHOWUI_SERVER = os.environ.get("SHOWUI_SERVER", "http://localhost:8100")

    def _vision_locate(self, description: str, step: SkillStep) -> tuple[int, int] | None:
        """Use screenshot + ShowUI-2B to locate a UI element when AX fails.

        Takes a screenshot and sends it to the ShowUI-2B server (vLLM OpenAI-compatible API)
        to identify the element's position. Returns (x, y) screen coordinates or None.
        """
        if os.environ.get("SKILL_ANYTHING_DISABLE_VISION", "").lower() in ("1", "true", "yes"):
            return None
        if self._vision_server_down:
            return None

        logger.info("  └─ AX failed, trying ShowUI vision fallback for: %r", description)

        # Capture screenshot at actual screen resolution
        try:
            from skill_anything.core.screenshot import capture_screen
            try:
                screen_w, screen_h = pyautogui.size()
            except Exception:
                screen_w, screen_h = 1470, 956
            screenshot_b64 = capture_screen(max_width=screen_w)
        except Exception as e:
            logger.warning("Vision fallback: screenshot failed: %s", e)
            return None

        # Save screenshot for debugging
        import base64
        from pathlib import Path
        debug_dir = Path("debug_screenshots")
        debug_dir.mkdir(exist_ok=True)
        action_name = step.action.lower()
        step_note = re.sub(r'[^\w\-]', '_', description)[:50]
        ts = time.strftime("%H%M%S")
        try:
            path = debug_dir / f"{ts}_{action_name}_{step_note}.png"
            path.write_bytes(base64.b64decode(screenshot_b64))
            logger.info("  └─ screenshot saved: %s", path)
        except Exception as e:
            logger.debug("Failed to save debug screenshot: %s", e)

        # Call ShowUI-2B via vLLM OpenAI-compatible API
        try:
            import json
            import requests

            # ShowUI expects the instruction as the text content
            image_url = f"data:image/png;base64,{screenshot_b64}"

            payload = {
                "model": "showlab/ShowUI-2B",
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": image_url}},
                        {"type": "text", "text": description},
                    ],
                }],
                "max_tokens": 128,
                "temperature": 0.0,
            }

            resp = requests.post(
                f"{self._SHOWUI_SERVER}/v1/chat/completions",
                json=payload,
                timeout=30,
            )
            resp.raise_for_status()
            data = resp.json()

            raw = data["choices"][0]["message"]["content"].strip()
            logger.info("  └─ ShowUI raw response: %r", raw)

            # Parse coordinates — ShowUI returns normalized coords like [0.45, 0.62]
            floats = re.findall(r'[\d.]+', raw)
            if len(floats) >= 2:
                raw_x = float(floats[0])
                raw_y = float(floats[1])

                # ShowUI returns normalized coords (0-1), scale to screen
                if raw_x <= 1.0 and raw_y <= 1.0:
                    sx = int(raw_x * screen_w)
                    sy = int(raw_y * screen_h)
                else:
                    # Pixel coords relative to image
                    from PIL import Image as _Image
                    import io as _io
                    img = _Image.open(_io.BytesIO(base64.b64decode(screenshot_b64)))
                    img_w, img_h = img.size
                    sx = int(raw_x * screen_w / img_w)
                    sy = int(raw_y * screen_h / img_h)

                logger.info(
                    "  └─ ShowUI located: raw=(%.4f, %.4f) → screen=(%d, %d)",
                    raw_x, raw_y, sx, sy,
                )

                # Refine with AX: ask the system what element is at that position,
                # then use its precise bounding box center
                refined = get_element_center_at_position(float(sx), float(sy))
                if refined:
                    logger.info(
                        "  └─ AX refined: (%d, %d) → (%d, %d)",
                        sx, sy, refined[0], refined[1],
                    )
                    sx, sy = refined[0], refined[1]

                # Save annotated screenshot with red dot
                try:
                    from PIL import Image as _Image, ImageDraw as _ImageDraw
                    import io as _io
                    img = _Image.open(_io.BytesIO(base64.b64decode(screenshot_b64)))
                    img_w, img_h = img.size
                    # Convert screen coords to image coords for annotation
                    ix = int(sx * img_w / screen_w)
                    iy = int(sy * img_h / screen_h)
                    draw = _ImageDraw.Draw(img)
                    r = 8
                    draw.ellipse([ix - r, iy - r, ix + r, iy + r], fill="red", outline="white", width=2)
                    draw.text((ix + r + 4, iy - r), f"({sx},{sy})", fill="red")
                    ann_path = debug_dir / f"{ts}_{action_name}_{step_note}_MARKED.png"
                    img.save(str(ann_path))
                    logger.info("  └─ annotated screenshot saved: %s", ann_path)
                except Exception as e:
                    logger.debug("Failed to save annotated screenshot: %s", e)

                return (sx, sy)
            else:
                logger.warning("  └─ ShowUI could not parse coords from: %r", raw)
                return None

        except Exception as e:
            # Cache server-down to skip screenshot + connect on every subsequent step
            if "Connection refused" in str(e) or "NewConnectionError" in str(e):
                logger.warning("ShowUI vision server not reachable — disabling for this session")
                self._vision_server_down = True
                return None
            logger.warning("ShowUI vision fallback failed: %s", e)
            return None

    _BROWSER_APPS = {"google chrome", "google chrome canary", "chromium", "brave browser", "safari", "arc"}

    def _resolve_web_target(self, step: SkillStep) -> tuple[int, int] | None:
        """Find a web element in the browser's AX tree by AXURL/text and return its position.

        Polls up to _AX_WAIT_TIMEOUT seconds for the element to appear
        (handles page navigation delays).
        """
        dt = step.dom_target
        if not dt:
            return None

        app_name = self.skill.app or "Google Chrome"
        pid = pid_for_app_name_match(app_name)
        if pid is None:
            logger.debug("_resolve_web_target: browser %r not running", app_name)
            return None

        url_pattern = self._resolve_params(dt.get("href_pattern", "") or dt.get("url_pattern", ""))
        text_content = self._resolve_params(dt.get("link_text", "") or dt.get("text_content", ""))
        css_selector = dt.get("css_selector", "")

        logger.info(
            "  └─ web AX search: url=%r text=%r in %r (pid=%d)",
            url_pattern, text_content, app_name, pid,
        )

        # Poll for the element — page may still be loading after navigation
        deadline = time.time() + self._AX_WAIT_TIMEOUT
        while True:
            pos = find_web_element_position(
                pid,
                url_pattern=url_pattern,
                text_content=text_content,
                css_selector=css_selector,
            )
            if pos:
                logger.info("  └─ web AX search found element at (%d, %d)", pos[0], pos[1])
                return pos

            if time.time() >= deadline:
                break
            logger.debug("  └─ web AX search: element not found yet, retrying in 0.5s …")
            time.sleep(0.5)

        logger.info("  └─ web AX search: not found after %.0fs", self._AX_WAIT_TIMEOUT)
        return None

    def _ensure_app_in_front(self, app_name: str) -> None:
        """Bring the target app to front if it isn't already.

        This is called before every click/type/scroll that targets the skill's
        app (not the Dock).  It prevents clicks from landing on the wrong
        window when another app (e.g. the terminal running the player) is
        in front.
        """
        info = get_focused_app()
        if app_name.lower() in info.get("name", "").lower():
            return
        logger.debug("_ensure_app_in_front: frontmost is %r, activating %r", info.get("name"), app_name)
        activate_app(app_name)
        time.sleep(0.15)

    def _reveal_auto_hidden_dock(self) -> None:
        """Move to bottom-center and wait so an auto-hiding Dock can appear before we resolve AX / click."""
        if os.environ.get("SKILL_ANYTHING_SKIP_DOCK_REVEAL", "").lower() in ("1", "true", "yes"):
            return
        raw = os.environ.get("SKILL_ANYTHING_DOCK_REVEAL_DELAY", "0.22").strip()
        try:
            delay = max(0.0, float(raw))
        except ValueError:
            delay = 0.22
        try:
            w, h = pyautogui.size()
        except Exception as e:
            logger.debug("Dock reveal: no screen size: %s", e)
            return
        logger.info(
            "  └─ Dock reveal: move to bottom-center, wait %.2fs (auto-hide Dock / 程序坞)",
            delay,
        )
        move_d = os.environ.get("SKILL_ANYTHING_DOCK_REVEAL_MOVE_DURATION", "0.06").strip()
        try:
            mdur = max(0.0, float(move_d))
        except ValueError:
            mdur = 0.06
        pyautogui.moveTo(max(1, w // 2), max(1, h - 2), duration=mdur)
        time.sleep(delay)

    def _ax_max_depth_for_label(self, label: str) -> int:
        """Shallower search for Dock/Launchpad — their AX trees are wide; depth 16 is very slow."""

        def _depth(env_key: str, default: str) -> int:
            try:
                return max(1, int(os.environ.get(env_key, default).strip()))
            except ValueError:
                return int(default)

        if label == "Dock":
            return _depth("SKILL_ANYTHING_DOCK_AX_MAX_DEPTH", "9")
        if label == "Launchpad":
            return _depth("SKILL_ANYTHING_LAUNCHPAD_AX_MAX_DEPTH", "11")
        # Browsers have very deep AX trees (web content nesting)
        if any(b in label.lower() for b in ("chrome", "safari", "arc", "brave", "firefox", "chromium")):
            return _depth("SKILL_ANYTHING_BROWSER_AX_MAX_DEPTH", "25")
        return _depth("SKILL_ANYTHING_AX_MAX_DEPTH", "14")

    @staticmethod
    def _ax_title_variants(role_q: str, title_q: str) -> list[str]:
        """Try localized Dock names (e.g. 启动台 vs Launchpad) when matching AX."""
        if not title_q:
            return [""]
        primary = title_q.strip()
        out: list[str] = [primary]
        if role_q != "AXDockItem":
            return out
        tl = primary.casefold()
        extras_map: tuple[tuple[str, ...], ...] = (
            ("启动台", ("Launchpad", "程式庫")),
            ("launchpad", ("启动台", "程式庫")),
            ("程式庫", ("Launchpad", "启动台")),
        )
        for needle, extras in extras_map:
            if needle.casefold() == tl:
                for e in extras:
                    if e not in out:
                        out.append(e)
                break
        return out

    def _scroll_to_find(self, step: SkillStep, params: dict[str, str]) -> None:
        """Scroll in a direction until the target element is found via AX, or max_scrolls is reached."""
        target = step.target
        role_q = self._resolve_params(target.get("role", ""))
        title_q = self._resolve_params(target.get("title", ""))
        ident_q = self._resolve_params(target.get("identifier", ""))

        direction = params.get("direction", "down")
        max_scrolls = int(params.get("max_scrolls", "10"))
        scroll_amount = int(params.get("scroll_amount", "3"))
        # macOS natural scrolling inverts the direction: pyautogui.scroll(positive)
        # scrolls content DOWN (i.e. the opposite of the gesture direction recorded).
        scroll_clicks = -scroll_amount if direction == "up" else scroll_amount

        # Use recorded position as scroll location, or screen center
        if step.position:
            sx, sy = step.position
        else:
            try:
                w, h = pyautogui.size()
                sx, sy = w // 2, h // 2
            except Exception:
                sx, sy = 735, 478

        logger.info(
            "  └─ scroll_to_find: target role=%r title=%r id=%r, direction=%s, max=%d",
            role_q, title_q, ident_q, direction, max_scrolls,
        )

        # Check if already visible before scrolling
        title_variants = self._ax_title_variants(role_q, title_q)
        candidates = self._iter_ax_search_pids(role_q)

        def _ax_search() -> tuple[int, int] | None:
            for pid, label in candidates:
                for title_try in title_variants:
                    try:
                        pos = find_element_by_attributes(
                            pid,
                            role=role_q,
                            title=title_try,
                            identifier=ident_q,
                            max_depth=self._ax_max_depth_for_label(label),
                        )
                    except (ValueError, TypeError):
                        pos = None
                    if pos:
                        return pos
            return None

        # Poll briefly before scrolling — gives overlays like Launchpad time
        # to populate their AX tree after the preceding click/animation.
        _INITIAL_POLL_TIMEOUT = 0.8
        _INITIAL_POLL_INTERVAL = 0.2
        poll_deadline = time.time() + _INITIAL_POLL_TIMEOUT
        while True:
            pos = _ax_search()
            if pos:
                logger.info(
                    "  └─ scroll_to_find: FOUND (before scrolling) at (%d, %d)",
                    pos[0], pos[1],
                )
                return
            if time.time() >= poll_deadline:
                break
            time.sleep(_INITIAL_POLL_INTERVAL)

        # Not found on current page — scroll to find it
        for attempt in range(1, max_scrolls + 1):
            pyautogui.moveTo(sx, sy, duration=self._pointer_move_duration())
            pyautogui.scroll(scroll_clicks)
            time.sleep(0.4)

            pos = _ax_search()
            if pos:
                logger.info(
                    "  └─ scroll_to_find: FOUND after %d scroll(s) at (%d, %d)",
                    attempt, pos[0], pos[1],
                )
                return

        # Not found in primary direction — try the reverse direction.
        # Launchpad remembers the last visited page, so the target may be
        # in the opposite direction from what was recorded.
        reverse_clicks = -scroll_clicks
        logger.info(
            "  └─ scroll_to_find: reversing direction (%s → %s)",
            direction, "down" if direction == "up" else "up",
        )
        # First scroll back to the starting page, then continue past it
        for attempt in range(1, max_scrolls * 2 + 1):
            pyautogui.moveTo(sx, sy, duration=self._pointer_move_duration())
            pyautogui.scroll(reverse_clicks)
            time.sleep(0.4)

            pos = _ax_search()
            if pos:
                logger.info(
                    "  └─ scroll_to_find: FOUND (reverse) after %d scroll(s) at (%d, %d)",
                    attempt, pos[0], pos[1],
                )
                return

        logger.warning(
            "  └─ scroll_to_find: NOT FOUND after %d scrolls in both directions (target role=%r title=%r)",
            max_scrolls, role_q, title_q,
        )

    def _pointer_move_duration(self) -> float:
        raw = os.environ.get("SKILL_ANYTHING_POINTER_DURATION", "0.05").strip()
        try:
            return max(0.0, float(raw))
        except ValueError:
            return 0.05

    @staticmethod
    def _has_dynamic_target(title: str, identifier: str) -> bool:
        """Return True if the AX target contains values likely to change between runs.

        Detects:
        - Qt memory addresses in identifiers (e.g. ``NXQtViewRoot:5185556480``)
        - AppKit dynamic identifiers (e.g. ``_NS:146``)
        - Titles containing meeting numbers (e.g. ``会议号：342 883 440``)
        - Titles containing email addresses
        - Titles containing long digit sequences
        """
        import re
        if identifier:
            # Colon followed by 8+ digits (decimal pointer address)
            if re.search(r":\d{8,}", identifier):
                return True
            # AppKit dynamic identifiers like _NS:146
            if re.search(r"^_NS:\d+$", identifier):
                return True
        if title:
            # Email addresses embedded in title
            if re.search(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+", title):
                return True
            # Meeting numbers / long digit sequences (e.g. "342 883 440")
            if re.search(r"\d[\d\s-]{6,}\d", title):
                return True
        return False

    def _move_click(self, x: int, y: int, *, clicks: int) -> None:
        pyautogui.moveTo(x, y, duration=self._pointer_move_duration())
        if clicks == 2:
            pyautogui.doubleClick()
        else:
            pyautogui.click()

    def _iter_ax_search_pids(self, role_q: str) -> list[tuple[int, str]]:
        """Search Dock → Launchpad → skill ``app`` → frontmost (not only the focused terminal)."""
        seen: set[int] = set()
        ordered: list[tuple[int, str]] = []

        def add(pid: int | None, label: str) -> None:
            if pid is None or pid in seen:
                return
            seen.add(pid)
            ordered.append((pid, label))

        # Always include Dock — it owns both Dock items and the Launchpad overlay
        add(pid_for_bundle_id("com.apple.dock"), "Dock")

        app = (self.skill.app or "").strip()
        if app:
            add(pid_for_app_name_match(app), f"skill.app={app!r}")

        # Also search the currently active app (may differ from skill.app in
        # multi-app workflows, e.g. after switching from 腾讯会议 to Outlook).
        cur = (self._current_app or "").strip()
        if cur and cur != app:
            add(pid_for_app_name_match(cur), f"current_app={cur!r}")

        fi = get_focused_app()
        if fi.get("pid"):
            try:
                add(int(fi["pid"]), f"frontmost={fi.get('name')!r}")
            except ValueError:
                pass

        return ordered

    def _wait(self, step: SkillStep) -> None:
        """Handle wait_after condition."""
        wait = step.wait_after
        if wait.type == "delay":
            delay = float(wait.value)
            if delay > 0:
                time.sleep(delay)
        elif wait.type == "app_focused":
            self._wait_for_app(wait.value, wait.timeout)
            self._current_app = wait.value
        elif wait.type == "element_exists":
            # Simple polling wait for element
            self._wait_for_element(wait.value, wait.timeout)

    def _wait_for_app(self, app_name: str, timeout: float) -> None:
        """Wait until the app is running and in front, actively activating it.

        Checks two conditions:
        1. The app process exists (``pid_for_app_name_match``).
        2. The app is the frontmost application.

        If the app is running but not frontmost, ``activate_app`` is called to
        bring it forward.  The method returns as soon as the app is confirmed
        frontmost, or when the app is at least running and has been activated
        (to avoid blocking for the full timeout when the terminal keeps
        reclaiming focus).
        """
        deadline = time.time() + timeout
        app_pid: int | None = None
        activated = False

        while time.time() < deadline:
            # Check if app is frontmost
            info = get_focused_app()
            if app_name.lower() in info.get("name", "").lower():
                logger.debug("_wait_for_app: %r is frontmost", app_name)
                return

            # Check if app is at least running
            if app_pid is None:
                app_pid = pid_for_app_name_match(app_name)

            if app_pid is not None and not activated:
                # App is running but not frontmost — activate it
                logger.debug("_wait_for_app: %r running (pid=%d), activating …", app_name, app_pid)
                activate_app(app_name)
                activated = True
                time.sleep(0.5)
                # Re-check after activation
                info = get_focused_app()
                if app_name.lower() in info.get("name", "").lower():
                    return
                # Even if frontmost check fails (terminal may reclaim focus),
                # the app has been activated and its windows brought forward.
                # Proceed — subsequent AX-based targeting will find elements.
                logger.info("_wait_for_app: %r activated (may not be frontmost due to terminal); proceeding", app_name)
                return

            time.sleep(0.3)

        # Last resort: try activating even if pid wasn't found earlier (app may
        # have just finished launching)
        activate_app(app_name)
        time.sleep(0.5)
        info = get_focused_app()
        if app_name.lower() in info.get("name", "").lower():
            return
        logger.warning("Timeout waiting for app %r (frontmost: %r)", app_name, info.get("name", ""))

    def _wait_for_element(self, query: str, timeout: float) -> None:
        """Wait until an element matching the query exists."""
        # query format: "role:AXButton,title:Save,identifier:OKButton"
        deadline = time.time() + timeout
        attrs = {}
        for part in query.split(","):
            if ":" in part:
                k, v = part.split(":", 1)
                attrs[k.strip()] = v.strip()

        role = attrs.get("role", "")
        title = attrs.get("title", "")
        identifier = attrs.get("identifier", "")

        while time.time() < deadline:
            # Refresh PID list each iteration — new windows/processes may appear
            pids = self._iter_ax_search_pids(role)
            if not pids:
                time.sleep(0.3)
                continue
            for pid, plabel in pids:
                try:
                    pos = find_element_by_attributes(
                        pid,
                        role=role,
                        title=title,
                        identifier=identifier,
                        max_depth=self._ax_max_depth_for_label(plabel),
                    )
                except (ValueError, TypeError):
                    pos = None
                if pos:
                    logger.debug("_wait_for_element: found %r in %s", query, plabel)
                    return
            time.sleep(0.3)
        logger.warning("Timeout waiting for element %r", query)

    def _resolve_params(self, text: str) -> str:
        """Replace {{param}} placeholders with actual values."""
        def replacer(match):
            key = match.group(1).strip()
            if key in self.params:
                return self.params[key]
            # Check skill default values
            for p in self.skill.params:
                if p.name == key and p.default_value:
                    return p.default_value
            logger.warning("Unresolved parameter: {{%s}}", key)
            return match.group(0)

        return re.sub(r"\{\{(.+?)\}\}", replacer, text)


def _type_unicode(text: str) -> None:
    """Type unicode text using clipboard on macOS."""
    import subprocess

    # Use pbcopy + Cmd+V for non-ASCII text
    process = subprocess.Popen(["pbcopy"], stdin=subprocess.PIPE)
    process.communicate(text.encode("utf-8"))
    pyautogui.hotkey("command", "v")
    time.sleep(0.1)
