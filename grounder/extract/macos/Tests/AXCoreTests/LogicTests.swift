import XCTest
@testable import AXCore

final class LogicTests: XCTestCase {
    func testKeyCodesCoverLettersDigitsAndPunctuation() {
        XCTAssertEqual(keyCode(for: "a"), 0)
        XCTAssertEqual(keyCode(for: "1"), 18)
        XCTAssertEqual(keyCode(for: "."), 47)
        XCTAssertEqual(keyCode(for: "period"), 47)
        XCTAssertEqual(keyCode(for: "DOT"), 47)
        XCTAssertEqual(keyCode(for: "fullstop"), 47)
        XCTAssertEqual(keyCode(for: ","), 43)
        XCTAssertEqual(keyCode(for: "-"), 27)
        XCTAssertEqual(keyCode(for: "return"), 36)
        XCTAssertNil(keyCode(for: "ctrl+alt"))
        XCTAssertEqual(keyChordForCharacter("a"), "a")
        XCTAssertEqual(keyChordForCharacter("A"), "shift+a")
        XCTAssertEqual(keyChordForCharacter("."), ".")
        XCTAssertEqual(keyChordForCharacter(" "), "space")
        XCTAssertEqual(keyChordForCharacter("!"), "shift+1")
        XCTAssertEqual(keyChordForCharacter("\n"), "return")
        XCTAssertNil(keyChordForCharacter("é"))
    }

    func testTypedTextSegmentsTurnLineBreaksAndTabsIntoKeys() {
        XCTAssertEqual(typedTextSegments("plain"), [.text("plain")])
        XCTAssertEqual(typedTextSegments("Title\nBody line"), [.text("Title"), .key("return"), .text("Body line")])
        XCTAssertEqual(typedTextSegments("a\tb\r\nc\n"), [.text("a"), .key("tab"), .text("b"), .key("return"), .text("c"), .key("return")])
        XCTAssertEqual(typedTextSegments("\n\n"), [.key("return"), .key("return")])
        XCTAssertEqual(typedTextSegments(""), [])
    }

    func testRoleMap() {
        XCTAssertEqual(mapRole("AXButton", parentRole: nil, actions: []), "button")
        XCTAssertEqual(mapRole("AXMenuButton", parentRole: nil, actions: []), "button")
        XCTAssertEqual(mapRole("AXIncrementor", parentRole: nil, actions: []), "slider")
        XCTAssertEqual(mapRole("AXDisclosureTriangle", parentRole: nil, actions: []), "button")
        XCTAssertEqual(mapRole("AXSearchField", parentRole: nil, actions: []), "searchbox")
        XCTAssertEqual(mapRole("AXDateTimeArea", parentRole: nil, actions: ["AXIncrement"]), "textbox")
        XCTAssertEqual(mapRole("AXRadioButton", parentRole: "AXTabGroup", actions: []), "tab")
        XCTAssertEqual(mapRole("AXRadioButton", parentRole: "AXGroup", actions: []), "radio")
    }


    func testTimeOnlyParserPreservesDateAndAppliesMeridiem() {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0)!
        let base = calendar.date(from: DateComponents(year: 2026, month: 12, day: 13, hour: 15, minute: 20, second: 30))!
        func parts(_ text: String) -> DateComponents? {
            parseTimeOnlyText(text, relativeTo: base, calendar: calendar).map {
                calendar.dateComponents([.year, .month, .day, .hour, .minute, .second], from: $0)
            }
        }
        XCTAssertEqual(parts("6:42 AM")?.hour, 6)
        XCTAssertEqual(parts("6:42 AM")?.minute, 42)
        XCTAssertEqual(parts("6:42 PM")?.hour, 18)
        XCTAssertEqual(parts("18:42")?.hour, 18)
        XCTAssertEqual(parts("642")?.hour, 6)
        XCTAssertEqual(parts("12:05 am")?.hour, 0)
        XCTAssertEqual(parts("12:05 pm")?.hour, 12)
        XCTAssertEqual(parts("6:42 AM")?.day, 13)
        XCTAssertEqual(parts("6:42 AM")?.second, 0)
        XCTAssertNil(parts("25:00"))
        XCTAssertNil(parts("6:99"))
        XCTAssertNil(parts("abc"))
        XCTAssertNil(parts("6:42abc"))
        XCTAssertEqual(parts("2026-12-14")?.day, 14)
        XCTAssertEqual(parts("2026-12-14")?.hour, 15)
        XCTAssertEqual(parts("12/14/2026")?.month, 12)
        XCTAssertEqual(parts("12/14/2026")?.day, 14)
        XCTAssertEqual(parts("2026-12-14T06:42")?.hour, 6)
        XCTAssertEqual(parts("2026-12-14T06:42")?.minute, 42)
        XCTAssertNil(parts("14/12/2026"))
    }

    func testContainersNeedAnAction() {
        XCTAssertNil(mapRole("AXCell", parentRole: nil, actions: []))
        XCTAssertNil(mapRole("AXRow", parentRole: nil, actions: ["AXScrollToVisible"]))
        XCTAssertEqual(mapRole("AXRow", parentRole: nil, actions: ["AXPick"]), "other")
        XCTAssertEqual(mapRole("AXRow", parentRole: nil, actions: ["AXShowDefaultUI"]), "other")
        XCTAssertEqual(mapRole("AXGroup", parentRole: nil, actions: ["AXPress"]), "button")
        XCTAssertNil(mapRole("AXGroup", parentRole: nil, actions: []))
        XCTAssertNil(mapRole("AXScrollBar", parentRole: nil, actions: []))
    }

    func testKept() {
        XCTAssertTrue(isKept(axRole: "AXTextField", actions: []))
        XCTAssertTrue(isKept(axRole: "AXImage", actions: ["AXPress"]))
        XCTAssertTrue(isKept(axRole: "AXButton", actions: []))
        XCTAssertTrue(isKept(axRole: "AXRow", actions: ["AXShowDefaultUI"]))
        XCTAssertTrue(isKept(axRole: "AXStaticText", actions: []))
    }


    func testVolatileStatusChrome() {
        XCTAssertTrue(isVolatileStatusChrome(axRole: "AXStaticText", identifier: "statusBarText"))
        XCTAssertFalse(isVolatileStatusChrome(axRole: "AXStaticText", identifier: "calculatorDisplay"))
        XCTAssertFalse(isVolatileStatusChrome(axRole: "AXTextField", identifier: "statusBarText"))
        XCTAssertFalse(isVolatileStatusChrome(axRole: "AXStaticText", identifier: nil))
    }

    func testWindowChromeSubroles() {
        XCTAssertTrue(isWindowChrome(axRole: "AXButton", subrole: "AXCloseButton"))
        XCTAssertTrue(isWindowChrome(axRole: "AXButton", subrole: "AXMinimizeButton"))
        XCTAssertTrue(isWindowChrome(axRole: "AXButton", subrole: "AXZoomButton"))
        XCTAssertTrue(isWindowChrome(axRole: "AXButton", subrole: "AXFullScreenButton"))
        XCTAssertFalse(isWindowChrome(axRole: "AXButton", subrole: "AXToolbarButton"))
        XCTAssertFalse(isWindowChrome(axRole: "AXButton", subrole: nil))
        XCTAssertFalse(isWindowChrome(axRole: "AXMenuButton", subrole: "AXCloseButton"))
        XCTAssertEqual(windowChromeText(subrole: "AXCloseButton"), "close window")
        XCTAssertEqual(windowChromeText(subrole: "AXMinimizeButton"), "minimize window")
        XCTAssertEqual(windowChromeText(subrole: "AXZoomButton"), "zoom window")
        XCTAssertEqual(windowChromeText(subrole: "AXFullScreenButton"), "full screen window")
        XCTAssertEqual(windowChromeText(subrole: "AXToolbarButton"), "")
    }

    func testTextPriorityAndSecureFields() {
        XCTAssertEqual(pickText(title: "", description: " Save  file ", value: "v", help: "h", placeholder: "p", isSecure: false), "Save file")
        XCTAssertEqual(pickText(title: nil, description: nil, value: "typed", help: "h", placeholder: nil, isSecure: false), "typed")
        XCTAssertEqual(pickText(title: nil, description: nil, value: "hunter2", help: nil, placeholder: "Password", isSecure: true), "Password")
        XCTAssertEqual(pickText(title: nil, description: nil, value: nil, help: nil, placeholder: nil, isSecure: false), "")
        XCTAssertEqual(pickText(title: String(repeating: "a", count: 200), description: nil, value: nil, help: nil, placeholder: nil, isSecure: false).count, 80)
    }

    func testVisibleAndNonvisualProvenance() {
        XCTAssertEqual(pickVisibleText(title: "Save", value: "typed", staticLabel: "Name", isSecure: false), "Save")
        XCTAssertEqual(pickVisibleText(title: "", value: "typed", staticLabel: "Name", isSecure: false), "typed")
        XCTAssertEqual(pickVisibleText(title: "", value: "secret", staticLabel: "Password", isSecure: true), "Password")
        XCTAssertEqual(pickVisibleText(title: "", value: "", staticLabel: "Name", isSecure: false), "Name")
        XCTAssertEqual(pickVisibleText(title: "", value: "", staticLabel: nil, isSecure: false), "")
        XCTAssertEqual(pickNonvisualText(description: " Compile ", help: "tooltip"), "Compile")
        XCTAssertEqual(pickNonvisualText(description: "", help: "tooltip"), "tooltip")
    }

    func testContext() {
        XCTAssertEqual(buildContext(windowTitle: "Settings", groupTitle: "Network", siblingTexts: ["Wi-Fi", "Save"], ownText: "Save"),
                       "Settings · Network · Wi-Fi")
        XCTAssertEqual(buildContext(windowTitle: "", groupTitle: "", siblingTexts: [], ownText: "x"), "")
        XCTAssertLessThanOrEqual(buildContext(windowTitle: String(repeating: "w", count: 300), groupTitle: "g", siblingTexts: [], ownText: "").count, 120)
    }

    func testNearestRowLabelUsesHorizontalPositionAndDedupesContext() {
        let control = [663.0, 326.0, 80.0, 25.0]
        let candidates = [
            LabelledFrame(text: "All Day:", frame: [603, 303, 48, 18]),
            LabelledFrame(text: "Starts:", frame: [609, 329, 42, 18]),
            LabelledFrame(text: "Ends:", frame: [615, 356, 36, 18]),
        ]
        XCTAssertEqual(nearestRowLabel(for: control, candidates: candidates), "Starts:")
        XCTAssertEqual(nearestRowLabel(for: [663, 353, 80, 25], candidates: candidates), "Ends:")
        XCTAssertNil(nearestRowLabel(for: [200, 326, 80, 25], candidates: candidates))
    }

    func testSwitchRowLabelTakesTheRowTitleAtAnyDistanceAndNotTheNeighbourRow() {
        let rows = [
            LabelledFrame(text: "Minimize windows into application icon", frame: [400, 300, 260, 16]),
            LabelledFrame(text: "Automatically hide and show the Dock", frame: [400, 330, 250, 16]),
            LabelledFrame(text: "Show suggested and recent apps in Dock", frame: [400, 360, 260, 16]),
            LabelledFrame(text: "Stage Manager", frame: [400, 400, 120, 16]),
            LabelledFrame(text: "Arranges your recent windows into a single strip", frame: [400, 418, 300, 14]),
        ]
        XCTAssertEqual(switchRowLabel(for: [1000, 327, 26, 22], candidates: rows), "Automatically hide and show the Dock")
        XCTAssertEqual(switchRowLabel(for: [1000, 300, 26, 22], candidates: rows), "Minimize windows into application icon")
        XCTAssertEqual(switchRowLabel(for: [1000, 404, 26, 22], candidates: rows), "Stage Manager")
        XCTAssertNil(switchRowLabel(for: [300, 327, 26, 22], candidates: rows))
        XCTAssertNil(switchRowLabel(for: [1000, 500, 26, 22], candidates: rows))
        XCTAssertEqual(
            buildContext(windowTitle: "Calendar", groupTitle: "", siblingTexts: ["All Day:", "Starts:", "Ends:"], ownText: "2026-12-14 06:00:00", leadingText: "Starts:"),
            "Calendar · Starts: · All Day: Ends:"
        )
    }

    func testBoxAndVisibility() {
        let window = [100.0, 50.0, 800.0, 600.0]
        XCTAssertEqual(normalisedBox([500, 350, 80, 30], window: window), [0.5, 0.5, 0.1, 0.05])
        XCTAssertTrue(isVisible([500, 350, 80, 30], window: window))
        XCTAssertTrue(isVisible([850, 100, 80, 30], window: window))
        XCTAssertFalse(isVisible([950, 100, 80, 30], window: window))
        XCTAssertFalse(isVisible([500, 350, 0, 30], window: window))
    }

    func testSheetFramesContributeToVisibilityAndUnionBounds() {
        let window = [100.0, 100.0, 400.0, 300.0]
        let sheet = [50.0, 130.0, 600.0, 360.0]
        let sheetOnlyControl = [510.0, 430.0, 80.0, 28.0]
        XCTAssertFalse(isVisible(sheetOnlyControl, window: window))
        XCTAssertTrue(isVisibleInFrames(sheetOnlyControl, frames: [window, sheet]))
        XCTAssertEqual(unionRects([window, sheet]), [50.0, 100.0, 600.0, 390.0])
        XCTAssertEqual(unionRects([window]), window)
        XCTAssertEqual(unionRects([]), [])
    }

    func testPartialTreeFlagIsOptionalOnTheWire() throws {
        var dump = Dump(viewport: [1, 1], docSize: [1, 1], title: "", app: "Fixture", origin: [0, 0], elements: [])
        let original = try JSONEncoder().encode(dump)
        XCTAssertNil(try JSONDecoder().decode(Dump.self, from: original).partialTree)
        XCTAssertFalse(String(decoding: original, as: UTF8.self).contains("_grounder_partial_tree"))
        dump.partialTree = true
        let data = try JSONEncoder().encode(dump)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertEqual(json["_grounder_partial_tree"] as? Bool, true)
    }

    func testDumpJSONUsesRecordFieldNames() throws {
        let el = DumpElement(id: 1, role: "button", text: "OK", context: "", tag: "AXButton", box: [0, 0, 1, 1],
                             absBox: [1, 2, 3, 4], inViewport: true, enabled: true)
        let data = try JSONEncoder().encode(Dump(viewport: [800, 600], docSize: [800, 600], title: "T", app: "Notes",
                                                         origin: [10, 20], elements: [el]))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        XCTAssertNotNil(json["doc_size"])
        XCTAssertEqual(json["app"] as? String, "Notes")
        XCTAssertEqual(json["origin"] as? [Double], [10, 20])
        let first = try XCTUnwrap((json["elements"] as? [[String: Any]])?.first)
        XCTAssertEqual(first["abs_box"] as? [Double], [1, 2, 3, 4])
        XCTAssertEqual(first["source"] as? String, "ax")
        XCTAssertEqual(first["in_viewport"] as? Bool, true)
        XCTAssertNotNil((first as NSDictionary)["visible_text"])
        XCTAssertNotNil((first as NSDictionary)["nonvisual_text"])
    }

    func testCollectionCards() {
        let window = [0.0, 0.0, 1000.0, 800.0]
        let card = [100.0, 100.0, 300.0, 200.0]
        XCTAssertTrue(isCollectionCard(axRole: "AXGroup", actions: [], inCollection: true, insideCard: false,
                                       text: "Mac essentials", rect: card, window: window))
        // Outside a collection, nested in a kept card, without text, tiny, or a whole region: not a card.
        XCTAssertFalse(isCollectionCard(axRole: "AXGroup", actions: [], inCollection: false, insideCard: false,
                                        text: "Mac essentials", rect: card, window: window))
        XCTAssertFalse(isCollectionCard(axRole: "AXGroup", actions: [], inCollection: true, insideCard: true,
                                        text: "Mac essentials", rect: card, window: window))
        XCTAssertFalse(isCollectionCard(axRole: "AXGroup", actions: [], inCollection: true, insideCard: false,
                                        text: " ", rect: card, window: window))
        XCTAssertFalse(isCollectionCard(axRole: "AXGroup", actions: [], inCollection: true, insideCard: false,
                                        text: "x", rect: [0, 0, 20, 20], window: window))
        XCTAssertFalse(isCollectionCard(axRole: "AXGroup", actions: [], inCollection: true, insideCard: false,
                                        text: "x", rect: [0, 0, 900, 700], window: window))
        XCTAssertFalse(isCollectionCard(axRole: "AXStaticText", actions: [], inCollection: true, insideCard: false,
                                        text: "x", rect: card, window: window))
    }

    func testCollectionRowsAreTargetsEvenWithoutAdvertisedActions() {
        XCTAssertTrue(isCollectionRow(axRole: "AXRow", inCollection: true, text: "alpha.txt", rect: [0, 0, 500, 22]))
        XCTAssertFalse(isCollectionRow(axRole: "AXRow", inCollection: false, text: "alpha.txt", rect: [0, 0, 500, 22]))
        XCTAssertFalse(isCollectionRow(axRole: "AXRow", inCollection: true, text: " ", rect: [0, 0, 500, 22]))
        XCTAssertFalse(isCollectionRow(axRole: "AXCell", inCollection: true, text: "alpha.txt", rect: [0, 0, 500, 22]))
    }

    func testNonEditingCollectionTextUsesInlineEditorEntry() {
        XCTAssertEqual(textEditEntryPlan(axRole: "AXTextField", focusedWithin: false, acceptsAXFocus: false, insideCollection: true),
                       .inlineCollectionEditor)
        XCTAssertEqual(textEditEntryPlan(axRole: "AXTextField", focusedWithin: true, acceptsAXFocus: false, insideCollection: true),
                       .alreadyEditing)
        XCTAssertEqual(textEditEntryPlan(axRole: "AXTextField", focusedWithin: false, acceptsAXFocus: true, insideCollection: true),
                       .clickControlThenKeyboard)
        XCTAssertEqual(textEditEntryPlan(axRole: "AXStaticText", focusedWithin: false, acceptsAXFocus: false, insideCollection: true),
                       .unavailable)
    }

    func testInlineEditorCandidateRequiresTargetGeometryAndInitialValue() {
        let target = [430.0, 193.0, 99.0, 18.0]
        let editor = [430.0, 193.0, 95.0, 16.0]
        XCTAssertTrue(inlineEditorCandidateMatches(targetFrame: target, editorFrame: editor,
                                                   initialValue: "comet-draft.txt", editorValue: "comet-draft.txt"))
        XCTAssertFalse(inlineEditorCandidateMatches(targetFrame: target, editorFrame: editor,
                                                    initialValue: "comet-draft.txt", editorValue: "other.txt"))
        XCTAssertFalse(inlineEditorCandidateMatches(targetFrame: target, editorFrame: [700.0, 300.0, 95.0, 16.0],
                                                    initialValue: "comet-draft.txt", editorValue: "comet-draft.txt"))
        XCTAssertTrue(inlineEditorCandidateMatches(targetFrame: target, editorFrame: editor,
                                                   initialValue: "", editorValue: ""))
        XCTAssertTrue(inlineEditorCandidateMatches(targetFrame: [409.0, 173.0, 64.0, 64.0],
                                                    editorFrame: [397.0, 244.0, 89.0, 15.0],
                                                    initialValue: "comet-draft.txt", editorValue: "comet-draft.txt"))
    }

    func testSecureTextRoleOrSubrole() {
        XCTAssertTrue(isSecureTextRole("AXSecureTextField", subrole: nil))
        XCTAssertTrue(isSecureTextRole("AXTextField", subrole: "AXSecureTextField"))
        XCTAssertFalse(isSecureTextRole("AXTextField", subrole: nil))
    }

    func testCheckedStateAndCappedValues() {
        XCTAssertEqual(checkedState(0), .off)
        XCTAssertEqual(checkedState(1), .on)
        XCTAssertEqual(checkedState(2), .mixed)
        XCTAssertNil(checkedState(3))
        XCTAssertEqual(checkedState(2)?.jsonValue, .string("mixed"))
        XCTAssertEqual(cappedValue(String(repeating: "x", count: 250))?.count, 200)
        XCTAssertEqual(cappedValue("line one\nline two"), "line one\nline two")
    }

    func testFallbackRowKeysAndColumnIDs() {
        XCTAssertEqual(fallbackRowKey(firstText: "alpha.txt", index: 0), "alpha.txt@1")
        XCTAssertEqual(fallbackRowKey(firstText: " ", index: 3), "row-4")
        XCTAssertEqual(columnID("Grand Total (Base)", index: 0), "grand-total-base")
        XCTAssertEqual(columnID("", index: 2), "column-3")
        XCTAssertEqual(uniqueColumnIDs(["Name", "Name", ""]), ["name", "name-2", "column-3"])
    }

    func testParseNumberUnit() {
        XCTAssertEqual(parseNumberUnit("$1,234.50").value, 1234.5)
        XCTAssertEqual(parseNumberUnit("$1,234.50").unit, "$")
        XCTAssertEqual(parseNumberUnit("42%").unit, "%")
        XCTAssertEqual(parseNumberUnit("2 MB").value, 2)
        XCTAssertEqual(parseNumberUnit("2 MB").unit, "MB")
        XCTAssertNil(parseNumberUnit("2 MB yesterday").value)
        XCTAssertNil(parseNumberUnit("not a number").value)
    }

    func testCollectionJSONUsesPythonFieldNames() throws {
        let row = DumpRow(key: "root", keyQuality: "source_id", cells: [
            DumpCell(column: "name", text: "alpha", state: ["checked": .bool(true)], ref: 3),
        ], actions: [3], depth: 1, parentKey: "parent", selected: true, expanded: false, unvisited: 2)
        let collection = DumpCollection(id: "mac-1", kind: "table", columns: [DumpColumn(id: "name", label: "Name")],
                                        rows: [row], coverage: ["seen": .number(1), "total": .null, "complete": .bool(false)])
        let data = try JSONEncoder().encode(Dump(viewport: [800, 600], docSize: [800, 600], title: "T", app: "Finder",
                                                 origin: [0, 0], elements: [], collections: [collection]))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
        let firstCollection = try XCTUnwrap((json["collections"] as? [[String: Any]])?.first)
        let firstRow = try XCTUnwrap((firstCollection["rows"] as? [[String: Any]])?.first)
        XCTAssertEqual(firstRow["key_quality"] as? String, "source_id")
        XCTAssertEqual(firstRow["parent_key"] as? String, "parent")
        XCTAssertEqual(firstRow["unvisited"] as? Int, 2)
        let coverage = try XCTUnwrap(firstCollection["coverage"] as? [String: Any])
        XCTAssertTrue(coverage["total"] is NSNull)
    }
}

final class CacheValidationLogicTests: XCTestCase {
    func testCacheableOwnTextRejectsBorrowedAndCollectionContexts() {
        XCTAssertTrue(cacheableOwnText(ownText: "Save", inCollectionContext: false))
        // Cleared or absent own label: no cache hit, so recycled rows and empty-label controls re-walk.
        XCTAssertFalse(cacheableOwnText(ownText: "", inCollectionContext: false))
        XCTAssertFalse(cacheableOwnText(ownText: "Save", inCollectionContext: true))
        XCTAssertFalse(cacheableOwnText(ownText: "secret", inCollectionContext: false, secure: true))
    }

    func testCachedTextMatchesIsExactWithNoEmptyEscape() {
        XCTAssertTrue(cachedTextMatches(freshText: "Save", recordedText: "Save"))
        XCTAssertFalse(cachedTextMatches(freshText: "", recordedText: "Save"))
        XCTAssertFalse(cachedTextMatches(freshText: "Save As", recordedText: "Save"))
    }

    func testWindowDriftSignals() {
        let frame: [Double] = [0, 0, 800, 600]
        XCTAssertFalse(windowDrifted(openBefore: true, openAfter: true, titleBefore: "W", titleAfter: "W",
                                     focusLost: false, windowCountBefore: 1, windowCountAfter: 1,
                                     sheetCountBefore: 0, sheetCountAfter: 0, frameBefore: frame, frameAfter: frame))
        // A new window or a modal sheet is drift even when the target window itself is unchanged.
        XCTAssertTrue(windowDrifted(openBefore: true, openAfter: true, titleBefore: "W", titleAfter: "W",
                                    focusLost: false, windowCountBefore: 1, windowCountAfter: 2,
                                    sheetCountBefore: 0, sheetCountAfter: 0, frameBefore: frame, frameAfter: frame))
        XCTAssertTrue(windowDrifted(openBefore: true, openAfter: true, titleBefore: "W", titleAfter: "W",
                                    focusLost: false, windowCountBefore: 1, windowCountAfter: 1,
                                    sheetCountBefore: 0, sheetCountAfter: 1, frameBefore: frame, frameAfter: frame))
        XCTAssertTrue(windowDrifted(openBefore: true, openAfter: true, titleBefore: "W", titleAfter: "W",
                                    focusLost: false, windowCountBefore: 1, windowCountAfter: 1,
                                    sheetCountBefore: 0, sheetCountAfter: 0, frameBefore: frame,
                                    frameAfter: [1, 0, 800, 600]))
    }

    func testCachedEnabledDecision() {
        // Missing AXEnabled means enabled, matching walker extraction.
        XCTAssertEqual(cachedEnabledDecision(current: nil, recorded: true, requireEnabled: true), .proceed)
        XCTAssertEqual(cachedEnabledDecision(current: false, recorded: true, requireEnabled: true), .failDisabled)
        XCTAssertEqual(cachedEnabledDecision(current: true, recorded: false, requireEnabled: true), .rejectMismatch)
        XCTAssertEqual(cachedEnabledDecision(current: false, recorded: false, requireEnabled: false), .proceed)
    }
}


final class CacheValidationAttributeTests: XCTestCase {
    func testValidationNamesIncludeIdentifierAndIdentitySet() {
        // Regression: a missing AXIdentifier made every identified element miss the cache and let
        // nil->non-nil identifier drift pass validation.
        XCTAssertTrue(cacheValidationAttributeNames.contains("AXIdentifier"))
        for required in ["AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXPosition", "AXSize", "AXEnabled", "AXWindow"] {
            XCTAssertTrue(cacheValidationAttributeNames.contains(required), required)
        }
        XCTAssertEqual(Set(cacheValidationAttributeNames).count, cacheValidationAttributeNames.count, "no duplicate fetches")
    }
}

final class SliderValueTextTests: XCTestCase {
    func testRangeIsShownWithCompactNumbers() {
        XCTAssertEqual(sliderValueText(value: 0.5, min: 0, max: 1), "0.5 (min 0, max 1)")
        XCTAssertEqual(sliderValueText(value: 50, min: 0, max: 100), "50 (min 0, max 100)")
        XCTAssertEqual(sliderValueText(value: 0.33333, min: 0, max: 1), "0.333 (min 0, max 1)")
    }

    func testEndLabelsFollowTheirNumbers() {
        XCTAssertEqual(sliderValueText(value: 1, min: 1, max: 6, minLabel: "Long", maxLabel: "Short"),
                       "1 (min 1 = Long, max 6 = Short)")
        XCTAssertEqual(sliderValueText(value: 7, min: 0, max: 7, minLabel: "Off", maxLabel: nil), "7 (min 0 = Off, max 7)")
    }

    func testEndLabelsComeFromZeroAndHundredPercentEntries() {
        let entries: [(label: String, value: String)] = [("Off", "0%"), ("Slow", "14%"), ("Fast", "100%")]
        let ends = sliderEndLabels(entries)
        XCTAssertEqual(ends.0, "Off")
        XCTAssertEqual(ends.1, "Fast")
        let none = sliderEndLabels([("Volume", "50"), ("", "0%")])
        XCTAssertNil(none.0)
        XCTAssertNil(none.1)
    }

    func testMissingRangeOrValue() {
        XCTAssertEqual(sliderValueText(value: 3, min: nil, max: 10), "3")
        XCTAssertNil(sliderValueText(value: nil, min: 0, max: 1))
        XCTAssertNil(sliderValueText(value: .nan, min: 0, max: 1))
    }
}
