import ApplicationServices
import Foundation
import Testing
@testable import FreefallClient
@testable import FreefallCore

struct BrowserNavigationTests {
    private let target = "https://www.google.com/search?q=red+tea"

    // No application, document, tab or keyboard touches a real user process.
    private final class Fixture {
        let process = ProcessIdentity(pid: 1_000_001, startSec: 42, startUsec: 7)
        let bundle = URL(fileURLWithPath: "/Mock/Browser.app")
        let poster = RecordingPoster()
        let executor: Executor
        var browser = BrowserNavigation()
        var launches: [OpenTarget] = []
        var allowed = true

        init() {
            executor = Executor(mode: .background, targetApp: "Mock Browser", poster: poster)
            executor.preferAX = false
            executor.typesIntoSecureField = { false }
            executor.runningPID = { _ in nil }
            executor.boundTarget = { [process] in process }
            executor.targetAlive = { [process] in $0 == process }
            executor.targetBrowser = { [bundle] in bundle }
            executor.frontmostPID = { [process] in process.pid }
            executor.launch = { [weak self] target, activate in
                #expect(!activate)
                self?.launches.append(target)
                return (nil, self?.process)
            }
            browser.resolveBrowser = { [bundle] name, shared in
                (name == .chrome || name == .default) && (shared == nil || shared == bundle) ? bundle : nil
            }
            browser.browserProcess = { [process] pid, name in
                pid == process.pid && name == .chrome ? process : nil
            }
            browser.tabStrip = { _ in nil }
            browser.document = { _ in nil }
        }

        func run(_ line: String, name: WireCommand.Browser.Name = .chrome, after: String? = nil,
                 previous: BrowserNavigation.Switched? = nil) throws -> (ExecOutcome, BrowserNavigation.Switched?) {
            var wire = WireCommand(cmdID: after == nil ? "first" : "second", line: line, frameSeq: 1, mode: "background")
            wire.browser = .init(name: name, after: after)
            let command = try #require(CommandParser.parse(line)?.command)
            return browser.run(wire, command, backend: executor, previous: previous, allowed: { self.allowed })
        }

        var downs: [String] {
            poster.log.compactMap { event, dest in
                #expect(dest == .process(process.pid))
                return event.kind == .keyDown ? event.key : nil
            }
        }
    }

    @Test func onlySearchTrackingAndEquivalentEncodingMayVary() throws {
        func matches(_ actual: String, expected: String) throws -> Bool {
            BrowserNavigation.matches(try #require(URL(string: expected)), try #require(URL(string: actual)))
        }
        #expect(try matches("https://WWW.GOOGLE.COM/search?source=x&q=red%20tea", expected: target))
        #expect(try matches("https://www.baidu.com/s?wd=%E8%8C%B6&src=a", expected: "https://www.baidu.com/s?wd=%E8%8C%B6"))
        #expect(try matches("https://example.org/", expected: "https://example.org"))
        for wrong in ["http://www.google.com/search?q=red+tea", "https://www.google.com.evil.test/search?q=red+tea",
                      "https://user@www.google.com/search?q=red+tea", "https://www.google.com:8080/search?q=red+tea",
                      "https://www.google.com/login?q=red+tea", "https://www.google.com/search?q=red%2Btea",
                      target + "#elsewhere", target + "&q=red+tea", target + "&%71=other", target + "s"] {
            #expect(try !matches(wrong, expected: target), "\(wrong)")
        }
        #expect(try !matches("https://example.org/?q=x&src=a", expected: "https://example.org/?q=x"))
    }

    @Test func defaultBrowserRequiresALiveWorkspaceReceipt() throws {
        let f = Fixture()
        f.executor.targetApp = nil
        let line = #"open "浏览器""#
        let (out, _) = try f.run(line, name: .default)
        #expect(out.ok && f.launches == [.app(path: f.bundle.path)])
        #expect(out.observedJSON == .object(["via": "workspace", "open": "app", "browser": "app"]))
        f.executor.targetAlive = { _ in false }
        let (stale, _) = try f.run(line, name: .default)
        #expect(!stale.ok && stale.error == "browser_unverified" && stale.observed.isEmpty)
        #expect(f.launches.count == 2 && f.poster.log.isEmpty)
    }

    @Test func onlyThePinnedProcessAndVerifiedAddressProduceAReceipt() throws {
        let f = Fixture()
        var reads = 0
        f.browser.document = { [process = f.process] pid in
            #expect(pid == process.pid)
            reads += 1
            return URL(string: reads == 1 ? "https://wrong.test/" : self.target + "&src=x")
        }
        let (out, _) = try f.run("open \"\(target)\"")
        #expect(out.ok && reads == 2)
        #expect(f.launches == [.link(url: URL(string: target)!, browser: f.bundle)])
        #expect(out.observedJSON == .object(["via": "workspace", "open": "url", "browser": "url"]))
        #expect(f.poster.log.isEmpty)
    }

    @Test func aMissingBindingWrongBrowserOrCancellationCannotOpenAnything() throws {
        let f = Fixture()
        let line = "open \"\(target)\""
        #expect(try !f.run(#"open "mailto:hello@example.org""#).0.ok)
        #expect(try !f.run(line, after: "old").0.ok)
        #expect(try !f.run("press cmd+r").0.ok)
        #expect(try !f.run("press cmd+w").0.ok)
        #expect(try f.run(line, name: .safari).0.error == "browser_unavailable")
        f.allowed = false
        #expect(try !f.run(line).0.ok)
        f.allowed = true
        f.executor.targetBrowser = { nil }
        #expect(try !f.run(line).0.ok)
        #expect(f.launches.isEmpty && f.poster.log.isEmpty)
    }

    @Test func unverifiedOpenDoesNotReplayOrReportTheURL() throws {
        let f = Fixture()
        f.browser.document = { [weak f] _ in
            f?.allowed = false
            return URL(string: "https://wrong.test/")
        }
        let (out, _) = try f.run("open \"\(target)\"")
        #expect(!out.ok && out.error == "browser_unverified" && out.postedAt != nil)
        #expect(out.observed.isEmpty && f.launches.count == 1 && f.poster.log.isEmpty)
    }

    @Test func missingAXOrACancelledSwitchNeverAuthorizesRefresh() throws {
        let f = Fixture()
        let line = "press control+tab"
        #expect(try !f.run(line).0.ok)
        #expect(f.poster.log.isEmpty)
        let window = AXUIElementCreateApplication(1_000_002)
        let tabs = [AXUIElementCreateApplication(1_000_003), AXUIElementCreateApplication(1_000_004)]
        f.browser.tabStrip = { [weak f] _ in
            guard let f else { return nil }
            if !f.poster.log.isEmpty { f.allowed = false }
            return .init(window: window, tabs: tabs, index: f.allowed ? 0 : 1)
        }
        f.executor.mode = .drive
        #expect(try !f.run(line).0.ok)
        #expect(f.poster.log.isEmpty)
        f.executor.mode = .background
        let (out, ticket) = try f.run(line)
        #expect(out.error == "browser_unverified" && ticket == nil)
        #expect(f.downs == ["control", "tab"])
    }

    @Test(arguments: [false, true]) func refreshNeedsTheVerifiedAdjacentTabAndTheSameStrip(back: Bool) throws {
        let f = Fixture()
        let window = AXUIElementCreateApplication(1_000_002)
        let tabs = (3...5).map { AXUIElementCreateApplication(pid_t(1_000_000 + $0)) }
        var index = 0
        var order = tabs
        f.browser.tabStrip = { _ in
            defer { index = back ? 2 : 1 }
            return .init(window: window, tabs: order, index: index)
        }
        let (first, selection) = try f.run(back ? "press control+shift+tab" : "press control+tab")
        let ticket = try #require(selection)
        #expect(first.ok && first.observed == ["browser": "switched"])
        let keys = back ? ["control", "shift", "tab"] : ["control", "tab"]
        #expect(f.downs == keys)
        let refresh = "press cmd+r"
        #expect(try !f.run(refresh, after: "first").0.ok)
        #expect(try !f.run(refresh, after: "other", previous: ticket).0.ok)
        let expired = BrowserNavigation.Switched(id: ticket.id, process: ticket.process, tabs: ticket.tabs, expires: 0)
        #expect(try !f.run(refresh, after: "first", previous: expired).0.ok)
        index = 0
        #expect(try !f.run(refresh, after: "first", previous: ticket).0.ok)
        order.swapAt(0, 1)
        #expect(try !f.run(refresh, after: "first", previous: ticket).0.ok)
        #expect(f.downs == keys)
        order = tabs
        let (second, grant) = try f.run(refresh, after: "first", previous: ticket)
        #expect(second.ok && second.observed == ["browser": "refresh_sent"] && grant == nil)
        #expect(f.downs == keys + ["cmd", "r"])
    }

    @Test func malformedBrowserBindingsCannotBecomeOrdinaryKeypresses() {
        for binding in ["null", "{}", #"{"name":"other"}"#, #"{"name":"chrome","after":null}"#,
                        #"{"name":"chrome","after":1}"#, #"{"name":"chrome","after":" "}"#,
                        #"{"name":"chrome","other":"yes"}"#] {
            let raw = #"{"cmd_id":"c","line":"press cmd+r","mode":"background","frame_seq":1,"browser":\#(binding)}"#
            #expect(throws: DecodingError.self) { try JSONDecoder().decode(WireCommand.self, from: Data(raw.utf8)) }
        }
    }
}
