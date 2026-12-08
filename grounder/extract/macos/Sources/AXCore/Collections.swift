/// Provider-independent collection extraction.
///
/// The extraction logic is generic over an `AXNodeProvider` so the exact same code that walks live
/// AXUIElements in production can be driven by an in-memory fake tree in tests. Providers normalize
/// attribute values into Swift types: String, NSNumber, node references (AnyObject), arrays of nodes
/// ([AnyObject]) and position/size as [Double] pairs. Frames are never exposed as AXValue here.
import Foundation

public protocol AXNodeProvider: AnyObject {
    /// One logical batched read of the named attributes; missing attributes are simply absent.
    func batchRead(_ node: AnyObject, names: [String]) -> [String: Any]
    func nodeEquals(_ a: AnyObject, _ b: AnyObject) -> Bool
    func nodeHash(_ node: AnyObject) -> Int
    /// True only for values that are themselves AX nodes (an AXUIElement in production); arrays,
    /// AXValue geometry and other CF values must never be treated as nodes.
    func isNode(_ value: Any) -> Bool
}

public enum NodeAttrs {
    public static func string(_ attrs: [String: Any], _ name: String) -> String? { attrs[name] as? String }

    public static func number(_ attrs: [String: Any], _ name: String) -> NSNumber? { attrs[name] as? NSNumber }

    public static func bool(_ attrs: [String: Any], _ name: String) -> Bool? { number(attrs, name)?.boolValue }

    public static func intValue(_ attrs: [String: Any], _ name: String) -> Int? {
        if let value = number(attrs, name) { return value.intValue }
        if let value = string(attrs, name) { return Int(value) }
        return nil
    }

    public static func node(_ attrs: [String: Any], _ name: String) -> AnyObject? { attrs[name] as? AnyObject }

    public static func nodes(_ attrs: [String: Any], _ name: String) -> [AnyObject] {
        (attrs[name] as? [AnyObject]) ?? []
    }

    public static func children(_ attrs: [String: Any]) -> [AnyObject] { nodes(attrs, "AXChildren") }

    /// Scalar string conversion: plain strings, attributed strings and numbers. Element references
    /// are resolved by CollectionExtractor.resolvedValueString, which needs provider access.
    public static func valueString(_ attrs: [String: Any], _ name: String) -> String? {
        guard let raw = attrs[name] else { return nil }
        if let value = raw as? String { return value }
        if let value = raw as? NSAttributedString { return value.string }
        if let value = raw as? NSNumber { return value.stringValue }
        return nil
    }

    /// [x, y, w, h] combined from normalized position [x, y] and size [w, h] pairs.
    public static func frame(_ attrs: [String: Any]) -> [Double]? {
        guard let position = attrs["AXPosition"] as? [Double], position.count == 2,
              let size = attrs["AXSize"] as? [Double], size.count == 2 else { return nil }
        return [position[0], position[1], size[0], size[1]]
    }
}

/// The attribute set read for nodes that were not already covered by the walker's batched reads.
/// AXValue is deliberately absent: it is merged lazily, per non-secure element, at most once.
public let collectionNodeAttributeNames = [
    "AXSelected", "AXExpanded", "AXDisclosing", "AXIdentifier",
    "AXDisclosureLevel", "AXDisclosedByRow", "AXOrientation", "AXHeader",
    "AXChildren", "AXRole", "AXSubrole", "AXTitle", "AXDescription",
    "AXPosition", "AXSize",
]

/// Roles whose control state can include a value read; everything else provably never surfaces one,
/// so the lazy AXValue merge is skipped for it.
public func roleReadsValue(_ role: String) -> Bool {
    ["AXCheckBox", "AXRadioButton", "AXDisclosureTriangle",
     "AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXPopUpButton"].contains(role)
}

public final class CollectionExtractor {
    public let provider: AXNodeProvider
    public let deadline: Date
    public let rowLimit: Int
    /// Flat element ref lookup supplied by the host (the walker's element index in production).
    public var flatID: (AnyObject) -> Int?
    /// Batched attribute cache keyed by provider hash; collisions are verified with nodeEquals.
    public var cache: [Int: (node: AnyObject, attrs: [String: Any])] = [:]
    /// Marker stored in a node's own verified cache entry once its AXValue was fetched (or attempted),
    /// so a nil value is never refetched. Keyed per entry, never by bare hash: distinct AXUIElements can
    /// share a CFHash, and a hash-only set made colliding nodes silently skip their value read.
    static let valueFetchedMarker = "__value_fetched"

    public init(provider: AXNodeProvider, deadline: Date, rowLimit: Int,
                flatID: @escaping (AnyObject) -> Int? = { _ in nil }) {
        self.provider = provider
        self.deadline = deadline
        self.rowLimit = rowLimit
        self.flatID = flatID
    }

    public func seed(_ node: AnyObject, attrs: [String: Any]) {
        cache[provider.nodeHash(node)] = (node, attrs)
    }

    func cached(_ node: AnyObject) -> [String: Any]? {
        guard let entry = cache[provider.nodeHash(node)], provider.nodeEquals(entry.node, node) else { return nil }
        return entry.attrs
    }

    /// Batched attributes for one node, cached for the whole extraction.
    public func attrsOf(_ node: AnyObject) -> [String: Any] {
        if let hit = cached(node) { return hit }
        let attrs = provider.batchRead(node, names: collectionNodeAttributeNames)
        cache[provider.nodeHash(node)] = (node, attrs)
        return attrs
    }

    /// Full base valueString semantics: scalars plus one-level resolution of element-valued
    /// attributes through the referenced element's AXTitle or AXValue.
    public func resolvedValueString(_ attrs: [String: Any], _ name: String) -> String? {
        guard let raw = attrs[name] else { return nil }
        if let value = raw as? String { return value }
        if let value = raw as? NSAttributedString { return value.string }
        if let value = raw as? NSNumber { return value.stringValue }
        if provider.isNode(raw) {
            // Base axdump: string(title) ?? string(value) on the referenced element, one level deep.
            let element = raw as AnyObject
            if let title = NodeAttrs.string(attrsOf(element), "AXTitle") { return title }
            return NodeAttrs.string(valueMergedAttrs(element), "AXValue")
        }
        return nil
    }

    func isSecure(_ attrs: [String: Any]) -> Bool {
        isSecureTextRole(NodeAttrs.string(attrs, "AXRole"), subrole: NodeAttrs.string(attrs, "AXSubrole"))
    }

    /// attrsOf plus AXValue, merged at most once per element and never for secure roles.
    public func valueMergedAttrs(_ node: AnyObject) -> [String: Any] {
        var base = attrsOf(node)
        if base["AXValue"] != nil || base[Self.valueFetchedMarker] != nil || isSecure(base) { return base }
        let merged = provider.batchRead(node, names: ["AXValue"])
        if let raw = merged["AXValue"] { base["AXValue"] = raw }
        base[Self.valueFetchedMarker] = true
        cache[provider.nodeHash(node)] = (node, base)
        return base
    }

    func same(_ a: AnyObject, _ b: AnyObject) -> Bool { provider.nodeEquals(a, b) }

    // MARK: static text and labels

    func staticTextPartsOf(_ node: AnyObject, depth: Int = 0) -> [String] {
        if depth > 4 { return [] }
        let base = attrsOf(node)
        if isSecure(base) { return [] }
        if NodeAttrs.string(base, "AXRole") == "AXStaticText" {
            let attrs = valueMergedAttrs(node)
            guard let text = resolvedValueString(attrs, "AXValue") ?? NodeAttrs.string(attrs, "AXTitle"), !text.isEmpty else { return [] }
            return [collapse(text, limit: maxTextChars)]
        }
        return NodeAttrs.children(base).flatMap { staticTextPartsOf($0, depth: depth + 1) }
    }

    func joinedStaticTextOf(_ node: AnyObject) -> String? {
        var seen = Set<String>()
        let parts = staticTextPartsOf(node).filter { seen.insert($0).inserted }
        return parts.isEmpty ? nil : collapse(parts.joined(separator: " "), limit: maxValueChars)
    }

    func labelOf(_ node: AnyObject) -> String {
        let base = attrsOf(node)
        let text = joinedStaticTextOf(node) ?? resolvedValueString(valueMergedAttrs(node), "AXValue") ?? NodeAttrs.string(base, "AXTitle")
            ?? NodeAttrs.string(base, "AXDescription") ?? ""
        return collapse(text, limit: maxTextChars)
    }

    func columnHeaderText(_ column: AnyObject) -> String? {
        guard let header = NodeAttrs.node(attrsOf(column), "AXHeader") else { return nil }
        let text = labelOf(header)
        return text.isEmpty ? nil : text
    }

    func columns(container: AnyObject, columnElements: [AnyObject], headerElements: [AnyObject], count: Int, axRole: String) -> [DumpColumn] {
        var labels: [String] = []
        for index in 0..<count {
            var label = ""
            if index < columnElements.count, let header = columnHeaderText(columnElements[index]) { label = header }
            if label.isEmpty, index < headerElements.count { label = labelOf(headerElements[index]) }
            if label.isEmpty, index < columnElements.count {
                label = collapse(NodeAttrs.string(attrsOf(columnElements[index]), "AXTitle") ?? "", limit: maxTextChars)
            }
            if label.isEmpty, count == 1 {
                let containerAttrs = attrsOf(container)
                label = collapse(NodeAttrs.string(containerAttrs, "AXTitle") ?? NodeAttrs.string(containerAttrs, "AXDescription") ?? "", limit: maxTextChars)
            }
            if label.isEmpty { label = count == 1 ? "Items" : "Column \(index + 1)" }
            labels.append(label)
        }
        return zip(uniqueColumnIDs(labels), labels).map { DumpColumn(id: $0.0, label: $0.1) }
    }

    // MARK: rows

    func isRowLike(_ node: AnyObject) -> Bool {
        let role = NodeAttrs.string(attrsOf(node), "AXRole") ?? ""
        return ["AXRow", "AXCell", "AXGroup", "AXUnknown", "AXStaticText"].contains(role)
    }

    func fallbackRows(_ container: AnyObject, axRole: String) -> [AnyObject] {
        let direct = NodeAttrs.children(attrsOf(container))
        if axRole == "AXBrowser" {
            let browserColumns = direct.filter { NodeAttrs.string(attrsOf($0), "AXRole") == "AXColumn" }
            if !browserColumns.isEmpty {
                return browserColumns.flatMap { NodeAttrs.children(attrsOf($0)).filter(isRowLike) }
            }
        }
        let rows = direct.filter { NodeAttrs.string(attrsOf($0), "AXRole") == "AXRow" }
        if !rows.isEmpty { return rows }
        guard ["AXList", "AXGrid", "AXCollection", "AXCollectionView", "AXBrowser", "AXBrowserColumn"].contains(axRole) else { return [] }
        return direct.filter { child in
            let role = NodeAttrs.string(attrsOf(child), "AXRole") ?? ""
            return !["AXScrollBar", "AXColumn", "AXButton", "AXPopUpButton", "AXTextField", "AXSearchField"].contains(role) && isRowLike(child)
        }
    }

    /// All the container-level list attributes in one batched read.
    public func containerLists(_ container: AnyObject) -> [String: Any] {
        provider.batchRead(container, names: ["AXSelectedRows", "AXRows", "AXVisibleRows", "AXColumns", "AXColumnHeaderUIElements"])
    }

    func rowCellElements(_ row: AnyObject, containerRole: String) -> [AnyObject] {
        if ["AXTable", "AXOutline"].contains(containerRole) {
            let rowChildren = NodeAttrs.children(attrsOf(row))
            let cells = rowChildren.filter { NodeAttrs.string(attrsOf($0), "AXRole") == "AXCell" }
            if !cells.isEmpty { return cells }
            let usable = rowChildren.filter { child in
                let role = NodeAttrs.string(attrsOf(child), "AXRole") ?? ""
                return role != "AXRow" && role != "AXDisclosureTriangle"
            }
            if !usable.isEmpty, usable.count > 1 { return usable }
        }
        return [row]
    }

    func descendantInputValue(_ node: AnyObject, depth: Int = 0) -> String? {
        if depth > 3 { return nil }
        let base = attrsOf(node)
        if isSecure(base) { return nil }
        let role = NodeAttrs.string(base, "AXRole") ?? ""
        if ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXPopUpButton"].contains(role),
           let value = resolvedValueString(valueMergedAttrs(node), "AXValue"), !value.isEmpty {
            return value
        }
        for child in NodeAttrs.children(base) {
            if let value = descendantInputValue(child, depth: depth + 1), !value.isEmpty { return value }
        }
        return nil
    }

    /// Cell text priority is static text, then an editable descendant value, then the cell's own
    /// AXValue and AXTitle. Secure values are skipped.
    func cellText(_ node: AnyObject) -> String {
        if let text = joinedStaticTextOf(node), !text.isEmpty { return collapse(text, limit: maxValueChars) }
        if let value = descendantInputValue(node), !value.isEmpty { return collapse(value, limit: maxValueChars) }
        let base = attrsOf(node)
        if !isSecure(base), let value = resolvedValueString(valueMergedAttrs(node), "AXValue"), !value.isEmpty {
            return collapse(value, limit: maxValueChars)
        }
        if let title = NodeAttrs.string(base, "AXTitle"), !title.isEmpty { return collapse(title, limit: maxValueChars) }
        return ""
    }

    func firstDisclosureTriangle(_ node: AnyObject, depth: Int = 0) -> AnyObject? {
        if depth > 3 { return nil }
        let base = attrsOf(node)
        if NodeAttrs.string(base, "AXRole") == "AXDisclosureTriangle" { return node }
        for child in NodeAttrs.children(base) {
            if let triangle = firstDisclosureTriangle(child, depth: depth + 1) { return triangle }
        }
        return nil
    }

    // MARK: state

    func checkedStateOf(_ attrs: [String: Any], axRole: String) -> JSONValue? {
        guard ["AXCheckBox", "AXRadioButton"].contains(axRole),
              let raw = NodeAttrs.intValue(attrs, "AXValue"),
              let state = checkedState(raw) else { return nil }
        return state.jsonValue
    }

    func expandedStateOf(_ attrs: [String: Any], axRole: String) -> Bool? {
        if let expanded = NodeAttrs.bool(attrs, "AXExpanded") { return expanded }
        if let disclosing = NodeAttrs.bool(attrs, "AXDisclosing") { return disclosing }
        guard axRole == "AXDisclosureTriangle" else { return nil }
        if let value = NodeAttrs.intValue(attrs, "AXValue") { return value == 1 }
        if let value = NodeAttrs.string(attrs, "AXValue")?.lowercased() {
            if ["1", "true", "expanded"].contains(value) { return true }
            if ["0", "false", "collapsed"].contains(value) { return false }
        }
        return nil
    }

    func popupSelectedTitleOf(_ node: AnyObject, depth: Int = 0) -> String? {
        guard depth <= 3 else { return nil }
        let base = attrsOf(node)
        let role = NodeAttrs.string(base, "AXRole") ?? ""
        if role.hasPrefix("AXMenuItem") {
            let marked = NodeAttrs.bool(base, "AXSelected") ?? ((NodeAttrs.intValue(valueMergedAttrs(node), "AXValue") ?? 0) == 1)
            if marked { return NodeAttrs.string(base, "AXTitle") ?? resolvedValueString(valueMergedAttrs(node), "AXValue") }
        }
        for child in NodeAttrs.children(base) {
            let childRole = NodeAttrs.string(attrsOf(child), "AXRole") ?? ""
            guard ["AXMenu", "AXMenuItem", "AXMenuItemRadio", "AXMenuItemCheckbox"].contains(childRole) || childRole.hasPrefix("AXMenuItem") else { continue }
            if let title = popupSelectedTitleOf(child, depth: depth + 1) { return title }
        }
        return nil
    }

    func elementStateValueOf(_ node: AnyObject, attrs: [String: Any], axRole: String, secure: Bool) -> String? {
        guard !secure else { return nil }
        if ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"].contains(axRole) {
            return cappedValue(resolvedValueString(attrs, "AXValue"))
        }
        if axRole == "AXPopUpButton" {
            return cappedValue(popupSelectedTitleOf(node) ?? resolvedValueString(attrs, "AXValue"))
        }
        return nil
    }

    public func controlState(_ node: AnyObject, depth: Int = 0) -> [String: JSONValue] {
        if depth > 3 { return [:] }
        let base = attrsOf(node)
        let axRole = NodeAttrs.string(base, "AXRole") ?? ""
        // Only roles whose state can involve AXValue pay for the lazy merge.
        let attrs = roleReadsValue(axRole) ? valueMergedAttrs(node) : base
        var state: [String: JSONValue] = [:]
        if let checked = checkedStateOf(attrs, axRole: axRole) { state["checked"] = checked }
        if let selected = NodeAttrs.bool(attrs, "AXSelected") { state["selected"] = .bool(selected) }
        if let expanded = expandedStateOf(attrs, axRole: axRole) { state["expanded"] = .bool(expanded) }
        if let value = elementStateValueOf(node, attrs: attrs, axRole: axRole, secure: isSecure(base)), !value.isEmpty {
            state["value"] = .string(value)
        }
        for child in NodeAttrs.children(base) {
            let childState = controlState(child, depth: depth + 1)
            for (key, value) in childState where state[key] == nil { state[key] = value }
        }
        return state
    }

    // MARK: refs

    func flatRef(_ node: AnyObject, depth: Int = 0) -> Int? {
        if let id = flatID(node) { return id }
        guard depth < 4 else { return nil }
        for child in NodeAttrs.children(attrsOf(node)) {
            if let id = flatRef(child, depth: depth + 1) { return id }
        }
        return nil
    }

    func flatRefs(in root: AnyObject, depth: Int = 0, seen: inout Set<Int>, out: inout [Int]) {
        if depth > 5 || Date() > deadline { return }
        if let id = flatID(root), seen.insert(id).inserted { out.append(id) }
        for child in NodeAttrs.children(attrsOf(root)) {
            flatRefs(in: child, depth: depth + 1, seen: &seen, out: &out)
        }
    }

    // MARK: scrollbar detection (descendant scan, unchanged semantics)

    func scrollbarIsVertical(_ node: AnyObject) -> Bool {
        let attrs = attrsOf(node)
        guard NodeAttrs.string(attrs, "AXRole") == "AXScrollBar" else { return false }
        let orientation = NodeAttrs.string(attrs, "AXOrientation") ?? ""
        if orientation == "AXVerticalOrientation" { return true }
        if let rect = NodeAttrs.frame(attrs), rect[3] > rect[2] { return true }
        return false
    }

    public func hasVerticalScrollbar(_ node: AnyObject, depth: Int = 0) -> Bool {
        if depth > 4 { return false }
        if scrollbarIsVertical(node) { return true }
        return NodeAttrs.children(attrsOf(node)).contains { hasVerticalScrollbar($0, depth: depth + 1) }
    }

    func kind(for axRole: String, columnCount: Int) -> String {
        switch axRole {
        case "AXTable", "AXOutline": return columnCount > 1 ? "table" : "list"
        case "AXGrid", "AXCollection", "AXCollectionView": return "cards"
        default: return "list"
        }
    }

    // MARK: row snapshots and extraction

    public struct RowSnap {
        public let node: AnyObject
        public let index: Int
        public let identifier: String?
        public let depth: Int?
        public let disclosedBy: AnyObject?
        public let selected: Bool?
        public let expanded: Bool?
        public let unvisited: Int?
        public let cellElements: [AnyObject]
        public let cellTexts: [String]
    }

    func snapshot(_ row: AnyObject, index: Int, containerRole: String, selectedRows: [AnyObject], allRows: [AnyObject]) -> RowSnap {
        let cellElements = rowCellElements(row, containerRole: containerRole)
        let cellTexts = cellElements.map(cellText)
        let rowAttrs = attrsOf(row)
        var selected = NodeAttrs.bool(rowAttrs, "AXSelected")
        if selected == nil, !selectedRows.isEmpty {
            selected = selectedRows.contains { same($0, row) }
        }
        var expanded = NodeAttrs.bool(rowAttrs, "AXExpanded")
        if expanded == nil, let triangle = firstDisclosureTriangle(row) {
            expanded = expandedStateOf(valueMergedAttrs(triangle), axRole: "AXDisclosureTriangle")
        }
        let childRows = NodeAttrs.children(rowAttrs).filter { NodeAttrs.string(attrsOf($0), "AXRole") == "AXRow" }
        let unreadChildRows = childRows.filter { child in !allRows.contains { same($0, child) } }
        let unvisited = expanded == false && !unreadChildRows.isEmpty ? unreadChildRows.count : nil
        return RowSnap(
            node: row, index: index,
            identifier: NodeAttrs.string(rowAttrs, "AXIdentifier"),
            depth: NodeAttrs.intValue(rowAttrs, "AXDisclosureLevel"),
            disclosedBy: NodeAttrs.node(rowAttrs, "AXDisclosedByRow"),
            selected: selected, expanded: expanded, unvisited: unvisited,
            cellElements: cellElements, cellTexts: cellTexts)
    }

    public func extract(_ container: AnyObject, axRole: String, index: Int) -> DumpCollection? {
        if Date() > deadline { return nil }
        if axRole == "AXBrowser", NodeAttrs.children(attrsOf(container)).contains(where: { NodeAttrs.string(attrsOf($0), "AXRole") == "AXColumn" }) {
            return nil
        }
        let lists = containerLists(container)
        let columnElements = NodeAttrs.nodes(lists, "AXColumns")
        let selectedRows = NodeAttrs.nodes(lists, "AXSelectedRows")
        let rowsAttr = NodeAttrs.nodes(lists, "AXRows")
        let visibleRows = NodeAttrs.nodes(lists, "AXVisibleRows")
        let rows: [AnyObject]
        let total: Int?
        let visibleOnly: Bool
        let visibleCount: Int
        if !rowsAttr.isEmpty {
            rows = rowsAttr; total = rowsAttr.count; visibleOnly = false; visibleCount = visibleRows.count
        } else if !visibleRows.isEmpty {
            rows = visibleRows; total = nil; visibleOnly = true; visibleCount = visibleRows.count
        } else {
            let fallback = fallbackRows(container, axRole: axRole)
            rows = fallback; total = fallback.isEmpty ? nil : fallback.count; visibleOnly = true; visibleCount = 0
        }
        guard !rows.isEmpty else { return nil }

        var snapshots: [RowSnap] = []
        var truncated = false
        for (position, row) in rows.enumerated() {
            if position >= rowLimit || Date() > deadline {
                truncated = true
                break
            }
            snapshots.append(snapshot(row, index: position, containerRole: axRole, selectedRows: selectedRows, allRows: rows))
        }
        guard !snapshots.isEmpty else { return nil }

        let maxRowCells = snapshots.map { $0.cellElements.count }.max() ?? 1
        let columnCount = max(columnElements.count, max(1, maxRowCells))
        let columns = columns(container: container, columnElements: columnElements,
                              headerElements: NodeAttrs.nodes(lists, "AXColumnHeaderUIElements"), count: columnCount, axRole: axRole)

        var usedKeys = Set<String>()
        var keys: [String] = []
        var qualities: [String] = []
        for snap in snapshots {
            var key = collapse(snap.identifier ?? "", limit: maxValueChars)
            var quality = "source_id"
            if key.isEmpty || usedKeys.contains(key) {
                key = fallbackRowKey(firstText: snap.cellTexts.first ?? "", index: snap.index)
                quality = "position"
            }
            while usedKeys.contains(key) { key += "-\(snap.index + 1)" }
            usedKeys.insert(key)
            keys.append(key)
            qualities.append(quality)
        }

        var keyByHash: [Int: (node: AnyObject, key: String)] = [:]
        for (snap, key) in zip(snapshots, keys) { keyByHash[provider.nodeHash(snap.node)] = (snap.node, key) }
        func keyFor(_ node: AnyObject) -> String? {
            guard let entry = keyByHash[provider.nodeHash(node)], same(entry.node, node) else { return nil }
            return entry.key
        }
        var parentKeys: [String?] = Array(repeating: nil, count: snapshots.count)
        for (index, snap) in snapshots.enumerated() {
            if let parent = snap.disclosedBy, let key = keyFor(parent) {
                parentKeys[index] = key
            } else if let depth = snap.depth, depth > 0, index > 0 {
                for prior in stride(from: index - 1, through: 0, by: -1) {
                    if snapshots[prior].depth == depth - 1 {
                        parentKeys[index] = keys[prior]
                        break
                    }
                }
            }
        }

        var rowsOut: [DumpRow] = []
        for (index, snap) in snapshots.enumerated() {
            var cells: [DumpCell] = []
            for columnIndex in 0..<columns.count {
                let cellElement = columnIndex < snap.cellElements.count ? snap.cellElements[columnIndex] : nil
                let text = cellElement == nil ? "" : snap.cellTexts[columnIndex]
                let parsed = parseNumberUnit(text)
                var state: [String: JSONValue] = [:]
                var ref: Int?
                if let cellElement {
                    state = controlState(cellElement)
                    ref = flatRef(cellElement)
                }
                cells.append(DumpCell(column: columns[columnIndex].id, text: text, value: parsed.value,
                                      unit: parsed.unit, state: state, ref: ref))
            }
            var seenRefs = Set<Int>()
            var refs: [Int] = []
            flatRefs(in: snap.node, seen: &seenRefs, out: &refs)
            rowsOut.append(DumpRow(
                key: keys[index], keyQuality: qualities[index], cells: cells, actions: refs,
                depth: snap.depth, parentKey: parentKeys[index], selected: snap.selected,
                expanded: snap.expanded, unvisited: snap.unvisited))
        }

        let collapsedRows = snapshots.filter { $0.expanded == false }.count
        let verticalScrollbar = hasVerticalScrollbar(container)
        let virtualizedRows = !visibleOnly && visibleCount == rows.count && verticalScrollbar
        let visibleOnlyIncomplete = (visibleOnly || virtualizedRows) && verticalScrollbar
        var totalOut = virtualizedRows ? nil : total
        if totalOut == nil, visibleOnly, !verticalScrollbar { totalOut = rows.count }
        let complete = !truncated && !visibleOnlyIncomplete && collapsedRows == 0
        // Keys, ids and labels must stay byte-identical with the pre-refactor axdump output.
        var coverage: [String: JSONValue] = [
            "seen": .number(Double(rowsOut.count)),
            "total": totalOut.map { JSONValue.number(Double($0)) } ?? .null,
            "complete": .bool(complete),
        ]
        if truncated { coverage["truncated"] = .bool(true) }
        if collapsedRows > 0 { coverage["collapsed_rows"] = .number(Double(collapsedRows)) }
        if visibleOnlyIncomplete { coverage["visible_only"] = .bool(true) }
        let containerAttrs = attrsOf(container)
        let label = collapse(NodeAttrs.string(containerAttrs, "AXTitle") ?? NodeAttrs.string(containerAttrs, "AXDescription") ?? "",
                             limit: maxTextChars)
        return DumpCollection(
            id: "mac-\(index + 1)", kind: kind(for: axRole, columnCount: columns.count), label: label,
            columns: columns, rows: rowsOut, coverage: coverage)
    }
}
