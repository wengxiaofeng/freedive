import ApplicationServices
import Foundation
import FreefallCore
import Testing
@testable import FreefallClient

@Suite struct MenuShortcutTests {
    private func chord(_ keys: [String]) -> MenuShortcut.Chord? {
        MenuShortcut.Chord(keys) { key in Keys.codes[key].map { KeyStroke(code: $0) } }
    }

    @Test func modifierMaskAccountsForImplicitCommandAndTheActualKeyboardLayout() throws {
        let go = try #require(chord(["rightcmd", "⇧", "G"]))
        #expect(go.matches(character: "G", virtualKey: nil, modifiers: 1))
        #expect(!go.matches(character: "g", virtualKey: nil, modifiers: 9))
        #expect(!go.matches(character: "g", virtualKey: 4, modifiers: 1))
        #expect(!go.matches(character: "s", virtualKey: 5, modifiers: 1))
        #expect(!go.matches(character: "g", virtualKey: nil, modifiers: nil))
        #expect(!go.matches(character: nil, virtualKey: nil, modifiers: 1))
        let special = try #require(chord(["ctrl", "alt", "left"]))
        #expect(special.matches(character: nil, virtualKey: 123, modifiers: 14))
        #expect(special.matches(character: "\u{F702}", virtualKey: 123, modifiers: 14))
        #expect(!special.matches(character: "\u{F703}", virtualKey: 123, modifiers: 14))
        let shifted = try #require(MenuShortcut.Chord(["cmd", "+"]) { _ in
            KeyStroke(code: 24, flags: CGEventFlags.maskShift.rawValue)
        })
        #expect(shifted.matches(character: "+", virtualKey: 24, modifiers: 1))
        #expect(!shifted.matches(character: "+", virtualKey: 24, modifiers: 0))
    }

    @Test func malformedOrUnsupportedChordsNeverMatch() {
        for keys in [[], ["cmd"], ["s"], ["cmd", "s", "g"], ["cmd", "fn", "g"], ["cmd", "unknown"]] {
            #expect(chord(keys) == nil)
        }
        #expect(MenuShortcut.Chord(["cmd", "s"]) { _ in nil } == nil)
    }

    @Test func completeMenuNamesOnly() {
        #expect(MenuShortcut.title(" 保存… ") == "保存")
        #expect(MenuShortcut.title("Go to Folder...") == "go to folder")
        #expect(MenuShortcut.title("Save As…") != MenuShortcut.title("Save"))
        #expect(MenuShortcut.title("…") == nil)
        #expect(MenuShortcut.title("Save\nAs") == nil)
    }

    @Test func onlyTransientReadFailuresMayRetryOnceWithinTheOriginalDeadline() {
        let reader = AXAttributeReader(pid: 1)
        var attempts = 0
        let answered = reader.request { timeout in
            #expect(timeout > 0 && timeout <= 0.08)
            attempts += 1
            return attempts == 1 ? .cannotComplete : .success
        }
        #expect(answered && attempts == 2)
        #expect(!reader.request { _ in attempts += 1; return .cannotComplete })
        #expect(attempts == 3)
        #expect(!AXAttributeReader(pid: 1).request { _ in attempts += 1; return .invalidUIElement })
        #expect(attempts == 4)
        #expect(!AXAttributeReader(pid: 1, deadline: 0).request { _ in attempts += 1; return .success })
        #expect(attempts == 4)
    }

    // AX references serve only as opaque tokens. No app is queried and no input is sent.
    private final class Fixture {
        let app: AXUIElement
        var window = AXUIElementCreateApplication(100002)
        var field = AXUIElementCreateApplication(100003)
        var bar = AXUIElementCreateApplication(100004)
        let header = AXUIElementCreateApplication(100005)
        let menu = AXUIElementCreateApplication(100006)
        let item = AXUIElementCreateApplication(100007)
        let other = AXUIElementCreateApplication(100008)
        let panel = AXUIElementCreateApplication(100009)
        let group = AXUIElementCreateApplication(100010)
        let submenu = AXUIElementCreateApplication(100011)
        let save = AXUIElementCreateApplication(100012)
        var enabled = true, duplicate = false, interrupted = false, sheet = false, changed = false
        var includeSave = false, secure = false
        var label = "前往文件夹…"
        var heading = "前往"
        var groupName: String?
        var readMenu = false, readSubmenu = false
        var readApp = 0, menuReads = 0, saveTitleReads = 0
        init(pid: pid_t = 100001) {
            app = AXUIElementCreateApplication(pid)
        }
        var tree: MenuShortcut.Menu {
            MenuShortcut.Menu(app: app, read: read, resolve: { key in Keys.codes[key].map { KeyStroke(code: $0) } })
        }
        func read(_ node: AXUIElement, _ names: [String]) -> [AnyObject]? {
            let values: [String: Any]
            switch node {
            case app:
                readApp += 1
                values = ["AXMainWindow": window, "AXFocusedWindow": window,
                          "AXFocusedUIElement": changed && readApp > 1 ? other : field, "AXMenuBar": bar]
            case window:
                values = ["AXRole": "AXWindow", "AXSubrole": "AXStandardWindow", "AXModal": false,
                          "AXChildren": sheet ? [panel] : [field]]
            case field, other:
                values = ["AXRole": "AXTextField", "AXSubrole": secure ? "AXSecureTextField" : "AXStandardTextField"]
            case panel: values = ["AXRole": "AXSheet"]
            case bar: values = ["AXChildren": [header]]
            case header: values = ["AXTitle": heading, "AXEnabled": true, "AXChildren": [menu]]
            case menu:
                readMenu = true
                menuReads += 1
                if interrupted { return nil }
                var items = groupName != nil ? [group] : duplicate ? [item, item] : [item]
                if includeSave { items.append(save) }
                values = ["AXChildren": items]
            case group: values = ["AXTitle": groupName ?? "", "AXEnabled": true, "AXChildren": [submenu]]
            case submenu:
                readSubmenu = true
                values = ["AXChildren": [item]]
            case item:
                values = ["AXRole": "AXMenuItem", "AXMenuItemCmdChar": "G", "AXMenuItemCmdModifiers": 1,
                          "AXEnabled": enabled, "AXTitle": label]
            case save:
                if names.contains("AXTitle") { saveTitleReads += 1 }
                values = ["AXRole": "AXMenuItem", "AXMenuItemCmdChar": "S", "AXMenuItemCmdModifiers": 0,
                          "AXEnabled": true, "AXTitle": "Save..."]
            default: return nil
            }
            return names.map { (values[$0] ?? NSNull()) as AnyObject }
        }
    }

    private let process = ProcessIdentity(pid: 100001, startSec: 1, startUsec: 0)

    @Test func eightPlanningTurnsReadTheMenuOnceAndReuseOnlyShareableTitles() {
        let cache = MenuShortcut.Cache()
        let f = Fixture()
        f.includeSave = true
        f.label = "Custom Document Action"
        for _ in 0..<8 {
            #expect(cache.hints(for: process, layout: "ABC", menu: f.tree) == ["cmd+s": "Save"])
        }
        #expect(f.menuReads == 1)
        cache.reset()
        f.label = "查找上一个"
        #expect(cache.hints(for: process, layout: "ABC", menu: f.tree)["cmd+shift+g"] == "查找上一个")
        #expect(f.menuReads == 2)
    }

    @Test func switchingAppsReusesEachInventoryButARestartInvalidatesIt() {
        let cache = MenuShortcut.Cache()
        let other = ProcessIdentity(pid: 200001, startSec: 1, startUsec: 0)
        let restarted = ProcessIdentity(pid: process.pid, startSec: 1, startUsec: 1)
        let a = Fixture(), b = Fixture(pid: other.pid)
        b.label = "查找上一个"
        #expect(cache.hints(for: process, layout: "ABC", menu: a.tree)["cmd+shift+g"] == "前往文件夹")
        #expect(cache.hints(for: other, layout: "ABC", menu: b.tree)["cmd+shift+g"] == "查找上一个")
        #expect(cache.hints(for: process, layout: "ABC", menu: a.tree)["cmd+shift+g"] == "前往文件夹")
        #expect(a.menuReads == 1 && b.menuReads == 1)
        a.label = "共享"
        #expect(cache.hints(for: restarted, layout: "ABC", menu: a.tree)["cmd+shift+g"] == "共享")
        #expect(a.menuReads == 2)
    }

    @Test func refreshesOnlyAfterTheLayoutOrKeyboardContextChanges() {
        let f = Fixture()
        let cache = MenuShortcut.Cache()
        func hint(_ layout: String) -> String? {
            cache.hints(for: process, layout: layout, menu: f.tree)["cmd+shift+g"]
        }
        #expect(hint("ABC") == "前往文件夹")
        f.label = "查找上一个"
        #expect(hint("Dvorak") == "查找上一个")
        f.window = AXUIElementCreateApplication(100013)
        f.label = "共享"
        #expect(hint("Dvorak") == "共享")
        f.field = AXUIElementCreateApplication(100014)
        f.label = "保存"
        #expect(hint("Dvorak") == "保存")
        f.bar = AXUIElementCreateApplication(100015)
        f.label = "查找"
        #expect(hint("Dvorak") == "查找")
        #expect(hint("Dvorak") == "查找")
        #expect(f.menuReads == 5)
    }

    @Test func aSheetOrSecureFieldInvalidatesHintsEvenWhenTheWindowIsUnchanged() {
        let f = Fixture()
        let cache = MenuShortcut.Cache()
        func hints() -> [String: String] { cache.hints(for: process, layout: "ABC", menu: f.tree) }
        #expect(hints()["cmd+shift+g"] == "前往文件夹")
        f.sheet = true
        #expect(hints().isEmpty)
        f.sheet = false
        f.label = "查找上一个"
        #expect(hints()["cmd+shift+g"] == "查找上一个")
        f.secure = true
        #expect(hints().isEmpty)
        f.secure = false
        f.label = "共享"
        #expect(hints()["cmd+shift+g"] == "共享")
        #expect(f.menuReads == 3)
    }

    @Test func incompleteScansAreRetriedAndNeverFallBackToAnotherLayout() {
        let f = Fixture()
        let cache = MenuShortcut.Cache()
        #expect(cache.hints(for: process, layout: "ABC", menu: f.tree)["cmd+shift+g"] == "前往文件夹")
        f.interrupted = true
        #expect(cache.hints(for: process, layout: "Dvorak", menu: f.tree).isEmpty)
        f.interrupted = false
        f.label = "查找上一个"
        #expect(cache.hints(for: process, layout: "Dvorak", menu: f.tree)["cmd+shift+g"] == "查找上一个")
        #expect(f.menuReads == 3)
    }

    @Test func cachedPlanningHintsCannotAuthorizeAChangedShortcut() throws {
        let f = Fixture()
        let cache = MenuShortcut.Cache()
        let go = try #require(chord(["cmd", "shift", "g"]))
        let name = try #require(cache.hints(for: process, layout: "ABC", menu: f.tree)["cmd+shift+g"])
        #expect(f.tree.verifies(go, name: name))
        f.duplicate = true
        #expect(!f.tree.verifies(go, name: name))
        f.duplicate = false
        f.enabled = false
        #expect(!f.tree.verifies(go, name: name))
        f.enabled = true
        f.label = "查找上一个"
        #expect(!f.tree.verifies(go, name: name))
    }

    @Test func onlyUsedItemIsRecheckedAndAToggledTitleRefreshesTheHints() throws {
        let f = Fixture()
        f.includeSave = true
        let cache = MenuShortcut.Cache()
        func hints() -> [String: String] { cache.hints(for: process, layout: "ABC", menu: f.tree) }
        let go = try #require(chord(["cmd", "shift", "g"]))
        let name = try #require(hints()[go.combo])
        #expect(f.menuReads == 1 && f.saveTitleReads == 1)
        #expect(f.tree.verifies(go, name: name))
        let before = f.menuReads
        cache.didUse(name, ok: true)
        #expect(hints()[go.combo] == name)
        #expect(f.menuReads == before && f.saveTitleReads == 1)
        cache.didUse(name, ok: true)
        f.label = "查找上一个"
        #expect(hints()[go.combo] == "查找上一个")
        #expect(f.menuReads == before + 1)
        cache.didUse("查找上一个", ok: false)
        f.enabled = false
        #expect(hints() == ["cmd+s": "Save"])
        #expect(f.menuReads == before + 2)
    }

    @Test func aFocusChangeDuringTheReadCannotSeedTheNextTurn() {
        let f = Fixture()
        let cache = MenuShortcut.Cache()
        f.changed = true
        #expect(cache.hints(for: process, layout: "ABC", menu: f.tree).isEmpty)
        f.changed = false
        f.label = "查找上一个"
        #expect(cache.hints(for: process, layout: "ABC", menu: f.tree)["cmd+shift+g"] == "查找上一个")
        #expect(f.menuReads == 2)
    }

    @Test func nestedCommandsCanBeVerifiedWithoutOpeningDynamicMenus() throws {
        let keys = try #require(chord(["cmd", "shift", "g"]))
        let f = Fixture()
        f.heading = "编辑"
        f.groupName = "查找"
        f.label = "查找上一个"
        let menu = f.tree
        #expect(menu.verifies(keys, name: "查找上一个"))
        #expect(!menu.verifies(keys, name: "前往文件夹"))
        f.groupName = "打开最近使用"
        f.readSubmenu = false
        #expect(!menu.verifies(keys, name: "查找上一个"))
        #expect(!f.readSubmenu)
        f.heading = "窗口"
        f.readMenu = false
        #expect(!menu.verifies(keys, name: "查找上一个"))
        #expect(!f.readMenu)
    }

    @Test func requireOneEnabledBindingInTheSameUnobstructedContext() throws {
        let go = try #require(chord(["cmd", "shift", "g"]))
        func verified(_ setup: (Fixture) -> Void) -> Bool {
            let f = Fixture()
            setup(f)
            return f.tree.verifies(go, name: "前往文件夹")
        }
        #expect(verified { _ in })
        #expect(!verified { $0.label = "查找上一个" })
        #expect(!verified { $0.label = "共享" })
        #expect(!verified { $0.enabled = false })
        #expect(!verified { $0.duplicate = true })
        #expect(!verified { $0.sheet = true })
        #expect(!verified { $0.changed = true })
        #expect(!verified { $0.interrupted = true })
    }

    @Test func inventoryAndFinalLookupShareBindingsForCustomSubmenus() throws {
        let f = Fixture()
        f.includeSave = true
        f.groupName = "Navigation"
        let available = f.tree.inventory()
        #expect(available == ["cmd+s": "Save", "cmd+shift+g": "前往文件夹"])
        for (combo, name) in available {
            let keys = try #require(Keys.parseCombo(combo))
            let command = try #require(chord(keys))
            #expect(f.tree.verifies(command, name: name.lowercased()))
        }
        f.enabled = false
        #expect(f.tree.inventory() == ["cmd+s": "Save"])
        f.enabled = true
        f.groupName = nil
        f.duplicate = true
        #expect(f.tree.inventory() == ["cmd+s": "Save"])
        f.duplicate = false
        f.label = "Open Private.txt"
        #expect(f.tree.inventory() == ["cmd+s": "Save"])
    }

    @Test func inventoryRejectsStaleOrPartialMenus() {
        let f = Fixture()
        f.sheet = true
        #expect(f.tree.inventory().isEmpty)
        f.sheet = false
        f.interrupted = true
        #expect(f.tree.inventory().isEmpty)
        f.interrupted = false
        f.changed = true
        f.readApp = 0
        #expect(f.tree.inventory().isEmpty)
    }

    @Test func physicalBindingsFollowCurrentLayoutAndNeverGuessUSLetters() {
        func resolve(_ key: String) -> KeyStroke? { key == "q" ? KeyStroke(code: 0) : nil }
        let actual = MenuShortcut.Chord(character: nil, virtualKey: 0, modifiers: 7, resolve: resolve)
        #expect(actual?.combo == "cmd+control+option+shift+q")
        #expect(MenuShortcut.Chord(character: "a", virtualKey: 0, modifiers: 0, resolve: resolve) == nil)
        #expect(MenuShortcut.Chord(character: nil, virtualKey: 1, modifiers: 0, resolve: resolve) == nil)
        #expect(MenuShortcut.Chord(character: nil, virtualKey: 0, modifiers: 0, resolve: { _ in KeyStroke(code: 0) }) == nil)
    }
}
