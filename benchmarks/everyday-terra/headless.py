"""Keep the macOS benchmark driver out of the Dock and the keyboard focus.

Call from the main thread at driver startup, before creating any fixtures.
Do not load this in the app or any program that needs its own windows.
"""


def prevent_driver_activation():
    import threading

    import AppKit

    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("Configure AppKit on the main thread")
    instance = AppKit.NSApplication.sharedApplication()
    policy = AppKit.NSApplicationActivationPolicyProhibited
    if instance.activationPolicy() != policy:
        instance.setActivationPolicy_(policy)
    if instance.activationPolicy() != policy:
        raise RuntimeError("The benchmark driver could still become the active app")


def _process_app_events():
    # NSRunningApplication caches termination state until the main run loop turns.
    from Foundation import NSDate, NSRunLoop

    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.01))


async def finish_test_instance(instance, previous_pids, close_and_check_empty, *, timeout=4.0):
    """Close a fixture and verify exit of the exact NSRunningApplication we launched.

    Pass the pre-launch PID set and a PID-scoped async callback. The callback
    must verify the fixture's identity, close it and confirm zero documents.
    Never quit by application name or force the process to exit.
    """
    import asyncio

    if instance.isTerminated():
        return
    pid = instance.processIdentifier()
    if pid <= 0 or pid in previous_pids:
        raise RuntimeError("Refusing to close a pre-existing application")
    if await close_and_check_empty(pid) is not True:
        raise RuntimeError("Could not confirm the test instance has no documents")
    if instance.isTerminated():
        return
    if instance.processIdentifier() != pid or not instance.terminate():
        if not instance.isTerminated():
            raise RuntimeError("The test instance did not accept Quit")
        return
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not instance.isTerminated():
        if loop.time() >= deadline:
            raise TimeoutError("The test instance is still running after Quit")
        _process_app_events()
        await asyncio.sleep(0.05)
