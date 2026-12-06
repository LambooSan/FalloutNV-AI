"""What NPCs can see: a frame of the game, described by a vision model.

The frame is grabbed the moment the player presses push-to-talk and described
while they are still speaking, so it adds no delay to the reply. Only the game
window's area is captured, only on demand, and frames never touch the disk.

Capture uses Desktop Duplication (dxcam), which also sees DXVK/Direct3D
fullscreen output that a plain window screenshot would get as black.
"""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import ctypes
import io
import logging
import time
from ctypes import wintypes

import numpy as np
from .config import LLMConfig, VisionConfig
from .llm import Endpoint, Rotation, log_failure, log_timing, reply_text

log = logging.getLogger(__name__)

_DESCRIBE = (
    "This is a frame from the game Fallout: New Vegas, seen through the eyes of the player character. "
    "{who} Describe what can be seen, for a character standing in this scene: the place, the light and time "
    "of day, the people and creatures (clothing, gear, what they hold, what they are doing) and anything "
    "striking. Ignore the game's interface (compass, health and action point bars, crosshair, subtitles). "
    "Answer in 2-4 short factual sentences in English. Do not guess anyone's name."
)


def _client_rect_on_screen(hwnd: int) -> tuple[int, int, int, int] | None:
    user32 = ctypes.windll.user32
    rect = wintypes.RECT()
    if not hwnd or not user32.GetClientRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return None
    origin = wintypes.POINT(0, 0)
    user32.ClientToScreen(wintypes.HWND(hwnd), ctypes.byref(origin))
    if rect.right <= 0 or rect.bottom <= 0:
        return None  # minimized
    return origin.x, origin.y, origin.x + rect.right, origin.y + rect.bottom


class FrameGrabber:
    """Grabs the game window's area from whichever monitor shows it."""

    MISSES_BEFORE_PAUSE = 3  # grabs in a row without a frame before capture is paused
    PAUSE_SECONDS = 60.0     # ...for this long: each try costs a second, and nothing has changed meanwhile

    def __init__(self):
        # dxcam objects are COM-bound: keep every call on one thread.
        self._thread = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="frame-grabber")
        self._cameras: dict[int, object] = {}
        self._misses = 0              # grabs in a row that got no frame
        self._paused_until = 0.0      # time.monotonic() before which no grab is tried
        try:  # window coordinates in real pixels, not DPI-scaled ones
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            pass

    def _camera(self, index: int):
        if index not in self._cameras:
            import dxcam

            try:
                self._cameras[index] = dxcam.create(output_idx=index, output_color="BGRA")
            except Exception:
                self._cameras[index] = None
        return self._cameras[index]

    def _no_frame(self, whole_screen: bool) -> None:
        """No frame came. A game filling its screen in exclusive fullscreen sends frames straight to the
        monitor, past the desktop: Desktop Duplication (or any other capture) never sees one."""
        self._misses += 1
        if self._misses == 1:
            if whole_screen:
                log.warning("no frames from the game: it seems to run in exclusive fullscreen, which screen capture "
                            "can't see, so NPCs see nothing. With DXVK (d3d9.dll and dxvk.conf next to the game's "
                            "exe) set dxvk.allowFse = False in dxvk.conf; otherwise play in a borderless window")
            else:
                log.warning("no new frame from the game window in 1s (paused, minimized or covered?)")
        if self._misses >= self.MISSES_BEFORE_PAUSE:
            self._paused_until = time.monotonic() + self.PAUSE_SECONDS
            if self._misses == self.MISSES_BEFORE_PAUSE:
                log.warning("vision: no frame %d times in a row; trying again every %d s", self._misses,
                            int(self.PAUSE_SECONDS))

    def _grab_frame(self, index: int, region: tuple[int, int, int, int], whole_screen: bool = False):
        """A BGRA frame, or None. Fullscreen switches can leave Desktop Duplication in a broken state
        (DXGI_ERROR_ACCESS_LOST, then DXGI_ERROR_INVALID_CALL): the camera is then rebuilt once."""
        for attempt in range(2):
            camera = self._camera(index)
            if camera is None:
                return None
            try:
                for _ in range(50):  # None means "no new frame since last grab": a running game draws constantly
                    frame = camera.grab(region=region)
                    if frame is not None:
                        if self._misses:
                            log.info("vision: frames from the game again")
                        self._misses = 0
                        return frame
                    time.sleep(0.02)
                self._no_frame(whole_screen)
                return None
            except Exception as error:
                log.warning("screen capture failed (%s), %s", error.__class__.__name__,
                            "rebuilding the capture" if attempt == 0 else "giving up on this frame")
                try:
                    camera.release()
                except Exception:
                    pass
                self._cameras.pop(index, None)
        return None

    def _grab(self, hwnd: int):
        from PIL import Image

        if time.monotonic() < self._paused_until:
            return None  # no frame lately (see _no_frame): not another second spent on this reply
        window = _client_rect_on_screen(hwnd)
        if window is None:
            log.warning("game window not found or minimized; no frame for vision")
            return None
        center_x, center_y = (window[0] + window[2]) // 2, (window[1] + window[3]) // 2
        for index in range(8):
            camera = self._camera(index)
            if camera is None:
                break
            desk = camera._output.desc.DesktopCoordinates
            if not (desk.left <= center_x < desk.right and desk.top <= center_y < desk.bottom):
                continue
            region = (max(window[0] - desk.left, 0), max(window[1] - desk.top, 0),
                      min(window[2] - desk.left, desk.right - desk.left), min(window[3] - desk.top, desk.bottom - desk.top))
            whole_screen = region == (0, 0, desk.right - desk.left, desk.bottom - desk.top)
            frame = self._grab_frame(index, region, whole_screen)
            if frame is None:
                return None
            rgb = np.ascontiguousarray(frame[..., 2::-1])  # BGRA -> RGB
            if rgb.mean() < 3:
                log.warning("captured frame is black: exclusive fullscreen may hide it; try borderless window mode")
                return None
            return Image.fromarray(rgb)
        log.warning("game window is not on any captured monitor")
        return None

    async def grab(self, hwnd: int):
        """The game window as a PIL image, or None."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._thread, self._grab, hwnd)


class VisionModel:
    """The `models.vision` role: a chat model that accepts images."""

    def __init__(self, model: LLMConfig, vision: VisionConfig):
        self._max_width = vision.max_width
        self._rotation = Rotation(model, vision.timeout_seconds)

    def _encode(self, image) -> str:
        if image.width > self._max_width:
            image = image.resize((self._max_width, round(image.height * self._max_width / image.width)))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=85)
        return base64.b64encode(buffer.getvalue()).decode()

    async def describe(self, image, facing: str | None = None) -> str:
        who = f"The person in the middle of the frame is probably {facing}." if facing else ""
        messages = [{"role": "user", "content": [
            {"type": "text", "text": _DESCRIBE.format(who=who)},
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + self._encode(image)}},
        ]}]

        async def ask(endpoint: Endpoint) -> str:
            started = time.perf_counter()
            response = await endpoint.create(messages, 0.2, 200)
            log_timing("vision" + endpoint.tag, started, response)
            return reply_text(response, "models.vision.reasoning_effort")

        return await self._rotation.run("vision", ask)


class Sight:
    """Grab + describe, as one background step per player line."""

    def __init__(self, grabber: FrameGrabber, model: VisionModel, wait_seconds: float):
        self._grabber = grabber
        self._model = model
        self.wait_seconds = wait_seconds

    async def look(self, message: dict, image=None) -> str | None:
        """`image`: the frame a friend's relay captured; else this computer's game window is."""
        started = time.perf_counter()
        try:
            if image is None:
                image = await self._grabber.grab(int(message.get("window") or 0))
            if image is None:
                return None
            facing = (message.get("npc") or {}).get("name")
            text = await self._model.describe(image, facing)
        except Exception as error:
            log_failure(log, "vision failed", error)
            return None
        log.info("sees (%.1fs): %s", time.perf_counter() - started, text)
        return text or None
