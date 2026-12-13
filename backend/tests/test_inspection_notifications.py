"""Completion events refresh dashboards without changing inspection results."""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend import main
from backend.services.inspection_notifications import InspectionNotifications


def test_notifications_reach_all_subscribers_and_coalesce():
    async def exercise():
        bus = InspectionNotifications()
        first = bus.subscribe()
        second = bus.subscribe()
        await asyncio.to_thread(bus.publish)
        await asyncio.to_thread(bus.publish)
        await asyncio.sleep(0)
        assert first[1].qsize() == 1
        assert second[1].qsize() == 1
        first[1].get_nowait()
        second[1].get_nowait()
        bus.unsubscribe(first)
        await asyncio.to_thread(bus.publish)
        await asyncio.sleep(0)
        assert first[1].empty()
        assert second[1].qsize() == 1
        bus.unsubscribe(second)

    asyncio.run(exercise())


def test_event_stream_sends_completion_and_unsubscribes():
    async def exercise():
        bus = InspectionNotifications()

        async def connected():
            return False

        with patch.object(main, "notifications", bus):
            response = await main.inspection_events(SimpleNamespace(is_disconnected=connected))
            stream = response.body_iterator
            assert await anext(stream) == ": connected\n\n"
            bus.publish()
            assert await asyncio.wait_for(anext(stream), 1) == "event: inspection-completed\ndata: changed\n\n"
            await stream.aclose()
            assert not bus._subscribers

    asyncio.run(exercise())


@pytest.mark.parametrize("saved", [True, False])
def test_completion_event_only_after_successful_cloud_save(saved):
    record = {
        "inspection_id": "INS-test", "board_id": "PCB-test", "comparison_mode": "whole_board",
        "status": "inspecting", "plan": main.whole_board_plan(10, 5),
        "regions": {1: {"region_no": 1, "upload_ms": 0}},
    }
    with patch.dict(main.inspections, {"INS-test": record}, clear=True), \
         patch.dict(main.boards, {"PCB-test": {}}, clear=True), \
         patch.object(main, "cv_inspect", return_value={"defects": [], "regions": [], "alignment_failures": []}), \
         patch.object(main, "ai_inspect", return_value={"defects": [], "model_version": "test"}), \
         patch.object(main, "save_annotated_images", return_value=["annotated.png"]), \
         patch.object(main, "save_record", return_value=saved), \
         patch.object(main, "upload_stitched_image"), \
         patch.object(main.iot_mqtt.link, "publish_result"), \
         patch.object(main.notifications, "publish") as publish:
        main.process_inspection("INS-test")
    assert record["status"] == "done"
    assert publish.call_count == int(saved)
