import AppKit
import ApplicationServices
import Foundation
import FreefallCore

/// Read the target's own menus for planning, then check again on the serial
/// input queue. Bindings can change with document, selection or keyboard.
enum MenuShortcut {
    struct Chord: Equatable {
        let key: String
        let code: UInt16
        let modifiers: Int

        struct Physical: Hashable {
            let code: UInt16
            let modifiers: Int
        }
        var physical: Physical { Physical(code: code, modifiers: modifiers) }

        private static func names(_ mask: AXMenuItemModifiers) -> [String] {
            var names: [String] = []
            if !mask.contains(.noCommand) { names.append("cmd") }
            if mask.contains(.control) { names.append("control") }
            if mask.contains(.option) { names.append("option") }
            if mask.contains(.shift) { names.append("shift") }
            return names
        }

        var combo: String {
            (Self.names(AXMenuItemModifiers(rawValue: UInt32(modifiers))) + [key]).joined(separator: "+")
        }

        init?(_ keys: [String], resolve: (String) -> KeyStroke?) {
            let names = keys.compactMap(Keys.normalize)
            guard names.count == keys.count, let key = names.last, !Keys.isModifier(key),
                  names.dropLast().allSatisfy(Keys.isModifier), !names.contains("fn"),
                  let stroke = resolve(key) else { return nil }
            let flags = CGEventFlags(rawValue: Keys.flags(for: names) | stroke.flags)
            guard !flags.isDisjoint(with: [.maskCommand, .maskControl, .maskAlternate]) else { return nil }
            // AXMenuItemModifiers assumes Command unless NoCommand is set.
            var mask: AXMenuItemModifiers = []
            if !flags.contains(.maskCommand) { mask.insert(.noCommand) }
            if flags.contains(.maskShift) { mask.insert(.shift) }
            if flags.contains(.maskAlternate) { mask.insert(.option) }
            if flags.contains(.maskControl) { mask.insert(.control) }
            self.key = key
            code = stroke.code
            modifiers = Int(mask.rawValue)
        }

        // AppKit sometimes exposes a non-printing key equivalent as a
        // character rather than a virtual key. Compare both when present.
        private static func keyName(_ character: String) -> String? {
            guard character.unicodeScalars.count == 1, let scalar = character.unicodeScalars.first else { return nil }
            switch Int(scalar.value) {
            case 9: return "tab"
            case 13: return "return"
            case 27: return "escape"
            case 32: return "space"
            case 127: return "delete"
            case NSUpArrowFunctionKey: return "up"
            case NSDownArrowFunctionKey: return "down"
            case NSLeftArrowFunctionKey: return "left"
            case NSRightArrowFunctionKey: return "right"
            case NSDeleteFunctionKey: return "forwarddelete"
            case NSHomeFunctionKey: return "home"
            case NSEndFunctionKey: return "end"
            case NSPageUpFunctionKey: return "pageup"
            case NSPageDownFunctionKey: return "pagedown"
            case NSF1FunctionKey...NSF12FunctionKey: return "f\(Int(scalar.value) - NSF1FunctionKey + 1)"
            default: return character.lowercased()
            }
        }

        // Convert an AX binding back to the key names EventPoster can send.
        // A virtual key is a physical position. Never infer letters from US codes.
        init?(character: String?, virtualKey: Int?, modifiers: Int?, resolve: (String) -> KeyStroke?) {
            guard let modifiers, let raw = UInt32(exactly: modifiers) else { return nil }
            let key: String
            if let character, !character.isEmpty {
                guard let name = Self.keyName(character) else { return nil }
                key = name
            } else {
                guard let virtualKey, let code = UInt16(exactly: virtualKey) else { return nil }
                let mapped = Keys.codes.keys.filter { !Keys.isModifier($0) && resolve($0) == KeyStroke(code: code) }
                guard mapped.count == 1 else { return nil }
                key = mapped[0]
            }
            self.init(Self.names(AXMenuItemModifiers(rawValue: raw)) + [key], resolve: resolve)
            guard matches(character: character, virtualKey: virtualKey, modifiers: modifiers) else { return nil }
        }

        func matches(character: String?, virtualKey: Int?, modifiers: Int?) -> Bool {
            guard modifiers == self.modifiers else { return false }
            if let virtualKey, virtualKey != Int(code) { return false }
            if let character, !character.isEmpty {
                return Self.keyName(character) == key
            }
            return virtualKey != nil
        }
    }

    private static func label(_ raw: String) -> String? {
        guard raw.utf8.count <= 384, raw.rangeOfCharacter(from: .controlCharacters) == nil else { return nil }
        var s = raw.trimmingCharacters(in: .whitespaces)
        if s.hasSuffix("…") { s.removeLast() }
        else if s.hasSuffix("...") { s.removeLast(3) }
        s = s.trimmingCharacters(in: .whitespaces)
        return s.isEmpty ? nil : s
    }

    static func title(_ raw: String) -> String? { label(raw)?.lowercased() }

    static func matches(pid: pid_t, keys: [String], expected: String) -> Bool {
        guard !Thread.isMainThread, pid > 0, pid != getpid(), let process = ProcessIdentity.of(pid),
              let name = title(expected), let chord = Chord(keys, resolve: KeyboardLayout.shared.resolveStroke)
        else { return false }
        let reader = AXAttributeReader(pid: pid)
        let menu = Menu(app: AXUIElementCreateApplication(pid), read: reader.read, resolve: KeyboardLayout.shared.resolveStroke)
        guard menu.verifies(chord, name: name),
              ProcessIdentity.of(pid) == process, Chord(keys, resolve: KeyboardLayout.shared.resolveStroke) == chord,
              reader.inTime else { return false }
        return true
    }

    fileprivate struct Context: Equatable {
        let window: AXUIElement
        let focus: AXUIElement
        let bar: AXUIElement
    }

    /// One task's planning hints, confined to the serial input queue. A hit
    /// still checks the live window, focus, menu bar and overlays. A cached
    /// hint is never used to authorize a key press.
    final class Cache {
        private struct Entry {
            let process: ProcessIdentity
            let layout: String
            let context: Context
            let hints: [String: String]
            let bindings: [String: Menu.Binding]
            var used: Set<String> = []
        }
        private var entries: [Entry] = []

        func reset() { entries.removeAll() }

        func hints(pid: pid_t) -> [String: String] {
            guard !Thread.isMainThread, pid > 0, pid != getpid(), let process = ProcessIdentity.of(pid) else {
                entries.removeAll { $0.process.pid == pid }
                return [:]
            }
            let layout = KeyboardLayout.shared
            let id = layout.currentLayoutID
            let reader = AXAttributeReader(pid: pid)
            let menu = Menu(app: AXUIElementCreateApplication(pid), read: reader.read, resolve: layout.resolveStroke)
            let result = hints(for: process, layout: id, menu: menu)
            guard ProcessIdentity.of(pid) == process, id == layout.currentLayoutID, reader.inTime else {
                entries.removeAll { $0.process.pid == pid }
                return [:]
            }
            return result
        }

        func hints(for process: ProcessIdentity, layout: String, menu: Menu) -> [String: String] {
            // Take the old entry out first. Unreadable menus, sheets and
            // partial scans must not resurrect a hint on the next turn.
            let prior = entries.firstIndex { $0.process.pid == process.pid }.map { entries.remove(at: $0) }
            guard !layout.isEmpty, let current = menu.context() else { return [:] }
            if var entry = prior, entry.process == process, entry.layout == layout, entry.context == current,
               entry.used.allSatisfy({ key in
                   guard let item = entry.bindings[key], let name = entry.hints[key] else { return false }
                   return menu.confirms(item, name: name.lowercased())
               }) {
                guard entry.used.isEmpty || menu.context() == current else { return [:] }
                entry.used.removeAll()
                entries.append(entry)
                return entry.hints
            }
            guard let snapshot = menu.snapshot(in: current) else { return [:] }
            let hints = ShortcutCatalog.shareable(snapshot.titles)
            let bindings = snapshot.items.filter { hints[$0.key] != nil }
            if entries.count >= 4 { entries.removeFirst() }
            entries.append(Entry(process: process, layout: layout, context: current, hints: hints, bindings: bindings))
            return hints
        }

        /// A command may toggle its own title or become disabled without a
        /// window change. Recheck only the used binding on the next lookup.
        func didUse(_ title: String, ok: Bool) {
            guard ok, let name = MenuShortcut.title(title) else { reset(); return }
            for i in entries.indices {
                let keys = entries[i].hints.compactMap { $0.value.lowercased() == name ? $0.key : nil }
                entries[i].used.formUnion(keys)
            }
        }
    }

    struct Menu {
        let app: AXUIElement
        let read: (AXUIElement, [String]) -> [AnyObject]?
        let resolve: (String) -> KeyStroke?

        func verifies(_ chord: Chord, name: String) -> Bool {
            guard let before = context(),
                  let item = bindings(in: before.bar, only: chord.physical)?[chord.physical],
                  item.chord == chord, confirms(item, name: name) else { return false }
            return context() == before
        }

        fileprivate func confirms(_ item: Binding, name: String) -> Bool {
            guard let values = read(item.node, Self.confirm),
                  values[3] as? String == "AXMenuItem", values[4] as? Bool == true,
                  let label = values[5] as? String, title(label) == name, Self.safeLabel(label),
                  item.chord.matches(character: values[0] as? String, virtualKey: values[1] as? Int,
                                     modifiers: values[2] as? Int) else { return false }
            return true
        }

        func inventory() -> [String: String] {
            guard let before = context() else { return [:] }
            return snapshot(in: before)?.titles ?? [:]
        }

        fileprivate func snapshot(in before: Context) -> (titles: [String: String], items: [String: Binding])? {
            guard let available = bindings(in: before.bar) else { return nil }
            var result: [String: String] = [:]
            var items: [String: Binding] = [:]
            for item in available.values {
                guard let attrs = read(item.node, [kAXTitleAttribute]) else { return nil }
                if let raw = attrs.first as? String, let name = label(raw), Self.safeLabel(raw) {
                    result[item.chord.combo] = name
                    items[item.chord.combo] = item
                }
            }
            return context() == before ? (result, items) : nil
        }

        fileprivate func context() -> Context? {
            guard let attrs = read(app, [
                kAXMainWindowAttribute, kAXFocusedWindowAttribute, kAXFocusedUIElementAttribute, kAXMenuBarAttribute,
            ]), attrs.allSatisfy({ CFGetTypeID($0) == AXUIElementGetTypeID() }), CFEqual(attrs[0], attrs[1])
            else { return nil }
            let window = attrs[0] as! AXUIElement, focus = attrs[2] as! AXUIElement
            guard let win = read(window, [kAXRoleAttribute, kAXSubroleAttribute, kAXModalAttribute, kAXChildrenAttribute]),
                  win[0] as? String == "AXWindow", win[1] as? String == "AXStandardWindow",
                  win[2] as? Bool == false, let children = win[3] as? [AXUIElement], children.count <= 64,
                  let field = read(focus, [kAXRoleAttribute, kAXSubroleAttribute]),
                  let role = field[0] as? String, !Self.overlays.contains(role),
                  field[1] as? String != "AXSecureTextField" else { return nil }
            // Some attached sheets occur only in AXChildren, not AXSheets.
            for child in children {
                guard let role = read(child, [kAXRoleAttribute])?.first as? String,
                      !Self.overlays.contains(role) else { return nil }
            }
            return Context(window: window, focus: focus, bar: attrs[3] as! AXUIElement)
        }

        private static let overlays: Set<String> = ["AXSheet", "AXDialog", "AXPopover", "AXMenu", "AXMenuItem"]
        private static let dynamicMenus: Set<String> = [
            "apple", "window", "windows", "history", "bookmarks", "favorites", "services", "share", "share with",
            "open with", "revert to", "profiles", "people", "devices", "accounts", "workspaces",
            "窗口", "历史记录", "历史", "书签", "个人收藏", "服务", "共享", "分享", "打开方式", "复原到", "个人资料",
            "用户", "设备", "账户", "帐户", "工作区", "視窗", "歷史記錄", "書籤", "服務", "裝置",
        ]

        // Skip dynamic branches before asking for their items. An app can
        // also interpolate a path, filename or selection into an action.
        private static func safeLabel(_ raw: String) -> Bool {
            raw.rangeOfCharacter(from: CharacterSet(charactersIn: "/\\@“”「」\"")) == nil &&
                raw.range(of: #"[.][A-Za-z0-9]{1,10}(?:$|[\s…])"#, options: .regularExpression) == nil
        }

        private static func commands(_ raw: String) -> Bool {
            guard let name = title(raw), safeLabel(raw), !dynamicMenus.contains(name) else { return false }
            return !["recent", "最近", "近期", "历史记录", "bookmark", "书签", "書籤"].contains {
                name.contains($0)
            }
        }

        fileprivate struct Binding {
            let node: AXUIElement
            let chord: Chord
        }

        private static let binding = [kAXMenuItemCmdCharAttribute, kAXMenuItemCmdVirtualKeyAttribute,
                                      kAXMenuItemCmdModifiersAttribute]
        private static let scan = binding + [kAXChildrenAttribute, kAXEnabledAttribute, kAXRoleAttribute]
        private static let confirm = binding + [kAXRoleAttribute, kAXEnabledAttribute, kAXTitleAttribute]

        private func bindings(in bar: AXUIElement, only target: Chord.Physical? = nil) -> [Chord.Physical: Binding]? {
            guard let headers = read(bar, [kAXChildrenAttribute])?.first as? [AXUIElement],
                  headers.count <= 32 else { return nil }
            var menus: [(AXUIElement, Int)] = []
            for header in headers {
                guard let attrs = read(header, [kAXTitleAttribute, kAXEnabledAttribute]),
                      let name = attrs[0] as? String else { return nil }
                if !Self.commands(name) || attrs[1] as? Bool == false { continue }
                guard attrs[1] as? Bool == true, let children = read(header, [kAXChildrenAttribute])?.first as? [AXUIElement],
                      children.count == 1 else { return nil }
                menus.append((children[0], 0))
            }
            var available = [Chord.Physical: Binding]()
            var seen = Set<Chord.Physical>()
            var budget = 1024
            while let (menu, depth) = menus.popLast() {
                guard let items = read(menu, [kAXChildrenAttribute])?.first as? [AXUIElement],
                      items.count <= budget, depth <= 8 else { return nil }
                budget -= items.count
                for item in items {
                    guard let values = read(item, Self.scan) else { return nil }
                    let enabled = values[4] as? Bool == true
                    // Execution needs only the requested key. Still inspect
                    // siblings for a newly introduced conflicting binding.
                    if (target == nil || target?.modifiers == values[2] as? Int),
                       let chord = Chord(character: values[0] as? String, virtualKey: values[1] as? Int,
                                         modifiers: values[2] as? Int, resolve: resolve),
                       target == nil || target == chord.physical {
                        // Duplicate bindings, including a disabled duplicate, are
                        // ambiguous. A third occurrence cannot restore one.
                        if seen.insert(chord.physical).inserted, enabled, values[5] as? String == "AXMenuItem" {
                            available[chord.physical] = Binding(node: item, chord: chord)
                        } else {
                            available.removeValue(forKey: chord.physical)
                        }
                    }
                    if enabled, let nested = values[3] as? [AXUIElement], !nested.isEmpty {
                        guard let group = read(item, [kAXTitleAttribute]) else { return nil }
                        if let name = group[0] as? String, Self.commands(name) {
                            guard nested.count == 1 else { return nil }
                            menus.append((nested[0], depth + 1))
                        }
                    }
                }
            }
            return available
        }
    }
}
