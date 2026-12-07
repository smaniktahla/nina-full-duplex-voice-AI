"""Named camera popups use the same camera resolver as spoken vision answers."""
import asyncio
import os
import sys
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "live"))
import camera_screen as camera


def test_current_question_opens_resolved_camera():
    async def run():
        with patch.object(camera.frigate_vision, "cameras_in", return_value=["Driveway"]), \
             patch.object(camera.frigate_vision, "choose_tool", return_value={"tool": "analyze_camera_image"}), \
             patch.object(camera.frigate_vision, "answer", return_value="A car is parked."), \
             patch.object(camera, "show", new_callable=AsyncMock) as show:
            result = await camera.answer(None, "peer", "what's happening in the driveway?", "screen")
            assert result == "A car is parked."
            show.assert_awaited_once_with(None, "peer", "screen", camera="Driveway")
    asyncio.run(run())


def test_history_does_not_open_current_feed():
    async def run():
        with patch.object(camera.frigate_vision, "cameras_in", return_value=["Driveway"]), \
             patch.object(camera.frigate_vision, "choose_tool", return_value={"tool": "query_camera_history"}), \
             patch.object(camera.frigate_vision, "answer", return_value="A car arrived earlier."), \
             patch.object(camera, "show", new_callable=AsyncMock) as show:
            assert await camera.answer(None, "peer", "what happened earlier?") == "A car arrived earlier."
            show.assert_not_awaited()
    asyncio.run(run())


def test_show_request_opens_feed_without_model():
    async def run():
        with patch.object(camera.frigate_vision, "cameras_in", return_value=["Driveway"]), \
             patch.object(camera.frigate_vision, "choose_tool", return_value={"tool": "analyze_camera_image"}), \
             patch.object(camera.frigate_vision, "answer") as describe, \
             patch.object(camera, "show", new_callable=AsyncMock, return_value="Opened") as show:
            assert await camera.answer(None, "peer", "show me the driveway") == "Opened"
            describe.assert_not_called()
            show.assert_awaited_once()
    asyncio.run(run())
