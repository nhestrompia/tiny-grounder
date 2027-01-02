import Foundation

/// Small JSON value type for source-specific cell state and coverage metadata.
public enum JSONValue: Codable, Equatable {
    case string(String)
    case number(Double)
    case bool(Bool)
    case array([JSONValue])
    case object([String: JSONValue])
    case null

    public init(from decoder: Decoder) throws {
        let container = try decoder.singleValueContainer()
        if container.decodeNil() { self = .null; return }
        if let value = try? container.decode(Bool.self) { self = .bool(value); return }
        if let value = try? container.decode(Double.self) { self = .number(value); return }
        if let value = try? container.decode(String.self) { self = .string(value); return }
        if let value = try? container.decode([JSONValue].self) { self = .array(value); return }
        if let value = try? container.decode([String: JSONValue].self) { self = .object(value); return }
        throw DecodingError.dataCorruptedError(in: container, debugDescription: "unsupported JSON value")
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        switch self {
        case .string(let value): try container.encode(value)
        case .number(let value): try container.encode(value)
        case .bool(let value): try container.encode(value)
        case .array(let value): try container.encode(value)
        case .object(let value): try container.encode(value)
        case .null: try container.encodeNil()
        }
    }
}

/// One UI element, matching `grounder/records.py:Element` (JSON keys are the Python field names).
public struct DumpElement: Codable, Equatable {
    public var id: Int
    public var role: String
    public var text: String
    public var context: String
    public var tag: String
    public var box: [Double]
    public var absBox: [Double]
    public var inViewport: Bool
    public var enabled: Bool
    public var visibleText: String
    public var nonvisualText: String
    public var conf: Double = 1.0
    public var source: String = "ax"
    public var href: String = ""
    public var checked: JSONValue?
    public var selected: Bool?
    public var value: String?
    public var expanded: Bool?
    public var group: String = ""
    public var focused: Bool?
    public var activeRegion: Bool?
    public var chrome: Bool?
    public var collectionRow: Bool?
    public var submenu: Bool?

    enum CodingKeys: String, CodingKey {
        case id, role, text, context, tag, box, conf, source, href, enabled, checked, selected, value, expanded, group
        case focused
        case chrome
        case activeRegion = "active_region"
        case collectionRow = "collection_row"
        case submenu
        case absBox = "abs_box"
        case inViewport = "in_viewport"
        case visibleText = "visible_text"
        case nonvisualText = "nonvisual_text"
    }

    public init(id: Int, role: String, text: String, context: String, tag: String, box: [Double],
                absBox: [Double], inViewport: Bool, enabled: Bool, visibleText: String = "", nonvisualText: String = "",
                checked: JSONValue? = nil, selected: Bool? = nil, value: String? = nil, expanded: Bool? = nil,
                group: String = "", focused: Bool? = nil, activeRegion: Bool? = nil, chrome: Bool? = nil, collectionRow: Bool? = nil, submenu: Bool? = nil) {
        self.id = id; self.role = role; self.text = text; self.context = context; self.tag = tag
        self.box = box; self.absBox = absBox; self.inViewport = inViewport; self.enabled = enabled
        self.visibleText = visibleText; self.nonvisualText = nonvisualText
        self.checked = checked; self.selected = selected; self.value = value; self.expanded = expanded; self.group = group
        self.focused = focused; self.activeRegion = activeRegion; self.chrome = chrome; self.collectionRow = collectionRow; self.submenu = submenu
    }
}

public struct DumpColumn: Codable, Equatable {
    public var id: String
    public var label: String

    public init(id: String, label: String) {
        self.id = id; self.label = label
    }
}

/// One typed collection cell, matching `grounder/records.py:Cell`.
public struct DumpCell: Codable, Equatable {
    public var column: String
    public var text: String
    public var value: Double?
    public var unit: String
    public var state: [String: JSONValue]
    public var ref: Int?
    public var href: String

    public init(column: String, text: String, value: Double? = nil, unit: String = "",
                state: [String: JSONValue] = [:], ref: Int? = nil, href: String = "") {
        self.column = column; self.text = text; self.value = value; self.unit = unit
        self.state = state; self.ref = ref; self.href = href
    }
}

/// One collection row. The optional hierarchy/state fields are absent for flat lists and old captures.
public struct DumpRow: Codable, Equatable {
    public var key: String
    public var keyQuality: String
    public var cells: [DumpCell]
    public var actions: [Int]
    public var depth: Int?
    public var parentKey: String?
    public var selected: Bool?
    public var expanded: Bool?
    public var unvisited: Int?

    enum CodingKeys: String, CodingKey {
        case key, cells, actions, depth, selected, expanded, unvisited
        case keyQuality = "key_quality"
        case parentKey = "parent_key"
    }

    public init(key: String, keyQuality: String = "position", cells: [DumpCell], actions: [Int] = [],
                depth: Int? = nil, parentKey: String? = nil, selected: Bool? = nil, expanded: Bool? = nil,
                unvisited: Int? = nil) {
        self.key = key; self.keyQuality = keyQuality; self.cells = cells; self.actions = actions
        self.depth = depth; self.parentKey = parentKey; self.selected = selected; self.expanded = expanded
        self.unvisited = unvisited
    }
}

/// A native table/list/grid whose rows stay together, matching `grounder/records.py:Collection`.
public struct DumpCollection: Codable, Equatable {
    public var id: String
    public var kind: String
    public var label: String
    public var columns: [DumpColumn]
    public var rows: [DumpRow]
    public var coverage: [String: JSONValue]
    public var pager: [String: JSONValue]?
    public var sort: String
    public var filter: String

    public init(id: String, kind: String, label: String = "", columns: [DumpColumn], rows: [DumpRow],
                coverage: [String: JSONValue], pager: [String: JSONValue]? = nil, sort: String = "", filter: String = "") {
        self.id = id; self.kind = kind; self.label = label; self.columns = columns; self.rows = rows
        self.coverage = coverage; self.pager = pager; self.sort = sort; self.filter = filter
    }
}

/// The JSON document `axdump` prints: viewport and doc_size are the window size in screen points; `origin` is the
/// window's top-left corner in screen points and `app` the dumped app's name (both extra to the Page fields).
public struct Dump: Codable {
    public var viewport: [Int]
    public var docSize: [Int]
    public var title: String
    public var app: String
    public var document: String?
    public var documentEdited: Bool?
    public var origin: [Double]
    public var elements: [DumpElement]
    public var collections: [DumpCollection]
    public var partialTree: Bool?

    enum CodingKeys: String, CodingKey {
        case viewport, title, app, document, origin, elements, collections
        case documentEdited = "document_edited"
        case docSize = "doc_size"
        case partialTree = "_grounder_partial_tree"
    }

    public init(viewport: [Int], docSize: [Int], title: String, app: String, document: String? = nil,
                documentEdited: Bool? = nil, origin: [Double],
                elements: [DumpElement], collections: [DumpCollection] = [], partialTree: Bool? = nil) {
        self.viewport = viewport; self.docSize = docSize; self.title = title; self.app = app
        self.document = document; self.documentEdited = documentEdited; self.origin = origin
        self.elements = elements; self.collections = collections; self.partialTree = partialTree
    }
}
