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
