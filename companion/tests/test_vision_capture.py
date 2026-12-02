"""Grabbing a frame of the game: what happens when the capture gets none (exclusive fullscreen)."""

import logging

import numpy as np

from fnvai import vision
from fnvai.vision import FrameGrabber


class Camera:
    """Desktop Duplication as dxcam gives it: None while no new frame reached the desktop."""

    def __init__(self, frames: bool):
        self.frames, self.grabs = frames, 0

    def grab(self, region):
        self.grabs += 1
        return np.full((4, 4, 4), 128, dtype=np.uint8) if self.frames else None


def _grabber(monkeypatch, camera: Camera) -> FrameGrabber:
    monkeypatch.setattr(vision.time, "sleep", lambda seconds: None)
    grabber = FrameGrabber.__new__(FrameGrabber)  # no capture thread nor dxcam: the camera is ours
    grabber._cameras, grabber._misses, grabber._paused_until = {0: camera}, 0, 0.0
    return grabber


def test_exclusive_fullscreen_is_named_with_the_fix_and_capture_pauses(monkeypatch, caplog):
    camera = Camera(frames=False)
    grabber = _grabber(monkeypatch, camera)
    with caplog.at_level(logging.WARNING, logger="fnvai.vision"):
        for _ in range(3):
            assert grabber._grab_frame(0, (0, 0, 1920, 1080), whole_screen=True) is None
    warnings = [r.getMessage() for r in caplog.records]
    assert len(warnings) == 2  # the cause once, then that it pauses: not a line per reply
    assert "exclusive fullscreen" in warnings[0] and "dxvk.allowFse = False" in warnings[0]
    assert vision.time.monotonic() < grabber._paused_until

    grabs = camera.grabs
    assert grabber._grab(hwnd=1) is None and camera.grabs == grabs  # paused: no second spent on this reply


def test_a_window_that_gives_no_frame_isnt_blamed_on_fullscreen(monkeypatch, caplog):
    grabber = _grabber(monkeypatch, Camera(frames=False))
    with caplog.at_level(logging.WARNING, logger="fnvai.vision"):
        grabber._grab_frame(0, (100, 100, 900, 700), whole_screen=False)
    assert "paused, minimized or covered" in caplog.records[0].getMessage()


def test_frames_coming_again_end_the_streak(monkeypatch):
    camera = Camera(frames=False)
    grabber = _grabber(monkeypatch, camera)
    grabber._grab_frame(0, (0, 0, 1920, 1080), whole_screen=True)
    camera.frames = True  # dxvk.allowFse = False, game restarted
    assert grabber._grab_frame(0, (0, 0, 1920, 1080), whole_screen=True) is not None
    assert grabber._misses == 0
