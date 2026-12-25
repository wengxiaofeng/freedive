import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

@Suite struct WorkspaceApplicationTests {
    let path = "/Applications/Lark.app"
    let identifier = "com.electron.lark"
    let process = ProcessIdentity(pid: 81, startSec: 600, startUsec: 24)

    private func snapshot(pid: Int32 = 81, usec: Int = 24, launched: Double = 601,
                          path: String? = nil, identifier: String? = nil) -> WorkspaceApplication {
        WorkspaceApplication(process: .init(pid: pid, startSec: 600, startUsec: usec),
                             launchDate: Date(timeIntervalSince1970: launched),
                             path: path ?? self.path, identifier: identifier ?? self.identifier)
    }

    @Test func launchRequiresTheSameProcessAndTheRequestedBundle() {
        let receipt = snapshot()
        #expect(receipt.verified(path: path, identifier: identifier, current: snapshot()) == process)
        #expect(receipt.verified(path: path, identifier: nil, current: receipt) == nil)
        #expect(receipt.verified(path: path, identifier: "other", current: receipt) == nil)
        #expect(receipt.verified(path: "/Other/Lark.app", identifier: identifier, current: receipt) == nil)
        #expect(receipt.verified(path: path, identifier: identifier, current: nil) == nil)
        for other in [snapshot(pid: 82), snapshot(usec: 25), snapshot(launched: 602),
                      snapshot(path: "/Other/Lark.app"), snapshot(identifier: "other")] {
            #expect(receipt.verified(path: path, identifier: identifier, current: other) == nil)
        }
    }

    @Test func aRunningPidAndAnInjectedOpenCannotAuthorizeAnApp() {
        let executor = Executor(mode: .background, poster: RecordingPoster())
        executor.resolveOpen = { [path] _ in .app(path: path) }
        executor.runningPID = { [process] _ in process.pid }
        var activated: Bool?
        executor.performOpen = { _, activate in activated = activate; return nil }
        let opened = executor.execute(.open(target: "飞书"), mapping: nil)
        #expect(opened.ok && activated == false)
        #expect(executor.lastPID == process.pid && opened.openedProcess == nil)
        executor.performOpen = { _, _ in "open_failed" }
        let failed = executor.execute(.open(target: "飞书"), mapping: nil)
        #expect(failed.error == "open_failed" && failed.openedProcess == nil)
    }

    @Test func launchIdentityNeverEntersTheCommandReceipt() {
        var opened = ExecOutcome(ok: true, via: "workspace", observed: ["open": "app"])
        opened.openedProcess = process
        #expect(opened.observedJSON == .object(["via": .string("workspace"), "open": .string("app")]))
    }
}
