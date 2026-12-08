import AppKit
import ApplicationServices
import AXCore
import Foundation

// axdump: dump the interesting accessibility elements of one app window as JSON.
//   axdump --pid 123 | --app Finder | --frontmost   [--window-title TITLE] [--max-depth 40] [--max-elements 2000] [--timeout 10]
// Needs the Accessibility permission for the terminal that runs it. Exit codes: 0 ok, 1 usage, 2 no permission,
// 3 app or window not found.

struct ActionSpec {
    var name = ""
    var node = ""
    var text = ""
    var replace = true
    var checked: Bool?
    var expanded: Bool?
    var path = ""
    var direction = "down"
    var pages = 1.0
    var expectedTag = ""
    var expectedLabel = ""
    var expectedBounds: [Double] = []
    var x: Double?
    var y: Double?
    var expectedPid: pid_t?
    var expectedWindowId: CGWindowID?
    var expectedWindowBounds: [Double] = []
    var cacheWalk = ""
}

struct Options {
    var pid: pid_t?
    var appName: String?
    var frontmost = false
    var maxDepth = 40
    var maxElements = 2000
    var timeout = 10.0
    var windowTitle = ""
    var manualAccessibility = true
    var action: ActionSpec?
}

struct RequestError: Error {
    let message: String
    let code: Int32
}

func parseBool(_ text: String, fallback: Bool) -> Bool {
    switch text.lowercased() {
    case "1", "true", "yes", "on": return true
    case "0", "false", "no", "off": return false
    default: return fallback
    }
}

func parseOptions(_ args: [String]) throws -> Options {
    var opts = Options()
    var i = 0
    func value() throws -> String {
        i += 1
        guard i < args.count else { throw RequestError(message: "missing value for \(args[i - 1])", code: 1) }
        return args[i]
    }
    while i < args.count {
        switch args[i] {
        case "--pid": opts.pid = pid_t(try value())
        case "--app": opts.appName = try value()
        case "--frontmost": opts.frontmost = true
        case "--max-depth": opts.maxDepth = Int(try value()) ?? opts.maxDepth
        case "--max-elements": opts.maxElements = Int(try value()) ?? opts.maxElements
        case "--timeout":
            let parsed = Double(try value()) ?? opts.timeout
            if parsed.isFinite, parsed > 0 { opts.timeout = parsed }
        case "--window-title": opts.windowTitle = try value()
        case "--act":
            var action = opts.action ?? ActionSpec()
            action.name = try value()
            opts.action = action
        case "--node": opts.action?.node = try value()
        case "--text": opts.action?.text = try value()
        case "--replace": opts.action?.replace = parseBool(try value(), fallback: true)
        case "--checked": opts.action?.checked = parseBool(try value(), fallback: false)
        case "--expanded": opts.action?.expanded = parseBool(try value(), fallback: false)
        case "--path": opts.action?.path = try value()
        case "--direction": opts.action?.direction = try value()
        case "--pages":
            let parsed = Double(try value()) ?? 1.0
            if parsed.isFinite { opts.action?.pages = parsed }
        case "--expected-tag": opts.action?.expectedTag = try value()
        case "--expected-label": opts.action?.expectedLabel = try value()
        case "--expected-bounds":
            opts.action?.expectedBounds = try value().split(separator: ",").compactMap { Double($0) }
        case "--x":
            let parsed = Double(try value())
            if let parsed, parsed.isFinite { opts.action?.x = parsed }
        case "--y":
            let parsed = Double(try value())
            if let parsed, parsed.isFinite { opts.action?.y = parsed }
        case "--expected-pid": opts.action?.expectedPid = pid_t(try value())
        case "--expected-window-id": opts.action?.expectedWindowId = CGWindowID(try value())
        case "--expected-window-bounds":
            opts.action?.expectedWindowBounds = try value().split(separator: ",").compactMap { Double($0) }
        case "--cache-walk": opts.action?.cacheWalk = try value()
        case "--no-manual-accessibility": opts.manualAccessibility = false
        default: throw RequestError(message: "usage: axdump --pid <pid> | --app <name> | --frontmost [--max-depth N] [--max-elements N] [--timeout SECONDS] [--act ACTION options]", code: 1)
        }
        i += 1
    }
    if [opts.pid != nil, opts.appName != nil, opts.frontmost].filter({ $0 }).count != 1 {
        throw RequestError(message: "give exactly one of --pid, --app or --frontmost", code: 1)
    }
    return opts
}

func findApp(_ opts: Options) throws -> (pid: pid_t, name: String) {
    if opts.frontmost {
        guard let app = NSWorkspace.shared.frontmostApplication else { throw RequestError(message: "no frontmost application", code: 3) }
        return (app.processIdentifier, app.localizedName ?? "")
    }
    if let pid = opts.pid {
        return (pid, NSRunningApplication(processIdentifier: pid)?.localizedName ?? "")
    }
    let name = opts.appName!.lowercased()
    let match = NSWorkspace.shared.runningApplications.first {
        $0.localizedName?.lowercased() == name || $0.bundleIdentifier?.lowercased() == name
    }
    guard let app = match else { throw RequestError(message: "no running app named '\(opts.appName!)'", code: 3) }
    return (app.processIdentifier, app.localizedName ?? "")
}

// MARK: attribute access

func attribute(_ el: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(el, name as CFString, &value) == .success ? value : nil
}

/// Fetch one node's hot attribute set in a single IPC round trip. Unsupported attributes come back as
/// CFNull or an AXValue-wrapped AXError; absent values mean the same thing they meant for the singly
/// copied attributes. If the batched call itself fails, fall back to the old
/// per-attribute path so a nonconforming app never changes extraction semantics.
func attributes(_ el: AXUIElement, names: [String]) -> [String: CFTypeRef] {
    guard !names.isEmpty else { return [:] }
    var values: CFArray?
    let error = AXUIElementCopyMultipleAttributeValues(el, names as CFArray, [], &values)
    if error == .invalidUIElement || error == .cannotComplete || error == .apiDisabled { return [:] }
    if error == .success, let values {
        let objects = values as [AnyObject]
        guard objects.count == names.count else { return [:] }
        var out: [String: CFTypeRef] = [:]
        for (name, value) in zip(names, objects) {
            if CFGetTypeID(value) == CFNullGetTypeID() { continue }
            if CFGetTypeID(value) == AXValueGetTypeID(), AXValueGetType(value as! AXValue) == .axError { continue }
            out[name] = value
        }
        return out
    }
    var out: [String: CFTypeRef] = [:]
    for name in names {
        if let value = attribute(el, name) { out[name] = value }
    }
    return out
}

struct AXAttributes {
    let values: [String: CFTypeRef]

    init(_ el: AXUIElement, names: [String]) {
        values = attributes(el, names: names)
    }

    init(values: [String: CFTypeRef]) {
        self.values = values
    }

    func value(_ name: String) -> CFTypeRef? { values[name] }
    func string(_ name: String) -> String? { values[name] as? String }
    func number(_ name: String) -> NSNumber? { values[name] as? NSNumber }
    func bool(_ name: String) -> Bool? { number(name)?.boolValue }
    func axElement(_ name: String) -> AXUIElement? {
        guard let raw = values[name], CFGetTypeID(raw) == AXUIElementGetTypeID() else { return nil }
        return (raw as! AXUIElement)
    }
    func axElements(_ name: String) -> [AXUIElement] { (values[name] as? [AXUIElement]) ?? [] }
    func children() -> [AXUIElement] { axElements(kAXChildrenAttribute) }

    func valueString(_ name: String) -> String? {
        guard let raw = values[name] else { return nil }
        if let value = raw as? String { return value }
        if let value = raw as? NSAttributedString { return value.string }
        if let value = raw as? NSNumber { return value.stringValue }
        if CFGetTypeID(raw) == AXUIElementGetTypeID() {
            let object = raw as! AXUIElement
            return attribute(object, kAXTitleAttribute) as? String ?? attribute(object, kAXValueAttribute) as? String
        }
        return nil
    }

    func intValue(_ name: String) -> Int? {
        if let value = number(name) { return value.intValue }
        if let value = string(name) { return Int(value) }
        return nil
    }

    func frame() -> [Double]? {
        frameValues(values[kAXPositionAttribute], values[kAXSizeAttribute])
    }
}

func frameValues(_ position: CFTypeRef?, _ sizeValue: CFTypeRef?) -> [Double]? {
    var point = CGPoint.zero, size = CGSize.zero
    guard let position, let sizeValue,
          CFGetTypeID(position) == AXValueGetTypeID(), CFGetTypeID(sizeValue) == AXValueGetTypeID(),
          AXValueGetValue(position as! AXValue, .cgPoint, &point),
          AXValueGetValue(sizeValue as! AXValue, .cgSize, &size)
    else { return nil }
    return [Double(point.x), Double(point.y), Double(size.width), Double(size.height)]
}

func axElement(_ el: AXUIElement, _ name: String) -> AXUIElement? {
    guard let value = attribute(el, name), CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
    return (value as! AXUIElement)
}

func string(_ el: AXUIElement, _ name: String) -> String? { attribute(el, name) as? String }

func valueString(_ el: AXUIElement, _ name: String) -> String? {
    guard let raw = attribute(el, name) else { return nil }
    if let value = raw as? String { return value }
    if let value = raw as? NSAttributedString { return value.string }
    if let value = raw as? NSNumber { return value.stringValue }
    if CFGetTypeID(raw) == AXUIElementGetTypeID() {
        let object = raw as! AXUIElement
        return string(object, kAXTitleAttribute) ?? string(object, kAXValueAttribute)
    }
    return nil
}

func number(_ el: AXUIElement, _ name: String) -> NSNumber? { attribute(el, name) as? NSNumber }

func intAttribute(_ el: AXUIElement, _ name: String) -> Int? {
    if let value = number(el, name) { return value.intValue }
    if let value = string(el, name) { return Int(value) }
    return nil
}

func bool(_ el: AXUIElement, _ name: String) -> Bool? { (attribute(el, name) as? NSNumber)?.boolValue }

func children(_ el: AXUIElement) -> [AXUIElement] { (attribute(el, kAXChildrenAttribute) as? [AXUIElement]) ?? [] }

func axElements(_ el: AXUIElement, _ name: String) -> [AXUIElement] {
    (attribute(el, name) as? [AXUIElement]) ?? []
}

func actions(_ el: AXUIElement) -> [String] {
    var names: CFArray?
    return AXUIElementCopyActionNames(el, &names) == .success ? (names as? [String]) ?? [] : []
}

/// Visible text of a separate static label element associated through AXTitleUIElement, when present.
func staticLabelText(_ el: AXUIElement) -> String? {
    guard let label = axElement(el, "AXTitleUIElement") else { return nil }
    return string(label, kAXValueAttribute) ?? string(label, kAXTitleAttribute)
}

/// First static text inside a table row/cell. Outline rows often expose selection actions but leave their
/// visible label on a child static-text element rather than on the row itself.
func rowStaticText(_ el: AXUIElement, depth: Int = 0) -> String? {
    if depth > 3 { return nil }
    if string(el, kAXRoleAttribute) == "AXStaticText" {
        return string(el, kAXValueAttribute) ?? string(el, kAXTitleAttribute)
    }
    for child in children(el) {
        if let text = rowStaticText(child, depth: depth + 1), !text.isEmpty { return text }
    }
    return nil
}

func staticTextParts(_ el: AXUIElement, depth: Int = 0) -> [String] {
    if depth > 4 || isSecureText(el) { return [] }
    if string(el, kAXRoleAttribute) == "AXStaticText" {
        guard let text = valueString(el, kAXValueAttribute) ?? string(el, kAXTitleAttribute), !text.isEmpty else { return [] }
        return [collapse(text, limit: maxTextChars)]
    }
    return children(el).flatMap { staticTextParts($0, depth: depth + 1) }
}

func joinedStaticText(_ el: AXUIElement) -> String? {
    var seen = Set<String>()
    let parts = staticTextParts(el).filter { seen.insert($0).inserted }
    return parts.isEmpty ? nil : collapse(parts.joined(separator: " "), limit: maxValueChars)
}

/// [x, y, w, h] in screen points.
func frame(_ el: AXUIElement) -> [Double]? {
    frameValues(attribute(el, kAXPositionAttribute), attribute(el, kAXSizeAttribute))
}

func usableWindow(_ el: AXUIElement) -> Bool {
    guard string(el, kAXRoleAttribute) == "AXWindow", let rect = frame(el) else { return false }
    return rect[2] >= 2 && rect[3] >= 2
}

func windowMatches(_ window: AXUIElement, title target: String) -> Bool {
    guard !target.isEmpty, let title = string(window, kAXTitleAttribute) else { return false }
    return title.caseInsensitiveCompare(target) == .orderedSame
}

/// Pick the focused/main window normally. When a caller declares a window title, never fall back to another
/// window: acting on the wrong native window is a privacy and correctness failure, not a recoverable miss.
func pickWindow(_ app: AXUIElement, title target: String = "") -> AXUIElement? {
    let windows = axElements(app, kAXWindowsAttribute).filter(usableWindow)
    if !target.isEmpty {
        if let focused = axElement(app, kAXFocusedWindowAttribute), usableWindow(focused), windowMatches(focused, title: target) { return focused }
        if let main = axElement(app, kAXMainWindowAttribute), usableWindow(main), windowMatches(main, title: target) { return main }
        return windows.first { windowMatches($0, title: target) }
    }
    if let focused = axElement(app, kAXFocusedWindowAttribute), usableWindow(focused) { return focused }
    if let main = axElement(app, kAXMainWindowAttribute), usableWindow(main) { return main }
    return windows.first
}

// MARK: element state

func isSecureText(_ el: AXUIElement) -> Bool {
    isSecureTextRole(string(el, kAXRoleAttribute), subrole: string(el, kAXSubroleAttribute))
}

func checkedJSON(_ el: AXUIElement, axRole: String) -> JSONValue? {
    guard ["AXCheckBox", "AXRadioButton"].contains(axRole),
          let raw = intAttribute(el, kAXValueAttribute),
          let state = checkedState(raw) else { return nil }
    return state.jsonValue
}

func expandedState(_ el: AXUIElement, axRole: String) -> Bool? {
    if let expanded = bool(el, "AXExpanded") { return expanded }
    if let disclosing = bool(el, "AXDisclosing") { return disclosing }
    guard axRole == "AXDisclosureTriangle" else { return nil }
    if let value = intAttribute(el, kAXValueAttribute) { return value == 1 }
    if let value = string(el, kAXValueAttribute)?.lowercased() {
        if ["1", "true", "expanded"].contains(value) { return true }
        if ["0", "false", "collapsed"].contains(value) { return false }
    }
    return nil
}

func popupSelectedTitle(_ el: AXUIElement, depth: Int = 0) -> String? {
    guard depth <= 3 else { return nil }
    let role = string(el, kAXRoleAttribute) ?? ""
    if role.hasPrefix("AXMenuItem") {
        let marked = bool(el, "AXSelected") ?? ((intAttribute(el, kAXValueAttribute) ?? 0) == 1)
        if marked { return string(el, kAXTitleAttribute) ?? valueString(el, kAXValueAttribute) }
    }
    for child in children(el) {
        let childRole = string(child, kAXRoleAttribute) ?? ""
        guard ["AXMenu", "AXMenuItem", "AXMenuItemRadio", "AXMenuItemCheckbox"].contains(childRole) || childRole.hasPrefix("AXMenuItem") else { continue }
        if let title = popupSelectedTitle(child, depth: depth + 1) { return title }
    }
    return nil
}

/// Editable text and popup values exposed separately from the label. Secure text values are never read into the record.
func elementStateValue(_ el: AXUIElement, axRole: String, secure: Bool) -> String? {
    guard !secure else { return nil }
    if ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"].contains(axRole) {
        return cappedValue(valueString(el, kAXValueAttribute))
    }
    if axRole == "AXPopUpButton" {
        return cappedValue(popupSelectedTitle(el) ?? valueString(el, kAXValueAttribute))
    }
    return nil
}

// MARK: traversal

/// AXUIElement references copied at different times can still denote the same backing element; CFEqual is the
/// comparison exposed by the accessibility API, so the walker uses it to attach collection refs to flat elements.
struct AXKey: Hashable {
    let element: AXUIElement

    static func == (lhs: AXKey, rhs: AXKey) -> Bool { CFEqual(lhs.element, rhs.element) }

    func hash(into hasher: inout Hasher) { hasher.combine(Int(bitPattern: CFHash(element))) }
}

func focusedState(app: AXUIElement, window: AXUIElement, maxDepth: Int) -> (focused: AXKey?, region: AXKey?) {
    guard let focused = axElement(app, kAXFocusedUIElementAttribute) else { return (nil, nil) }
    var region: AXUIElement? = nil
    var node = axElement(focused, kAXParentAttribute)
    for _ in 0..<max(0, maxDepth) {
        guard let current = node, !CFEqual(current, window) else { break }
        if ["AXGroup", "AXToolbar", "AXRadioGroup", "AXTabGroup", "AXScrollArea"].contains(string(current, kAXRoleAttribute) ?? "") {
            region = current
            break
        }
        node = axElement(current, kAXParentAttribute)
    }
    return (AXKey(element: focused), region.map { AXKey(element: $0) })
}

struct CachedElementSnapshot {
    let element: AXUIElement
    let record: DumpElement
    let axRole: String
    let axSubrole: String?
    let identifier: String?
    let title: String?
    let elementDescription: String?
    let frame: [Double]
    let enabled: Bool
    let window: AXUIElement
    /// True only when the element's own attributes supplied its text and it is not a collection
    /// row/cell/card or a descendant of one. Borrowed-label and collection elements decline cache hits.
    let ownTextCacheable: Bool
}

final class ActionElementCache {
    let session = UUID().uuidString
    var generation = 0
    var token = ""
    var pid: pid_t = 0
    var requestedWindowTitle = ""
    var windowTitle = ""
    var windowFrame: [Double] = []
    var window: AXUIElement?
    var sheetCount = 0
    var elements: [Int: CachedElementSnapshot] = [:]

    func store(pid: pid_t, requestedWindowTitle: String, windowTitle: String, windowFrame: [Double],
                        window: AXUIElement, sheetCount: Int, walker: Walker) -> String {
        generation += 1
        token = "\(session)-\(generation)"
        self.pid = pid
        self.requestedWindowTitle = requestedWindowTitle
        self.windowTitle = windowTitle
        self.windowFrame = windowFrame
        self.window = window
        self.sheetCount = sheetCount
        elements = walker.elementSnapshots
        return token
    }

    func invalidate() {
        token = ""
        pid = 0
        requestedWindowTitle = ""
        windowTitle = ""
        windowFrame = []
        window = nil
        sheetCount = 0
        elements = [:]
    }

    func element(pid: pid_t, requestedWindowTitle: String, walk: String, node: String) -> CachedElementSnapshot? {
        guard !walk.isEmpty, walk == token, self.pid == pid, self.requestedWindowTitle == requestedWindowTitle,
              let index = nodeIndex(node), index >= 0 else { return nil }
        return elements[index]
    }
}

// AXValue is deliberately absent: it is fetched lazily per kept, non-secure element so secure text
// fields never expose their value to this process. AXRows/AXColumns are fetched lazily only on
// collection roles and browsers instead of being queried on every node.
let walkerNodeAttributeNames = [
    kAXRoleAttribute, kAXSubroleAttribute, "AXIdentifier",
    kAXTitleAttribute, kAXDescriptionAttribute, kAXHelpAttribute, "AXPlaceholderValue",
    kAXEnabledAttribute, "AXSelected", "AXExpanded", "AXDisclosing",
    kAXPositionAttribute, kAXSizeAttribute, kAXChildrenAttribute,
    "AXDisclosureLevel", "AXDisclosedByRow", "AXTitleUIElement",
]

func checkedJSON(_ attrs: AXAttributes, axRole: String) -> JSONValue? {
    guard ["AXCheckBox", "AXRadioButton"].contains(axRole),
          let raw = attrs.intValue(kAXValueAttribute),
          let state = checkedState(raw) else { return nil }
    return state.jsonValue
}

func expandedState(_ attrs: AXAttributes, axRole: String) -> Bool? {
    if let expanded = attrs.bool("AXExpanded") { return expanded }
    if let disclosing = attrs.bool("AXDisclosing") { return disclosing }
    guard axRole == "AXDisclosureTriangle" else { return nil }
    if let value = attrs.intValue(kAXValueAttribute) { return value == 1 }
    if let value = attrs.string(kAXValueAttribute)?.lowercased() {
        if ["1", "true", "expanded"].contains(value) { return true }
        if ["0", "false", "collapsed"].contains(value) { return false }
    }
    return nil
}

func elementStateValue(_ attrs: AXAttributes, element el: AXUIElement, axRole: String, secure: Bool) -> String? {
    guard !secure else { return nil }
    if ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"].contains(axRole) {
        return cappedValue(attrs.valueString(kAXValueAttribute))
    }
    if axRole == "AXPopUpButton" {
        return cappedValue(popupSelectedTitle(el) ?? attrs.valueString(kAXValueAttribute))
    }
    return nil
}

struct Walker {
    let window: [Double]
    let windowTitle: String
    let opts: Options
    let deadline: Date
    var elements: [DumpElement] = []
    var elementSnapshots: [Int: CachedElementSnapshot] = [:]
    var elementIDs: [AXKey: Int] = [:]
    /// Per-walk batched attributes keyed by element identity, reused by the collection reader so rows
    /// and cells do not pay a second round of single-attribute IPCs after the walk.
    var attrCache: [AXKey: AXAttributes] = [:]
    var collectionContainers: [(element: AXUIElement, role: String)] = []
    var visited = Set<AXKey>()
    var radioGroupCounter = 0
    var focusedElement: AXKey? = nil
    var focusRegion: AXKey? = nil
    /// Action dispatches only need the preorder prefix up to the referenced ordinal: once the target
    /// element has been appended, later siblings/descendants cannot change its identity or resolution.
    var stopAfterElement: Int? = nil
    var windowElement: AXUIElement? = nil

    var done: Bool {
        elements.count >= opts.maxElements || Date() > deadline || stopAfterElement.map { elements.count > $0 } == true
    }

    /// Text of the static-text children of `parent`, used as sibling context.
    func siblingTexts(_ kids: [AXUIElement]) -> [String] {
        kids.compactMap { kid in
            string(kid, kAXRoleAttribute) == "AXStaticText" ? (string(kid, kAXValueAttribute) ?? string(kid, kAXTitleAttribute)) : nil
        }
    }

    mutating func visit(_ el: AXUIElement, parentRole: String?, groupTitle: String, siblings: [String], depth: Int,
                        inCollection: Bool = false, insideCard: Bool = false, radioGroup: String = "", activeRegion: Bool = false) {
        if done || depth > opts.maxDepth { return }
        let key = AXKey(element: el)
        guard visited.insert(key).inserted else { return }
        let attrs = AXAttributes(el, names: walkerNodeAttributeNames)
        let axRole = attrs.string(kAXRoleAttribute) ?? ""
        let axSubrole = attrs.string(kAXSubroleAttribute)
        let secureRole = isSecureTextRole(axRole, subrole: axSubrole)
        let inActiveRegion = activeRegion || focusRegion == key || ["AXSheet", "AXDialog", "AXMenu"].contains(axRole)
        if isVolatileStatusChrome(axRole: axRole, identifier: attrs.string("AXIdentifier")) { return }
        let acts = actions(el)
        var card = false
        var collectionRow = false
        if !isKept(axRole: axRole, actions: acts), inCollection, !insideCard,
           let rect = attrs.frame(), isVisible(rect, window: window) {
            let rowText = attrs.string(kAXDescriptionAttribute) ?? rowStaticText(el) ?? attrs.string(kAXTitleAttribute) ?? (secureRole ? nil : valueString(el, kAXValueAttribute)) ?? ""
            collectionRow = isCollectionRow(axRole: axRole, inCollection: inCollection, text: rowText, rect: rect)
            if cardRoles.contains(axRole) {
                card = isCollectionCard(axRole: axRole, actions: acts, inCollection: inCollection, insideCard: insideCard,
                                        text: rowText, rect: rect, window: window)
            }
        }
        if card || collectionRow || isKept(axRole: axRole, actions: acts),
           let role = (card || collectionRow) ? "other" : mapRole(axRole, parentRole: parentRole, actions: acts),
           let rect = attrs.frame(), isVisible(rect, window: window) {
            let secure = secureRole
            // Fetch AXValue only here, only for non-secure elements: non-kept nodes never pay for it
            // and secure fields never expose a value to this process.
            var mergedValues = attrs.values
            if !secure, let rawValue = attribute(el, kAXValueAttribute) { mergedValues[kAXValueAttribute] = rawValue }
            let attrs = AXAttributes(values: mergedValues)
            attrCache[key] = attrs
            let title = attrs.string(kAXTitleAttribute)
            let description = attrs.string(kAXDescriptionAttribute)
            let value = secure ? nil : attrs.string(kAXValueAttribute)
            let help = attrs.string(kAXHelpAttribute)
            let placeholder = attrs.string("AXPlaceholderValue")
            let associatedLabel = staticLabelText(el) ?? ((card || ["AXRow", "AXCell"].contains(axRole)) ? rowStaticText(el) : nil)
            var text = pickText(title: title, description: description, value: value, help: help,
                                placeholder: placeholder, isSecure: secure)
            let ownText = text
            if text.isEmpty, let associatedLabel {
                text = collapse(associatedLabel, limit: maxTextChars)
            }
            let visible = pickVisibleText(title: title, value: value,
                                          staticLabel: associatedLabel, isSecure: secure)
            let nonvisual = pickNonvisualText(description: description, help: help)
            let id = elements.count
            elements.append(DumpElement(
                id: id, role: role, text: text,
                context: buildContext(windowTitle: windowTitle, groupTitle: groupTitle, siblingTexts: siblings, ownText: text),
                tag: axRole, box: normalisedBox(rect, window: window), absBox: rect,
                inViewport: true, enabled: attrs.bool(kAXEnabledAttribute) ?? true,
                visibleText: visible, nonvisualText: nonvisual,
                checked: checkedJSON(attrs, axRole: axRole), selected: attrs.bool("AXSelected"),
                value: elementStateValue(attrs, element: el, axRole: axRole, secure: secure),
                expanded: expandedState(attrs, axRole: axRole),
                group: axRole == "AXRadioButton" ? radioGroup : "",
                focused: focusedElement == key ? true : nil,
                activeRegion: inActiveRegion ? true : nil))
            elementIDs[key] = id
            if opts.action == nil, let snapshotWindow = windowElement ?? (depth == 0 ? el : nil) {
                let inCollectionContext = inCollection || card || collectionRow || ["AXRow", "AXCell"].contains(axRole)
                elementSnapshots[id] = CachedElementSnapshot(
                    element: el, record: elements[id], axRole: axRole, axSubrole: axSubrole,
                    identifier: attrs.string("AXIdentifier"), title: title,
                    elementDescription: description, frame: rect,
                    enabled: attrs.bool(kAXEnabledAttribute) ?? true, window: snapshotWindow,
                    ownTextCacheable: !ownText.isEmpty && !inCollectionContext)
            }
            // Preorder ordinals are fixed at append time: once the referenced element is recorded there
            // is nothing left to learn from its descendants or later siblings for an action dispatch.
            if done { return }
        }
        if attrCache[key] == nil { attrCache[key] = attrs }
        if collectionRoles.contains(axRole), collectionContainers.count < 200 {
            collectionContainers.append((element: el, role: axRole))
        }
        if axRole == "AXColumn", parentRole == "AXBrowser", collectionContainers.count < 200 {
            collectionContainers.append((element: el, role: "AXBrowserColumn"))
        }
        var kids = attrs.children()
        if collectionRoles.contains(axRole) {
            for row in axElements(el, "AXRows") where !kids.contains(where: { CFEqual($0, row) }) {
                kids.append(row)
            }
        }
        if axRole == "AXBrowser" {
            for column in axElements(el, "AXColumns") where !kids.contains(where: { CFEqual($0, column) }) {
                kids.append(column)
            }
        }
        var nextGroup = groupTitle
        if ["AXGroup", "AXToolbar", "AXScrollArea", "AXTabGroup", "AXSplitGroup", "AXRadioGroup"].contains(axRole) {
            let title = collapse(attrs.string(kAXTitleAttribute) ?? attrs.string(kAXDescriptionAttribute) ?? "", limit: 40)
            if !title.isEmpty { nextGroup = title }
        }
        var nextRadioGroup = radioGroup
        if axRole == "AXRadioGroup" {
            radioGroupCounter += 1
            let name = attrs.string("AXIdentifier") ?? attrs.string(kAXTitleAttribute) ?? attrs.string(kAXDescriptionAttribute) ?? ""
            nextRadioGroup = collapse(name, limit: maxTextChars)
            if nextRadioGroup.isEmpty { nextRadioGroup = "radio-group-\(radioGroupCounter)" }
        }
        let kidTexts = siblingTexts(kids)
        let kidsInCollection = inCollection || collectionRoles.contains(axRole)
        for kid in kids {
            visit(kid, parentRole: axRole, groupTitle: nextGroup, siblings: kidTexts, depth: depth + 1,
                  inCollection: kidsInCollection, insideCard: insideCard || card, radioGroup: nextRadioGroup,
                  activeRegion: inActiveRegion)
        }
    }
}

// MARK: collections

struct RowSnapshot {
    let element: AXUIElement
    let index: Int
    let identifier: String?
    let depth: Int?
    let disclosedBy: AXUIElement?
    let selected: Bool?
    let expanded: Bool?
    let unvisited: Int?
    let cellElements: [AXUIElement]
    let cellTexts: [String]
}

struct CollectionReader {
    let elementIDs: [AXKey: Int]
    let deadline: Date
    let rowLimit: Int
    var attrCache: [AXKey: AXAttributes] = [:]

    /// Attributes for one collection node, reusing the walker's batched per-walk reads where possible
    /// and otherwise fetching the same set in one batched call instead of many single IPCs.
    func attrsOf(_ el: AXUIElement) -> AXAttributes {
        if let hit = attrCache[AXKey(element: el)] { return hit }
        return AXAttributes(el, names: [
            "AXSelected", "AXExpanded", "AXDisclosing", "AXIdentifier",
            "AXDisclosureLevel", "AXDisclosedByRow",
            kAXChildrenAttribute, kAXRoleAttribute, kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
        ])
    }

    func labelOf(_ el: AXUIElement) -> String {
        let text = joinedStaticText(el) ?? valueString(el, kAXValueAttribute) ?? string(el, kAXTitleAttribute)
            ?? string(el, kAXDescriptionAttribute) ?? ""
        return collapse(text, limit: maxTextChars)
    }

    func columnHeaderText(_ column: AXUIElement) -> String? {
        guard let header = axElement(column, "AXHeader") else { return nil }
        let text = labelOf(header)
        return text.isEmpty ? nil : text
    }

    func columns(container: AXUIElement, columnElements: [AXUIElement], count: Int, axRole: String) -> [DumpColumn] {
        let headerElements = axElements(container, "AXColumnHeaderUIElements")
        var labels: [String] = []
        for index in 0..<count {
            var label = ""
            if index < columnElements.count, let header = columnHeaderText(columnElements[index]) { label = header }
            if label.isEmpty, index < headerElements.count { label = labelOf(headerElements[index]) }
            if label.isEmpty, index < columnElements.count {
                label = collapse(string(columnElements[index], kAXTitleAttribute) ?? "", limit: maxTextChars)
            }
            if label.isEmpty, count == 1 {
                label = collapse(string(container, kAXTitleAttribute) ?? string(container, kAXDescriptionAttribute) ?? "", limit: maxTextChars)
            }
            if label.isEmpty { label = count == 1 ? "Items" : "Column \(index + 1)" }
            labels.append(label)
        }
        return zip(uniqueColumnIDs(labels), labels).map { DumpColumn(id: $0.0, label: $0.1) }
    }

    func isRowLike(_ el: AXUIElement) -> Bool {
        let role = string(el, kAXRoleAttribute) ?? ""
        return ["AXRow", "AXCell", "AXGroup", "AXUnknown", "AXStaticText"].contains(role)
    }

    func fallbackRows(_ container: AXUIElement, axRole: String) -> [AXUIElement] {
        let direct = children(container)
        if axRole == "AXBrowser" {
            let browserColumns = direct.filter { string($0, kAXRoleAttribute) == "AXColumn" }
            if !browserColumns.isEmpty {
                return browserColumns.flatMap { children($0).filter(isRowLike) }
            }
        }
        let rows = direct.filter { string($0, kAXRoleAttribute) == "AXRow" }
        if !rows.isEmpty { return rows }
        guard ["AXList", "AXGrid", "AXCollection", "AXCollectionView", "AXBrowser", "AXBrowserColumn"].contains(axRole) else { return [] }
        return direct.filter { child in
            let role = string(child, kAXRoleAttribute) ?? ""
            return !["AXScrollBar", "AXColumn", "AXButton", "AXPopUpButton", "AXTextField", "AXSearchField"].contains(role) && isRowLike(child)
        }
    }

    func rowElements(_ container: AXUIElement, axRole: String) -> (rows: [AXUIElement], total: Int?, visibleOnly: Bool, selectedRows: [AXUIElement], visibleCount: Int) {
        let selectedRows = axElements(container, "AXSelectedRows")
        let rows = axElements(container, "AXRows")
        let visibleRows = axElements(container, "AXVisibleRows")
        if !rows.isEmpty { return (rows, rows.count, false, selectedRows, visibleRows.count) }
        if !visibleRows.isEmpty { return (visibleRows, nil, true, selectedRows, visibleRows.count) }
        let fallback = fallbackRows(container, axRole: axRole)
        return (fallback, fallback.isEmpty ? nil : fallback.count, true, selectedRows, 0)
    }

    func rowCellElements(_ row: AXUIElement, containerRole: String) -> [AXUIElement] {
        if ["AXTable", "AXOutline"].contains(containerRole) {
            let cells = children(row).filter { string($0, kAXRoleAttribute) == "AXCell" }
            if !cells.isEmpty { return cells }
            let usable = children(row).filter { child in
                let role = string(child, kAXRoleAttribute) ?? ""
                return role != "AXRow" && role != "AXDisclosureTriangle"
            }
            if !usable.isEmpty, usable.count > 1 { return usable }
        }
        return [row]
    }

    func descendantInputValue(_ el: AXUIElement, depth: Int = 0) -> String? {
        if depth > 3 || isSecureText(el) { return nil }
        let role = string(el, kAXRoleAttribute) ?? ""
        if ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXPopUpButton"].contains(role),
           let value = valueString(el, kAXValueAttribute), !value.isEmpty {
            return value
        }
        for child in children(el) {
            if let value = descendantInputValue(child, depth: depth + 1), !value.isEmpty { return value }
        }
        return nil
    }

    /// Cell text priority is static text, then an editable descendant value (Finder uses text fields for file
    /// names), then the cell's own AXValue and AXTitle. Secure values are skipped.
    func cellText(_ el: AXUIElement) -> String {
        if let text = joinedStaticText(el), !text.isEmpty { return collapse(text, limit: maxValueChars) }
        if let value = descendantInputValue(el), !value.isEmpty { return collapse(value, limit: maxValueChars) }
        if !isSecureText(el), let value = valueString(el, kAXValueAttribute), !value.isEmpty {
            return collapse(value, limit: maxValueChars)
        }
        if let title = string(el, kAXTitleAttribute), !title.isEmpty { return collapse(title, limit: maxValueChars) }
        return ""
    }

    func firstDisclosureTriangle(_ el: AXUIElement, depth: Int = 0) -> AXUIElement? {
        if depth > 3 { return nil }
        if string(el, kAXRoleAttribute) == "AXDisclosureTriangle" { return el }
        for child in children(el) {
            if let triangle = firstDisclosureTriangle(child, depth: depth + 1) { return triangle }
        }
        return nil
    }

    func snapshot(_ row: AXUIElement, index: Int, containerRole: String, selectedRows: [AXUIElement], allRows: [AXUIElement]) -> RowSnapshot {
        let cellElements = rowCellElements(row, containerRole: containerRole)
        let cellTexts = cellElements.map(cellText)
        let rowAttrs = attrsOf(row)
        var selected = rowAttrs.bool("AXSelected")
        if selected == nil, !selectedRows.isEmpty {
            selected = selectedRows.contains { CFEqual($0, row) }
        }
        var expanded = rowAttrs.bool("AXExpanded")
        if expanded == nil, let triangle = firstDisclosureTriangle(row) {
            expanded = expandedState(triangle, axRole: "AXDisclosureTriangle")
        }
        let childRows = rowAttrs.children().filter { attrsOf($0).string(kAXRoleAttribute) == "AXRow" }
        let unreadChildRows = childRows.filter { child in !allRows.contains { CFEqual($0, child) } }
        let unvisited = expanded == false && !unreadChildRows.isEmpty ? unreadChildRows.count : nil
        return RowSnapshot(
            element: row, index: index,
            identifier: rowAttrs.string("AXIdentifier"),
            depth: rowAttrs.intValue("AXDisclosureLevel"),
            disclosedBy: rowAttrs.axElement("AXDisclosedByRow"),
            selected: selected, expanded: expanded, unvisited: unvisited,
            cellElements: cellElements, cellTexts: cellTexts)
    }

    func flatRef(_ el: AXUIElement, depth: Int = 0) -> Int? {
        if let id = elementIDs[AXKey(element: el)] { return id }
        guard depth < 4 else { return nil }
        for child in children(el) {
            if let id = flatRef(child, depth: depth + 1) { return id }
        }
        return nil
    }

    func flatRefs(in root: AXUIElement, depth: Int = 0, seen: inout Set<Int>, out: inout [Int]) {
        if depth > 5 || Date() > deadline { return }
        if let id = elementIDs[AXKey(element: root)], seen.insert(id).inserted { out.append(id) }
        for child in children(root) {
            flatRefs(in: child, depth: depth + 1, seen: &seen, out: &out)
        }
    }

    func controlState(_ el: AXUIElement, depth: Int = 0) -> [String: JSONValue] {
        if depth > 3 { return [:] }
        let axRole = string(el, kAXRoleAttribute) ?? ""
        var state: [String: JSONValue] = [:]
        if let checked = checkedJSON(el, axRole: axRole) { state["checked"] = checked }
        if let selected = bool(el, "AXSelected") { state["selected"] = .bool(selected) }
        if let expanded = expandedState(el, axRole: axRole) { state["expanded"] = .bool(expanded) }
        if let value = elementStateValue(el, axRole: axRole, secure: isSecureText(el)), !value.isEmpty {
            state["value"] = .string(value)
        }
        for child in children(el) {
            let childState = controlState(child, depth: depth + 1)
            for (key, value) in childState where state[key] == nil { state[key] = value }
        }
        return state
    }

    func kind(for axRole: String, columnCount: Int) -> String {
        switch axRole {
        case "AXTable", "AXOutline": return columnCount > 1 ? "table" : "list"
        case "AXGrid", "AXCollection", "AXCollectionView": return "cards"
        default: return "list"
        }
    }

    func hasVerticalScrollbar(_ el: AXUIElement, depth: Int = 0) -> Bool {
        if depth > 4 { return false }
        if string(el, kAXRoleAttribute) == "AXScrollBar" {
            let orientation = string(el, "AXOrientation") ?? ""
            if orientation == "AXVerticalOrientation" { return true }
            if let rect = frame(el), rect[3] > rect[2] { return true }
        }
        return children(el).contains { hasVerticalScrollbar($0, depth: depth + 1) }
    }

    func extract(_ container: AXUIElement, axRole: String, index: Int) -> DumpCollection? {
        if Date() > deadline { return nil }
        if axRole == "AXBrowser", children(container).contains(where: { string($0, kAXRoleAttribute) == "AXColumn" }) {
            return nil
        }
        let columnElements = axElements(container, "AXColumns")
        let rowInfo = rowElements(container, axRole: axRole)
        guard !rowInfo.rows.isEmpty else { return nil }

        var snapshots: [RowSnapshot] = []
        var truncated = false
        for (position, row) in rowInfo.rows.enumerated() {
            if position >= rowLimit || Date() > deadline {
                truncated = true
                break
            }
            snapshots.append(snapshot(row, index: position, containerRole: axRole, selectedRows: rowInfo.selectedRows, allRows: rowInfo.rows))
        }
        guard !snapshots.isEmpty else { return nil }

        let maxRowCells = snapshots.map { $0.cellElements.count }.max() ?? 1
        let columnCount = max(columnElements.count, max(1, maxRowCells))
        let columns = columns(container: container, columnElements: columnElements, count: columnCount, axRole: axRole)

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

        var keyByElement: [AXKey: String] = [:]
        for (snap, key) in zip(snapshots, keys) { keyByElement[AXKey(element: snap.element)] = key }
        var parentKeys: [String?] = Array(repeating: nil, count: snapshots.count)
        for (index, snap) in snapshots.enumerated() {
            if let parent = snap.disclosedBy, let key = keyByElement[AXKey(element: parent)] {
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

        var rows: [DumpRow] = []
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
            flatRefs(in: snap.element, seen: &seenRefs, out: &refs)
            rows.append(DumpRow(
                key: keys[index], keyQuality: qualities[index], cells: cells, actions: refs,
                depth: snap.depth, parentKey: parentKeys[index], selected: snap.selected,
                expanded: snap.expanded, unvisited: snap.unvisited))
        }

        let collapsedRows = snapshots.filter { $0.expanded == false }.count
        let verticalScrollbar = hasVerticalScrollbar(container)
        let virtualizedRows = !rowInfo.visibleOnly && rowInfo.visibleCount == rowInfo.rows.count && verticalScrollbar
        let visibleOnlyIncomplete = (rowInfo.visibleOnly || virtualizedRows) && verticalScrollbar
        var total = virtualizedRows ? nil : rowInfo.total
        if total == nil, rowInfo.visibleOnly, !verticalScrollbar { total = rowInfo.rows.count }
        let complete = !truncated && !visibleOnlyIncomplete && collapsedRows == 0
        var coverage: [String: JSONValue] = [
            "seen": .number(Double(rows.count)),
            "total": total.map { JSONValue.number(Double($0)) } ?? .null,
            "complete": .bool(complete),
        ]
        if truncated { coverage["truncated"] = .bool(true) }
        if collapsedRows > 0 { coverage["collapsed_rows"] = .number(Double(collapsedRows)) }
        if visibleOnlyIncomplete { coverage["visible_only"] = .bool(true) }

        let label = collapse(string(container, kAXTitleAttribute) ?? string(container, kAXDescriptionAttribute) ?? "", limit: maxTextChars)
        return DumpCollection(
            id: "mac-\(index + 1)", kind: kind(for: axRole, columnCount: columns.count), label: label,
            columns: columns, rows: rows, coverage: coverage)
    }
}


// MARK: native actions

func isSettable(_ el: AXUIElement, _ name: String) -> Bool {
    var settable = DarwinBoolean(false)
    return AXUIElementIsAttributeSettable(el, name as CFString, &settable) == .success && settable.boolValue
}

@discardableResult
func setAttribute(_ el: AXUIElement, _ name: String, _ value: CFTypeRef) -> Bool {
    AXUIElementSetAttributeValue(el, name as CFString, value) == .success
}

@discardableResult
func performAXAction(_ el: AXUIElement, _ name: String) -> Bool {
    AXUIElementPerformAction(el, name as CFString) == .success
}

func parentElement(_ el: AXUIElement) -> AXUIElement? {
    axElement(el, kAXParentAttribute)
}

func nodeIndex(_ text: String) -> Int? {
    if text.hasPrefix("ax") { return Int(text.dropFirst(2)) }
    return Int(text)
}

func boundsMatch(_ lhs: [Double], _ rhs: [Double], tolerance: Double = 3.0) -> Bool {
    guard lhs.count == 4, rhs.count == 4 else { return false }
    return zip(lhs, rhs).allSatisfy { abs($0 - $1) <= tolerance }
}

let cachedElementValidationNames = [
    kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
    kAXValueAttribute, kAXHelpAttribute, "AXPlaceholderValue",
    kAXPositionAttribute, kAXSizeAttribute, kAXEnabledAttribute, kAXWindowAttribute,
]

struct ValidatedCachedElement {
    let snapshot: CachedElementSnapshot
    let attributes: AXAttributes
    let frame: [Double]
    let windowFrame: [Double]
    let windowTitle: String
}

let cachedWindowValidationNames = [
    kAXRoleAttribute, kAXTitleAttribute, kAXPositionAttribute, kAXSizeAttribute, "AXMinimized", "AXSheets",
]

func liveSheetsCount(_ window: AXUIElement) -> Int {
    (attribute(window, "AXSheets") as? [AXUIElement])?.count ?? 0
}

// AXManualAccessibility only needs to be requested once per application lifetime; the helper memoizes
// the attempt (success or rejection) so cached actions and repeated requests do not pay for it.
var manualAccessibilityMemo: [pid_t: Bool] = [:]

func applyManualAccessibilityOnce(_ app: AXUIElement, pid: pid_t, enabled: Bool) {
    guard enabled, manualAccessibilityMemo[pid] == nil else { return }
    if manualAccessibilityMemo.count >= 128 { manualAccessibilityMemo.removeAll(keepingCapacity: true) }
    manualAccessibilityMemo[pid] = true
    setAttribute(app, "AXManualAccessibility", true as CFBoolean)
}

func sheetsCount(_ attrs: AXAttributes) -> Int {
    (attrs.value("AXSheets") as? [AXUIElement])?.count ?? 0
}

/// Validate a retained AXUIElement with one batched attribute read plus one batched read of its window.
/// Any absent, invalid or changed identity attribute returns nil so the caller re-walks; only an
/// actionable-but-disabled target throws, because that answer is certain without a traversal.
/// Borrowed-label elements (rows, cells, cards, collection descendants) are never cache-eligible:
/// their text cannot be revalidated exactly with one read, so they always fall back to the fresh walk.
func validatedCachedActionElement(_ spec: ActionSpec, cache: ActionElementCache, pid: pid_t, requestedWindowTitle: String,
                                  requireEnabled: Bool = true) throws -> ValidatedCachedElement? {
    guard let snapshot = cache.element(
        pid: pid, requestedWindowTitle: requestedWindowTitle, walk: spec.cacheWalk, node: spec.node),
          snapshot.ownTextCacheable,
          let cachedWindow = cache.window
    else { return nil }
    let attributes = AXAttributes(snapshot.element, names: cachedElementValidationNames)
    guard attributes.string(kAXRoleAttribute) == snapshot.axRole,
          attributes.string(kAXSubroleAttribute) == snapshot.axSubrole,
          attributes.string("AXIdentifier") == snapshot.identifier,
          attributes.string(kAXTitleAttribute) == snapshot.title,
          attributes.string(kAXDescriptionAttribute) == snapshot.elementDescription,
          let currentFrame = attributes.frame(),
          boundsMatch(currentFrame, snapshot.frame, tolerance: 0.5),
          let currentWindow = attributes.axElement(kAXWindowAttribute),
          CFEqual(currentWindow, snapshot.window)
    else { return nil }
    guard snapshot.record.text == spec.expectedLabel else { return nil }
    let secure = isSecureTextRole(attributes.string(kAXRoleAttribute), subrole: attributes.string(kAXSubroleAttribute))
    let freshText = pickText(
        title: attributes.string(kAXTitleAttribute),
        description: attributes.string(kAXDescriptionAttribute),
        value: secure ? nil : attributes.string(kAXValueAttribute),
        help: attributes.string(kAXHelpAttribute),
        placeholder: attributes.string("AXPlaceholderValue"),
        isSecure: secure)
    // Exact own-text equality with no empty escape: a cleared or changed label invalidates the hit.
    guard freshText == snapshot.record.text else { return nil }
    if !spec.expectedTag.isEmpty, attributes.string(kAXRoleAttribute) != spec.expectedTag { return nil }
    if !spec.expectedBounds.isEmpty, !boundsMatch(currentFrame, spec.expectedBounds) { return nil }
    // Missing AXEnabled means enabled, matching the walker's extraction default.
    switch cachedEnabledDecision(current: attributes.bool(kAXEnabledAttribute), recorded: snapshot.enabled, requireEnabled: requireEnabled) {
    case .failDisabled:
        throw RequestError(message: "disabled: the target is disabled", code: 4)
    case .rejectMismatch:
        return nil
    case .proceed:
        break
    }

    // Live window validation: a hit is only valid while the exact same window is present, unminimized,
    // unmoved, same-titled and carrying the same number of sheets.
    let windowAttrs = AXAttributes(cachedWindow, names: cachedWindowValidationNames)
    guard windowAttrs.string(kAXRoleAttribute) == "AXWindow",
          windowAttrs.bool("AXMinimized") != true,
          let liveWindowFrame = windowAttrs.frame(),
          liveWindowFrame[2] >= 2, liveWindowFrame[3] >= 2,
          boundsMatch(liveWindowFrame, cache.windowFrame, tolerance: 0.5),
          sheetsCount(windowAttrs) == cache.sheetCount
    else { return nil }
    let liveWindowTitle = collapse(windowAttrs.string(kAXTitleAttribute) ?? "", limit: maxContextChars)
    guard liveWindowTitle == cache.windowTitle else { return nil }
    if !requestedWindowTitle.isEmpty && windowAttrs.string(kAXTitleAttribute) != requestedWindowTitle
        && liveWindowTitle != requestedWindowTitle { return nil }
    return ValidatedCachedElement(snapshot: snapshot, attributes: attributes, frame: currentFrame,
                                  windowFrame: liveWindowFrame, windowTitle: liveWindowTitle)
}

struct WindowState {
    let open: Bool
    let title: String
    let frame: [Double]
    let focused: Bool
    let windowCount: Int
    let sheetCount: Int
    let focusedWindow: AXUIElement?
}

func readWindowState(app: AXUIElement, window: AXUIElement) -> WindowState {
    let attributes = AXAttributes(window, names: [kAXRoleAttribute, kAXTitleAttribute, kAXPositionAttribute, kAXSizeAttribute, "AXSheets"])
    let currentFrame = attributes.frame() ?? []
    let focusedWindow = axElement(app, kAXFocusedWindowAttribute)
    let focused = focusedWindow.map { CFEqual($0, window) } ?? false
    return WindowState(open: attributes.string(kAXRoleAttribute) == "AXWindow" && currentFrame.count == 4,
                       title: attributes.string(kAXTitleAttribute) ?? "", frame: currentFrame, focused: focused,
                       windowCount: axElements(app, kAXWindowsAttribute).count,
                       sheetCount: sheetsCount(attributes), focusedWindow: focusedWindow)
}

func focusedWindowIdentityChanged(_ before: AXUIElement?, _ after: AXUIElement?) -> Bool {
    switch (before, after) {
    case let (b?, a?): return !CFEqual(b, a)
    case (nil, nil): return false
    default: return true
    }
}

func windowStateChanged(_ before: WindowState, _ after: WindowState) -> Bool {
    // Gaining focus on the same window is the expected result of activating the captured target.
    // A different focused window, a new window or a changed sheet count is always drift.
    let focusLost = before.focused && !after.focused
    return focusedWindowIdentityChanged(before.focusedWindow, after.focusedWindow)
        || windowDrifted(openBefore: before.open, openAfter: after.open,
                         titleBefore: before.title, titleAfter: after.title, focusLost: focusLost,
                         windowCountBefore: before.windowCount, windowCountAfter: after.windowCount,
                         sheetCountBefore: before.sheetCount, sheetCountAfter: after.sheetCount,
                         frameBefore: before.frame, frameAfter: after.frame, tolerance: 0.5)
}

func resolveActionElement(_ spec: ActionSpec, walker: Walker, requireEnabled: Bool = true) throws -> AXUIElement {
    guard let index = nodeIndex(spec.node), index >= 0, index < walker.elements.count else {
        throw RequestError(message: "stale_ref: node \(spec.node) is absent from the fresh AX traversal", code: 5)
    }
    var found: AXUIElement?
    for (key, elementIndex) in walker.elementIDs where elementIndex == index {
        found = key.element
        break
    }
    guard let element = found else {
        throw RequestError(message: "stale_ref: node \(spec.node) has no backing accessibility element", code: 5)
    }
    let dumped = walker.elements[index]
    let axRole = string(element, kAXRoleAttribute) ?? ""
    if !spec.expectedTag.isEmpty && axRole != spec.expectedTag {
        throw RequestError(message: "stale_ref: fresh role \(axRole) does not match expected \(spec.expectedTag)", code: 5)
    }
    if dumped.text != spec.expectedLabel {
        throw RequestError(message: "stale_ref: fresh label does not match the referenced element", code: 5)
    }
    if !spec.expectedBounds.isEmpty {
        guard let current = frame(element), boundsMatch(current, spec.expectedBounds) else {
            throw RequestError(message: "invalid_bounds: the referenced element moved since the revision was captured", code: 5)
        }
    }
    if requireEnabled && bool(element, kAXEnabledAttribute) == false {
        throw RequestError(message: "disabled: the target is disabled", code: 4)
    }
    return element
}

func activate(pid: pid_t) {
    guard let app = NSRunningApplication(processIdentifier: pid) else { return }
    app.activate(options: [.activateIgnoringOtherApps])
}

func activateAndWait(pid: pid_t, timeout: TimeInterval = 6.0) -> Bool {
    activate(pid: pid)
    var lastActivation = Date()
    let started = Date()
    let deadline = started.addingTimeInterval(timeout)
    while Date() < deadline {
        if NSWorkspace.shared.frontmostApplication?.processIdentifier == pid { return true }
        if Date().timeIntervalSince(lastActivation) >= 0.25 {
            activate(pid: pid)
            lastActivation = Date()
        }
        RunLoop.current.run(mode: .default, before: Date().addingTimeInterval(0.02))
        Thread.sleep(forTimeInterval: 0.005)
    }
    return NSWorkspace.shared.frontmostApplication?.processIdentifier == pid
}

@discardableResult
func focusElement(_ el: AXUIElement) -> Bool {
    if isSettable(el, kAXFocusedAttribute), setAttribute(el, kAXFocusedAttribute, true as CFBoolean) {
        return true
    }
    return bool(el, kAXFocusedAttribute) == true
}

func keyCode(for token: String) -> CGKeyCode? {
    let folded = token.lowercased()
    let named: [String: CGKeyCode] = [
        "return": 36, "enter": 36, "escape": 53, "esc": 53, "delete": 51, "backspace": 51,
        "forwarddelete": 117, "tab": 48, "space": 49, "left": 123, "right": 124,
        "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
    ]
    if let code = named[folded] { return code }
    let letters: [Character: CGKeyCode] = [
        "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7,
        "c": 8, "v": 9, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
        "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37,
        "j": 38, "k": 40, "n": 45, "m": 46,
    ]
    let digits: [Character: CGKeyCode] = [
        "0": 29, "1": 18, "2": 19, "3": 20, "4": 21, "5": 23, "6": 22, "7": 26, "8": 28, "9": 25,
    ]
    guard let character = folded.first, folded.count == 1 else { return nil }
    return letters[character] ?? digits[character]
}

func postKey(_ chord: String, to pid: pid_t) -> Bool {
    let parts = chord.split(separator: "+").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    guard let keyToken = parts.last, let code = keyCode(for: keyToken) else { return false }
    var flags = CGEventFlags()
    for token in parts.dropLast() {
        switch token.lowercased() {
        case "command", "cmd", "meta", "controlormeta": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "option", "alt": flags.insert(.maskAlternate)
        case "control", "ctrl": flags.insert(.maskControl)
        default: break
        }
    }
    let source = CGEventSource(stateID: .hidSystemState)
    guard let down = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: true),
          let up = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: false) else { return false }
    down.flags = flags
    up.flags = flags
    down.postToPid(pid)
    Thread.sleep(forTimeInterval: 0.01)
    up.postToPid(pid)
    return true
}

func postUnicodeText(_ text: String, to pid: pid_t) {
    let source = CGEventSource(stateID: .hidSystemState)
    for character in text {
        let units = Array(String(character).utf16)
        guard let down = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: true),
              let up = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: false) else { continue }
        units.withUnsafeBufferPointer { buffer in
            down.keyboardSetUnicodeString(stringLength: units.count, unicodeString: buffer.baseAddress)
            up.keyboardSetUnicodeString(stringLength: units.count, unicodeString: buffer.baseAddress)
        }
        down.postToPid(pid)
        Thread.sleep(forTimeInterval: 0.005)
        up.postToPid(pid)
    }
}

func typeText(_ spec: ActionSpec, element: AXUIElement, pid: pid_t) throws -> String {
    if isSecureText(element) {
        throw RequestError(message: "password_refused: secure text fields are never written through this adapter", code: 6)
    }
    let desired: String
    if spec.replace {
        desired = spec.text
    } else {
        desired = (valueString(element, kAXValueAttribute) ?? "") + spec.text
    }
    if isSettable(element, kAXValueAttribute),
       setAttribute(element, kAXValueAttribute, desired as CFString) {
        return "AXValue"
    }
    guard activateAndWait(pid: pid) else {
        throw RequestError(message: "action_failed: the target application did not become frontmost for keyboard input", code: 6)
    }
    guard focusElement(element) else {
        throw RequestError(message: "not_actionable: the text element cannot be focused for keyboard input", code: 6)
    }
    if spec.replace, !postKey("command+a", to: pid) {
        throw RequestError(message: "action_failed: could not select existing text for replacement", code: 6)
    }
    postUnicodeText(spec.text, to: pid)
    return "keyboard"
}

func selectElement(_ element: AXUIElement) throws -> String {
    if isSettable(element, "AXSelected"), setAttribute(element, "AXSelected", true as CFBoolean) {
        return "AXSelected"
    }
    if performAXAction(element, "AXPick") { return "AXPick" }
    var ancestor = parentElement(element)
    for _ in 0..<5 {
        guard let container = ancestor else { break }
        if isSettable(container, "AXSelectedRows"),
           setAttribute(container, "AXSelectedRows", [element] as CFArray) {
            return "AXSelectedRows"
        }
        ancestor = parentElement(container)
    }
    if performAXAction(element, "AXPress") { return "AXPress" }
    throw RequestError(message: "not_actionable: the row or item does not support selection", code: 6)
}

func setChecked(_ spec: ActionSpec, element: AXUIElement) throws -> String {
    guard let desired = spec.checked else { throw RequestError(message: "invalid_argument: set_checked requires a boolean", code: 4) }
    let role = string(element, kAXRoleAttribute) ?? ""
    let current = intAttribute(element, kAXValueAttribute)
    if current == (desired ? 1 : 0) { return "already-set" }
    if role == "AXRadioButton", !desired {
        throw RequestError(message: "unsupported: a checked radio button cannot be unchecked directly", code: 4)
    }
    guard performAXAction(element, "AXPress") else {
        throw RequestError(message: "not_actionable: the checkbox or radio button does not support AXPress", code: 6)
    }
    return "AXPress"
}

func firstDisclosureTriangle(in element: AXUIElement, depth: Int = 0) -> AXUIElement? {
    if depth > 4 { return nil }
    if string(element, kAXRoleAttribute) == "AXDisclosureTriangle" { return element }
    for child in children(element) {
        if let triangle = firstDisclosureTriangle(in: child, depth: depth + 1) { return triangle }
    }
    return nil
}

func setExpanded(_ spec: ActionSpec, element: AXUIElement) throws -> String {
    guard let desired = spec.expanded else { throw RequestError(message: "invalid_argument: expand requires a boolean expanded value", code: 4) }
    let role = string(element, kAXRoleAttribute) ?? ""
    if expandedState(element, axRole: role) == desired { return "already-set" }
    if isSettable(element, "AXExpanded"), setAttribute(element, "AXExpanded", desired as CFBoolean) {
        return "AXExpanded"
    }
    if isSettable(element, "AXDisclosing"), setAttribute(element, "AXDisclosing", desired as CFBoolean) {
        return "AXDisclosing"
    }
    let triangle = role == "AXDisclosureTriangle" ? element : firstDisclosureTriangle(in: element)
    if let triangle, performAXAction(triangle, "AXPress") { return "AXPress disclosure" }
    throw RequestError(message: "not_actionable: the row does not expose expansion through AX", code: 6)
}

func isMenuItem(_ element: AXUIElement) -> Bool {
    (string(element, kAXRoleAttribute) ?? "").hasPrefix("AXMenuItem")
}

func directMenuItems(of element: AXUIElement) -> [AXUIElement] {
    let direct = children(element)
    if let menu = direct.first(where: { string($0, kAXRoleAttribute) == "AXMenu" }) {
        return children(menu).filter(isMenuItem)
    }
    return direct.filter(isMenuItem)
}

func menuTitle(_ element: AXUIElement) -> String {
    collapse(string(element, kAXTitleAttribute) ?? valueString(element, kAXValueAttribute) ?? "", limit: maxTextChars)
}

func pickMenuItem(app: AXUIElement, path: String) throws -> String {
    let normalisedPath = path.replacingOccurrences(of: "->", with: ">")
    let parts = normalisedPath.split(separator: ">", omittingEmptySubsequences: false)
        .map { $0.trimmingCharacters(in: .whitespaces) }
        .filter { !$0.isEmpty }
    guard !parts.isEmpty else { throw RequestError(message: "invalid_argument: menu path is empty", code: 4) }
    guard let bar = axElement(app, "AXMenuBar") else {
        throw RequestError(message: "unavailable: the application has no accessible menu bar", code: 6)
    }
    var choices = children(bar).filter { string($0, kAXRoleAttribute) == "AXMenuBarItem" }
    var current: AXUIElement?
    for (index, part) in parts.enumerated() {
        if index > 0, let parent = current {
            var nextChoices = directMenuItems(of: parent)
            if nextChoices.isEmpty {
                _ = performAXAction(parent, "AXPick") || performAXAction(parent, "AXPress")
                nextChoices = directMenuItems(of: parent)
            }
            choices = nextChoices
        }
        current = choices.first { menuTitle($0).caseInsensitiveCompare(part) == .orderedSame }
        guard current != nil else {
            throw RequestError(message: "not_found: menu path component '\(part)' was not found", code: 4)
        }
    }
    guard let item = current else { throw RequestError(message: "not_found: menu item was not found", code: 4) }
    if bool(item, kAXEnabledAttribute) == false {
        throw RequestError(message: "disabled: the menu item is disabled in the current application state", code: 6)
    }
    if performAXAction(item, "AXPick") { return "AXPick menu" }
    if performAXAction(item, "AXPress") { return "AXPress menu" }
    throw RequestError(message: "not_actionable: the menu item does not support AXPick or AXPress", code: 6)
}

func centre(of rect: [Double]) -> CGPoint {
    CGPoint(x: rect[0] + rect[2] / 2, y: rect[1] + rect[3] / 2)
}

func postMouseMove(_ point: CGPoint) {
    let source = CGEventSource(stateID: .hidSystemState)
    let event = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left)
    event?.post(tap: .cghidEventTap)
}

func scrollAt(point: CGPoint, direction: String, pages: Double, windowRect: [Double]) -> Bool {
    guard pages.isFinite else { return false }
    let amount = min(max(1.0, pages) * max(windowRect[3], windowRect[2], 100.0), Double(Int32.max) - 1)
    var vertical: Int32 = 0
    var horizontal: Int32 = 0
    switch direction.lowercased() {
    case "down": vertical = -Int32(amount)
    case "up": vertical = Int32(amount)
    case "right": horizontal = -Int32(amount)
    case "left": horizontal = Int32(amount)
    default: return false
    }
    let original = CGEvent(source: nil)?.location ?? point
    postMouseMove(point)
    let source = CGEventSource(stateID: .hidSystemState)
    guard let event = CGEvent(scrollWheelEvent2Source: source, units: .pixel, wheelCount: 2,
                              wheel1: vertical, wheel2: horizontal, wheel3: 0) else { return false }
    event.post(tap: .cghidEventTap)
    postMouseMove(original)
    return true
}

func focusTarget(window: AXUIElement, element: AXUIElement?, pid: pid_t) throws -> String {
    guard activateAndWait(pid: pid) else {
        throw RequestError(message: "action_failed: the target application did not become frontmost", code: 6)
    }
    _ = performAXAction(window, "AXRaise")
    if isSettable(window, kAXMainAttribute) { _ = setAttribute(window, kAXMainAttribute, true as CFBoolean) }
    if isSettable(window, kAXFocusedAttribute) { _ = setAttribute(window, kAXFocusedAttribute, true as CFBoolean) }
    if let element {
        guard focusElement(element) else {
            throw RequestError(message: "not_actionable: the target element does not accept AX focus", code: 6)
        }
        return "AXRaise window and AXFocused element"
    }
    return "AXRaise window"
}

// MARK: visual window binding

struct VisualWindow: Encodable {
    let pid: pid_t
    let window_id: CGWindowID
    let bounds: [Double]
    let crop: [Double]?
}

struct OnScreenWindow {
    let id: CGWindowID
    let pid: pid_t
    let layer: Int
    let rect: CGRect
}

/// Front-to-back on-screen windows from the window server. Metadata (bounds/pid/layer) is available
/// without Screen Recording permission; only pixel capture needs it.
func onScreenWindows() -> [OnScreenWindow] {
    guard let list = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { return [] }
    var out: [OnScreenWindow] = []
    for entry in list {
        guard let idNumber = entry[kCGWindowNumber as String] as? NSNumber,
              let pidNumber = entry[kCGWindowOwnerPID as String] as? NSNumber,
              let layerNumber = entry[kCGWindowLayer as String] as? NSNumber,
              let boundsDict = entry[kCGWindowBounds as String] as? [String: Any],
              let rect = CGRect(dictionaryRepresentation: boundsDict as CFDictionary)
        else { continue }
        out.append(OnScreenWindow(id: CGWindowID(idNumber.uint32Value), pid: pid_t(pidNumber.int32Value), layer: layerNumber.intValue, rect: rect))
    }
    return out
}

/// The CG window id backing one AX window: the unique on-screen layer-0 window of the same process whose
/// bounds match the AX frame within 2pt. Ambiguity or absence fails closed — capture or coordinate input
/// must never silently bind to a sibling window.
func cgWindowID(forPID pid: pid_t, axBounds: [Double]) throws -> CGWindowID {
    guard axBounds.count == 4 else {
        throw RequestError(message: "invalid_bounds: the AX window frame is missing", code: 5)
    }
    let matches = onScreenWindows().filter { candidate in
        candidate.pid == pid && candidate.layer == 0
            && abs(Double(candidate.rect.origin.x) - axBounds[0]) <= 2
            && abs(Double(candidate.rect.origin.y) - axBounds[1]) <= 2
            && abs(Double(candidate.rect.width) - axBounds[2]) <= 2
            && abs(Double(candidate.rect.height) - axBounds[3]) <= 2
    }
    guard matches.count == 1, let match = matches.first else {
        throw RequestError(message: "invalid_bounds: no unique on-screen window matches the AX window frame", code: 5)
    }
    return match.id
}

/// One validated coordinate click inside the captured window. Every binding check compares against the
/// screenshot-time identity handed back in `--expected-*`: pid, window id and window bounds within half a
/// point. The event is posted without focusing or raising anything.
func clickAtPoint(_ spec: ActionSpec, app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> String {
    guard let x = spec.x, let y = spec.y, x.isFinite, y.isFinite else {
        throw RequestError(message: "invalid_bounds: click-at requires finite --x and --y", code: 4)
    }
    guard x >= 0, y >= 0, x < windowRect[2], y < windowRect[3] else {
        throw RequestError(message: "invalid_bounds: coordinates (\(x), \(y)) are outside the captured window", code: 4)
    }
    guard let expectedPid = spec.expectedPid, expectedPid == pid else {
        throw RequestError(message: "stale_ref: the captured window belongs to a different process", code: 5)
    }
    guard let expectedId = spec.expectedWindowId else {
        throw RequestError(message: "invalid_argument: click-at requires --expected-window-id from a fresh screenshot", code: 4)
    }
    guard spec.expectedWindowBounds.count == 4,
          zip(spec.expectedWindowBounds, windowRect).allSatisfy({ abs($0 - $1) <= 0.5 }) else {
        throw RequestError(message: "invalid_bounds: the window moved or resized since the screenshot was captured", code: 5)
    }
    guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
        throw RequestError(message: "unavailable: the captured window's application is not frontmost", code: 3)
    }
    guard let focused = axElement(app, kAXFocusedWindowAttribute), CFEqual(focused, window) else {
        throw RequestError(message: "unavailable: the captured window is no longer the focused window", code: 3)
    }
    let windowId = try cgWindowID(forPID: pid, axBounds: windowRect)
    guard windowId == expectedId else {
        throw RequestError(message: "stale_ref: the on-screen window changed since the screenshot was captured", code: 5)
    }
    let point = CGPoint(x: windowRect[0] + x, y: windowRect[1] + y)
    // CGWindowListCopyWindowInfo is ordered front-to-back: the first window covering the target pixel
    // must be the captured one, otherwise the click would land on whatever occludes it.
    let covering = onScreenWindows().filter { $0.layer >= 0 && $0.rect.contains(point) }
    guard covering.first?.id == windowId else {
        throw RequestError(message: "invalid_bounds: the target pixel is covered by another window", code: 5)
    }
    guard let down = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: point, mouseButton: .left),
          let up = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: point, mouseButton: .left) else {
        throw RequestError(message: "action_failed: could not create the click event", code: 6)
    }
    down.post(tap: .cghidEventTap)
    up.post(tap: .cghidEventTap)
    return "CGEvent click"
}

func performSpecifiedAction(_ spec: ActionSpec, app: AXUIElement, window: AXUIElement, windowRect: [Double], walker: Walker, pid: pid_t,
                            resolvedElement: AXUIElement? = nil) throws -> (method: String, nodeUsed: Bool) {
    let element: AXUIElement?
    if spec.node.isEmpty {
        element = nil
    } else if let resolvedElement {
        element = resolvedElement
    } else {
        element = try resolveActionElement(spec, walker: walker)
    }
    switch spec.name {
    case "press":
        guard let element else { throw RequestError(message: "invalid_argument: press requires --node", code: 4) }
        if performAXAction(element, "AXPress") { return ("AXPress", true) }
        if performAXAction(element, "AXConfirm") { return ("AXConfirm", true) }
        throw RequestError(message: "not_actionable: the element does not support AXPress", code: 6)
    case "type":
        guard let element else { throw RequestError(message: "invalid_argument: type requires --node", code: 4) }
        return (try typeText(spec, element: element, pid: pid), true)
    case "select":
        guard let element else { throw RequestError(message: "invalid_argument: select requires --node", code: 4) }
        return (try selectElement(element), true)
    case "set-checked":
        guard let element else { throw RequestError(message: "invalid_argument: set_checked requires --node", code: 4) }
        return (try setChecked(spec, element: element), true)
    case "expand":
        guard let element else { throw RequestError(message: "invalid_argument: expand requires --node", code: 4) }
        return (try setExpanded(spec, element: element), true)
    case "menu":
        _ = try focusTarget(window: window, element: nil, pid: pid)
        return (try pickMenuItem(app: app, path: spec.path), false)
    case "focus":
        return (try focusTarget(window: window, element: element, pid: pid), element != nil)
    case "scroll":
        _ = try focusTarget(window: window, element: nil, pid: pid)
        let rect = element.flatMap(frame) ?? windowRect
        guard scrollAt(point: centre(of: rect), direction: spec.direction, pages: spec.pages, windowRect: windowRect) else {
            throw RequestError(message: "invalid_argument: scroll direction must be up, down, left or right", code: 4)
        }
        return ("CGEvent scroll", element != nil)
    case "key":
        _ = try focusTarget(window: window, element: element, pid: pid)
        guard postKey(spec.text, to: pid) else { throw RequestError(message: "invalid_argument: unsupported key chord \(spec.text)", code: 4) }
        return ("CGEvent key", element != nil)
    case "click-at":
        return (try clickAtPoint(spec, app: app, window: window, windowRect: windowRect, pid: pid), false)
    default:
        throw RequestError(message: "unsupported: unknown AX action '\(spec.name)'", code: 4)
    }
}

// MARK: main

struct ActionResult: Encodable {
    let ok = true
    let action: String
    let method: String
    let window_open: Bool
    let window_changed: Bool
}

struct RequestOutput {
    let data: Data
    var cacheWalk: String? = nil
    var cacheHit: Bool? = nil
}

func runRequest(_ args: [String], cache: ActionElementCache) throws -> RequestOutput {
    let opts = try parseOptions(args)
    guard AXIsProcessTrusted() else {
        throw RequestError(message: """
        axdump needs the Accessibility permission. Open System Settings > Privacy & Security > Accessibility, \
        enable the terminal app you run this from, then run axdump again.
        """, code: 2)
    }
    let (pid, appName) = try findApp(opts)
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 1.0)
    // Electron and some cross-platform applications expose a useful tree only after this opt-in.
    // Rejection is harmless and intentionally ignored; the attempt is memoized per pid.
    applyManualAccessibilityOnce(app, pid: pid, enabled: opts.manualAccessibility)

    var window: AXUIElement?
    var windowFrame: [Double]?
    var title = ""
    var cachedElement: AXUIElement?
    var cachedFrame: [Double]?
    var cacheHit = false
    if let spec = opts.action, !spec.node.isEmpty, !spec.cacheWalk.isEmpty,
       let validated = try validatedCachedActionElement(
           spec, cache: cache, pid: pid, requestedWindowTitle: opts.windowTitle,
           requireEnabled: spec.name != "window-info") {
        cachedElement = validated.snapshot.element
        cachedFrame = validated.frame
        cacheHit = true
        window = validated.snapshot.window
        windowFrame = validated.windowFrame
        title = validated.windowTitle
    }

    if window == nil {
        guard let pickedWindow = pickWindow(app, title: opts.windowTitle), let pickedFrame = frame(pickedWindow) else {
            if opts.windowTitle.isEmpty {
                throw RequestError(message: "pid \(pid) has no accessible window (is it running, on screen and not minimised?)", code: 3)
            }
            throw RequestError(message: "pid \(pid) has no accessible window titled '\(opts.windowTitle)'", code: 3)
        }
        window = pickedWindow
        windowFrame = pickedFrame
        title = collapse(string(pickedWindow, kAXTitleAttribute) ?? "", limit: maxContextChars)
    }
    guard let window, let windowFrame else {
        throw RequestError(message: "unavailable: could not bind the target window", code: 3)
    }

    var walker = Walker(window: windowFrame, windowTitle: title, opts: opts, deadline: Date().addingTimeInterval(opts.timeout))
    walker.windowElement = window
    if !cacheHit {
        if let action = opts.action, !action.node.isEmpty, let index = nodeIndex(action.node), index >= 0 {
            walker.stopAfterElement = index
        }
        if opts.action == nil {
            // A full walk is the cache generation boundary even if extraction later fails or truncates.
            cache.invalidate()
            let focus = focusedState(app: app, window: window, maxDepth: opts.maxDepth)
            walker.focusedElement = focus.focused
            walker.focusRegion = focus.region
        }
        if opts.action == nil || opts.action?.node.isEmpty == false {
            walker.visit(window, parentRole: nil, groupTitle: "", siblings: [], depth: 0)
        }
    }
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    if let spec = opts.action, spec.name == "window-info" || spec.name == "click-at", !opts.windowTitle.isEmpty {
        // Same-title siblings make the window binding ambiguous: never capture or click whichever one
        // happened to be focused.
        let matching = axElements(app, kAXWindowsAttribute).filter { usableWindow($0) && windowMatches($0, title: opts.windowTitle) }
        if matching.count > 1 {
            throw RequestError(message: "invalid_argument: multiple windows titled '\(opts.windowTitle)' are open; visual reads and coordinate input require a unique exact title", code: 4)
        }
    }
    if let spec = opts.action, spec.name == "window-info" {
        guard CGPreflightScreenCaptureAccess() else {
            throw RequestError(message: "permission_denied: axdump needs Screen Recording permission for window capture", code: 2)
        }
        var crop: [Double]? = nil
        if !spec.node.isEmpty {
            let element: AXUIElement
            if let cachedElement {
                element = cachedElement
            } else {
                element = try resolveActionElement(spec, walker: walker, requireEnabled: false)
            }
            guard let elementFrame = cachedFrame ?? frame(element) else {
                throw RequestError(message: "invalid_bounds: the crop element has no frame", code: 5)
            }
            crop = elementFrame
        }
        let windowId = try cgWindowID(forPID: pid, axBounds: windowFrame)
        var output = RequestOutput(data: try encoder.encode(VisualWindow(pid: pid, window_id: windowId, bounds: windowFrame, crop: crop)))
        output.cacheHit = cacheHit
        return output
    }
    if let spec = opts.action {
        guard !spec.name.isEmpty else { throw RequestError(message: "invalid_argument: --act requires an action name", code: 4) }
        let beforeWindow = readWindowState(app: app, window: window)
        let result = try performSpecifiedAction(
            spec, app: app, window: window, windowRect: windowFrame, walker: walker, pid: pid,
            resolvedElement: cachedElement)
        let afterWindow = readWindowState(app: app, window: window)
        var output = RequestOutput(data: try encoder.encode(ActionResult(
            action: spec.name, method: result.method,
            window_open: afterWindow.open, window_changed: windowStateChanged(beforeWindow, afterWindow))))
        output.cacheHit = cacheHit
        return output
    }
    let reader = CollectionReader(elementIDs: walker.elementIDs, deadline: walker.deadline,
                                  rowLimit: max(1, opts.maxElements), attrCache: walker.attrCache)
    var collections: [DumpCollection] = []
    var seenContainers = Set<AXKey>()
    for container in walker.collectionContainers {
        if Date() > walker.deadline { break }
        guard seenContainers.insert(AXKey(element: container.element)).inserted else { continue }
        if let collection = reader.extract(container.element, axRole: container.role, index: collections.count) {
            collections.append(collection)
        }
    }
    let size = [Int(windowFrame[2]), Int(windowFrame[3])]
    let dump = Dump(viewport: size, docSize: size, title: title, app: appName,
                    origin: [windowFrame[0], windowFrame[1]], elements: walker.elements, collections: collections)
    var output = RequestOutput(data: try encoder.encode(dump))
    output.cacheWalk = cache.store(
        pid: pid, requestedWindowTitle: opts.windowTitle, windowTitle: title,
        windowFrame: windowFrame, window: window, sheetCount: liveSheetsCount(window), walker: walker)
    return output
}

func errorFrame(code: Int32, message: String) -> Data {
    let object: [String: Any] = ["ok": false, "code": Int(code), "error": message]
    return (try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]))
        ?? Data("{\"code\":6,\"error\":\"encoding error\",\"ok\":false}".utf8)
}

func successFrame(_ output: RequestOutput) -> Data {
    var frame = Data("{\"ok\":true,\"result\":".utf8)
    frame.append(output.data)
    var cache: [String: Any] = [:]
    if let walk = output.cacheWalk { cache["walk"] = walk }
    if let hit = output.cacheHit { cache["hit"] = hit }
    if !cache.isEmpty, let encoded = try? JSONSerialization.data(withJSONObject: cache, options: [.sortedKeys]) {
        frame.append(Data(",\"cache\":".utf8))
        frame.append(encoded)
    }
    frame.append(Data("}".utf8))
    return frame
}

let arguments = Array(CommandLine.arguments.dropFirst())
if arguments == ["--stdio"] {
    FileHandle.standardOutput.write(Data("{\"protocol\":1}\n".utf8))
    let stdioCache = ActionElementCache()
    while let line = readLine() {
        autoreleasepool {
            let frame: Data
            if let lineData = line.data(using: .utf8),
               let parsed = try? JSONSerialization.jsonObject(with: lineData),
               let args = parsed as? [String] {
                do {
                    frame = successFrame(try runRequest(args, cache: stdioCache))
                } catch let error as RequestError {
                    frame = errorFrame(code: error.code, message: error.message)
                } catch {
                    frame = errorFrame(code: 6, message: "encoding error: \(error.localizedDescription)")
                }
            } else {
                frame = errorFrame(code: 1, message: "invalid request: expected a JSON array of argument strings")
            }
            FileHandle.standardOutput.write(frame)
            FileHandle.standardOutput.write(Data("\n".utf8))
        }
    }
    exit(0)
}
do {
    let output = try runRequest(arguments, cache: ActionElementCache())
    FileHandle.standardOutput.write(output.data)
    FileHandle.standardOutput.write(Data("\n".utf8))
} catch let error as RequestError {
    FileHandle.standardError.write(Data((error.message + "\n").utf8))
    exit(error.code)
} catch {
    FileHandle.standardError.write(Data(("encoding error: \(error.localizedDescription)\n").utf8))
    exit(6)
}
