"""Completing an inline edit must remain a decision of the acting planner."""

import pytest
from test_chatgpt_provider import requests
from test_codex_feedback import push, reply, screen
from test_visual_review import codex_task, desktop

from freefall.brain.work import Progress
from freefall.elements import ElementStore, parse_table


def test_edit_after_focus_is_a_one_turn_hint_only():
    progress = Progress()
    frame = screen()
    progress.record(frame, 1, "click", "ack")
    progress.record(frame, 1, "type", "ack")
    assert progress.typed_in_control(1)
    assert not progress.typed_in_control(2)
    progress.record(frame, 1, "press", "ack")
    assert not progress.typed_in_control(1)
    progress.record(frame, 2, "el_focus", "ack")
    progress.record(frame, 2, "el_type", "refused")
    assert not progress.typed_in_control(2)
    progress.record(frame, 2, "el_focus", "ack")
    progress.record(frame, 3, "el_type", "ack")
    assert not progress.typed_in_control(3)


def test_property_hint_does_not_commit_or_call_another_planner():
    brain, _, backend = desktop()
    execute = brain.executor.execute

    async def dispatch(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.verb == "type":
            push(brain, screen("blue"))
        return result

    brain.executor.execute = dispatch

    async def turn(t):
        if len(requests(t, "turn/start")) == 1:
            reply(t, 'click 20 30\ntype "East"')
        else:
            reply(t, 'done "updated"', "U2")

    result, t = codex_task(brain, "Change the region to East", turn)
    assert result.status == "done"
    prompts = [p["input"][-1]["text"] for p in requests(t, "turn/start")]
    assert ["inline property" in text for text in prompts] == [False, True]
    assert not any(e.kind == "key_down" and e.key == "return" for e in backend.posted)


def fields(seq, **attrs):
    field = dict(n=1, role="AXTextField", title="Location", x=30, y=55, w=110, h=24)
    return dict(table=f"tab{seq}", frame_seq=seq, frame=[320, 200], elements=[field | attrs])


@pytest.mark.parametrize("finish", [False, True])
def test_choice_prompts_on_same_thread_without_automatic_commit(finish):
    brain, _, backend = desktop(element_commands=True)
    brain.elements = ElementStore()
    brain.elements.receive(fields(brain.ring.seq))
    execute = brain.executor.execute

    async def dispatch(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.verb == "press":
            push(brain, screen("blue"))
        brain.elements.receive(fields(brain.ring.seq))
        return result

    brain.executor.execute = dispatch
    lines = ['type "North"\nclick 115 100']
    if finish:
        lines.append("press return")
    lines.append('done "saved"')

    async def turn(t):
        i = len(requests(t, "turn/start")) - 1
        reply(t, lines[i], f"U{i + 1}" if i else "U")

    result, t = codex_task(brain, "Change the location in this record", turn)
    assert result.status == "done"
    assert result.usage["by_stage"] == {"plan": len(lines)}
    assert len(requests(t, "thread/start")) == 1
    prompts = [p["input"][-1]["text"] for p in requests(t, "turn/start")]
    assert ["inline edit controls" in p for p in prompts] == [i == 1 for i in range(len(lines))]
    assert sum(e.kind == "key_down" and e.key == "return" for e in backend.posted) == int(finish)


@pytest.mark.parametrize(
    "attrs",
    [
        {"role": "AXSecureTextField"},
        {"role": "AXTextArea"},
        {"role": "AXSearchField"},
        {"title": "Search"},
        {"title": "Message"},
        {"enabled": False},
        {"role": "AXButton"},
    ],
)
def test_unrelated_fields_do_not_prompt(attrs):
    brain, _, _ = desktop()
    brain.task = "Change the location"
    frame = brain.ring.newest()
    brain.table = parse_table(fields(frame.seq, **attrs))
    for verb in ("el_type", "press", "el_press"):
        brain.progress.record(frame, 1, verb, "ack")
    assert not brain._check_inline_edit()


def test_choice_needs_fresh_acknowledged_evidence_and_excludes_sends():
    brain, _, _ = desktop()
    frame = brain.ring.newest()
    brain.task = "Create a record"
    for verb in ("el_type", "press", "el_press"):
        brain.progress.record(frame, 1, verb, "ack")
    assert not brain._check_inline_edit()
    brain.table = parse_table(fields(frame.seq))
    assert brain._check_inline_edit()
    brain.task = "Send a message"
    assert not brain._check_inline_edit()
    brain.task = "Create a record"
    brain._sent.append((1, ("", "", "")))
    assert not brain._check_inline_edit()
    brain._sent.clear()
    brain.progress.sync(screen(hold_generation=1))
    assert not brain._check_inline_edit()


@pytest.mark.parametrize("failed", [0, 1, 2])
def test_refusals_never_prompt_another_input(failed):
    progress = Progress()
    frame = screen()
    for i, verb in enumerate(("type", "press", "click")):
        progress.record(frame, i, verb, "refused" if i == failed else "ack")
    assert not progress.choice_after_typing()
