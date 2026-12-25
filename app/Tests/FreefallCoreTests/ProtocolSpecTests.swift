import Foundation
import Testing
@testable import FreefallCore

/// Every example in the machine-readable protocol (protocol/freefall-protocol.v1.json)
/// decodes into the Swift type the spec names for it (`x-swift`), and client
/// payloads the app builds encode only keys the spec knows.
/// tests/test_protocol_spec.py checks the same file against the brain and the
/// field lists in Protocol.swift.
@Suite struct ProtocolSpecTests {
    static func specURL() throws -> URL {
        var dir = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
        for _ in 0..<6 {
            let candidate = dir.appendingPathComponent("protocol/freefall-protocol.v1.json")
            if FileManager.default.fileExists(atPath: candidate.path) { return candidate }
            dir = dir.deletingLastPathComponent()
        }
        throw CocoaError(.fileNoSuchFile)
    }

    static func defs() throws -> [String: [String: Any]] {
        let spec = try JSONSerialization.jsonObject(with: Data(contentsOf: specURL())) as? [String: Any]
        return spec?["$defs"] as? [String: [String: Any]] ?? [:]
    }

    static let decoders: [String: (Data) throws -> Void] = [
        "SessionCreate": { _ = try JSONDecoder().decode(SessionCreate.self, from: $0) },
        "DisplayInfo": { _ = try JSONDecoder().decode(DisplayInfo.self, from: $0) },
        "CommandResults": { _ = try JSONDecoder().decode(CommandResults.self, from: $0) },
        "CommandResult": { _ = try JSONDecoder().decode(CommandResult.self, from: $0) },
        "InputNack": { _ = try JSONDecoder().decode(InputNack.self, from: $0) },
        "ConfirmReply": { _ = try JSONDecoder().decode(ConfirmReply.self, from: $0) },
        "DrawEvent": { _ = try JSONDecoder().decode(DrawEvent.self, from: $0) },
        "InputAudioEnd": { _ = try JSONDecoder().decode(InputAudioEnd.self, from: $0) },
        "InputTextAppend": { _ = try JSONDecoder().decode(InputTextAppend.self, from: $0) },
        "ClientState": { _ = try JSONDecoder().decode(ClientState.self, from: $0) },
        "FrameMeta": { _ = try JSONDecoder().decode(FrameMeta.self, from: $0) },
        "LiveStart": { _ = try JSONDecoder().decode(LiveStart.self, from: $0) },
        "AXElementInfo": { _ = try JSONDecoder().decode(AXElementInfo.self, from: $0) },
        "AXResult": { _ = try JSONDecoder().decode(AXResult.self, from: $0) },
        "AXElements": { _ = try JSONDecoder().decode(AXElements.self, from: $0) },
        "SessionCreated": { _ = try JSONDecoder().decode(SessionCreated.self, from: $0) },
        "LabelUpdated": { _ = try JSONDecoder().decode(LabelUpdated.self, from: $0) },
        "CommandsEvent": { _ = try JSONDecoder().decode(CommandsEvent.self, from: $0) },
        "WatchCancel": { _ = try JSONDecoder().decode(WatchCancel.self, from: $0) },
        "WireCommand": { _ = try JSONDecoder().decode(WireCommand.self, from: $0) },
        "SafetyEvent": { _ = try JSONDecoder().decode(SafetyEvent.self, from: $0) },
        "ConfirmRequest": { _ = try JSONDecoder().decode(ConfirmRequest.self, from: $0) },
        "InkDraw": { _ = try JSONDecoder().decode(InkDraw.self, from: $0) },
        "SayEvent": { _ = try JSONDecoder().decode(SayEvent.self, from: $0) },
        "TaskUpdated": { _ = try JSONDecoder().decode(TaskUpdated.self, from: $0) },
        "ClockReport": { _ = try JSONDecoder().decode(ClockReport.self, from: $0) },
        "ErrorEvent": { _ = try JSONDecoder().decode(ErrorEvent.self, from: $0) },
        "LiveState": { _ = try JSONDecoder().decode(LiveState.self, from: $0) },
        "LiveTranscript": { _ = try JSONDecoder().decode(LiveTranscript.self, from: $0) },
        "LiveActivity": { _ = try JSONDecoder().decode(LiveActivity.self, from: $0) },
        "AXQuery": { _ = try JSONDecoder().decode(AXQuery.self, from: $0) },
    ]

    @Test func everySpecExampleDecodesIntoItsSwiftType() throws {
        let defs = try Self.defs()
        var decoded = 0
        for (name, def) in defs {
            guard let swift = def["x-swift"] as? String else { continue }
            let decode = try #require(Self.decoders[swift], "no Swift decoder registered for \(swift) (\(name))")
            for example in def["examples"] as? [Any] ?? [] {
                try decode(JSONSerialization.data(withJSONObject: example))
                decoded += 1
            }
        }
        #expect(decoded >= 25)
        #expect(Set(defs.values.compactMap { $0["x-swift"] as? String }) == Set(Self.decoders.keys))
    }

    @Test func tabFieldsRoundTripOnlyWhenPresent() throws {
        func roundTrip<T: Codable & Equatable>(_ value: T) throws -> [String: Any] {
            let bytes = try JSONEncoder().encode(value)
            let decoded = try JSONDecoder().decode(T.self, from: bytes)
            #expect(decoded == value)
            return try #require(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
        }
        #expect(!Freefall.capabilities.contains("ax.tab"))
        #expect(!Freefall.capabilities.contains("ax.tab.open"))
        let plainQuery = try roundTrip(AXQuery(query_id: "ax_1", app: nil))
        #expect(plainQuery["tab_label"] == nil && plainQuery["frame_seq"] == nil)
        let appQuery = try roundTrip(AXQuery(queryID: "ax_2", app: "飞书"))
        #expect(appQuery["app"] as? String == "飞书")
        #expect(appQuery["open_cmd_id"] == nil)
        let plainResult = try roundTrip(AXResult(queryID: "ax_1", app: nil, elements: []))
        #expect(plainResult["tab_status"] == nil)
        let plainCommand = try roundTrip(WireCommand(cmdID: "1", line: "click 58 95"))
        #expect(plainCommand["tab_query_id"] == nil)

        let id = "ax_8a756efa161b4728975a8f6adb316180"
        let query = try roundTrip(AXQuery(queryID: id, tabLabel: "Inbox", frameSeq: 19))
        #expect(query["tab_label"] as? String == "Inbox")
        #expect(query["frame_seq"] as? Int == 19)
        #expect(query["app"] == nil && query["open_cmd_id"] == nil)
        let bound = try roundTrip(AXQuery(queryID: id, app: "飞书", tabLabel: "字节圈", frameSeq: 19, openCmdID: "3"))
        #expect(bound["app"] as? String == "飞书")
        #expect(bound["open_cmd_id"] as? String == "3")
        let tab = AXElementInfo(role: "AXTab", label: "Inbox", value: "0", x: 14, y: 80, w: 89, h: 31)
        let result = try roundTrip(AXResult(queryID: id, app: nil, elements: [tab], frame: [1280, 800], tabStatus: "found"))
        #expect(result["tab_status"] as? String == "found")
        let cmd = try roundTrip(WireCommand(cmdID: "4", line: "click 58 95", frameSeq: 19, mode: "background", tabQueryID: id))
        #expect(cmd["tab_query_id"] as? String == id)
    }

    @Test func openTabBindingCannotBeDroppedDuringDecoding() throws {
        let bound: [String: Any] = ["query_id": "ax_8a756efa161b4728975a8f6adb316180",
                                    "app": "飞书", "open_cmd_id": "3", "tab_label": "字节圈", "frame_seq": 19]
        for key in ["app", "open_cmd_id", "tab_label", "frame_seq"] {
            for value in [nil, NSNull(), "   "] as [Any?] {
                var invalid = bound
                invalid[key] = value
                let bytes = try JSONSerialization.data(withJSONObject: invalid)
                #expect(throws: DecodingError.self) { try JSONDecoder().decode(AXQuery.self, from: bytes) }
            }
        }
        let plain = Data(#"{"query_id":"ax_1","app":null}"#.utf8)
        let decoded = try JSONDecoder().decode(AXQuery.self, from: plain)
        #expect(decoded.app == nil && decoded.open_cmd_id == nil)
    }

    @Test func malformedTabFieldsCannotBecomeOrdinaryRequests() throws {
        for raw in [
            #"{"query_id":"ax_1","open_cmd_id":null}"#,
            #"{"query_id":"ax_1","app":"飞书","open_cmd_id":"3"}"#,
            #"{"query_id":"ax_1","app":null,"tab_label":"Inbox","frame_seq":1}"#,
            #"{"query_id":"ax_1","tab_label":null}"#,
            #"{"query_id":"ax_1","frame_seq":null}"#,
            #"{"query_id":"ax_1","tab_label":"Inbox"}"#,
            #"{"query_id":"ax_1","frame_seq":1}"#
        ] {
            #expect(throws: DecodingError.self) { try JSONDecoder().decode(AXQuery.self, from: Data(raw.utf8)) }
        }
        let raw = #"{"cmds":[{"cmd_id":"c","line":"click 58 95","tab_query_id":null}]}"#
        #expect(throws: DecodingError.self) { try JSONDecoder().decode(CommandsEvent.self, from: Data(raw.utf8)) }
    }

    @Test func shortcutRequestsCannotBecomeAppOrTabQueries() throws {
        let q = AXQuery(queryID: "ax_3", frameSeq: 23, shortcuts: true)
        let bytes = try JSONEncoder().encode(q)
        #expect(try JSONDecoder().decode(AXQuery.self, from: bytes) == q)
        let fields = try #require(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
        #expect(Set(fields.keys) == ["query_id", "frame_seq", "shortcuts"])
        for (key, value) in [
            ("frame_seq", nil), ("frame_seq", -1), ("frame_seq", NSNull()),
            ("app", NSNull()), ("app", "FixtureApp"), ("open_cmd_id", "1"), ("tab_label", "Inbox"),
            ("shortcuts", false), ("shortcuts", NSNull()), ("shortcuts", "true"), ("shortcuts", 1)
        ] as [(String, Any?)] {
            var invalid = fields
            invalid[key] = value
            let query = try JSONSerialization.data(withJSONObject: invalid)
            #expect(throws: DecodingError.self) { try JSONDecoder().decode(AXQuery.self, from: query) }
        }
    }

    @Test func shortcutRepliesCannotIncludeOtherAXData() throws {
        let titles = ["cmd+s": "存储…", "cmd+shift+g": "查找上一个"]
        let item = AXElementInfo(role: "AXButton", title: "private", x: 1, y: 2, w: 3, h: 4)
        let mixed = AXResult(queryID: "ax_3", app: "FixtureApp", elements: [item], windows: [[1, 2, 3, 4]],
                             frame: [10, 10], tabStatus: "selected", shortcuts: titles)
        let encoded = try JSONEncoder().encode(mixed)
        let decoded = try JSONDecoder().decode(AXResult.self, from: encoded)
        #expect(decoded == AXResult(queryID: "ax_3", app: nil, elements: [], shortcuts: titles))
        let fields = try #require(JSONSerialization.jsonObject(with: encoded) as? [String: Any])
        #expect(Set(fields.keys) == ["query_id", "elements", "shortcuts"])
        var oversized = [String: String]()
        for modifier in ["cmd", "control", "option", "cmd+shift"] {
            for key in "abcdefghijklmnopqrstuvwxyz123456" {
                oversized["\(modifier)+\(key)"] = "Save"
            }
        }
        let full = AXResult(queryID: "ax_3", app: nil, elements: [], shortcuts: oversized)
        #expect(try JSONDecoder().decode(AXResult.self, from: JSONEncoder().encode(full)) == full)
        oversized["cmd+9"] = "Save"
        for value in [NSNull(), ["cmd+s": " Save"], ["cmd+s": "a\nb"], ["s": "Save"], oversized] as [Any] {
            var invalid = fields
            invalid["shortcuts"] = value
            let bytes = try JSONSerialization.data(withJSONObject: invalid)
            #expect(throws: DecodingError.self) { try JSONDecoder().decode(AXResult.self, from: bytes) }
        }
        let unavailable = AXResult(queryID: "ax_3", app: nil, elements: [], shortcuts: oversized)
        let safe = try JSONDecoder().decode(AXResult.self, from: JSONEncoder().encode(unavailable))
        #expect(safe.shortcuts == [:])
    }

    @Test func menuBindingsRoundTripAndCannotDowngradeToOrdinaryKeys() throws {
        let plain = WireCommand(cmdID: "1", line: "press cmd+s")
        let data = try JSONEncoder().encode(plain)
        let fields = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        #expect(fields["shortcut_title"] == nil)
        for title in ["存储…", "Save As…", String(repeating: "文", count: 100)] {
            let cmd = WireCommand(cmdID: "2", line: "press cmd+s", frameSeq: 20, mode: "drive", shortcutTitle: title)
            let bytes = try JSONEncoder().encode(cmd)
            #expect(try JSONDecoder().decode(WireCommand.self, from: bytes) == cmd)
        }
        for title in [NSNull(), 1, "", " Save", "保存　", "a\nb", "a\u{2028}b", "a\u{7f}b",
                      String(repeating: "文", count: 101)] as [Any] {
            var cmd = fields
            cmd["shortcut_title"] = title
            let bytes = try JSONSerialization.data(withJSONObject: ["cmds": [cmd]])
            #expect(throws: DecodingError.self) { try JSONDecoder().decode(CommandsEvent.self, from: bytes) }
        }
    }

    @Test func legacyCommandFieldsSurviveDecoding() throws {
        var cmd = WireCommand(cmdID: "3", line: "press #2", frameSeq: 18, mode: "background",
                              element: .init(table: "t1", n: 2), axOnly: true, confirmed: false)
        cmd.target = .init(x: 20, y: 30, display: 1)
        cmd.image = .init(png: "aGk=", width: 1, height: 1)
        let decoded = try JSONDecoder().decode(WireCommand.self, from: JSONEncoder().encode(cmd))
        #expect(decoded == cmd)
    }

    @Test func clientPayloadsEncodeOnlySpecKeys() throws {
        let defs = try Self.defs()
        func keys(_ value: some Encodable) throws -> Set<String> {
            let obj = try JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as? [String: Any]
            return Set(obj?.keys ?? [:].keys)
        }
        func known(_ def: String) -> Set<String> {
            Set((defs[def]?["properties"] as? [String: Any])?.keys ?? [:].keys)
        }
        let create = SessionCreate(displays: [DisplayInfo(id: 1, widthPt: 10, heightPt: 10, scale: 2, originX: 0, originY: 0)],
                                   mode: .background, inputBackend: "ax+pid", targetApp: "FixtureApp")
        #expect(try keys(create).isSubset(of: known("SessionCreate")))
        let end = InputAudioEnd(pointer: .init(x: 10, y: 20), expectedTaskID: "3", recordingID: UUID().uuidString)
        #expect(try keys(end).isSubset(of: known("InputAudioEnd")))
        #expect(try keys(InputTextAppend(text: "wait", expectedTaskID: "3")).isSubset(of: known("InputTextAppend")))
        let state = ClientState(held: [], frontmostApp: nil, pointerX: 1, pointerY: 2, axFocus: (role: "AXButton", title: "Go"),
                                focusContext: "Delete it?", focusAfterCmd: "c_000000000001")
        let stateProps = defs["ClientState"]?["properties"] as? [String: Any]
        let focusProps = (stateProps?["ax_focus"] as? [String: Any])?["properties"] as? [String: Any]
        #expect(try keys(state.ax_focus!) == Set(focusProps?.keys ?? [:].keys))
        #expect(try keys(state).isSubset(of: known("ClientState")))
        let meta = FrameMeta(seq: 1, width: 2, height: 3, display: 1, scale: 2, changedRect: [], region: [0, 0, 1, 1], windows: 1,
                             captured: 0.5)
        #expect(try keys(meta).isSubset(of: known("FrameMeta")))
        let el = AXElementInfo(role: "AXButton", title: "Go", x: 1, y: 2, w: 3, h: 4, n: 1, enabled: false,
                               help: "Go there", ancestor: "Toolbar", dialog: "Delete it?")
        #expect(try keys(AXElements(table: "t", frameSeq: 1, frame: [2, 3], elements: [el], truncated: true)).isSubset(of: known("AXElements")))
        #expect(try keys(el).isSubset(of: known("AXElement")))
        #expect(try keys(CommandResult(cmdID: "c", ok: true, at: 1, error: "x", observed: [:])).isSubset(of: known("CommandResult")))
        #expect(try keys(InputNack(scope: .escape, cmdIDs: [], released: [])).isSubset(of: known("InputNack")))
    }
}
