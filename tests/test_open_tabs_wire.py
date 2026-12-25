"""Run a two-step instruction over an owned local socket, without real input or a model."""

import asyncio
import json
import time

import pytest
from brain_host import as_brain_host
from test_instant import NoNetwork, send, until
from test_protocol_spec import jpeg
from ws_test_server import APP_OWNER_TOKEN, owner_fields, socket_dir, ws_connection

from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server import Hub
from freefall.server.session import HEADER


@pytest.mark.parametrize("order", ["ack_first", "pixels_first", "selected", "starting", "cold", "transcript"])
def test_first_local_open_and_tab_over_wire(tmp_path, monkeypatch, order):
    """Deliver an old capture late, then real frame metadata before or after the open receipt."""
    as_brain_host(monkeypatch, "macos")
    monkeypatch.setattr("freefall.safety.acting.lock_path", lambda: tmp_path / "acting.lock")
    offline = NoNetwork(monkeypatch)
    pixels = jpeg(1280, 800)
    misses = {"starting": 1, "cold": 3}.get(order, 0)
    planner = FakeProvider()
    warmups = []

    def pending(prompt):
        # For a Mac with Codex configured, even a stalled prewarm must not
        # delay a local command. This future is deliberately never fulfilled.
        assert "字节圈" not in prompt
        warmups.append(asyncio.get_running_loop().create_future())
        return warmups[-1]

    monkeypatch.setattr(planner, "prepare_task", pending, raising=False)
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def exercise(ws):
        await send(
            ws,
            "session.create",
            mode="background",
            # As in SessionCreate on the Mac, infer the platform from the host.
            modes=["dry-run", "background"],
            capabilities=["ax.query", "ax.elements", "ax.tab", "ax.tab.open"],
            displays=[dict(id=7, width_pt=1600, height_pt=1000, scale=2, origin=[0, 0])],
            **owner_fields(),
        )
        await until(ws, "computer.label.updated", label="Listening")

        async def capture(seq, ts, captured):
            await ws.send(HEADER.pack(1, ts, seq) + pixels)
            # Binary image and frame metadata are separate WebSocket messages.
            await asyncio.sleep(0)
            await send(
                ws,
                "media.frame.meta",
                seq=seq,
                display=7,
                captured=captured,
                width=1280,
                height=800,
                scale=2,
                changed_rect=[],
            )

        await capture(1, 0.99, 0.98)
        begin = time.perf_counter()
        if order == "transcript":
            await send(ws, "input.text.append", text="打开飞书， 然后点一下字节圈。", spoken=True, expected_task_id="")
        else:
            await send(ws, "input.text.append", text="打开飞书，点击字节圈。", expected_task_id="")
        lines, checks, lookups = [], [], []
        opened_id = None
        while True:
            message = json.loads(await ws.recv())
            kind, data = message["type"], message["data"]
            assert kind not in ("error", "confirm.request"), message
            if kind == "computer.safety.finished":
                checks.append(data["outcome"])
            elif kind == "computer.commands":
                [command] = data["cmds"]
                assert command["mode"] == "background"
                lines.append(command["line"])
                if len(lines) == 1:
                    assert command["line"] == 'open "飞书"'
                    opened_id = command["cmd_id"]
                    if misses:
                        # The first 500 ms state tick can follow the first command.
                        await send(ws, "client.state", frontmost_app="Freefall", held=[], pointer={"x": 1, "y": 1})
                    # Sent after the open, but captured before it.
                    await capture(2, 1.01, 0.995)
                    if order == "pixels_first":
                        await capture(3, 1.03, 1.02)
                    await send(
                        ws,
                        "computer.command.results",
                        results=[dict(cmd_id=opened_id, at=1, ok=True, observed=dict(via="workspace", open="app"))],
                    )
                    if order != "pixels_first":
                        await capture(3, 1.03, 1.02)
                else:
                    assert len(lines) == 2 and order != "selected"
                    assert command["line"] == "click 76 367"
                    assert command["frame_seq"] == 3 + misses
                    assert command["tab_query_id"] == lookups[-1]
                    receipt = dict(via="ax-tab", tab_selected="1")
                    await send(
                        ws,
                        "computer.command.results",
                        results=[dict(cmd_id=command["cmd_id"], at=3.1, ok=True, observed=receipt)],
                    )
            elif kind == "ax.query":
                assert data["frame_seq"] == 3 + len(lookups) and data["open_cmd_id"] == opened_id
                assert data["app"] == "飞书" and data["tab_label"] == "字节圈"
                lookups.append(data["query_id"])
                if len(lookups) <= misses:
                    await send(ws, "ax.result", query_id=lookups[-1], tab_status="unavailable", elements=[])
                    ts = 1.03 + 0.02 * len(lookups)
                    await capture(3 + len(lookups), ts, ts - 0.01)
                    continue
                assert len(lookups) == 1 + misses
                selected = order == "selected"
                await send(
                    ws,
                    "ax.result",
                    query_id=lookups[-1],
                    tab_status="selected" if selected else "found",
                    frame=[1280, 800],
                    elements=[dict(role="AXTab", label="字节圈", value=str(int(selected)), x=46, y=347, w=60, h=40)],
                )
            elif kind == "task.updated" and data["state"] != "active":
                assert data["state"] == "done", data
                break
        assert len(set(lookups)) == 1 + misses
        assert len(lines) == (1 if order == "selected" else 2)
        assert checks == ["allow"] * len(lines)
        print(f"Local socket, synthetic captures ({order}): {(time.perf_counter() - begin) * 1000:.1f} ms")

    async def run():
        provider = "chatgpt:" if misses else "openai:unused"
        hub = Hub(Config(provider=provider, decider="local", data_dir=str(tmp_path)), owner_token=APP_OWNER_TOKEN)
        with socket_dir() as tmp:
            async with ws_connection(hub.websocket, tmp + "/ws") as ws:
                async with asyncio.timeout(6):
                    await exercise(ws)
                    if misses:
                        assert len(warmups) == 1 and not warmups[0].done()
                        warmups[0].cancel()

    asyncio.run(run())
    assert not offline.calls and not planner.calls
