"""Screenshot capture for macOS using Quartz and screencapture CLI."""

from __future__ import annotations

import base64
import io
import logging
import subprocess
import tempfile

from PIL import Image

logger = logging.getLogger(__name__)

try:
    import Quartz

    HAS_QUARTZ = True
except ImportError:
    HAS_QUARTZ = False
    logger.warning("Quartz not available — using screencapture CLI fallback")

MAX_WIDTH = 1280


def capture_screen(max_width: int = MAX_WIDTH) -> str:
    """Capture the full screen and return base64-encoded PNG.

    Tries Quartz first, falls back to screencapture CLI.
    """
    if HAS_QUARTZ:
        try:
            return _capture_quartz(max_width)
        except Exception as e:
            logger.debug(f"Quartz capture failed, falling back to CLI: {e}")

    return _capture_cli(max_width)


def capture_region(x: int, y: int, w: int, h: int, max_width: int = MAX_WIDTH) -> str:
    """Capture a screen region and return base64-encoded PNG."""
    if HAS_QUARTZ:
        try:
            return _capture_quartz_region(x, y, w, h, max_width)
        except Exception as e:
            logger.debug(f"Quartz region capture failed: {e}")

    return _capture_cli(max_width, region=(x, y, w, h))


def _capture_quartz(max_width: int) -> str:
    """Capture full screen using Quartz CGWindowListCreateImage."""
    rect = Quartz.CGRectInfinite
    image = Quartz.CGWindowListCreateImage(
        rect,
        Quartz.kCGWindowListOptionOnScreenOnly,
        Quartz.kCGNullWindowID,
        Quartz.kCGWindowImageDefault,
    )
    return _cg_image_to_b64(image, max_width)


def _capture_quartz_region(x: int, y: int, w: int, h: int, max_width: int) -> str:
    """Capture a region using Quartz."""
    rect = Quartz.CGRectMake(x, y, w, h)
    image = Quartz.CGWindowListCreateImage(
        rect,
        Quartz.kCGWindowListOptionOnScreenOnly,
        Quartz.kCGNullWindowID,
        Quartz.kCGWindowImageDefault,
    )
    return _cg_image_to_b64(image, max_width)


def _cg_image_to_b64(cg_image, max_width: int) -> str:
    """Convert a CGImage to base64 PNG string."""
    if cg_image is None:
        raise RuntimeError("CGWindowListCreateImage returned None")

    width = Quartz.CGImageGetWidth(cg_image)
    height = Quartz.CGImageGetHeight(cg_image)

    # Create bitmap rep
    bitmap = AppKit_NSBitmapImageRep(cg_image, width, height)
    png_data = bitmap.representationUsingType_properties_(
        4,  # NSBitmapImageFileTypePNG
        None,
    )
    img = Image.open(io.BytesIO(png_data.bytes().tobytes()))

    # Resize if needed
    if img.width > max_width:
        ratio = max_width / img.width
        new_h = int(img.height * ratio)
        img = img.resize((max_width, new_h), Image.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def AppKit_NSBitmapImageRep(cg_image, width: int, height: int):
    """Create NSBitmapImageRep from CGImage."""
    import AppKit

    return AppKit.NSBitmapImageRep.alloc().initWithCGImage_(cg_image)


def _capture_cli(max_width: int, region: tuple[int, int, int, int] | None = None) -> str:
    """Capture screen using macOS screencapture CLI."""
    with tempfile.NamedTemporaryFile(suffix=".png", delete=True) as f:
        cmd = ["screencapture", "-x"]  # -x = no sound
        if region:
            x, y, w, h = region
            cmd.extend(["-R", f"{x},{y},{w},{h}"])
        cmd.append(f.name)

        subprocess.run(cmd, check=True, capture_output=True, timeout=5)

        img = Image.open(f.name)
        if img.width > max_width:
            ratio = max_width / img.width
            new_h = int(img.height * ratio)
            img = img.resize((max_width, new_h), Image.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("utf-8")
