"""No GUI, real application or event loop integration is needed for these checks."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

import headless


def test_exit_waits_for_the_original_instance(monkeypatch):
    app = Mock()
    app.isTerminated.return_value = False
    app.processIdentifier.return_value = 42
    app.terminate.return_value = True
    close = AsyncMock(return_value=True)

    def update():
        app.terminate.assert_called_once_with()
        app.isTerminated.return_value = True

    monkeypatch.setattr(headless, "_process_app_events", update)
    asyncio.run(headless.finish_test_instance(app, {1}, close))
    close.assert_awaited_once_with(42)
    assert app.isTerminated()


def test_leave_existing_apps_and_unverified_documents_alone():
    app = Mock()
    app.isTerminated.return_value = False
    app.processIdentifier.return_value = 42
    close = AsyncMock(return_value=False)
    with pytest.raises(RuntimeError, match="pre-existing"):
        asyncio.run(headless.finish_test_instance(app, {42}, close))
    close.assert_not_awaited()
    with pytest.raises(RuntimeError, match="documents"):
        asyncio.run(headless.finish_test_instance(app, set(), close))
    app.terminate.assert_not_called()


def test_quit_request_alone_is_not_a_success():
    app = Mock()
    app.isTerminated.return_value = False
    app.processIdentifier.return_value = 42
    app.terminate.return_value = True
    with pytest.raises(TimeoutError):
        asyncio.run(headless.finish_test_instance(app, set(), AsyncMock(return_value=True), timeout=0))
    app.terminate.assert_called_once_with()
