"""macOS Accessibility API bridge using pyobjc."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

try:
    import AppKit
    import ApplicationServices as AS
    from ApplicationServices import (
        AXUIElementCopyAttributeValue,
        AXUIElementCopyElementAtPosition,
        AXUIElementCreateApplication,
        AXUIElementCreateSystemWide,
    )

    HAS_AX = True
except ImportError:
    HAS_AX = False
    logger.warning("pyobjc not available — accessibility features disabled")


def _ax_attr(element, attr: str):
    """Get a single AX attribute value, returning None on failure."""
    if not HAS_AX:
        return None
    try:
        err, value = AXUIElementCopyAttributeValue(element, attr, None)
        if err == 0 and value is not None:
            return value
    except Exception:
        pass
    return None


def get_element_center_at_position(x: float, y: float) -> tuple[int, int] | None:
    """Get the precise center of the UI element at screen coordinates (x, y).

    Uses AXUIElementCopyElementAtPosition to find the element, then reads its
    AXPosition + AXSize to compute the exact center. This refines an approximate
    position (e.g. from vision model) to pixel-perfect accuracy.

    Returns (center_x, center_y) or None if no element found.
    """
    if not HAS_AX:
        return None
    try:
        system_wide = AXUIElementCreateSystemWide()
        err, element = AXUIElementCopyElementAtPosition(system_wide, x, y, None)
        if err != 0 or element is None:
            return None

        point = _extract_point(_ax_attr(element, "AXPosition"))
        size = _extract_size(_ax_attr(element, "AXSize"))
        if point and size:
            cx = int(point[0] + size[0] / 2)
            cy = int(point[1] + size[1] / 2)
            role = _ax_attr(element, "AXRole") or ""
            title = _ax_attr(element, "AXTitle") or ""
            logger.debug(
                "AX element at (%.0f, %.0f) → center (%d, %d) role=%s title=%r",
                x, y, cx, cy, role, str(title)[:50],
            )
            return (cx, cy)
    except Exception as e:
        logger.debug("get_element_center_at_position failed: %s", e)
    return None


def get_element_at_position(x: float, y: float) -> dict[str, str]:
    """Get accessibility info for the UI element at screen coordinates (x, y).

    If the element at the position is a generic container (e.g. AXGroup)
    with no title/description/identifier, walks up the AXParent chain to
    find the nearest informative ancestor (e.g. the AXButton wrapping an icon).

    Returns dict with keys: role, title, identifier, value.
    """
    result = {"role": "", "title": "", "identifier": "", "value": ""}
    if not HAS_AX:
        return result

    try:
        system_wide = AXUIElementCreateSystemWide()
        err, element = AXUIElementCopyElementAtPosition(system_wide, x, y, None)
        if err != 0 or element is None:
            return result

        # Walk up the parent chain if the element has no useful info
        candidate = element
        max_climb = 5
        for _ in range(max_climb + 1):
            role = _ax_attr(candidate, "AXRole")
            title = _ax_attr(candidate, "AXTitle")
            identifier = _ax_attr(candidate, "AXIdentifier")
            value = _ax_attr(candidate, "AXValue")
            description = _ax_attr(candidate, "AXDescription")

            has_useful_info = any([title, description, identifier])
            if has_useful_info:
                break

            # Try parent
            parent = _ax_attr(candidate, "AXParent")
            if parent is None:
                break
            candidate = parent

        if role:
            result["role"] = str(role)
        if title:
            result["title"] = str(title)
        elif description:
            result["title"] = str(description)
        if identifier:
            result["identifier"] = str(identifier)
        if value:
            val_str = str(value)
            if len(val_str) <= 200:
                result["value"] = val_str

    except Exception as e:
        logger.debug(f"AX lookup failed at ({x}, {y}): {e}")

    return result


def pid_for_bundle_id(bundle_id: str) -> int | None:
    """Return the process ID of a running app with the given bundle identifier."""
    if not HAS_AX or not bundle_id:
        return None
    try:
        workspace = AppKit.NSWorkspace.sharedWorkspace()
        for app in workspace.runningApplications():
            if (app.bundleIdentifier() or "") == bundle_id:
                return int(app.processIdentifier())
    except Exception as e:
        logger.debug("pid_for_bundle_id failed: %s", e)
    return None


def pid_for_app_name_match(name_substring: str) -> int | None:
    """Return PID of a running app whose localized name or bundle id matches the substring.

    Exact localized name or bundle id match wins; otherwise first containment match.
    """
    if not HAS_AX or not name_substring.strip():
        return None
    needle = name_substring.strip().lower()
    try:
        workspace = AppKit.NSWorkspace.sharedWorkspace()
        exact: int | None = None
        partial: int | None = None
        for app in workspace.runningApplications():
            loc = (app.localizedName() or "")
            bid = (app.bundleIdentifier() or "")
            loc_l = loc.lower()
            bid_l = bid.lower()
            pid = int(app.processIdentifier())
            if loc_l == needle or bid_l == needle:
                exact = pid
                break
            if needle in loc_l or needle in bid_l:
                if partial is None:
                    partial = pid
        return exact if exact is not None else partial
    except Exception as e:
        logger.debug("pid_for_app_name_match failed: %s", e)
    return None


def activate_app(name_substring: str) -> bool:
    """Bring the named app to the foreground.

    First tries ``NSRunningApplication.activateWithOptions_``.  If the app
    is still not frontmost after a short pause, falls back to AppleScript
    ``tell application ... to activate`` which is more reliable when the
    caller process itself is not the frontmost app.
    """
    if not name_substring.strip():
        return False

    needle = name_substring.strip().lower()
    app_name_for_osascript: str | None = None

    # Attempt 1: NSRunningApplication
    if HAS_AX:
        try:
            workspace = AppKit.NSWorkspace.sharedWorkspace()
            for app in workspace.runningApplications():
                loc = (app.localizedName() or "")
                bid = (app.bundleIdentifier() or "").lower()
                if needle in loc.lower() or needle in bid:
                    app.activateWithOptions_(
                        AppKit.NSApplicationActivateIgnoringOtherApps
                    )
                    app_name_for_osascript = loc
                    logger.debug("activate_app: NSRunningApplication.activate requested for %r", loc)
                    break
        except Exception as e:
            logger.debug("activate_app (NSRunningApplication) failed: %s", e)

    # Attempt 2: AppleScript fallback — more reliable from non-frontmost processes
    target = app_name_for_osascript or name_substring.strip()
    try:
        import subprocess
        subprocess.run(
            ["osascript", "-e", f'tell application "{target}" to activate'],
            capture_output=True, timeout=5,
        )
        logger.debug("activate_app: osascript activated %r", target)
        return True
    except Exception as e:
        logger.debug("activate_app (osascript) failed: %s", e)

    return app_name_for_osascript is not None


def get_focused_app() -> dict[str, str]:
    """Get info about the currently focused application.

    Returns dict with keys: name, bundle_id, pid.
    """
    result = {"name": "", "bundle_id": "", "pid": ""}
    if not HAS_AX:
        return result

    try:
        workspace = AppKit.NSWorkspace.sharedWorkspace()
        app = workspace.frontmostApplication()
        if app:
            result["name"] = app.localizedName() or ""
            result["bundle_id"] = app.bundleIdentifier() or ""
            result["pid"] = str(app.processIdentifier())
    except Exception as e:
        logger.debug(f"Failed to get focused app: {e}")

    return result


def get_window_title(pid: int) -> str:
    """Get the title of the frontmost window for a given PID."""
    if not HAS_AX:
        return ""

    try:
        app_element = AXUIElementCreateApplication(pid)
        windows = _ax_attr(app_element, "AXWindows")
        if windows and len(windows) > 0:
            title = _ax_attr(windows[0], "AXTitle")
            return str(title) if title else ""
    except Exception as e:
        logger.debug(f"Failed to get window title for PID {pid}: {e}")

    return ""


def _extract_point(ax_value) -> tuple[float, float] | None:
    """Extract (x, y) from an AXPosition AXValueRef, handling different pyobjc representations."""
    if ax_value is None:
        return None
    # 1. Direct attribute access (works in some pyobjc versions)
    try:
        return (float(ax_value.x), float(ax_value.y))
    except (AttributeError, TypeError):
        pass
    # 2. NSValue.pointValue()
    try:
        pt = ax_value.pointValue()
        return (float(pt.x), float(pt.y))
    except (AttributeError, TypeError):
        pass
    # 3. AXValueGetValue for raw AXValueRef → CGPoint
    try:
        import Quartz
        ok, point = Quartz.AXValueGetValue(ax_value, Quartz.kAXValueTypeCGPoint, None)
        if ok and point is not None:
            return (float(point.x), float(point.y))
    except Exception:
        pass
    # 4. Parse str repr: "<AXValue ...> {value = x:641.000000 y:231.000000 type = ...}"
    try:
        import re
        s = str(ax_value)
        m = re.search(r'x:([\d.]+)\s+y:([\d.]+)', s)
        if m:
            return (float(m.group(1)), float(m.group(2)))
    except Exception:
        pass
    return None


def _extract_size(ax_value) -> tuple[float, float] | None:
    """Extract (width, height) from an AXSize AXValueRef, handling different pyobjc representations."""
    if ax_value is None:
        return None
    try:
        return (float(ax_value.width), float(ax_value.height))
    except (AttributeError, TypeError):
        pass
    try:
        sz = ax_value.sizeValue()
        return (float(sz.width), float(sz.height))
    except (AttributeError, TypeError):
        pass
    try:
        import Quartz
        ok, size = Quartz.AXValueGetValue(ax_value, Quartz.kAXValueTypeCGSize, None)
        if ok and size is not None:
            return (float(size.width), float(size.height))
    except Exception:
        pass
    # Parse str repr: "<AXValue ...> {value = w:150.000000 h:34.000000 type = ...}"
    try:
        import re
        s = str(ax_value)
        m = re.search(r'w:([\d.]+)\s+h:([\d.]+)', s)
        if m:
            return (float(m.group(1)), float(m.group(2)))
    except Exception:
        pass
    return None


def find_element_by_attributes(
    pid: int,
    role: str = "",
    title: str = "",
    identifier: str = "",
    *,
    max_depth: int = 16,
) -> tuple[int, int] | None:
    """Find a UI element by AX attributes and return its center position.

    Searches the AX tree of the given application for matching elements.
    Returns (x, y) center coordinates or None if not found.
    """
    if not HAS_AX:
        logger.debug("AX search skipped: pyobjc not available")
        return None

    try:
        app_element = AXUIElementCreateApplication(pid)
        app_role = _ax_attr(app_element, "AXRole")
        app_title = _ax_attr(app_element, "AXTitle")
        logger.debug(
            "AX search: pid=%d app=%s query(role=%r, title=%r, id=%r) max_depth=%d",
            pid, app_title or app_role or "?", role, title, identifier, max_depth,
        )
        _ctx = _SearchContext(nodes_visited=0)
        match = _search_tree(app_element, role, title, identifier, depth=0, max_depth=max_depth, ctx=_ctx)
        if match is None:
            logger.debug("AX search: NO MATCH after visiting %d nodes", _ctx.nodes_visited)
            return None

        point = _extract_point(_ax_attr(match, "AXPosition"))
        size = _extract_size(_ax_attr(match, "AXSize"))
        if point is not None and size is not None:
            px, py = point
            sw, sh = size
            x = px + sw / 2
            y = py + sh / 2
            logger.debug(
                "AX search: FOUND at (%.0f, %.0f) size=(%.0f, %.0f) after %d nodes",
                x, y, sw, sh, _ctx.nodes_visited,
            )
            return (int(x), int(y))
        logger.debug("AX search: matched element has no AXPosition/AXSize (point=%s, size=%s)", point, size)
    except Exception as e:
        logger.debug(f"Element search failed: {e}")

    return None


def find_all_elements_by_attributes(
    pid: int,
    role: str = "",
    title: str = "",
    identifier: str = "",
    *,
    max_depth: int = 16,
) -> list[tuple[int, int]]:
    """Find ALL UI elements matching AX attributes and return their center positions.

    Unlike find_element_by_attributes which returns the first match,
    this returns all matches so the caller can pick the best one
    (e.g. closest to recorded position).
    """
    if not HAS_AX:
        return []

    results: list[tuple[int, int]] = []
    try:
        app_element = AXUIElementCreateApplication(pid)
        _ctx = _SearchContext(nodes_visited=0)
        matches = _search_tree_all(app_element, role, title, identifier, depth=0, max_depth=max_depth, ctx=_ctx)
        for match in matches:
            point = _extract_point(_ax_attr(match, "AXPosition"))
            size = _extract_size(_ax_attr(match, "AXSize"))
            if point is not None and size is not None:
                px, py = point
                sw, sh = size
                x = int(px + sw / 2)
                y = int(py + sh / 2)
                results.append((x, y))
        if results:
            logger.debug("AX search all: found %d matches for role=%r title=%r id=%r",
                         len(results), role, title, identifier)
    except Exception as e:
        logger.debug(f"Element search all failed: {e}")

    return results


class _SearchContext:
    """Mutable counter passed through recursion to track work done."""
    __slots__ = ("nodes_visited",)

    def __init__(self, nodes_visited: int = 0):
        self.nodes_visited = nodes_visited


def _search_tree(element, role: str, title: str, identifier: str, depth: int, max_depth: int, *, ctx: _SearchContext | None = None):
    """Recursively search the AX tree for a matching element."""
    if ctx is not None:
        ctx.nodes_visited += 1
    if depth > max_depth:
        return None

    # Check current element
    if _matches(element, role, title, identifier):
        return element

    # Recurse into children
    children = _ax_attr(element, "AXChildren")
    if children:
        for child in children:
            match = _search_tree(child, role, title, identifier, depth + 1, max_depth, ctx=ctx)
            if match is not None:
                return match

    return None


def _search_tree_all(element, role: str, title: str, identifier: str, depth: int, max_depth: int, *, ctx: _SearchContext | None = None) -> list:
    """Recursively search the AX tree and return ALL matching elements."""
    results = []
    if ctx is not None:
        ctx.nodes_visited += 1
    if depth > max_depth:
        return results

    if _matches(element, role, title, identifier):
        results.append(element)

    children = _ax_attr(element, "AXChildren")
    if children:
        for child in children:
            results.extend(_search_tree_all(child, role, title, identifier, depth + 1, max_depth, ctx=ctx))

    return results


def _title_core(text: str) -> str:
    """Extract the leading meaningful segment from a title for fuzzy matching.

    Recorded AX titles often include transient suffixes like "，按下" or
    ";按空格键执行其他操作" that differ from the runtime title.  Strip them
    so that "新邮件，按下" matches an element whose AXDescription is
    "新邮件;按空格键执行其他操作".
    """
    import re
    # Split on common CJK/ascii punctuation that typically separates the
    # core label from contextual hints (，；;、— , etc.)
    parts = re.split(r"[，；;、—,]", text, maxsplit=1)
    return parts[0].strip()


def _matches(element, role: str, title: str, identifier: str) -> bool:
    """Check if an element matches the given criteria."""
    if role:
        el_role = _ax_attr(element, "AXRole")
        if not el_role or str(el_role) != role:
            return False
    if title:
        el_title = _ax_attr(element, "AXTitle")
        el_desc = _ax_attr(element, "AXDescription")
        el_label = _ax_attr(element, "AXLabel")
        t = title.lower()
        t_core = _title_core(t)
        texts = [
            str(el_title).lower() if el_title else "",
            str(el_desc).lower() if el_desc else "",
            str(el_label).lower() if el_label else "",
        ]
        # First try exact substring match with full title, then fall back
        # to matching only the core (pre-punctuation) segment.
        if not any(t in s for s in texts) and not any(t_core in s for s in texts if t_core):
            return False
    if identifier:
        el_id = _ax_attr(element, "AXIdentifier")
        if not el_id or str(el_id) != identifier:
            return False
    return True


# ---------------------------------------------------------------------------
# Web element search + AXPress — find links/buttons in browser AX trees
# by URL pattern or visible text, then trigger them directly.
# ---------------------------------------------------------------------------

def _get_element_visible_text(element) -> str:
    """Extract visible text from an AX element and its children.

    For AXLink elements in Chrome, the link text is often in a child
    AXStaticText node rather than in AXTitle/AXDescription.
    """
    # Try direct text attributes first
    for attr in ("AXTitle", "AXDescription", "AXValue"):
        val = _ax_attr(element, attr)
        if val and str(val).strip():
            return str(val).strip()

    # Collect text from child AXStaticText elements
    children = _ax_attr(element, "AXChildren")
    if children:
        parts = []
        for child in children:
            role = _ax_attr(child, "AXRole")
            if role and str(role) == "AXStaticText":
                val = _ax_attr(child, "AXValue")
                if val and str(val).strip():
                    parts.append(str(val).strip())
        if parts:
            return " ".join(parts)

    return ""


def _web_element_matches(element, url_pattern: str, text_content: str, css_selector: str) -> bool:
    """Check if a web AX element matches by URL pattern and/or visible text."""
    if url_pattern:
        ax_url = _ax_attr(element, "AXURL")
        if not ax_url:
            return False
        url_str = str(ax_url).lower()
        if url_pattern.lower() not in url_str:
            return False

    if text_content:
        visible = _get_element_visible_text(element).lower()
        if text_content.lower() not in visible:
            return False

    # At least one criterion must have been checked
    if not url_pattern and not text_content:
        return False

    return True


def _search_web_elements(element, role: str, url_pattern: str, text_content: str, css_selector: str,
                         depth: int, max_depth: int) -> list:
    """Recursively find all AX elements matching web criteria."""
    results = []
    if depth > max_depth:
        return results

    el_role = _ax_attr(element, "AXRole")

    # Only match elements of the expected role
    if el_role and (not role or str(el_role) == role):
        if _web_element_matches(element, url_pattern, text_content, css_selector):
            results.append(element)

    children = _ax_attr(element, "AXChildren")
    if children:
        for child in children:
            results.extend(_search_web_elements(
                child, role, url_pattern, text_content, css_selector,
                depth + 1, max_depth,
            ))

    return results


def find_web_element_position(
    pid: int,
    url_pattern: str = "",
    text_content: str = "",
    css_selector: str = "",
    role: str = "AXLink",
    *,
    max_depth: int = 16,
) -> tuple[int, int] | None:
    """Find a web element in the AX tree and return its center position.

    Searches by AXURL pattern and/or visible text content.

    Args:
        pid: Process ID of the browser.
        url_pattern: Substring to match in the element's AXURL (e.g. "/pdf/").
        text_content: Substring to match in the element's visible text.
        css_selector: Currently unused, reserved for future AXDOMIdentifier matching.
        role: AX role to filter (default "AXLink"). Use "" to match any role.
        max_depth: Max AX tree depth to search.

    Returns:
        (x, y) center coordinates, or None if not found.
    """
    if not HAS_AX:
        return None

    try:
        app_element = AXUIElementCreateApplication(pid)
        matches = _search_web_elements(
            app_element, role, url_pattern, text_content, css_selector,
            depth=0, max_depth=max_depth,
        )
        if not matches:
            logger.debug(
                "find_web_element_position: no match for url=%r text=%r role=%r in pid=%d",
                url_pattern, text_content, role, pid,
            )
            return None

        # Use the first match
        target = matches[0]
        visible = _get_element_visible_text(target)
        ax_url = _ax_attr(target, "AXURL") or ""

        point = _extract_point(_ax_attr(target, "AXPosition"))
        size = _extract_size(_ax_attr(target, "AXSize"))
        if point is not None and size is not None:
            cx = int(point[0] + size[0] / 2)
            cy = int(point[1] + size[1] / 2)
            logger.info(
                "find_web_element_position: found %d match(es), first: text=%r url=%r → (%d, %d)",
                len(matches), visible[:60], str(ax_url)[:80], cx, cy,
            )
            return (cx, cy)

        logger.debug("find_web_element_position: matched element has no AXPosition/AXSize")

    except Exception as e:
        logger.debug("find_web_element_position failed: %s", e)
    return None
