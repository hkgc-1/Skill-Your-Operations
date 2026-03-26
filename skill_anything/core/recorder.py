"""Record mouse/keyboard events with accessibility context and screenshots."""

from __future__ import annotations

import logging
import threading
import time

from pynput import keyboard, mouse

from skill_anything.accessibility.ax_bridge import (
    get_element_at_position,
    get_focused_app,
    get_window_title,
)
from skill_anything.core.screenshot import capture_screen
from skill_anything.core.types import ActionType, ElementContext, RecordedAction, RecordingSession

logger = logging.getLogger(__name__)

# Time threshold to coalesce keystrokes into text chunks
TEXT_COALESCE_TIMEOUT = 0.5
# Minimum interval between screenshots (seconds)
SCREENSHOT_MIN_INTERVAL = 1.0


class Recorder:
    """Records user interactions (mouse clicks, keyboard input) with AX context."""

    def __init__(
        self,
        timeout: float = 300.0,
        capture_screenshots: bool = True,
        task_description: str = "",
    ):
        self.timeout = timeout
        self.capture_screenshots = capture_screenshots
        self.session = RecordingSession(task_description=task_description)

        self._lock = threading.Lock()
        self._running = False
        self._text_buffer = ""
        self._text_last_time = 0.0
        self._last_screenshot_time = 0.0
        self._pressed_modifiers: set[str] = set()

        self._mouse_listener: mouse.Listener | None = None
        self._keyboard_listener: keyboard.Listener | None = None
        self._timer: threading.Timer | None = None

    def start(self) -> None:
        """Start recording events."""
        logger.info("Recording started (timeout=%ss). Press Ctrl+C or Esc to stop.", self.timeout)
        self.session.started_at = time.time()
        self._running = True

        self._mouse_listener = mouse.Listener(
            on_click=self._on_click,
            on_scroll=self._on_scroll,
        )
        self._keyboard_listener = keyboard.Listener(
            on_press=self._on_key_press,
            on_release=self._on_key_release,
        )

        self._mouse_listener.start()
        self._keyboard_listener.start()

        # Auto-stop timer
        self._timer = threading.Timer(self.timeout, self.stop)
        self._timer.daemon = True
        self._timer.start()

    def stop(self) -> RecordingSession:
        """Stop recording and return the session."""
        if not self._running:
            return self.session

        self._running = False
        self._flush_text_buffer()

        if self._mouse_listener:
            self._mouse_listener.stop()
        if self._keyboard_listener:
            self._keyboard_listener.stop()
        if self._timer:
            self._timer.cancel()

        self.session.ended_at = time.time()
        duration = self.session.ended_at - self.session.started_at
        logger.info(
            "Recording stopped. Duration: %.1fs, Actions: %d",
            duration,
            len(self.session.actions),
        )
        return self.session

    def wait(self) -> RecordingSession:
        """Block until recording finishes."""
        if self._keyboard_listener:
            self._keyboard_listener.join()
        return self.stop()

    def _add_action(self, action: RecordedAction) -> None:
        with self._lock:
            self.session.actions.append(action)

    def _get_context(self, x: int, y: int) -> tuple[str, str, ElementContext]:
        """Get app name, window title, and element context at position."""
        app_info = get_focused_app()
        app_name = app_info.get("name", "")
        pid_str = app_info.get("pid", "")
        window_title = ""
        if pid_str:
            try:
                window_title = get_window_title(int(pid_str))
            except (ValueError, TypeError):
                pass

        el = get_element_at_position(x, y)
        element_ctx = ElementContext(
            role=el.get("role", ""),
            title=el.get("title", ""),
            identifier=el.get("identifier", ""),
            value=el.get("value", ""),
        )

        # Update session app_name with the most recent
        if app_name and not self.session.app_name:
            self.session.app_name = app_name

        return app_name, window_title, element_ctx

    def _maybe_screenshot(self) -> str:
        """Take a screenshot if enough time has passed since the last one."""
        if not self.capture_screenshots:
            return ""
        now = time.time()
        if now - self._last_screenshot_time < SCREENSHOT_MIN_INTERVAL:
            return ""
        try:
            b64 = capture_screen()
            self._last_screenshot_time = now
            return b64
        except Exception as e:
            logger.debug(f"Screenshot failed: {e}")
            return ""

    # --- Mouse callbacks ---

    def _on_click(self, x: int, y: int, button, pressed: bool) -> None:
        if not self._running or not pressed:
            return

        self._flush_text_buffer()

        if button == mouse.Button.right:
            action_type = ActionType.RIGHT_CLICK
        elif button == mouse.Button.left:
            action_type = ActionType.CLICK
        else:
            return

        app_name, window_title, element_ctx = self._get_context(x, y)
        screenshot = self._maybe_screenshot()

        self._add_action(
            RecordedAction(
                action_type=action_type,
                position=(int(x), int(y)),
                app_name=app_name,
                window_title=window_title,
                element_context=element_ctx,
                screenshot_b64=screenshot,
            )
        )
        logger.debug(
            "Click at (%d, %d) — %s [%s]", x, y, element_ctx.summary(), app_name
        )

    def _on_scroll(self, x: int, y: int, dx: int, dy: int) -> None:
        if not self._running:
            return

        self._flush_text_buffer()
        app_name, window_title, element_ctx = self._get_context(x, y)

        self._add_action(
            RecordedAction(
                action_type=ActionType.SCROLL,
                position=(int(x), int(y)),
                scroll_delta=(int(dx), int(dy)),
                app_name=app_name,
                window_title=window_title,
                element_context=element_ctx,
            )
        )

    # --- Keyboard callbacks ---

    def _on_key_press(self, key) -> None:
        if not self._running:
            return

        # Track modifiers
        key_str = self._key_to_str(key)
        if key_str in ("ctrl", "alt", "shift", "cmd"):
            self._pressed_modifiers.add(key_str)
            return

        # Esc stops recording
        if key == keyboard.Key.esc:
            logger.info("Esc pressed — stopping recording")
            threading.Thread(target=self.stop, daemon=True).start()
            return

        # Hotkey detection: if modifiers are held
        if self._pressed_modifiers:
            self._flush_text_buffer()
            modifiers = sorted(self._pressed_modifiers)
            combo = "+".join(modifiers + [key_str])
            app_info = get_focused_app()
            self._add_action(
                RecordedAction(
                    action_type=ActionType.HOTKEY,
                    key_info=combo,
                    app_name=app_info.get("name", ""),
                )
            )
            logger.debug("Hotkey: %s", combo)
            return

        # Special keys (enter, tab, etc.)
        if isinstance(key, keyboard.Key):
            self._flush_text_buffer()
            app_info = get_focused_app()
            self._add_action(
                RecordedAction(
                    action_type=ActionType.PRESS,
                    key_info=key_str,
                    app_name=app_info.get("name", ""),
                )
            )
            return

        # Regular character — coalesce into text buffer
        char = getattr(key, "char", None)
        if char:
            self._text_buffer += char
            self._text_last_time = time.time()

    def _on_key_release(self, key) -> None:
        key_str = self._key_to_str(key)
        self._pressed_modifiers.discard(key_str)

    def _flush_text_buffer(self) -> None:
        """Flush accumulated text as a single TYPE action."""
        if not self._text_buffer:
            return
        app_info = get_focused_app()
        self._add_action(
            RecordedAction(
                action_type=ActionType.TYPE,
                text=self._text_buffer,
                app_name=app_info.get("name", ""),
            )
        )
        logger.debug("Text typed: %r", self._text_buffer)
        self._text_buffer = ""

    @staticmethod
    def _key_to_str(key) -> str:
        """Convert pynput key to readable string."""
        special_map = {
            keyboard.Key.ctrl_l: "ctrl",
            keyboard.Key.ctrl_r: "ctrl",
            keyboard.Key.alt_l: "alt",
            keyboard.Key.alt_r: "alt",
            keyboard.Key.shift_l: "shift",
            keyboard.Key.shift_r: "shift",
            keyboard.Key.cmd_l: "cmd",
            keyboard.Key.cmd_r: "cmd",
            keyboard.Key.enter: "enter",
            keyboard.Key.tab: "tab",
            keyboard.Key.space: "space",
            keyboard.Key.backspace: "backspace",
            keyboard.Key.delete: "delete",
            keyboard.Key.esc: "esc",
            keyboard.Key.up: "up",
            keyboard.Key.down: "down",
            keyboard.Key.left: "left",
            keyboard.Key.right: "right",
            keyboard.Key.home: "home",
            keyboard.Key.end: "end",
            keyboard.Key.page_up: "page_up",
            keyboard.Key.page_down: "page_down",
        }
        if key in special_map:
            return special_map[key]
        if hasattr(key, "char") and key.char:
            return key.char
        return str(key).replace("Key.", "")
