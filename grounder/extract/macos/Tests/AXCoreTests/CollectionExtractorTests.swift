import XCTest
@testable import AXCore

/// In-memory fake modelling a fixture-like tree: a scroll area containing a table of 50 rows x 2
/// columns with a header, plus an outline with disclosure triangles and a secure field.
final class FakeNode {
    var attrs: [String: Any] = [:]
    init(_ attrs: [String: Any]) { self.attrs = attrs }
}

final class FakeProvider: AXNodeProvider {
    var batchedReads = 0
    var batchedAttributes = 0

    func batchRead(_ node: AnyObject, names: [String]) -> [String: Any] {
        batchedReads += 1
        batchedAttributes += names.count
        guard let fake = node as? FakeNode else { return [:] }
        var out: [String: Any] = [:]
        for name in names {
            if let value = fake.attrs[name] { out[name] = value }
        }
        return out
    }

    func nodeEquals(_ a: AnyObject, _ b: AnyObject) -> Bool { a === b }
    func nodeHash(_ node: AnyObject) -> Int { ObjectIdentifier(node).hashValue }
    func isNode(_ value: Any) -> Bool { value is FakeNode }
}

private func fakeStatic(_ text: String, position: [Double] = [0, 0], size: [Double] = [80, 20]) -> FakeNode {
    FakeNode(["AXRole": "AXStaticText", "AXValue": text, "AXChildren": [AnyObject]()])
}

/// A table row whose cells contain a static text (col 0) and a checkbox (col 1).
private func fakeRow(_ index: Int) -> FakeNode {
    let label = fakeStatic("Row \(index) label")
    let textCell = FakeNode(["AXRole": "AXCell", "AXChildren": [label]])
    let checkbox = FakeNode(["AXRole": "AXCheckBox", "AXValue": NSNumber(value: index % 2),
                             "AXChildren": [AnyObject]()])
    let toggleCell = FakeNode(["AXRole": "AXCell", "AXChildren": [checkbox]])
    return FakeNode(["AXRole": "AXRow", "AXIdentifier": "row-\(index)",
                     "AXChildren": [textCell, toggleCell]])
}

private func fixtureTable(rowCount: Int = 50) -> (scrollArea: FakeNode, table: FakeNode) {
    let rows = (0..<rowCount).map(fakeRow)
    let header = FakeNode(["AXRole": "AXButton", "AXTitle": "Name", "AXChildren": [AnyObject]()])
    let column = FakeNode(["AXRole": "AXColumn", "AXHeader": header, "AXChildren": [AnyObject]()])
    let scrollbar = FakeNode(["AXRole": "AXScrollBar", "AXOrientation": "AXVerticalOrientation",
                              "AXChildren": [AnyObject]()])
    let scrollArea = FakeNode(["AXRole": "AXScrollArea", "AXChildren": [AnyObject]()])
    let table = FakeNode([
        "AXRole": "AXTable", "AXTitle": "Fixture table",
        "AXRows": rows, "AXColumns": [column], "AXSelectedRows": [rows[1]],
        "AXChildren": rows + [column],
    ])
    scrollArea.attrs["AXChildren"] = [table, scrollbar]
    table.attrs["AXParent"] = scrollArea
    return (scrollArea, table)
}

final class CollectionExtractorTests: XCTestCase {
    private func makeExtractor(_ provider: FakeProvider, deadline seconds: TimeInterval = 30) -> CollectionExtractor {
        CollectionExtractor(provider: provider, deadline: Date().addingTimeInterval(seconds), rowLimit: 500)
    }

    func testTableExtractionMatchesGoldenStructure() {
        let provider = FakeProvider()
        let (_, table) = fixtureTable()
        let extractor = makeExtractor(provider)
        let collection = extractor.extract(table, axRole: "AXTable", index: 0)
        XCTAssertNotNil(collection)
        guard let collection else { return }
        // Pre-refactor axdump semantics (verified byte-identical live on GrounderFixture): 1-based
        // "mac-N" ids and the container's own AXTitle/AXDescription as the collection label.
        XCTAssertEqual(collection.id, "mac-1")
        XCTAssertEqual(collection.kind, "table")
        XCTAssertEqual(collection.label, "Fixture table")
        XCTAssertEqual(collection.rows.count, 50)
        XCTAssertEqual(collection.columns.count, 2)
        XCTAssertEqual(collection.columns[0].label, "Name")
        // Rows keyed by source identifier, checked state surfaced from the checkbox value.
        XCTAssertEqual(collection.rows[0].key, "row-0")
        XCTAssertEqual(collection.rows[0].keyQuality, "source_id")
        XCTAssertEqual(collection.rows[0].cells[0].text, "Row 0 label")
        XCTAssertEqual(collection.rows[0].cells[1].state["checked"], .bool(false))
        XCTAssertEqual(collection.rows[1].cells[1].state["checked"], .bool(true))
        // Row 1 is in AXSelectedRows.
        XCTAssertEqual(collection.rows[1].selected, true)
        // Original semantics: when AXSelectedRows is non-empty every row reports explicit membership.
        XCTAssertEqual(collection.rows[0].selected, false)
        // Coverage: full AXRows read with no truncation.
        XCTAssertEqual(collection.coverage["seen"], .number(50))
        XCTAssertEqual(collection.coverage["total"], .number(50))
        XCTAssertEqual(collection.coverage["complete"], .bool(true))
    }

    func testIPCBudgetStaysUnderCeiling() {
        let provider = FakeProvider()
        let (_, table) = fixtureTable()
        let extractor = makeExtractor(provider)
        _ = extractor.extract(table, axRole: "AXTable", index: 0)
        // 50 rows: each row pays one batched cache fill plus one for each cell and the static text /
        // checkbox inside, plus at most one lazy AXValue merge per leaf. Before the batched rewrite the
        // same walk cost roughly 40-60 single reads per row (2,000-3,000 total); the budget below is
        // the regression ceiling for the batched implementation.
        XCTAssertLessThanOrEqual(provider.batchedReads, 420,
                                 "extraction IPCs regressed: \(provider.batchedReads) batched reads")
    }

    func testNilValueIsNotRefetched() {
        let provider = FakeProvider()
        let cell = FakeNode(["AXRole": "AXStaticText", "AXChildren": [AnyObject]()]) // no AXValue at all
        let extractor = makeExtractor(provider)
        _ = extractor.controlState(cell)
        let readsAfterFirst = provider.batchedReads
        _ = extractor.controlState(cell)
        XCTAssertEqual(provider.batchedReads, readsAfterFirst, "nil AXValue must never be refetched")
    }

    func testSecureValueNeverRead() {
        let provider = FakeProvider()
        let secure = FakeNode(["AXRole": "AXSecureTextField", "AXValue": "secret",
                               "AXChildren": [AnyObject]()])
        let cell = FakeNode(["AXRole": "AXCell", "AXChildren": [secure]])
        let row = FakeNode(["AXRole": "AXRow", "AXChildren": [cell]])
        let table = FakeNode(["AXRole": "AXTable", "AXRows": [row], "AXChildren": [row]])
        let extractor = makeExtractor(provider)
        let collection = extractor.extract(table, axRole: "AXTable", index: 0)
        XCTAssertNotNil(collection)
        XCTAssertEqual(collection?.rows[0].cells[0].text ?? "x", "", "secure value must never surface")
    }

    func testVerticalScrollbarDetectedInDescendants() {
        let provider = FakeProvider()
        let (scrollArea, _) = fixtureTable()
        let extractor = makeExtractor(provider)
        XCTAssertTrue(extractor.hasVerticalScrollbar(scrollArea))
    }

    func testControlStateValueGatingSkipsValuelessRoles() {
        let provider = FakeProvider()
        // A plain button never reads AXValue through controlState.
        let button = FakeNode(["AXRole": "AXButton", "AXChildren": [AnyObject]()])
        let extractor = makeExtractor(provider)
        _ = extractor.controlState(button)
        // one batched cache fill, no lazy value merge
        XCTAssertEqual(provider.batchedReads, 1)
        // A checkbox does merge its value.
        let box = FakeNode(["AXRole": "AXCheckBox", "AXValue": NSNumber(value: 1), "AXChildren": [AnyObject]()])
        let state = extractor.controlState(box)
        XCTAssertEqual(state["checked"], .bool(true))
    }
}

extension CollectionExtractorTests {
    /// Regression: base axdump resolved element-valued AXValue references when extracting cell
    /// text (Notes exposes note cells this way). A cell whose only text lives behind an
    /// element-valued AXValue must resolve to the referenced element's title/value, matching base.
    func testCellTextResolvesElementValuedAXValue() {
        let provider = FakeProvider()
        let inner = FakeNode(["AXRole": "AXStaticText", "AXValue": "referenced note text",
                              "AXChildren": [AnyObject]()])
        let cell = FakeNode(["AXRole": "AXCell", "AXValue": inner, "AXChildren": [AnyObject]()])
        let row = FakeNode(["AXRole": "AXRow", "AXChildren": [cell]])
        let table = FakeNode(["AXRole": "AXTable", "AXRows": [row], "AXChildren": [row]])
        let extractor = makeExtractor(provider)
        let collection = extractor.extract(table, axRole: "AXTable", index: 0)
        XCTAssertEqual(collection?.rows[0].cells[0].text, "referenced note text")
    }

    /// Regression: a static text element whose AXValue is an element reference resolves through
    /// the reference, exactly as base valueString did; scalar AXValue still wins over AXTitle.
    func testStaticTextElementValuedAndScalarPrecedence() {
        let provider = FakeProvider()
        let target = FakeNode(["AXRole": "AXStaticText", "AXTitle": "via reference",
                               "AXChildren": [AnyObject]()])
        let leafRef = FakeNode(["AXRole": "AXStaticText", "AXValue": target, "AXChildren": [AnyObject]()])
        let leafScalar = FakeNode(["AXRole": "AXStaticText", "AXValue": "scalar wins",
                                   "AXTitle": "title loses", "AXChildren": [AnyObject]()])
        // nested 3 levels inside the cell, matching Notes interior structure
        let group2 = FakeNode(["AXRole": "AXGroup", "AXChildren": [leafRef, leafScalar]])
        let group1 = FakeNode(["AXRole": "AXGroup", "AXChildren": [group2]])
        let cell = FakeNode(["AXRole": "AXCell", "AXChildren": [group1]])
        let extractor = makeExtractor(provider)
        XCTAssertEqual(extractor.cellText(cell), "via reference scalar wins")
    }

    func testNonElementReferenceValuesAreNotResolvedAsNodes() {
        let provider = FakeProvider()
        let extractor = makeExtractor(provider)
        // An array (or other non-node CF value) in AXValue must not be treated as an element reference.
        let arrayValued = ["AXValue": [FakeNode(["AXRole": "AXStaticText", "AXTitle": "x"])]] as [String: Any]
        XCTAssertNil(extractor.resolvedValueString(arrayValued, "AXValue"))
        // Base semantics: the referenced element's AXTitle, else its AXValue only when it is a string.
        let numericTarget = FakeNode(["AXRole": "AXStaticText", "AXValue": NSNumber(value: 3)])
        XCTAssertNil(extractor.resolvedValueString(["AXValue": numericTarget], "AXValue"))
        let titled = FakeNode(["AXRole": "AXStaticText", "AXTitle": "Ref title", "AXValue": "v"])
        XCTAssertEqual(extractor.resolvedValueString(["AXValue": titled], "AXValue"), "Ref title")
    }

    func testHashCollidingNodesEachReadTheirOwnValue() {
        final class CollidingProvider: AXNodeProvider {
            let inner = FakeProvider()
            func batchRead(_ node: AnyObject, names: [String]) -> [String: Any] { inner.batchRead(node, names: names) }
            func nodeEquals(_ a: AnyObject, _ b: AnyObject) -> Bool { a === b }
            func nodeHash(_ node: AnyObject) -> Int { 7 }  // every node collides
            func isNode(_ value: Any) -> Bool { value is FakeNode }
        }
        let provider = CollidingProvider()
        let extractor = CollectionExtractor(provider: provider, deadline: Date().addingTimeInterval(30), rowLimit: 500)
        let first = FakeNode(["AXRole": "AXStaticText", "AXValue": "first text", "AXChildren": [AnyObject]()])
        let second = FakeNode(["AXRole": "AXStaticText", "AXValue": "second text", "AXChildren": [AnyObject]()])
        XCTAssertEqual(extractor.staticTextPartsOf(first), ["first text"])
        XCTAssertEqual(extractor.staticTextPartsOf(second), ["second text"])
        XCTAssertEqual(extractor.staticTextPartsOf(first), ["first text"])
    }
}
