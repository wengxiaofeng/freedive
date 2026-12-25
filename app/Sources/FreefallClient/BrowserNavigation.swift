import AppKit
import FreefallCore

/// Only for explicit browser requests. Keep the inspected address, tab handles
/// and process identity on this Mac; a receipt exposes only the check performed.
struct BrowserNavigation {
    typealias Name = WireCommand.Browser.Name

    static let bundles: [Name: String] = [
        .chrome: "com.google.Chrome", .safari: "com.apple.Safari", .edge: "com.microsoft.edgemac",
        .firefox: "org.mozilla.firefox", .brave: "com.brave.Browser",
    ]

    static func resolve(_ name: Name, shared: URL?) -> URL? {
        let ws = NSWorkspace.shared
        let bundle: URL?
        if let shared {
            bundle = shared
        } else if name == .default {
            bundle = ws.urlForApplication(toOpen: URL(string: "https://example.com")!)
        } else {
            bundle = bundles[name].flatMap { ws.urlForApplication(withBundleIdentifier: $0) }
        }
        guard let bundle = bundle?.standardizedFileURL, let id = Bundle(url: bundle)?.bundleIdentifier,
              name == .default || bundles[name] == id else { return nil }
        for scheme in ["http", "https"] {
            guard let sample = URL(string: "\(scheme)://example.com"),
                  ws.urlsForApplications(toOpen: sample).contains(where: { $0.standardizedFileURL == bundle })
            else { return nil }
        }
        return bundle
    }

    /// Search redirects can add tracking fields. Never accept a different host,
    /// query, duplicate search parameter, login redirect, or a merely similar URL.
    static func matches(_ expected: URL, _ actual: URL) -> Bool {
        guard let a = URLComponents(url: expected, resolvingAgainstBaseURL: false),
              let b = URLComponents(url: actual, resolvingAgainstBaseURL: false),
              b.user == nil, b.password == nil, a.scheme?.lowercased() == b.scheme?.lowercased(),
              let host = a.host?.lowercased(), host == b.host?.lowercased(), a.port == b.port,
              (a.path.isEmpty ? "/" : a.percentEncodedPath) == (b.path.isEmpty ? "/" : b.percentEncodedPath),
              a.percentEncodedFragment == b.percentEncodedFragment else { return false }
        if a.percentEncodedQuery == b.percentEncodedQuery { return true }
        let searches = ["www.baidu.com/s": "wd", "www.google.com/search": "q", "www.bing.com/search": "q"]
        guard let key = searches[host + a.path] else { return false }
        func fields(_ parts: URLComponents) -> [URLQueryItem] {
            var p = parts
            p.percentEncodedQuery = parts.percentEncodedQuery?.replacingOccurrences(of: "+", with: "%20")
            return p.queryItems ?? []
        }
        let terms = fields(a)
        return terms.count == 1 && terms[0].name == key && terms[0].value?.isEmpty == false &&
            fields(b).filter { $0.name == key } == terms
    }

    struct Tabs {
        let window: AXUIElement
        let tabs: [AXUIElement]
        let index: Int

        func sameStrip(as other: Tabs) -> Bool {
            CFEqual(window, other.window) && tabs.count == other.tabs.count &&
                zip(tabs, other.tabs).allSatisfy { CFEqual($0, $1) }
        }
    }

    struct Switched {
        let id: String
        let process: ProcessIdentity
        let tabs: Tabs
        let expires: Double
    }

    static func window(_ pid: pid_t) -> AXNode? {
        let root = AXNode.application(pid: pid)
        AXUIElementSetMessagingTimeout(root.element, 0.1)
        guard let w = root.node(kAXFocusedWindowAttribute) ?? root.node(kAXMainWindowAttribute),
              w.pid == pid, w.role == "AXWindow", w.subrole != "AXDialog",
              w.attr(kAXModalAttribute) as? Bool != true,
              !PasswordManagers.matches(bundleID: NSRunningApplication(processIdentifier: pid)?.bundleIdentifier,
                                         appName: nil, title: w.title) else { return nil }
        return w
    }

    /// Inspect only the browser chrome. Never descend into page content, and
    /// never take the address from arbitrary web links, titles or text fields.
    static func inspect(_ pid: pid_t, tabs: Bool) -> (URL?, Tabs?) {
        guard let window = window(pid) else { return (nil, nil) }
        if !tabs, let value = window.attr(kAXDocumentAttribute) {
            let url = value as? URL ?? (value as? String).flatMap(URL.init(string:))
            if let url, url.host != nil { return (url, nil) }
        }
        let end = ProcessInfo.processInfo.systemUptime + 0.18
        var nodes = [(window, "")], index = 0, selected: Int?
        var strip: [AXUIElement] = []
        while index < nodes.count {
            guard ProcessInfo.processInfo.systemUptime < end else { return (nil, nil) }
            let (node, parentRole) = nodes[index]
            index += 1
            let role = node.role
            if role == "AXWebArea" {
                if tabs { continue }
                let address = node.attr(kAXURLAttribute) as? URL ?? node.string(kAXURLAttribute).flatMap(URL.init(string:))
                return (address, nil)
            }
            if ["AXSheet", "AXDialog"].contains(role) { return (nil, nil) }
            if ["AXMenu", "AXMenuBar", "AXList", "AXTable", "AXOutline", "AXStaticText",
                "AXImage", "AXTextField", "AXSecureTextField", "AXTextArea"].contains(role) { continue }
            if tabs && NativeTabs.isTab(role: role, subrole: node.subrole, parentRole: parentRole) {
                guard node.pid == pid, node.enabled,
                      let current = NativeTabs.selection(value: node.value, selected: node.attr(kAXSelectedAttribute) as? Bool)
                else { return (nil, nil) }
                if current {
                    guard selected == nil else { return (nil, nil) }
                    selected = strip.count
                }
                strip.append(node.element)
                continue
            }
            let children = node.children
            guard nodes.count + children.count <= 300 else { return (nil, nil) }
            nodes += children.map { ($0, role) }
        }
        guard let selected, strip.count > 1 else { return (nil, nil) }
        return (nil, Tabs(window: window.element, tabs: strip, index: selected))
    }

    var resolveBrowser = resolve
    var document: (pid_t) -> URL? = { inspect($0, tabs: false).0 }
    var tabStrip: (pid_t) -> Tabs? = { inspect($0, tabs: true).1 }
    var browserProcess: (pid_t, Name) -> ProcessIdentity? = { pid, name in
        guard let id = bundles[name], NSRunningApplication(processIdentifier: pid)?.bundleIdentifier == id else { return nil }
        return ProcessIdentity.of(pid)
    }

    static func accepts(_ cmd: WireCommand, _ command: Command) -> Bool {
        guard let binding = cmd.browser, cmd.mode == "background", cmd.frame_seq != nil,
              !cmd.cmd_id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
              cmd.tab_query_id == nil, cmd.element == nil, cmd.image == nil, cmd.target == nil, cmd.ax_only == nil
        else { return false }
        switch command {
        case .open(let target):
            guard binding.after == nil else { return false }
            if target == "浏览器" { return binding.name == .default }
            guard let url = try? OpenTarget.linkURL(target), let scheme = url.scheme?.lowercased() else { return false }
            return scheme == "https" || scheme == "http"
        case .press(let keys):
            guard binding.name != .default else { return false }
            if let previous = binding.after {
                return !previous.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && keys == ["cmd", "r"]
            }
            return keys == ["control", "tab"] || keys == ["control", "shift", "tab"]
        default: return false
        }
    }

    /// Called on the serial input queue. Repeat only the read, never the action.
    func run(_ cmd: WireCommand, _ command: Command, backend: Executor, previous: Switched?,
             allowed: @escaping () -> Bool) -> (ExecOutcome, Switched?) {
        let refused = (ExecOutcome(ok: false, error: "browser_unavailable", via: "none"), nil as Switched?)
        guard Self.accepts(cmd, command), let binding = cmd.browser, backend.mode == .background,
              backend.held.isEmpty, allowed() else { return refused }
        func live(_ process: ProcessIdentity) -> Bool {
            allowed() && backend.targetAlive(process) && (backend.boundTarget().map { $0 == process } ?? true)
        }
        func unverified(_ result: ExecOutcome) -> (ExecOutcome, Switched?) {
            (ExecOutcome(ok: false, error: "browser_unverified", via: result.via, postedAt: result.postedAt), nil)
        }
        if case .open(let name) = command {
            let shared = backend.targetApp == nil ? nil : backend.targetBrowser()
            guard backend.targetApp == nil || shared != nil,
                  let browser = resolveBrowser(binding.name, shared), allowed() else { return refused }
            var out = backend.guardedInput(allowed: allowed) {
                backend.execute(command, mapping: nil, confirmed: cmd.confirmed == true, browser: browser)
            }
            guard out.ok else { return (out, nil) }
            guard let process = out.openedProcess, live(process) else { return unverified(out) }
            if name == "浏览器" {
                out.observed["browser"] = "app"
                return (out, nil)
            }
            guard let url = try? OpenTarget.linkURL(name) else { return unverified(out) }
            let deadline = backend.clock.now() + 1.5
            while live(process) && backend.clock.now() < deadline {
                if let address = document(process.pid), Self.matches(url, address), live(process) {
                    out.observed["browser"] = "url"
                    return (out, nil)
                }
                usleep(40_000)
            }
            return unverified(out)
        }
        guard case .press(let keys) = command, let pid = backend.targetPID(at: nil),
              let process = browserProcess(pid, binding.name), live(process) else { return refused }
        func current() -> Bool {
            live(process) && backend.targetPID(at: nil) == pid &&
                (backend.targetApp != nil || backend.frontmostPID() == pid)
        }
        guard current(), let before = tabStrip(pid) else { return refused }
        if let id = binding.after {
            guard let previous, previous.id == id, previous.process == process, backend.clock.now() < previous.expires,
                  before.sameStrip(as: previous.tabs), previous.tabs.index == before.index else { return refused }
        }
        var result = backend.guardedInput(allowed: current) {
            backend.execute(command, mapping: nil, confirmed: cmd.confirmed == true)
        }
        result.observed = [:]
        guard result.ok else { return (result, nil) }
        if binding.after != nil {
            result.observed["browser"] = "refresh_sent"
            return (result, nil)
        }
        let count = before.tabs.count
        let next = (before.index + (keys.contains("shift") ? count - 1 : 1)) % count
        let deadline = backend.clock.now() + 0.6
        while current() && backend.clock.now() < deadline {
            if let after = tabStrip(pid), before.sameStrip(as: after), after.index == next,
               backend.followTab(process, allowed: current) {
                result.observed["browser"] = "switched"
                return (result, Switched(id: cmd.cmd_id, process: process, tabs: after, expires: backend.clock.now() + 2))
            }
            usleep(20_000)
        }
        return unverified(result)
    }
}
