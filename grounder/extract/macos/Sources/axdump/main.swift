import Accessibility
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
    var amount = 0
    var node = ""
    var text = ""
    var replace: Bool?
    var submit = false
    var values: [String] = []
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
    var toX: Double?
    var toY: Double?
    var expectedPid: pid_t?
    var expectedWindowId: CGWindowID?
    var expectedWindowBounds: [Double] = []
    var cacheWalk = ""
    var preferPhysical = false
    var setValue: Double?
    var additive = false
}

struct Options {
    var pid: pid_t?
    var appName: String?
    var frontmost = false
    var maxDepth = 40
    var maxElements = 2000
    var maxRows = 120
    var timeout = 10.0
    var windowTitle = ""
    var manualAccessibility = true
    var activateOnly = false
    var listWindows = false
    var listApps = false
    var action: ActionSpec?
}

struct AppListEntry: Codable {
    let app: String
    let windows: [String]
}

struct AppListResult: Codable {
    let apps: [AppListEntry]
}

struct ActivationResult: Codable {
    let pid: pid_t
    let name: String
    let frontmost: Bool
}

struct WindowListEntry: Codable {
    let title: String
    let role: String
    let subrole: String
    let frame: [Double]
    let focused: Bool
    let main: Bool
    let modal: Bool
    let minimized: Bool
}

struct WindowListResult: Codable {
    let pid: pid_t
    let name: String
    let windows: [WindowListEntry]
}

struct RequestError: Error {
    let message: String
    let code: Int32
    /// True only when the error was raised during pre-dispatch validation, before any mutation of the
    /// target application: the action deterministically never happened.
    var preDispatch: Bool = false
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
        case "--max-rows": opts.maxRows = Int(try value()) ?? opts.maxRows
        case "--timeout":
            let parsed = Double(try value()) ?? opts.timeout
            if parsed.isFinite, parsed > 0 { opts.timeout = parsed }
        case "--window-title": opts.windowTitle = try value()
        case "--manual-accessibility": opts.manualAccessibility = true
        case "--activate-only": opts.activateOnly = true
        case "--list-windows": opts.listWindows = true
        case "--list-apps": opts.listApps = true
        case "--act":
            var action = opts.action ?? ActionSpec()
            action.name = try value()
            opts.action = action
        case "--node": opts.action?.node = try value()
        case "--text": opts.action?.text = try value()
        case "--replace": opts.action?.replace = parseBool(try value(), fallback: true)
        case "--submit": opts.action?.submit = parseBool(try value(), fallback: false)
        case "--value": opts.action?.values.append(try value())
        case "--checked": opts.action?.checked = parseBool(try value(), fallback: false)
        case "--amount": opts.action?.amount = Int(try value()) ?? 0
        case "--expanded": opts.action?.expanded = parseBool(try value(), fallback: false)
        case "--path": opts.action?.path = try value()
        case "--set-value":
            let parsed = Double(try value())
            if let parsed, parsed.isFinite { opts.action?.setValue = parsed }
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
        case "--to-x":
            let parsed = Double(try value())
            if let parsed, parsed.isFinite { opts.action?.toX = parsed }
        case "--to-y":
            let parsed = Double(try value())
            if let parsed, parsed.isFinite { opts.action?.toY = parsed }
        case "--expected-pid": opts.action?.expectedPid = pid_t(try value())
        case "--expected-window-id": opts.action?.expectedWindowId = CGWindowID(try value())
        case "--expected-window-bounds":
            opts.action?.expectedWindowBounds = try value().split(separator: ",").compactMap { Double($0) }
        case "--cache-walk": opts.action?.cacheWalk = try value()
        case "--prefer-physical": opts.action?.preferPhysical = parseBool(try value(), fallback: false)
        case "--additive": opts.action?.additive = parseBool(try value(), fallback: false)
        case "--no-manual-accessibility": opts.manualAccessibility = false
        default: throw RequestError(message: "usage: axdump --pid <pid> | --app <name> | --frontmost [--max-depth N] [--max-elements N] [--timeout SECONDS] [--act ACTION options]", code: 1)
        }
        i += 1
    }
    if !opts.listApps && [opts.pid != nil, opts.appName != nil, opts.frontmost].filter({ $0 }).count != 1 {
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
    let matches = NSWorkspace.shared.runningApplications.filter {
        $0.localizedName?.lowercased() == name || $0.bundleIdentifier?.lowercased() == name
    }
    if let app = matches.first(where: { $0.activationPolicy == .regular }) ?? matches.first {
        return (app.processIdentifier, app.localizedName ?? "")
    }
    // A long-lived helper process never pumps its main runloop, so NSWorkspace's application list
    // goes stale within seconds of spawn and cold-launched apps stay invisible to it for a long time.
    // The window server is authoritative and always current: resolve the owner pid of any on-screen
    // window whose owner name matches before declaring the app absent.
    let windowMatch = onScreenWindows().first { $0.owner.lowercased() == name && $0.layer == 0 }
        ?? onScreenWindows().first { $0.owner.lowercased() == name }
    if let windowMatch {
        return (windowMatch.pid, windowMatch.owner)
    }
    throw RequestError(message: "no running app named '\(opts.appName!)'", code: 3)
}

// MARK: attribute access

/// Offline instrumentation: every AX IPC round trip is counted when AXDUMP_COUNT_IPC=1, so the effect
/// of batching can be measured without a profiler. Batched copies count as one round trip each.
enum IPCCounter {
    static var enabled = ProcessInfo.processInfo.environment["AXDUMP_COUNT_IPC"] == "1"
    static var singleReads = 0
    static var batchedReads = 0
    static var batchedAttributes = 0
    static var actionNameReads = 0

    static var totalRoundTrips: Int { singleReads + batchedReads + actionNameReads }

    static func report() {
        guard enabled else { return }
        let line = "ipc: single=\(singleReads) batched=\(batchedReads) batchedAttributes=\(batchedAttributes) actionNames=\(actionNameReads) total=\(totalRoundTrips)\n"
        FileHandle.standardError.write(Data(line.utf8))
    }
}

func attribute(_ el: AXUIElement, _ name: String) -> CFTypeRef? {
    if IPCCounter.enabled { IPCCounter.singleReads += 1 }
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(el, name as CFString, &value) == .success ? value : nil
}

/// Fetch one node's hot attribute set in a single IPC round trip. Unsupported attributes come back as
/// CFNull or an AXValue-wrapped AXError; absent values mean the same thing they meant for the singly
/// copied attributes. If the batched call itself fails, fall back to the old
/// per-attribute path so a nonconforming app never changes extraction semantics.
func attributes(_ el: AXUIElement, names: [String]) -> [String: CFTypeRef] {
    guard !names.isEmpty else { return [:] }
    if IPCCounter.enabled {
        IPCCounter.batchedReads += 1
        IPCCounter.batchedAttributes += names.count
    }
    var values: CFArray?
    let error = AXUIElementCopyMultipleAttributeValues(el, names as CFArray, [], &values)
    if error == .invalidUIElement || error == .apiDisabled { return [:] }
    if error == .cannotComplete {
        // The element may be dying or the application may just be overloaded: one cheap probe decides.
        // A dead element abandons the read entirely; a live one falls through to per-attribute reads.
        return attribute(el, kAXRoleAttribute) == nil ? [:] : perAttributeRead(el, names: names)
    }
    if error == .success, let values {
        let objects = values as [AnyObject]
        if objects.count == names.count {
            var out: [String: CFTypeRef] = [:]
            for (name, value) in zip(names, objects) {
                if CFGetTypeID(value) == CFNullGetTypeID() { continue }
                if CFGetTypeID(value) == AXValueGetTypeID(), AXValueGetType(value as! AXValue) == .axError { continue }
                out[name] = value
            }
            return out
        }
        // A nonconforming app answered with the wrong count: fall through to the per-attribute loop,
        // which is the semantics the batched path must never change.
    }
    return perAttributeRead(el, names: names)
}

func perAttributeRead(_ el: AXUIElement, names: [String]) -> [String: CFTypeRef] {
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
        if let value = raw as? Date { return dateValueDisplayString(value) }
        if CFGetTypeID(raw) == CFDateGetTypeID() { return dateValueDisplayString((raw as! CFDate) as Date) }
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
    if let value = raw as? Date { return dateValueDisplayString(value) }
    if CFGetTypeID(raw) == CFDateGetTypeID() { return dateValueDisplayString((raw as! CFDate) as Date) }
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
    if IPCCounter.enabled { IPCCounter.actionNameReads += 1 }
    var names: CFArray?
    return AXUIElementCopyActionNames(el, &names) == .success ? (names as? [String]) ?? [] : []
}

/// Visible text of a separate static label element associated through AXTitleUIElement, when present.
func staticLabelText(_ el: AXUIElement) -> String? {
    guard let label = axElement(el, "AXTitleUIElement") else { return nil }
    return string(label, kAXValueAttribute) ?? string(label, kAXTitleAttribute)
}

/// Same lookup over an already-fetched batched attribute set: the AXTitleUIElement reference itself
/// costs no extra IPC, only the label element's own text does.
func staticLabelText(_ attrs: AXAttributes) -> String? {
    guard let label = attrs.axElement("AXTitleUIElement") else { return nil }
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

func owningWindow(_ element: AXUIElement) -> AXUIElement? {
    var current: AXUIElement? = element
    for _ in 0..<20 {
        guard let node = current else { return nil }
        if usableWindow(node) { return node }
        current = axElement(node, kAXParentAttribute)
    }
    return nil
}

func windowListEntries(app: AXUIElement) -> [WindowListEntry] {
    let focused = axElement(app, kAXFocusedWindowAttribute)
    let main = axElement(app, kAXMainWindowAttribute)
    return axElements(app, kAXWindowsAttribute).filter(usableWindow).map { window in
        WindowListEntry(
            title: string(window, kAXTitleAttribute) ?? "",
            role: string(window, kAXRoleAttribute) ?? "",
            subrole: string(window, kAXSubroleAttribute) ?? "",
            frame: frame(window) ?? [],
            focused: focused.map { CFEqual($0, window) } ?? false,
            main: main.map { CFEqual($0, window) } ?? false,
            modal: bool(window, "AXModal") ?? false,
            minimized: bool(window, "AXMinimized") ?? false)
    }
}

/// Pick the focused/main window normally. When a caller declares a window title, never fall back to another
/// window: acting on the wrong native window is a privacy and correctness failure, not a recoverable miss.
func pickWindow(_ app: AXUIElement, title target: String = "") -> AXUIElement? {
    let windows = axElements(app, kAXWindowsAttribute).filter(usableWindow)
    if !target.isEmpty {
        if let focused = axElement(app, kAXFocusedWindowAttribute), let owner = owningWindow(focused), windowMatches(owner, title: target) { return owner }
        if let main = axElement(app, kAXMainWindowAttribute), let owner = owningWindow(main), windowMatches(owner, title: target) { return owner }
        return windows.first { windowMatches($0, title: target) }
    }
    if let focused = axElement(app, kAXFocusedWindowAttribute), let owner = owningWindow(focused) { return owner }
    if let main = axElement(app, kAXMainWindowAttribute), let owner = owningWindow(main) { return owner }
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
/// (label, value) pairs a control publishes through AXCustomContent (an archived [AXCustomContent]).
/// System Settings sliders name their ends this way ("Long" at 0%, "Short" at 100%) and nowhere else.
func customContentEntries(_ el: AXUIElement) -> [(label: String, value: String)] {
    guard let raw = attribute(el, "AXCustomContent"), CFGetTypeID(raw) == CFDataGetTypeID() else { return [] }
    let data = (raw as! CFData) as Data
    // The archive nests attributed strings (with attribute dictionaries) inside each entry, so secure
    // decoding must allow those container classes alongside AXCustomContent itself.
    let classes: [AnyClass] = [NSArray.self, AXCustomContent.self, NSAttributedString.self, NSDictionary.self, NSString.self]
    guard let object = try? NSKeyedUnarchiver.unarchivedObject(ofClasses: classes, from: data),
          let items = object as? [AXCustomContent] else { return [] }
    return items.map { (label: $0.label, value: $0.value) }
}

func sliderText(value: Double?, element el: AXUIElement) -> String? {
    let ends = sliderEndLabels(customContentEntries(el))
    return sliderValueText(value: value, min: number(el, "AXMinValue")?.doubleValue, max: number(el, "AXMaxValue")?.doubleValue,
                           minLabel: ends.0, maxLabel: ends.1)
}

func elementStateValue(_ el: AXUIElement, axRole: String, secure: Bool) -> String? {
    guard !secure else { return nil }
    if ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXDateTimeArea"].contains(axRole) {
        return cappedValue(valueString(el, kAXValueAttribute))
    }
    if axRole == "AXPopUpButton" {
        return cappedValue(popupSelectedTitle(el) ?? valueString(el, kAXValueAttribute))
    }
    if axRole == "AXSlider" {
        return sliderText(value: number(el, kAXValueAttribute)?.doubleValue, element: el)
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
        if ["AXGroup", "AXToolbar", "AXRadioGroup", "AXTabGroup", "AXScrollArea", "AXPopover", "AXPanel", "AXFloatingWindow"].contains(string(current, kAXRoleAttribute) ?? "") {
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
    /// AXManualAccessibility attempts keyed by (pid, launch date). Only terminal answers are memoized —
    /// success or a definite rejection — so transient failures are retried on the next request and a
    /// relaunched application always gets a fresh attempt.
    var manualAccessibilityMemo: [String: Bool] = [:]
    var generation = 0
    var token = ""
    var pid: pid_t = 0
    var requestedWindowTitle = ""
    var windowTitle = ""
    var windowFrame: [Double] = []
    var window: AXUIElement?
    var sheetCount = 0
    var windowCount = 0
    var windowWasFocusedOrMain = false
    var elements: [Int: CachedElementSnapshot] = [:]

    func store(pid: pid_t, requestedWindowTitle: String, windowTitle: String, windowFrame: [Double],
                        window: AXUIElement, windowState: WindowState, walker: Walker) -> String {
        generation += 1
        token = "\(session)-\(generation)"
        self.pid = pid
        self.requestedWindowTitle = requestedWindowTitle
        self.windowTitle = windowTitle
        self.windowFrame = windowFrame
        self.window = window
        sheetCount = windowState.sheetCount
        windowCount = windowState.windowCount
        windowWasFocusedOrMain = windowState.focused
            || (windowState.mainWindow.map { CFEqual($0, window) } ?? false)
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
        windowCount = 0
        windowWasFocusedOrMain = false
        elements = [:]
    }

    func element(pid: pid_t, requestedWindowTitle: String, walk: String, node: String) -> CachedElementSnapshot? {
        guard !walk.isEmpty, walk == token, self.pid == pid, self.requestedWindowTitle == requestedWindowTitle,
              let index = nodeIndex(node), index >= 0 else { return nil }
        return elements[index]
    }

    /// Electron and some cross-platform applications expose a useful tree only after this opt-in.
    /// Rejection is harmless and intentionally ignored: the ordinary walk is the fallback.
    func applyManualAccessibilityOnce(_ app: AXUIElement, pid: pid_t, enabled: Bool) {
        guard enabled else { return }
        let key = launchDateKey(pid)
        guard manualAccessibilityMemo[key] == nil else { return }
        let error = AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, true as CFBoolean)
        switch error {
        case .success, .attributeUnsupported, .illegalArgument, .notImplemented:
            if manualAccessibilityMemo.count >= 128 { manualAccessibilityMemo.removeAll(keepingCapacity: true) }
            manualAccessibilityMemo[key] = true
        default:
            // Transient failure (timeout, cannotComplete, invalid element): do not memoize, retry next time.
            break
        }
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
    "AXDisclosureLevel", "AXDisclosedByRow", "AXTitleUIElement", "AXOrientation", "AXHeader",
]

func checkedJSON(_ attrs: AXAttributes, axRole: String) -> JSONValue? {
    // AXSelected can mean the item is highlighted. Only interpret an explicit
    // checkmark or an explicitly empty mark, never a missing or custom glyph.
    if axRole.hasPrefix("AXMenuItem") {
        switch attrs.string("AXMenuItemMarkChar") {
        case "✓": return .bool(true)
        case "": return .bool(false)
        default: return nil
        }
    }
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
    if let value = attrs.valueString(kAXValueAttribute)?.lowercased() {
        if ["1", "true", "expanded"].contains(value) { return true }
        if ["0", "false", "collapsed"].contains(value) { return false }
    }
    return nil
}

func dateValueDisplayString(_ date: Date) -> String {
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.dateFormat = "yyyy-MM-dd HH:mm:ss"
    return formatter.string(from: date)
}

func dateAttribute(_ element: AXUIElement, _ name: String = kAXValueAttribute) -> Date? {
    guard let raw = attribute(element, name) else { return nil }
    if let value = raw as? Date { return value }
    if CFGetTypeID(raw) == CFDateGetTypeID() { return (raw as! CFDate) as Date }
    return nil
}

func elementStateValue(_ attrs: AXAttributes, element el: AXUIElement, axRole: String, secure: Bool) -> String? {
    guard !secure else { return nil }
    if ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXDateTimeArea"].contains(axRole) {
        return cappedValue(attrs.valueString(kAXValueAttribute))
    }
    if axRole == "AXPopUpButton" {
        return cappedValue(popupSelectedTitle(el) ?? attrs.valueString(kAXValueAttribute))
    }
    if axRole == "AXSlider" {
        // Sliders expose their position only as AXValue inside AXMinValue...AXMaxValue; without it an
        // agent cannot aim an adjust or read back where the control landed.
        return sliderText(value: attrs.number(kAXValueAttribute)?.doubleValue, element: el)
    }
    return nil
}


func documentLocation(_ element: AXUIElement) -> String? {
    var value: AnyObject?
    guard AXUIElementCopyAttributeValue(element, "AXDocument" as CFString, &value) == .success,
          let raw = value else { return nil }
    if let text = raw as? String, !text.isEmpty { return text }
    if let url = raw as? URL { return url.absoluteString }
    if CFGetTypeID(raw) == CFURLGetTypeID() {
        return (raw as! CFURL as URL).absoluteString
    }
    return nil
}

func attachedSheets(_ window: AXUIElement) -> [AXUIElement] {
    let declared = axElements(window, "AXSheets")
    if !declared.isEmpty { return declared }
    return axElements(window, kAXChildrenAttribute).filter { string($0, kAXRoleAttribute) == "AXSheet" }
}

func interactionBounds(windowFrame: [Double], sheets: [AXUIElement]) -> [Double] {
    unionRects([windowFrame] + sheets.compactMap { frame($0) })
}

func isAttachedSheet(_ candidate: AXUIElement, of window: AXUIElement) -> Bool {
    attachedSheets(window).contains { CFEqual($0, candidate) }
}

func elementIsInsideAnySheet(_ element: AXUIElement, sheets: [AXUIElement]) -> Bool {
    guard !sheets.isEmpty else { return false }
    var current: AXUIElement? = element
    for _ in 0..<20 {
        guard let node = current else { return false }
        if sheets.contains(where: { CFEqual($0, node) }) { return true }
        current = axElement(node, kAXParentAttribute)
    }
    return false
}

func sameWindowIdentity(_ lhs: AXUIElement, _ rhs: AXUIElement) -> Bool {
    // Cross-toolkit applications can reuse element tokens for the same role in sibling document windows.
    // Equality is evidence only when the visible window frame/title agrees too.
    let leftFrame = frame(lhs), rightFrame = frame(rhs)
    if let leftFrame, let rightFrame, !boundsMatch(leftFrame, rightFrame, tolerance: 2.0) { return false }
    let leftTitle = string(lhs, kAXTitleAttribute), rightTitle = string(rhs, kAXTitleAttribute)
    if let leftTitle, let rightTitle, leftTitle != rightTitle { return false }
    return CFEqual(lhs, rhs)
}

func focusedOnWindowOrAttachedSheet(app: AXUIElement, window: AXUIElement) -> Bool {
    guard let focused = axElement(app, kAXFocusedWindowAttribute) else { return false }
    return sameWindowIdentity(focused, window) || isAttachedSheet(focused, of: window)
}

func raiseWindowForInput(app: AXUIElement, window: AXUIElement, timeout: TimeInterval = 0.6) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        _ = performAXAction(window, "AXRaise")
        if isSettable(window, kAXMainAttribute) { _ = setAttribute(window, kAXMainAttribute, true as CFBoolean) }
        if isSettable(window, kAXFocusedAttribute) { _ = setAttribute(window, kAXFocusedAttribute, true as CFBoolean) }
        if focusedOnWindowOrAttachedSheet(app: app, window: window) { return true }
        Thread.sleep(forTimeInterval: 0.05)
    }
    return focusedOnWindowOrAttachedSheet(app: app, window: window)
}

struct Walker {
    let window: [Double]
    let visibilityFrames: [[Double]]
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
    var partialTree = false

    var done: Bool {
        elements.count >= opts.maxElements || Date() > deadline || stopAfterElement.map { elements.count > $0 } == true
    }

    /// Lazily merge AXValue into a cached attribute set for one non-secure element, so the value is
    /// paid for at most once per element per walk and secure roles never expose it.
    mutating func valueMergedAttrs(_ el: AXUIElement, base: AXAttributes, secure: Bool) -> AXAttributes {
        if secure || base.value(kAXValueAttribute) != nil { return base }
        var merged = base.values
        if base.string(kAXRoleAttribute)?.hasPrefix("AXMenuItem") == true {
            let menu = attributes(el, names: [kAXValueAttribute, "AXMenuItemMarkChar"])
            merged.merge(menu) { _, value in value }
        } else {
            guard let raw = attribute(el, kAXValueAttribute) else { return base }
            merged[kAXValueAttribute] = raw
        }
        let out = AXAttributes(values: merged)
        attrCache[AXKey(element: el)] = out
        return out
    }

    /// Text of the static-text children of `parent`, used as sibling context. Each child's hot attribute
    /// set is fetched once here and reused when visit() reaches the child moments later, so the sibling
    /// scan is amortised into the per-node batched read the walk would have paid anyway.
    mutating func siblingTexts(_ kids: [AXUIElement]) -> [LabelledFrame] {
        kids.compactMap { kid in
            let attrs = attrsFor(kid)
            guard attrs.string(kAXRoleAttribute) == "AXStaticText" else { return nil }
            let merged = valueMergedAttrs(kid, base: attrs, secure: false)
            guard let text = merged.valueString(kAXValueAttribute) ?? merged.string(kAXTitleAttribute) else { return nil }
            return LabelledFrame(text: text, frame: attrs.frame() ?? [])
        }
    }

    /// Batched attributes for one node, reused across the whole walk once fetched.
    mutating func attrsFor(_ el: AXUIElement) -> AXAttributes {
        let key = AXKey(element: el)
        if let hit = attrCache[key] { return hit }
        let attrs = AXAttributes(el, names: walkerNodeAttributeNames)
        attrCache[key] = attrs
        return attrs
    }

    /// rowStaticText mirrored over batched attribute sets: children arrays come from the parent's
    /// already-fetched attributes and each descendant pays at most one batched read.
    mutating func rowStaticTextWalking(_ attrs: AXAttributes, element el: AXUIElement, depth: Int = 0) -> String? {
        if depth > 3 { return nil }
        if attrs.string(kAXRoleAttribute) == "AXStaticText" {
            let merged = valueMergedAttrs(el, base: attrs, secure: false)
            return merged.valueString(kAXValueAttribute) ?? merged.string(kAXTitleAttribute)
        }
        for child in attrs.children() {
            if let text = rowStaticTextWalking(attrsFor(child), element: child, depth: depth + 1), !text.isEmpty { return text }
        }
        return nil
    }

    mutating func visit(_ el: AXUIElement, parentRole: String?, groupTitle: String, siblings: [LabelledFrame], depth: Int,
                        inCollection: Bool = false, insideCard: Bool = false, radioGroup: String = "", activeRegion: Bool = false) {
        let key = AXKey(element: el)
        if done || depth > opts.maxDepth {
            if opts.action == nil && !visited.contains(key) { partialTree = true }
            return
        }
        guard visited.insert(key).inserted else { return }
        let attrs = attrsFor(el)
        let axRole = attrs.string(kAXRoleAttribute) ?? ""
        let axSubrole = attrs.string(kAXSubroleAttribute)
        let secureRole = isSecureTextRole(axRole, subrole: axSubrole)
        let inActiveRegion = activeRegion || focusRegion == key || ["AXSheet", "AXDialog", "AXMenu", "AXPopover", "AXPanel", "AXFloatingWindow"].contains(axRole)
        if isVolatileStatusChrome(axRole: axRole, identifier: attrs.string("AXIdentifier")) { return }
        // A role already retained and mapped without actions cannot change its
        // classification with them. Custom controls and actionable groups still need the probe.
        let skipsActionRead = isKept(axRole: axRole, actions: [])
            && mapRole(axRole, parentRole: parentRole, actions: []) != nil
        let acts = skipsActionRead ? [] : actions(el)
        var card = false
        var collectionRow = false
        if !isKept(axRole: axRole, actions: acts), inCollection, !insideCard,
           let rect = attrs.frame(), isVisibleInFrames(rect, frames: visibilityFrames) {
            let rowText = attrs.string(kAXDescriptionAttribute) ?? rowStaticTextWalking(attrs, element: el) ?? attrs.string(kAXTitleAttribute) ?? (secureRole ? nil : valueMergedAttrs(el, base: attrs, secure: false).valueString(kAXValueAttribute)) ?? ""
            collectionRow = isCollectionRow(axRole: axRole, inCollection: inCollection, text: rowText, rect: rect)
            if cardRoles.contains(axRole) {
                card = isCollectionCard(axRole: axRole, actions: acts, inCollection: inCollection, insideCard: insideCard,
                                        text: rowText, rect: rect, window: window)
            }
        }
        if card || collectionRow || isKept(axRole: axRole, actions: acts),
           let role = (card || collectionRow) ? "other" : mapRole(axRole, parentRole: parentRole, actions: acts),
           let rect = attrs.frame(), isVisibleInFrames(rect, frames: visibilityFrames) {
            let secure = secureRole
            // Fetch AXValue only here, only for non-secure elements: non-kept nodes never pay for it
            // and secure fields never expose a value to this process.
            let attrs = valueMergedAttrs(el, base: attrs, secure: secure)
            attrCache[key] = attrs
            let title = attrs.string(kAXTitleAttribute)
            let description = attrs.string(kAXDescriptionAttribute)
            let value = secure ? nil : attrs.valueString(kAXValueAttribute)
            let help = attrs.string(kAXHelpAttribute)
            let placeholder = attrs.string("AXPlaceholderValue")
            let associatedLabel = staticLabelText(attrs) ?? ((card || ["AXRow", "AXCell"].contains(axRole)) ? rowStaticTextWalking(attrs, element: el) : nil)
            var text = pickText(title: title, description: description, value: value, help: help,
                                placeholder: placeholder, isSecure: secure)
            if text.isEmpty, isWindowChrome(axRole: axRole, subrole: axSubrole) {
                text = windowChromeText(subrole: axSubrole)
            }
            var ownText = text
            if text.isEmpty, let associatedLabel {
                text = collapse(associatedLabel, limit: maxTextChars)
            }
            // A SwiftUI settings switch has no title or description; its only text is AXValue ("0"/"1"),
            // which names nothing and flips on every toggle. Borrow the row title instead so find/snapshot
            // name the switch and its identity survives the toggle. Borrowed text is never cache-eligible.
            if axRole == "AXCheckBox", (title ?? "").isEmpty, (description ?? "").isEmpty,
               let row = associatedLabel.map({ collapse($0, limit: maxTextChars) }).flatMap({ $0.isEmpty ? nil : $0 })
                ?? switchRowLabel(for: rect, candidates: siblings) {
                text = row
                ownText = ""
            }
            let visible = pickVisibleText(title: title, value: value,
                                          staticLabel: associatedLabel, isSecure: secure)
            let nonvisual = pickNonvisualText(description: description, help: help)
            let rowLabel = ["textbox", "searchbox", "combobox", "checkbox", "radio", "slider"].contains(role)
                ? nearestRowLabel(for: rect, candidates: siblings)
                : nil
            // Paired AXDateTimeArea controls expose identical full date/time values; their stable
            // AXIdentifier is often the only machine-readable distinction between date and time parts.
            let controlIdentifier = axRole == "AXDateTimeArea" ? collapse(attrs.string("AXIdentifier") ?? "", limit: 40) : ""
            let leadingContext = [rowLabel ?? "", controlIdentifier].filter { !$0.isEmpty }.joined(separator: " ")
            let id = elements.count
            elements.append(DumpElement(
                id: id, role: role, text: text,
                context: buildContext(windowTitle: windowTitle, groupTitle: groupTitle, siblingTexts: siblings.map(\.text), ownText: text, leadingText: leadingContext),
                tag: axRole, box: normalisedBox(rect, window: window), absBox: rect,
                inViewport: true, enabled: attrs.bool(kAXEnabledAttribute) ?? true,
                visibleText: visible, nonvisualText: nonvisual,
                checked: checkedJSON(attrs, axRole: axRole), selected: attrs.bool("AXSelected"),
                value: elementStateValue(attrs, element: el, axRole: axRole, secure: secure),
                expanded: expandedState(attrs, axRole: axRole),
                group: axRole == "AXRadioButton" ? radioGroup : "",
                focused: focusedElement == key ? true : nil,
                activeRegion: inActiveRegion ? true : nil,
                chrome: isWindowChrome(axRole: axRole, subrole: axSubrole) ? true : nil,
                collectionRow: inCollection ? true : nil,
                submenu: axRole.hasPrefix("AXMenuItem") && attrs.children().contains(where: { child in
                    let childRole = string(child, kAXRoleAttribute) ?? ""
                    return childRole == "AXMenu" || childRole.hasPrefix("AXMenuItem")
                }) ? true : nil))
            elementIDs[key] = id
            if opts.action == nil, let snapshotWindow = windowElement ?? (depth == 0 ? el : nil) {
                let inCollectionContext = inCollection || card || collectionRow || ["AXRow", "AXCell"].contains(axRole)
                elementSnapshots[id] = CachedElementSnapshot(
                    element: el, record: elements[id], axRole: axRole, axSubrole: axSubrole,
                    identifier: attrs.string("AXIdentifier"), title: title,
                    elementDescription: description, frame: rect,
                    enabled: attrs.bool(kAXEnabledAttribute) ?? true, window: snapshotWindow,
                    ownTextCacheable: cacheableOwnText(ownText: ownText, inCollectionContext: inCollectionContext, secure: secure))
            }
            // Preorder ordinals are fixed at append time: once the referenced element is recorded there
            // is nothing left to learn from its descendants or later siblings for an action dispatch.
            if done {
                if opts.action == nil { partialTree = true }
                return
            }
        }
        if collectionRoles.contains(axRole), collectionContainers.count < 200 {
            collectionContainers.append((element: el, role: axRole))
        }
        if axRole == "AXColumn", parentRole == "AXBrowser", collectionContainers.count < 200 {
            collectionContainers.append((element: el, role: "AXBrowserColumn"))
        }
        var kids = attrs.children()
        if collectionRoles.contains(axRole) {
            let explicitRows = axElements(el, "AXRows")
            // Keep the child order, adding only rows the provider omitted. AXKey
            // uses the same CFEqual identity without rescanning all previous siblings.
            if !explicitRows.isEmpty {
                var known = Set(kids.map { AXKey(element: $0) })
                for row in explicitRows where known.insert(AXKey(element: row)).inserted {
                    kids.append(row)
                }
            }
            if explicitRows.count > opts.maxRows {
                if opts.action == nil { partialTree = true }
                let rowKeys = Set(explicitRows.map { AXKey(element: $0) })
                let keptRows = Set(explicitRows.prefix(max(1, opts.maxRows)).map { AXKey(element: $0) })
                kids = kids.filter { child in
                    let childKey = AXKey(element: child)
                    return !rowKeys.contains(childKey) || keptRows.contains(childKey)
                }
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
        let lastDepth = depth + 1 > opts.maxDepth
        let halting = stopAfterElement != nil && done
        let kidTexts = (lastDepth || halting) ? [] : siblingTexts(kids)
        let kidsInCollection = inCollection || collectionRoles.contains(axRole)
        for kid in kids {
            visit(kid, parentRole: axRole, groupTitle: nextGroup, siblings: kidTexts, depth: depth + 1,
                  inCollection: kidsInCollection, insideCard: insideCard || card, radioGroup: nextRadioGroup,
                  activeRegion: inActiveRegion)
        }
    }
}

// MARK: live provider glue

/// Normalize walker-cached CF attributes into the provider-independent representation: position and
/// size become [Double] pairs, everything else passes through as the same object.
func normalizeLiveAttrs(_ attrs: AXAttributes) -> [String: Any] {
    var out: [String: Any] = [:]
    for (name, raw) in attrs.values {
        if name == kAXPositionAttribute || name == kAXSizeAttribute {
            var point = CGPoint.zero, size = CGSize.zero
            if CFGetTypeID(raw) == AXValueGetTypeID() {
                if name == kAXPositionAttribute, AXValueGetValue(raw as! AXValue, .cgPoint, &point) {
                    out[name] = [Double(point.x), Double(point.y)]
                } else if name == kAXSizeAttribute, AXValueGetValue(raw as! AXValue, .cgSize, &size) {
                    out[name] = [Double(size.width), Double(size.height)]
                }
            }
            continue
        }
        if let elements = raw as? [AXUIElement] {
            out[name] = elements.map { $0 as AnyObject }
        } else {
            out[name] = raw
        }
    }
    return out
}

final class LiveAXProvider: AXNodeProvider {
    // The provider is only ever handed AXUIElement-backed nodes in production; CF bridged casts are
    // unconditional, so forced casts document that invariant.
    func batchRead(_ node: AnyObject, names: [String]) -> [String: Any] {
        normalizeLiveAttrs(AXAttributes(node as! AXUIElement, names: names))
    }

    func nodeEquals(_ a: AnyObject, _ b: AnyObject) -> Bool {
        CFEqual(a as! AXUIElement, b as! AXUIElement)
    }

    func nodeHash(_ node: AnyObject) -> Int {
        Int(bitPattern: CFHash(node))
    }

    func isNode(_ value: Any) -> Bool {
        CFGetTypeID(value as CFTypeRef) == AXUIElementGetTypeID()
    }
}

// MARK: collections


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
func axActionError(_ el: AXUIElement, _ name: String) -> AXError {
    AXUIElementPerformAction(el, name as CFString)
}

func performAXAction(_ el: AXUIElement, _ name: String) -> Bool {
    axActionError(el, name) == .success
}

func parentElement(_ el: AXUIElement) -> AXUIElement? {
    axElement(el, kAXParentAttribute)
}

func compatibilityText(_ text: String) -> String {
    // Python Element records are NFKC-normalised before they become expected labels; compatibility
    // characters such as U+2026 therefore arrive as ASCII "...". Apply the same normal form here so
    // strict identity validation compares semantic text rather than encoding artefacts.
    text.precomposedStringWithCompatibilityMapping
}

func nodeIndex(_ text: String) -> Int? {
    if text.hasPrefix("ax") { return Int(text.dropFirst(2)) }
    return Int(text)
}

func boundsMatch(_ lhs: [Double], _ rhs: [Double], tolerance: Double = 3.0) -> Bool {
    guard lhs.count == 4, rhs.count == 4 else { return false }
    return zip(lhs, rhs).allSatisfy { abs($0 - $1) <= tolerance }
}

// The authoritative list lives in AXCore (cacheValidationAttributeNames) so the identity contract is
// unit-testable; the kAX constants are the same strings.
let cachedElementValidationNames = cacheValidationAttributeNames

struct ValidatedCachedElement {
    let snapshot: CachedElementSnapshot
    let attributes: AXAttributes
    let frame: [Double]
    let windowFrame: [Double]
    let windowTitle: String
    /// The state read performed during validation, reused as the action's beforeWindow so the
    /// before/after comparison does not pay for a second set of IPCs.
    let windowState: WindowState
}

let cachedWindowValidationNames = [
    kAXRoleAttribute, kAXTitleAttribute, kAXPositionAttribute, kAXSizeAttribute, "AXMinimized", "AXSheets",
]

func liveSheetsCount(_ window: AXUIElement) -> Int {
    (attribute(window, "AXSheets") as? [AXUIElement])?.count ?? 0
}

func launchDateKey(_ pid: pid_t) -> String {
    let launch = NSRunningApplication(processIdentifier: pid)?.launchDate?.timeIntervalSince1970 ?? 0
    return "\(pid)-\(launch)"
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
    guard compatibilityText(snapshot.record.text) == compatibilityText(spec.expectedLabel) else { return nil }
    let secure = isSecureTextRole(attributes.string(kAXRoleAttribute), subrole: attributes.string(kAXSubroleAttribute))
    if secure { return nil }
    let freshText = pickText(
        title: attributes.string(kAXTitleAttribute),
        description: attributes.string(kAXDescriptionAttribute),
        value: secure ? nil : attributes.valueString(kAXValueAttribute),
        help: attributes.string(kAXHelpAttribute),
        placeholder: attributes.string("AXPlaceholderValue"),
        isSecure: secure)
    // Exact own-text equality with no empty escape: a cleared or changed label invalidates the hit.
    guard cachedTextMatches(freshText: freshText, recordedText: snapshot.record.text) else { return nil }
    if !spec.expectedTag.isEmpty, attributes.string(kAXRoleAttribute) != spec.expectedTag { return nil }
    if !spec.expectedBounds.isEmpty, !boundsMatch(currentFrame, spec.expectedBounds) { return nil }
    // Missing AXEnabled means enabled, matching the walker's extraction default.
    switch cachedEnabledDecision(current: attributes.bool(kAXEnabledAttribute), recorded: snapshot.enabled, requireEnabled: requireEnabled) {
    case .failDisabled:
        throw RequestError(message: "disabled: the target is disabled", code: 4, preDispatch: true)
    case .rejectMismatch:
        return nil
    case .proceed:
        break
    }

    // Live window validation: a hit is only valid while the exact same window is present, unminimized,
    // unmoved, same-titled, carrying the same number of sheets, inside an unchanged window set and —
    // when no explicit title constrained the pick — still the focused or main window.
    let windowAttrs = AXAttributes(cachedWindow, names: cachedWindowValidationNames)
    let app = AXUIElementCreateApplication(pid)
    let appAttrs = AXAttributes(app, names: appWindowAttributeNames)
    let state = windowState(window: cachedWindow, windowAttrs: windowAttrs, appAttrs: appAttrs)
    guard windowAttrs.string(kAXRoleAttribute) == "AXWindow",
          windowAttrs.bool("AXMinimized") != true,
          let liveWindowFrame = windowAttrs.frame(),
          liveWindowFrame[2] >= 2, liveWindowFrame[3] >= 2,
          boundsMatch(liveWindowFrame, cache.windowFrame, tolerance: 0.5),
          sheetsCount(windowAttrs) == cache.sheetCount,
          state.windowCount == cache.windowCount
    else { return nil }
    if requestedWindowTitle.isEmpty {
        // The cached window was picked as the focused or main window; a hit is only the same target
        // while that is still true.
        let focusedIsCached = state.focusedWindow.map { CFEqual($0, cachedWindow) } ?? false
        let mainIsCached = state.mainWindow.map { CFEqual($0, cachedWindow) } ?? false
        // Focused wins when anything is focused; main is the fallback identity only when nothing is.
        guard cache.windowWasFocusedOrMain,
              focusedIsCached || (state.focusedWindow == nil && mainIsCached) else { return nil }
    }
    let liveWindowTitle = collapse(windowAttrs.string(kAXTitleAttribute) ?? "", limit: maxContextChars)
    guard liveWindowTitle == cache.windowTitle else { return nil }
    if !requestedWindowTitle.isEmpty && windowAttrs.string(kAXTitleAttribute) != requestedWindowTitle
        && liveWindowTitle != requestedWindowTitle { return nil }
    return ValidatedCachedElement(snapshot: snapshot, attributes: attributes, frame: currentFrame,
                                  windowFrame: liveWindowFrame, windowTitle: liveWindowTitle, windowState: state)
}

struct WindowState {
    let open: Bool
    let title: String
    let frame: [Double]
    let focused: Bool
    let windowCount: Int
    let sheetCount: Int
    let focusedWindow: AXUIElement?
    let mainWindow: AXUIElement?
}

let appWindowAttributeNames = [kAXFocusedWindowAttribute, kAXMainWindowAttribute, kAXWindowsAttribute]

func windowState(window: AXUIElement, windowAttrs: AXAttributes, appAttrs: AXAttributes) -> WindowState {
    let currentFrame = windowAttrs.frame() ?? []
    let focusedWindow = appAttrs.axElement(kAXFocusedWindowAttribute)
    let focused = focusedWindow.map { CFEqual($0, window) } ?? false
    return WindowState(open: windowAttrs.string(kAXRoleAttribute) == "AXWindow" && currentFrame.count == 4,
                       title: windowAttrs.string(kAXTitleAttribute) ?? "", frame: currentFrame, focused: focused,
                       windowCount: appAttrs.axElements(kAXWindowsAttribute).count,
                       sheetCount: sheetsCount(windowAttrs), focusedWindow: focusedWindow,
                       mainWindow: appAttrs.axElement(kAXMainWindowAttribute))
}

func readWindowState(app: AXUIElement, window: AXUIElement) -> WindowState {
    let attributes = AXAttributes(window, names: [kAXRoleAttribute, kAXTitleAttribute, kAXPositionAttribute, kAXSizeAttribute, "AXSheets"])
    let appAttributes = AXAttributes(app, names: appWindowAttributeNames)
    return windowState(window: window, windowAttrs: attributes, appAttrs: appAttributes)
}

func focusedWindowIdentityChanged(_ before: AXUIElement?, _ after: AXUIElement?) -> Bool {
    switch (before, after) {
    case let (b?, a?): return !CFEqual(b, a)
    case (nil, nil): return false
    default: return true
    }
}

func windowStateChanged(_ before: WindowState, _ after: WindowState) -> Bool {
    // Any change of the focused window identity is drift, including focus appearing or disappearing:
    // activation can legitimately move focus to the target window, but the signal deliberately stays
    // conservative and lets the caller decide rather than guessing which focus moves are benign.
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
        throw RequestError(message: "stale_ref: node \(spec.node) is absent from the fresh AX traversal", code: 5, preDispatch: true)
    }
    var found: AXUIElement?
    for (key, elementIndex) in walker.elementIDs where elementIndex == index {
        found = key.element
        break
    }
    guard let element = found else {
        throw RequestError(message: "stale_ref: node \(spec.node) has no backing accessibility element", code: 5, preDispatch: true)
    }
    let dumped = walker.elements[index]
    let axRole = string(element, kAXRoleAttribute) ?? ""
    if !spec.expectedTag.isEmpty && axRole != spec.expectedTag {
        throw RequestError(message: "stale_ref: fresh role \(axRole) does not match expected \(spec.expectedTag)", code: 5, preDispatch: true)
    }
    if compatibilityText(dumped.text) != compatibilityText(spec.expectedLabel) {
        throw RequestError(message: "stale_ref: fresh label does not match the referenced element", code: 5, preDispatch: true)
    }
    if !spec.expectedBounds.isEmpty {
        guard let current = frame(element), boundsMatch(current, spec.expectedBounds) else {
            throw RequestError(message: "invalid_bounds: the referenced element moved since the revision was captured", code: 5, preDispatch: true)
        }
    }
    if requireEnabled && bool(element, kAXEnabledAttribute) == false {
        throw RequestError(message: "disabled: the target is disabled", code: 4, preDispatch: true)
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

func keyEvents(for chord: String) -> (down: CGEvent, up: CGEvent)? {
    let parts = chord.split(separator: "+").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    guard let keyToken = parts.last, let code = keyCode(for: keyToken) else { return nil }
    var flags = CGEventFlags()
    for token in parts.dropLast() {
        switch token.lowercased() {
        case "command", "cmd", "meta", "controlormeta": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "option", "opt", "alt": flags.insert(.maskAlternate)
        case "control", "ctrl": flags.insert(.maskControl)
        default: break
        }
    }
    let source = CGEventSource(stateID: .hidSystemState)
    guard let down = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: true),
          let up = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: false) else { return nil }
    down.flags = flags
    up.flags = flags
    return (down, up)
}

func postKey(_ chord: String, to pid: pid_t) -> Bool {
    guard let events = keyEvents(for: chord) else { return false }
    events.down.post(tap: .cghidEventTap)
    Thread.sleep(forTimeInterval: 0.005)
    events.up.post(tap: .cghidEventTap)
    return true
}

func postKeyToPid(_ chord: String, pid: pid_t) -> Bool {
    guard let events = keyEvents(for: chord) else { return false }
    events.down.postToPid(pid)
    Thread.sleep(forTimeInterval: 0.01)
    events.up.postToPid(pid)
    return true
}

func keyboardTypePhysicalKeys(_ desired: String, pid: pid_t, selectExisting: Bool = true) -> Bool {
    if selectExisting, !postKey("command+a", to: pid) { return false }
    for character in desired {
        guard let chord = keyChordForCharacter(character), postKey(chord, to: pid) else { return false }
        Thread.sleep(forTimeInterval: 0.002)
    }
    return true
}

func postUnicodeText(_ text: String, to pid: pid_t) {
    let segments = typedTextSegments(text)
    guard segments.contains(where: { if case .key = $0 { return true } else { return false } }) else {
        postUnicodeRun(text, to: pid)
        return
    }
    // Line breaks and tabs are keys, not text: rich-text editors switch paragraph style (Notes title ->
    // body, list items, table cells) only on a real Return, and a Tab inserted as text never indents or
    // moves to the next cell. Send each one as its key event and the runs between them as Unicode.
    let app = AXUIElementCreateApplication(pid)
    for segment in segments {
        switch segment {
        case .text(let run):
            postUnicodeRunEnsuringInsertion(run, app: app, pid: pid)
        case .key(let chord):
            // The HID tap is the path a physical key takes, the same one the `key` op and submit use.
            // Settle on both sides so the pid-posted text around it is processed in order.
            Thread.sleep(forTimeInterval: 0.06)
            _ = postKey(chord, to: pid)
            Thread.sleep(forTimeInterval: 0.06)
        }
    }
}

/// Post one Unicode run and confirm the focused editor changed. Some editors ignore synthetic Unicode
/// key events in places (the title line of a new Notes note drops them while later lines accept them).
/// Overwriting the whole value afterwards would drop the paragraph styles the keys just created, so a
/// run that visibly did not land is inserted at the caret through the editor's AXSelectedText instead,
/// which is how assistive input inserts text and keeps the current typing attributes.
func postUnicodeRunEnsuringInsertion(_ run: String, app: AXUIElement, pid: pid_t) {
    struct TextState: Equatable { let value: String?; let count: Int? }
    func textState(_ element: AXUIElement) -> TextState {
        TextState(value: valueString(element, kAXValueAttribute), count: intAttribute(element, kAXNumberOfCharactersAttribute))
    }
    let editor = focusedElement(app: app)
    let before = editor.map(textState)
    postUnicodeRun(run, to: pid)
    guard let editor, let before, isSettable(editor, kAXSelectedTextAttribute) else { return }
    let deadline = Date().addingTimeInterval(0.35)
    var after = textState(editor)
    while after == before, Date() < deadline {
        Thread.sleep(forTimeInterval: 0.03)
        after = textState(editor)
    }
    // An unreadable editor proves nothing either way. Only a readable, unchanged text (an empty editor
    // still reports its character count) shows that the run was dropped.
    guard after == before, after.value != nil || after.count != nil else { return }
    _ = setAttribute(editor, kAXSelectedTextAttribute, run as CFString)
}

func postUnicodeRun(_ text: String, to pid: pid_t) {
    // One keyboard event carries a multi-character Unicode string, so type in chunks of whole
    // characters instead of one event pair per character. Verification after input is what proves
    // delivery; a chunk an application drops or reorders fails that exact-match read and the caller
    // falls back to physical keys, so chunking never trades correctness for speed.
    let source = CGEventSource(stateID: .hidSystemState)
    let characters = Array(text)
    let chunkSize = 20
    var index = 0
    while index < characters.count {
        let end = min(index + chunkSize, characters.count)
        let units = Array(String(characters[index..<end]).utf16)
        guard let down = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: true),
              let up = CGEvent(keyboardEventSource: source, virtualKey: 0, keyDown: false) else {
            index = end
            continue
        }
        units.withUnsafeBufferPointer { buffer in
            down.keyboardSetUnicodeString(stringLength: units.count, unicodeString: buffer.baseAddress)
            up.keyboardSetUnicodeString(stringLength: units.count, unicodeString: buffer.baseAddress)
        }
        down.postToPid(pid)
        Thread.sleep(forTimeInterval: 0.002)
        up.postToPid(pid)
        index = end
        if index < characters.count {
            Thread.sleep(forTimeInterval: 0.004)
        }
    }
}

func focusedElement(app: AXUIElement) -> AXUIElement? {
    axElement(app, kAXFocusedUIElementAttribute)
}

func isElementWithin(_ candidate: AXUIElement, ancestor: AXUIElement) -> Bool {
    var node: AXUIElement? = candidate
    for _ in 0..<10 {
        guard let current = node else { return false }
        if CFEqual(current, ancestor) { return true }
        node = parentElement(current)
    }
    return false
}

func targetHasActiveEditing(_ target: AXUIElement, app: AXUIElement) -> Bool {
    guard let focused = focusedElement(app: app) else { return false }
    return CFEqual(focused, target) || isElementWithin(focused, ancestor: target)
}

func inlineTextContainer(_ element: AXUIElement) -> (rowOrCell: AXUIElement?, insideCollection: Bool) {
    var cell: AXUIElement?
    var insideCollection = false
    var node = parentElement(element)
    for _ in 0..<10 {
        guard let current = node else { break }
        let role = string(current, kAXRoleAttribute) ?? ""
        if collectionRoles.contains(role) { insideCollection = true }
        if role == "AXRow" { return (current, true) }
        if cell == nil, role == "AXCell" { cell = current }
        node = parentElement(current)
    }
    return (cell, insideCollection || cell != nil)
}

func waitForActiveTextEditing(_ target: AXUIElement, app: AXUIElement, timeout: TimeInterval = 0.6) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if targetHasActiveEditing(target, app: app) { return true }
        Thread.sleep(forTimeInterval: 0.03)
    }
    return targetHasActiveEditing(target, app: app)
}

func displayedText(_ element: AXUIElement) -> String? {
    valueString(element, kAXValueAttribute) ?? string(element, kAXTitleAttribute)
}

func keyboardTypeDesiredText(_ desired: String, submit: Bool, pid: pid_t, selectExisting: Bool = true) throws {
    if selectExisting, !postKeyToPid("command+a", pid: pid) {
        throw RequestError(message: "action_failed: could not select existing text for replacement", code: 6)
    }
    postUnicodeText(desired, to: pid)
    if submit {
        Thread.sleep(forTimeInterval: 0.03)
        guard postKey("return", to: pid) else {
            throw RequestError(message: "action_failed: could not post Return after typing", code: 6)
        }
    }
}

func submitUsesCommandReturn(_ element: AXUIElement, insideCollection: Bool, pid: pid_t) -> Bool {
    guard insideCollection else { return false }
    if (string(element, kAXRoleAttribute) ?? "") == "AXTextArea" { return true }
    guard NSRunningApplication(processIdentifier: pid)?.bundleIdentifier == "com.apple.reminders",
          let rect = frame(element), rect.count == 4 else { return false }
    return rect[2] >= 150
}

func postSubmitKey(for element: AXUIElement, insideCollection: Bool, pid: pid_t) throws -> String {
    Thread.sleep(forTimeInterval: 0.03)
    let chord = submitUsesCommandReturn(element, insideCollection: insideCollection, pid: pid) ? "command+return" : "return"
    guard postKey(chord, to: pid) else {
        throw RequestError(message: "action_failed: could not post the submit key after typing", code: 6)
    }
    return chord == "command+return" ? "+cmdreturn" : "+return"
}

func controlTextVerificationTimeout(typedLength: Int) -> TimeInterval {
    min(6.0, max(1.6, 1.0 + Double(typedLength) * 0.05))
}

func waitForControlText(_ element: AXUIElement, desired: String, timeout: TimeInterval = 1.6) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    var firstMatch: Date?
    while Date() < deadline {
        if displayedText(element) == desired {
            if let firstMatch, Date().timeIntervalSince(firstMatch) >= 0.08 { return true }
            if firstMatch == nil { firstMatch = Date() }
        } else {
            firstMatch = nil
        }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return false
}

func frameOverlapRatio(_ lhs: [Double], _ rhs: [Double]) -> Double {
    guard lhs.count == 4, rhs.count == 4 else { return 0 }
    let ix = max(0.0, min(lhs[0] + lhs[2], rhs[0] + rhs[2]) - max(lhs[0], rhs[0]))
    let iy = max(0.0, min(lhs[1] + lhs[3], rhs[1] + rhs[3]) - max(lhs[1], rhs[1]))
    let overlap = ix * iy
    let smaller = min(lhs[2] * lhs[3], rhs[2] * rhs[3])
    guard smaller > 0 else { return 0 }
    return overlap / smaller
}

func findTextControlNear(_ root: AXUIElement, targetFrame: [Double], axRole: String, depth: Int = 0, visited: inout Set<AXKey>) -> AXUIElement? {
    guard depth <= 12 else { return nil }
    let key = AXKey(element: root)
    guard visited.insert(key).inserted else { return nil }
    let role = string(root, kAXRoleAttribute) ?? ""
    if textInputRoles.contains(role), role == axRole, let candidateFrame = frame(root), frameOverlapRatio(candidateFrame, targetFrame) >= 0.55 {
        return root
    }
    for child in children(root) {
        if let match = findTextControlNear(child, targetFrame: targetFrame, axRole: axRole, depth: depth + 1, visited: &visited) {
            return match
        }
    }
    return nil
}

func findTextControlWithValue(_ root: AXUIElement, desired: String, depth: Int = 0, visited: inout Set<AXKey>) -> AXUIElement? {
    guard depth <= 12 else { return nil }
    let key = AXKey(element: root)
    guard visited.insert(key).inserted else { return nil }
    let role = string(root, kAXRoleAttribute) ?? ""
    if textInputRoles.contains(role), displayedText(root) == desired { return root }
    for child in children(root) {
        if let match = findTextControlWithValue(child, desired: desired, depth: depth + 1, visited: &visited) {
            return match
        }
    }
    return nil
}

/// Verify text input even when a native document editor replaces or invalidates the pre-input AX object.
/// LibreOffice does this after Select All + typing: the visible control keeps the same frame, but the old
/// accessibility object can keep reading empty while keyboard delivery is still correct.
func waitForControlTextWithRefresh(_ element: AXUIElement, desired: String, timeout: TimeInterval, window: AXUIElement, targetFrame: [Double]?, pid: pid_t) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    var firstMatch: Date?
    var refreshedMatched = false
    var nextRefreshSearch = Date()
    let axRole = string(element, kAXRoleAttribute) ?? ""
    while Date() < deadline {
        var matched = displayedText(element) == desired || refreshedMatched
        if !matched, Date() >= nextRefreshSearch {
            // Reacquire the application window as well as the control: some native document editors
            // invalidate the whole pre-edit window subtree while keeping the same visible window.
            let freshWindow = pickWindow(AXUIElementCreateApplication(pid)) ?? window
            var candidate: AXUIElement?
            if let targetFrame {
                var frameVisited = Set<AXKey>()
                candidate = findTextControlNear(freshWindow, targetFrame: targetFrame, axRole: axRole, visited: &frameVisited)
            }
            if (candidate == nil || displayedText(candidate!) != desired), desired.count >= 8 {
                var valueVisited = Set<AXKey>()
                candidate = findTextControlWithValue(freshWindow, desired: desired, visited: &valueVisited) ?? candidate
            }
            refreshedMatched = candidate.flatMap { displayedText($0) } == desired
            matched = matched || refreshedMatched
            nextRefreshSearch = Date().addingTimeInterval(0.12)
        }
        if matched {
            if let firstMatch, Date().timeIntervalSince(firstMatch) >= 0.08 { return true }
            if firstMatch == nil { firstMatch = Date() }
        } else {
            firstMatch = nil
        }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return false
}

func editingSessionActive(_ editor: AXUIElement, app: AXUIElement) -> Bool {
    guard let focused = focusedElement(app: app) else { return false }
    return CFEqual(focused, editor) || isElementWithin(focused, ancestor: editor)
}

func waitForEditingSessionExit(_ editor: AXUIElement, app: AXUIElement, timeout: TimeInterval = 1.2) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if !editingSessionActive(editor, app: app) { return true }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return !editingSessionActive(editor, app: app)
}

func treeDisplaysText(_ element: AXUIElement, desired: String, depth: Int = 0) -> Bool {
    if depth > 5 || isSecureText(element) { return false }
    if displayedText(element) == desired { return true }
    return children(element).contains { treeDisplaysText($0, desired: desired, depth: depth + 1) }
}

func persistedInlineTextVisible(_ target: AXUIElement, container: AXUIElement?, desired: String, root: AXUIElement? = nil) -> Bool {
    if displayedText(target) == desired { return true }
    if container.map({ treeDisplaysText($0, desired: desired) }) == true { return true }
    // A committed rename can reorder the row and invalidate the pre-edit AX object immediately
    // (alphabetical sidebars do this). The committed label anywhere in the captured window is then
    // the only stable evidence; the pre-edit label is known to have differed, so this is not a stale read.
    return root.map { treeDisplaysText($0, desired: desired) } ?? false
}

func waitForPersistedInlineText(_ target: AXUIElement, container: AXUIElement?, desired: String, root: AXUIElement? = nil, timeout: TimeInterval = 1.2) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    var firstMatch: Date?
    while Date() < deadline {
        if persistedInlineTextVisible(target, container: container, desired: desired, root: root) {
            if let firstMatch, Date().timeIntervalSince(firstMatch) >= 0.08 { return true }
            if firstMatch == nil { firstMatch = Date() }
        } else {
            firstMatch = nil
        }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return false
}

func matchingInlineEditor(app: AXUIElement, target: AXUIElement, targetFrame: [Double]?, initialValue: String) -> AXUIElement? {
    guard let focused = focusedElement(app: app), textInputRoles.contains(string(focused, kAXRoleAttribute) ?? "") else { return nil }
    if CFEqual(focused, target) || isElementWithin(focused, ancestor: target) { return focused }
    guard let targetFrame, let editorFrame = frame(focused),
          inlineEditorCandidateMatches(
              targetFrame: targetFrame, editorFrame: editorFrame,
              initialValue: initialValue, editorValue: valueString(focused, kAXValueAttribute)
          ) else { return nil }
    return focused
}

func waitForInlineEditor(app: AXUIElement, target: AXUIElement, targetFrame: [Double]?, initialValue: String, timeout: TimeInterval = 0.9) -> AXUIElement? {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if let editor = matchingInlineEditor(app: app, target: target, targetFrame: targetFrame, initialValue: initialValue) { return editor }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return matchingInlineEditor(app: app, target: target, targetFrame: targetFrame, initialValue: initialValue)
}

func setControlTextWithAX(_ element: AXUIElement, desired: String) -> Bool {
    guard isSettable(element, kAXValueAttribute),
          setAttribute(element, kAXValueAttribute, desired as CFString) else { return false }
    return waitForControlText(element, desired: desired, timeout: 0.5)
}

func documentLikeTextElement(_ element: AXUIElement) -> Bool {
    let role = string(element, kAXRoleAttribute) ?? ""
    if role == "AXTextArea" { return true }
    if let elementFrame = frame(element), elementFrame.count == 4, elementFrame[3] >= 80 { return true }
    return (valueString(element, kAXValueAttribute) ?? "").contains("\n")
}

struct TextInputPlan {
    let desired: String
    let typed: String
    let selectExisting: Bool
}

func selectedTextRange(_ element: AXUIElement) -> CFRange? {
    var value: AnyObject?
    guard AXUIElementCopyAttributeValue(element, "AXSelectedTextRange" as CFString, &value) == .success,
          let raw = value, CFGetTypeID(raw) == AXValueGetTypeID() else { return nil }
    var range = CFRange()
    guard AXValueGetValue(raw as! AXValue, .cfRange, &range) else { return nil }
    return range
}

func textInputPlan(for spec: ActionSpec, currentValue: String?, element: AXUIElement) -> TextInputPlan {
    // Replacement is explicit. In document-sized text areas an unqualified type means ordinary insertion
    // at the caret/selection; in one-line controls it keeps the form-filling replacement behavior.
    let replace = spec.replace ?? !documentLikeTextElement(element)
    if replace { return TextInputPlan(desired: spec.text, typed: spec.text, selectExisting: true) }
    let current = currentValue ?? ""
    if let range = selectedTextRange(element) {
        let foundation = current as NSString
        if range.location >= 0, range.location <= foundation.length {
            let length = max(0, min(range.length, foundation.length - range.location))
            let desired = foundation.replacingCharacters(in: NSMakeRange(range.location, length), with: spec.text)
            return TextInputPlan(desired: desired, typed: spec.text, selectExisting: false)
        }
    }
    return TextInputPlan(desired: current + spec.text, typed: spec.text, selectExisting: false)
}

func desiredText(for spec: ActionSpec, currentValue: String?, element: AXUIElement) -> String {
    textInputPlan(for: spec, currentValue: currentValue, element: element).desired
}


func findMenuItemTitled(_ root: AXUIElement, title: String, depth: Int = 0) -> AXUIElement? {
    if depth > 12 { return nil }
    if isMenuItem(root), string(root, kAXTitleAttribute) == title, bool(root, kAXEnabledAttribute) != false {
        return root
    }
    for child in children(root) {
        if let match = findMenuItemTitled(child, title: title, depth: depth + 1) { return match }
    }
    return nil
}

func triggerStandardRenameCommand(app: AXUIElement) -> Bool {
    guard let item = findMenuItemTitled(app, title: "Rename") else { return false }
    return performAXAction(item, "AXPress") || performAXAction(item, "AXPick")
}

func typeInlineCollectionText(_ spec: ActionSpec, element: AXUIElement, container: AXUIElement, app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> String {
    let targetFrame = frame(element)
    let initialValue = valueString(element, kAXValueAttribute) ?? string(element, kAXTitleAttribute) ?? ""
    if bool(container, "AXSelected") != true {
        // Rename is a user editing gesture: selecting the visible item with a real click is the normal
        // first half of it and also focuses the correct window. AX selection remains the fallback for
        // items whose frames are not independently clickable.
        if let clickFrame = frame(container) {
            _ = try clickElementCenterValidated(element: container, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
        }
        if bool(container, "AXSelected") != true {
            _ = try? selectElement(container)
        }
        Thread.sleep(forTimeInterval: 0.12)
    }
    if bool(container, "AXSelected") == false {
        throw RequestError(message: "not_actionable: the containing row or cell could not be selected for editing", code: 6)
    }
    // Selection alone is not keyboard focus in a native collection. Finder-style icon cells expose
    // AXFocused as settable, and their inline edit gesture is handled only when the item owns focus.
    _ = performAXAction(window, "AXRaise")
    if isSettable(window, kAXMainAttribute) { _ = setAttribute(window, kAXMainAttribute, true as CFBoolean) }
    if isSettable(window, kAXFocusedAttribute) { _ = setAttribute(window, kAXFocusedAttribute, true as CFBoolean) }
    _ = focusElement(container)
    Thread.sleep(forTimeInterval: 0.08)
    var editor = triggerStandardRenameCommand(app: app)
        ? waitForInlineEditor(app: app, target: element, targetFrame: targetFrame, initialValue: initialValue)
        : nil
    if editor == nil {
        guard postKey("return", to: pid) else {
            throw RequestError(message: "action_failed: could not post the row edit key", code: 6)
        }
        editor = waitForInlineEditor(app: app, target: element, targetFrame: targetFrame, initialValue: initialValue)
    }
    if editor == nil, let clickFrame = frame(element) ?? frame(container) {
        // A second, deliberately slow click on an already-selected label is the safe inline-edit gesture
        // in Finder-style collections. Sidebar apps such as Font Book require a true double-click, so that
        // broader fallback runs only after the slow click did not create an editor.
        _ = try? clickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
        Thread.sleep(forTimeInterval: 0.2)
        editor = waitForInlineEditor(app: app, target: element, targetFrame: targetFrame, initialValue: initialValue, timeout: 0.45)
        if editor == nil {
            _ = try? doubleClickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
            editor = waitForInlineEditor(app: app, target: element, targetFrame: targetFrame, initialValue: initialValue)
        }
    }
    guard let editor else {
        throw RequestError(message: "not_actionable: the row edit gesture did not create an editable text session", code: 6)
    }
    let currentValue = valueString(editor, kAXValueAttribute)
    let desired = desiredText(for: spec, currentValue: currentValue, element: editor)
    let verificationTimeout = controlTextVerificationTimeout(typedLength: desired.count)
    try keyboardTypeDesiredText(desired, submit: false, pid: pid)
    var keyboardVerified = waitForControlText(editor, desired: desired, timeout: min(0.7, verificationTimeout))
    if !keyboardVerified {
        // Inline rename editors in Finder-style collections often reject direct-to-pid Unicode text even
        // though ordinary physical typing is accepted. Verify before submitting so a failed Unicode write
        // cannot commit the old name; physical keys are the same user input channel and are safe here
        // because replacement starts by selecting the existing editor text.
        keyboardVerified = keyboardTypePhysicalKeys(desired, pid: pid, selectExisting: true)
            && waitForControlText(editor, desired: desired, timeout: verificationTimeout)
    }
    guard keyboardVerified else {
        throw RequestError(message: "action_failed: the typed value was not present in the active editor", code: 6)
    }
    if spec.submit {
        let commandReturn = submitUsesCommandReturn(editor, insideCollection: true, pid: pid)
        let suffix = try postSubmitKey(for: editor, insideCollection: true, pid: pid)
        let exited = waitForEditingSessionExit(editor, app: app)
        let persisted = commandReturn || waitForPersistedInlineText(element, container: container, desired: desired, root: window)
        guard exited, persisted else {
            throw RequestError(message: "action_failed: the typed value did not persist after the edit session committed", code: 6)
        }
        return "inline-keyboard" + suffix + "+verified"
    }
    return "inline-keyboard+verified"
}

func waitForDateControlValue(_ element: AXUIElement, desired: Date, timeout: TimeInterval = 0.8) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if let actual = dateAttribute(element), abs(actual.timeIntervalSince(desired)) <= 1.0 { return true }
        Thread.sleep(forTimeInterval: 0.04)
    }
    if let actual = dateAttribute(element) { return abs(actual.timeIntervalSince(desired)) <= 1.0 }
    return false
}

func typeDateTimeText(_ spec: ActionSpec, element: AXUIElement, pid: pid_t) throws -> String {
    guard let current = dateAttribute(element) else {
        throw RequestError(message: "unsupported: the date/time control does not expose its current value", code: 4, preDispatch: true)
    }
    guard let desired = parseTimeOnlyText(spec.text, relativeTo: current) else {
        throw RequestError(message: "invalid_argument: date/time text must be a date or time such as '6:42 AM' or '18:42'", code: 4, preDispatch: true)
    }
    guard isSettable(element, kAXValueAttribute) else {
        throw RequestError(message: "not_actionable: the date/time control value is not settable", code: 6)
    }
    guard setAttribute(element, kAXValueAttribute, desired as NSDate) else {
        throw RequestError(message: "action_failed: the date/time control rejected the requested value", code: 6)
    }
    guard waitForDateControlValue(element, desired: desired) else {
        throw RequestError(message: "action_failed: the date/time value did not persist in a fresh read after input", code: 6)
    }
    if spec.submit {
        let suffix = try postSubmitKey(for: element, insideCollection: false, pid: pid)
        return "axvalue-datetime+verified" + suffix
    }
    return "axvalue-datetime+verified"
}

func typeFocusedText(_ spec: ActionSpec, app: AXUIElement, window: AXUIElement, windowRect: [Double], walker: Walker, pid: pid_t) throws -> String {
    var focused = focusedElement(app: app)
    let focusedIsTextInput = focused.map { textInputRoles.contains(string($0, kAXRoleAttribute) ?? "") } ?? false
    if !focusedIsTextInput {
        var selectedMatches: [AXUIElement] = []
        for (key, index) in walker.elementIDs {
            guard index >= 0, index < walker.elements.count else { continue }
            let record = walker.elements[index]
            if record.selected == true, textInputRoles.contains(record.tag) {
                selectedMatches.append(key.element)
            }
        }
        if selectedMatches.count == 1 { focused = selectedMatches[0] }
    }
    if focused == nil || !textInputRoles.contains(string(focused!, kAXRoleAttribute) ?? "") {
        // Document-centric native apps often expose a large body text area without reporting AX focus
        // until the first caret click. When exactly one such body exists in this captured window, it is
        // the unambiguous referent of ref-less typing; small form fields never qualify.
        var documentMatches: [AXUIElement] = []
        for (key, index) in walker.elementIDs {
            guard index >= 0, index < walker.elements.count else { continue }
            let record = walker.elements[index]
            guard record.enabled, record.inViewport, textInputRoles.contains(record.tag), documentLikeTextElement(key.element) else { continue }
            documentMatches.append(key.element)
        }
        if documentMatches.count == 1 { focused = documentMatches[0] }
    }
    guard let focused else {
        throw RequestError(message: "invalid_argument: ref-less type needs a focused input element", code: 4, preDispatch: true)
    }
    if isSecureText(focused) {
        throw RequestError(message: "password_refused: secure text fields are never written through this adapter", code: 6, preDispatch: true)
    }
    let focusedRole = string(focused, kAXRoleAttribute) ?? ""
    if focusedRole == "AXDateTimeArea" {
        return try typeDateTimeText(spec, element: focused, pid: pid)
    }
    guard textInputRoles.contains(focusedRole) else {
        throw RequestError(message: "invalid_argument: ref-less type needs a focused editable text element", code: 4, preDispatch: true)
    }
    guard activateAndWait(pid: pid) else {
        throw RequestError(message: "action_failed: the target application did not become frontmost for keyboard input", code: 6)
    }
    // An already-live editing session is stronger evidence than a click. Save panels and native editing
    // popovers can be separate window-server windows, so clicking merely to re-focus them can fail an
    // occlusion check (or dismiss the editor) even though keyboard input is already correctly targeted.
    if !targetHasActiveEditing(focused, app: app) {
        for _ in 0..<2 {
            guard let clickFrame = frame(focused) else {
                throw RequestError(message: "invalid_bounds: the focused text element has no clickable frame", code: 5)
            }
            _ = try clickElementCenterValidated(element: focused, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
            if waitForActiveTextEditing(focused, app: app) { break }
            Thread.sleep(forTimeInterval: 0.12)
        }
    }
    let currentValue = valueString(focused, kAXValueAttribute)
    var plan = textInputPlan(for: spec, currentValue: currentValue, element: focused)
    if spec.preferPhysical, plan.typed == plan.desired, let current = currentValue {
        // Native file panels mangle their format's extension when it is typed into the name field;
        // the stem is enough because the panel appends the extension itself when saving.
        let currentExtension = (current as NSString).pathExtension
        let extensionSuffix = "." + currentExtension
        if !currentExtension.isEmpty, plan.typed.lowercased().hasSuffix(extensionSuffix.lowercased()) {
            let stemmed = String(plan.typed.dropLast(extensionSuffix.count))
            plan = TextInputPlan(desired: stemmed, typed: stemmed, selectExisting: plan.selectExisting)
        }
    }
    var skipUnicode = spec.preferPhysical
    if !skipUnicode {
        try keyboardTypeDesiredText(plan.typed, submit: false, pid: pid, selectExisting: plan.selectExisting)
    }
    let keyboardVerified = !skipUnicode && waitForControlText(focused, desired: plan.desired, timeout: controlTextVerificationTimeout(typedLength: plan.typed.count))
    let unchangedAfterUnicode = skipUnicode || displayedText(focused) == currentValue
    let canRetryPhysically = plan.selectExisting || unchangedAfterUnicode
    let physicalVerified = !keyboardVerified && canRetryPhysically && keyboardTypePhysicalKeys(plan.typed, pid: pid, selectExisting: plan.selectExisting) && waitForControlText(focused, desired: plan.desired, timeout: controlTextVerificationTimeout(typedLength: plan.typed.count))
    let axVerified = !keyboardVerified && !physicalVerified && setControlTextWithAX(focused, desired: plan.desired)
    guard keyboardVerified || physicalVerified || axVerified else {
        throw RequestError(message: "action_failed: the typed value could not be confirmed by a fresh read after input", code: 6)
    }
    let inputMethod = plan.selectExisting ? "focused-keyboard" : "focused-keyboard-insert"
    let method = axVerified ? "focused-keyboard+axvalue+verified" : (physicalVerified ? "\(inputMethod)+physical+verified" : "\(inputMethod)+verified")
    if spec.submit {
        let suffix = try postSubmitKey(for: focused, insideCollection: inlineTextContainer(focused).insideCollection, pid: pid)
        return method + suffix
    }
    return method
}

func typeText(_ spec: ActionSpec, element: AXUIElement, app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> String {
    if isSecureText(element) {
        throw RequestError(message: "password_refused: secure text fields are never written through this adapter", code: 6)
    }
    let role = string(element, kAXRoleAttribute) ?? ""
    if role == "AXDateTimeArea" {
        return try typeDateTimeText(spec, element: element, pid: pid)
    }
    let containerInfo = inlineTextContainer(element)
    guard textInputRoles.contains(role) else {
        // Finder and similar native collections display filenames in image/static-text cells that become
        // editable only after the row rename gesture. Treat type on that visible item as inline editing
        // instead of forcing the agent to rediscover the select/Return incantation.
        if containerInfo.insideCollection {
            let container = containerInfo.rowOrCell ?? element
            guard activateAndWait(pid: pid) else {
                throw RequestError(message: "action_failed: the target application did not become frontmost for keyboard input", code: 6)
            }
            return try typeInlineCollectionText(spec, element: element, container: container, app: app, window: window, windowRect: windowRect, pid: pid)
        }
        throw RequestError(message: "unsupported: type on AX targets a text field, text area, search field or combo box", code: 4, preDispatch: true)
    }
    guard activateAndWait(pid: pid) else {
        throw RequestError(message: "action_failed: the target application did not become frontmost for keyboard input", code: 6)
    }

    let acceptsAXFocus = isSettable(element, kAXFocusedAttribute) || bool(element, kAXFocusedAttribute) == true
    var entry = textEditEntryPlan(
        axRole: role, focusedWithin: targetHasActiveEditing(element, app: app),
        acceptsAXFocus: acceptsAXFocus, insideCollection: containerInfo.insideCollection
    )
    if entry == .unavailable {
        throw RequestError(message: "unsupported: type on AX targets a text field, text area, search field or combo box", code: 4, preDispatch: true)
    }

    let currentValue = valueString(element, kAXValueAttribute)
    var plan = textInputPlan(for: spec, currentValue: currentValue, element: element)
    if spec.preferPhysical, plan.typed == plan.desired, let current = currentValue {
        // Same panel extension rule as the degenerate-frame panel path below: the adapter's
        // prefer-physical flag marks a native file panel regardless of what frame the element
        // reports, so the panel-managed extension comes off here too.
        let currentExtension = (current as NSString).pathExtension
        let extensionSuffix = "." + currentExtension
        if !currentExtension.isEmpty, plan.typed.lowercased().hasSuffix(extensionSuffix.lowercased()) {
            let stemmed = String(plan.typed.dropLast(extensionSuffix.count))
            plan = TextInputPlan(desired: stemmed, typed: stemmed, selectExisting: plan.selectExisting)
        }
    }

    // Sandboxed open/save panels host their controls in a remote service process: the owning window
    // reports a degenerate frame for them, click-to-focus validation cannot hit a 2x2 ghost frame,
    // and pid-targeted events die in the wrong process. The panel's name field already owns keyboard
    // focus, so type with HID-tap physical keys, which reach whatever process truly holds focus.
    if let elementFrame = frame(element), elementFrame.count == 4, elementFrame[2] <= 4 || elementFrame[3] <= 4 {
        // Save/export panels control the extension through their format picker: typing the same
        // extension into the name field hits the panel's extension formatter and mangles the input
        // into fragments. Drop the matching extension and type the stem; the panel appends the
        // format's extension itself when saving.
        var panelTypedText = plan.typed
        var panelDesiredText = plan.desired
        if panelTypedText == panelDesiredText, let current = currentValue {
            let currentExtension = (current as NSString).pathExtension
            let extensionSuffix = "." + currentExtension
            if !currentExtension.isEmpty, panelTypedText.lowercased().hasSuffix(extensionSuffix.lowercased()) {
                panelTypedText = String(panelTypedText.dropLast(extensionSuffix.count))
                panelDesiredText = panelTypedText
            }
        }
        let panelVerificationTimeout = controlTextVerificationTimeout(typedLength: panelTypedText.count)
        var panelTyped = keyboardTypePhysicalKeys(panelTypedText, pid: pid, selectExisting: plan.selectExisting)
            && waitForControlTextWithRefresh(element, desired: panelDesiredText, timeout: panelVerificationTimeout, window: window, targetFrame: nil, pid: pid)
        if !panelTyped {
            panelTyped = setControlTextWithAX(element, desired: panelDesiredText)
        }
        guard panelTyped else {
            throw RequestError(message: "action_failed: the typed value did not persist in a fresh read after input", code: 6)
        }
        if spec.submit {
            let suffix = try postSubmitKey(for: element, insideCollection: containerInfo.insideCollection, pid: pid)
            return "physical+panel+verified" + suffix
        }
        return "physical+panel+verified"
    }

    if entry == .clickControlThenKeyboard {
        var clickError: RequestError?
        for _ in 0..<2 {
            do {
                guard let clickFrame = frame(element) else {
                    throw RequestError(message: "invalid_bounds: the text element has no clickable frame", code: 5)
                }
                _ = try clickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
                if waitForActiveTextEditing(element, app: app) {
                    entry = .alreadyEditing
                    break
                }
            } catch let error as RequestError {
                clickError = error
                break
            }
            Thread.sleep(forTimeInterval: 0.12)
        }
        if entry != .alreadyEditing, clickError == nil, containerInfo.insideCollection {
            entry = .inlineCollectionEditor
        }
        if entry != .alreadyEditing, entry != .inlineCollectionEditor, let clickError {
            // Separate native popovers/panels can fail owner-window occlusion validation even though their
            // accessibility object is writable. Direct AX value input is the same control-channel fallback
            // exposed by competing native tools; use it only when the safer click-to-edit path could not dispatch.
            if !spec.submit, setControlTextWithAX(element, desired: plan.desired) {
                return "axvalue+verified"
            }
            throw clickError
        }
    }

    if entry == .inlineCollectionEditor {
        return try typeInlineCollectionText(spec, element: element, container: containerInfo.rowOrCell ?? element, app: app, window: window, windowRect: windowRect, pid: pid)
    }
    let targetFrameBeforeInput = frame(element)
    let verificationTimeout = controlTextVerificationTimeout(typedLength: plan.typed.count)
    // Direct-to-pid Unicode events are reliable in Cocoa controls that observably own editing focus.
    // Native toolkits may instead interpret them as menu mnemonics when focus is not exposed through AX;
    // in that unconfirmed state use real HID keys first rather than risking destructive shortcuts.
    // Sandboxed file panels host their fields in a remote service process where pid-directed Unicode
    // events die unpredictably; the python adapter marks those surfaces prefer-physical so the first
    // write already uses HID-tap keys, which follow keyboard focus across the process boundary.
    let confirmedEditing = entry == .alreadyEditing && !spec.preferPhysical
    var keyboardVerified = false
    var physicalVerified = false
    if confirmedEditing {
        try keyboardTypeDesiredText(plan.typed, submit: false, pid: pid, selectExisting: plan.selectExisting)
        let unicodeTimeout = min(0.7, verificationTimeout)
        keyboardVerified = waitForControlTextWithRefresh(element, desired: plan.desired, timeout: unicodeTimeout, window: window, targetFrame: targetFrameBeforeInput, pid: pid)
        let unchangedAfterUnicode = displayedText(element) == currentValue
        let canRetryPhysically = plan.selectExisting || unchangedAfterUnicode
        physicalVerified = !keyboardVerified && canRetryPhysically && keyboardTypePhysicalKeys(plan.typed, pid: pid, selectExisting: plan.selectExisting) && waitForControlTextWithRefresh(element, desired: plan.desired, timeout: verificationTimeout, window: window, targetFrame: targetFrameBeforeInput, pid: pid)
        if !keyboardVerified && !physicalVerified && !canRetryPhysically {
            // Partial Unicode input may still be settling; never retype it physically (that would duplicate
            // insertion), but give the original write the full verification window before AX fallback.
            keyboardVerified = waitForControlTextWithRefresh(element, desired: plan.desired, timeout: verificationTimeout, window: window, targetFrame: targetFrameBeforeInput, pid: pid)
        }
    } else {
        physicalVerified = keyboardTypePhysicalKeys(plan.typed, pid: pid, selectExisting: plan.selectExisting) && waitForControlTextWithRefresh(element, desired: plan.desired, timeout: verificationTimeout, window: window, targetFrame: targetFrameBeforeInput, pid: pid)
    }
    let axVerified = !keyboardVerified && !physicalVerified && setControlTextWithAX(element, desired: plan.desired)
    guard keyboardVerified || physicalVerified || axVerified else {
        throw RequestError(message: "action_failed: the typed value did not persist in a fresh read after input", code: 6)
    }
    let inputMethod = plan.selectExisting ? "keyboard" : "keyboard-insert"
    let method = axVerified ? "keyboard+axvalue+verified" : (physicalVerified ? "\(inputMethod)+physical+verified" : "\(inputMethod)+verified")
    if spec.submit {
        let suffix = try postSubmitKey(for: element, insideCollection: containerInfo.insideCollection, pid: pid)
        return method + suffix
    }
    return method
}

func normalisedOptionTitle(_ text: String) -> String {
    collapse(text, limit: maxValueChars).folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
}

func menuItemsInside(_ element: AXUIElement, depth: Int = 0) -> [AXUIElement] {
    guard depth <= 5 else { return [] }
    var out: [AXUIElement] = []
    for child in children(element) {
        let role = string(child, kAXRoleAttribute) ?? ""
        if isMenuItem(child) { out.append(child) }
        if role == "AXMenu" || isMenuItem(child) {
            out.append(contentsOf: menuItemsInside(child, depth: depth + 1))
        }
    }
    return out
}

func popupOptionMatches(_ element: AXUIElement, desired: [String]) -> [String] {
    menuItemsInside(element).compactMap { item in
        let title = menuTitle(item)
        return desired.contains { normalisedOptionTitle($0) == normalisedOptionTitle(title) } ? title : nil
    }
}

func popupStateMatches(_ element: AXUIElement, desired: [String]) -> Bool {
    guard let current = elementStateValue(element, axRole: string(element, kAXRoleAttribute) ?? "", secure: false) else { return false }
    let normalised = normalisedOptionTitle(current)
    return desired.contains { normalisedOptionTitle($0) == normalised }
}

func waitForPopupState(_ element: AXUIElement, desired: [String], timeout: TimeInterval = 0.8) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if popupStateMatches(element, desired: desired) { return true }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return popupStateMatches(element, desired: desired)
}

/// Choose one exact option in a native popup/combo button. AX menu items often exist only while the popup
/// is open, so direct selection is attempted first and the popup is then opened generically for a retry.
func selectPopupOption(_ spec: ActionSpec, element: AXUIElement, pid: pid_t) throws -> String {
    let role = string(element, kAXRoleAttribute) ?? ""
    guard ["AXPopUpButton", "AXComboBox", "AXMenuButton"].contains(role) else {
        throw RequestError(message: "unsupported: select_option on AX targets a native popup or combo button", code: 4)
    }
    let desired = spec.values.map { collapse($0, limit: maxValueChars) }.filter { !$0.isEmpty }
    guard !desired.isEmpty else {
        throw RequestError(message: "invalid_argument: select_option requires at least one non-empty value", code: 4)
    }
    if popupStateMatches(element, desired: desired) { return "already-set" }

    func matchingItem() -> AXUIElement? {
        let items = menuItemsInside(element)
        for value in desired {
            let wanted = normalisedOptionTitle(value)
            if let item = items.first(where: { normalisedOptionTitle(menuTitle($0)) == wanted }) {
                return item
            }
        }
        return nil
    }

    if let item = matchingItem(), bool(item, kAXEnabledAttribute) != false {
        let picked = performAXAction(item, "AXPick")
        if picked && waitForPopupState(element, desired: desired, timeout: 0.25) { return "AXPick popup option" }
        if performAXAction(item, "AXPress"), waitForPopupState(element, desired: desired, timeout: 0.4) {
            return "AXPress popup option"
        }
    }

    guard activateAndWait(pid: pid) else {
        throw RequestError(message: "action_failed: the target application did not become frontmost for popup selection", code: 6)
    }
    if !performAXAction(element, "AXPress") { _ = performAXAction(element, "AXShowMenu") }
    Thread.sleep(forTimeInterval: 0.08)
    guard let item = matchingItem() else {
        let available = menuItemsInside(element).map { menuTitle($0) }.filter { !$0.isEmpty }.prefix(8).joined(separator: ", ")
        let suffix = available.isEmpty ? "" : "; available options include: \(available)"
        throw RequestError(message: "not_found: no popup option exactly matches the requested value\(suffix)", code: 4)
    }
    if bool(item, kAXEnabledAttribute) == false {
        throw RequestError(message: "disabled: the matching popup option is disabled", code: 6)
    }
    let picked = performAXAction(item, "AXPick")
    if picked && waitForPopupState(element, desired: desired, timeout: 0.25) { return "AXPick popup option" }
    if performAXAction(item, "AXPress"), waitForPopupState(element, desired: desired, timeout: 0.4) {
        return "AXPress popup option"
    }
    throw RequestError(message: "action_failed: the popup option did not become selected", code: 6)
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

/// The AXOutline a selectable row belongs to (directly or through one cell level).
func enclosingOutline(_ element: AXUIElement) -> AXUIElement? {
    var node = parentElement(element)
    for _ in 0..<3 {
        guard let current = node else { return nil }
        let role = string(current, kAXRoleAttribute) ?? ""
        if role == "AXOutline" { return current }
        if role == "AXTable" || role == "AXWindow" { return nil }
        node = parentElement(current)
    }
    return nil
}

/// A source-list sidebar: an outline (or its scroll area) anchored at the window's leading edge and
/// narrower than 40% of the window. Content outlines (Finder list view) sit right of the sidebar.
func isLeadingSidebar(_ outline: AXUIElement, windowRect: [Double]) -> Bool {
    guard windowRect.count == 4, windowRect[2] > 0 else { return false }
    let container = parentElement(outline).flatMap { string($0, kAXRoleAttribute) == "AXScrollArea" ? $0 : nil } ?? outline
    guard let rect = frame(container) ?? frame(outline), rect.count == 4 else { return false }
    return rect[0] - windowRect[0] <= 24 && rect[2] <= windowRect[2] * 0.4
}

func waitForWindowTitleChange(_ window: AXUIElement, from before: String, timeout: TimeInterval) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if (string(window, kAXTitleAttribute) ?? "") != before { return true }
        Thread.sleep(forTimeInterval: 0.05)
    }
    return (string(window, kAXTitleAttribute) ?? "") != before
}

func waitForSelectedState(_ element: AXUIElement, desired: Bool = true, timeout: TimeInterval = 0.6) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if bool(element, "AXSelected") == desired { return true }
        Thread.sleep(forTimeInterval: 0.03)
    }
    return bool(element, "AXSelected") == desired
}

func selectionAfterPress(_ element: AXUIElement, method: String, app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> String {
    // In native collections a click on a selectable row/item is expected to select it. Some SwiftUI/AppKit
    // objects report AXPress success without dispatching any visible effect; correct that false success through
    // the selection channel rather than reporting a completed no-op or clicking a second time.
    guard inlineTextContainer(element).insideCollection, attribute(element, "AXSelected") != nil else { return method }
    guard bool(element, "AXSelected") == false else { return method }
    if isSettable(element, "AXSelected"), setAttribute(element, "AXSelected", true as CFBoolean), waitForSelectedState(element) {
        return method + "+AXSelected"
    }
    var ancestor = parentElement(element)
    for _ in 0..<5 {
        guard let container = ancestor else { break }
        if isSettable(container, "AXSelectedRows"), setAttribute(container, "AXSelectedRows", [element] as CFArray), waitForSelectedState(element) {
            return method + "+AXSelectedRows"
        }
        ancestor = parentElement(container)
    }
    if waitForSelectedState(element, timeout: 0.15) { return method }
    if let clickFrame = frame(element) {
        let clickMethod = try clickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
        if waitForSelectedState(element) { return method + "+" + clickMethod }
    }
    throw RequestError(message: "action_failed: the selectable item did not become selected", code: 6)
}

func waitForCheckedState(_ element: AXUIElement, desired: Bool, timeout: TimeInterval = 0.9) -> Bool {
    let wanted = desired ? 1 : 0
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if intAttribute(element, kAXValueAttribute) == wanted { return true }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return intAttribute(element, kAXValueAttribute) == wanted
}

func setChecked(_ spec: ActionSpec, element: AXUIElement, app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> String {
    guard let desired = spec.checked else { throw RequestError(message: "invalid_argument: set_checked requires a boolean", code: 4) }
    let role = string(element, kAXRoleAttribute) ?? ""
    guard let current = intAttribute(element, kAXValueAttribute) else {
        throw RequestError(message: "not_actionable: the checkbox or radio button state cannot be read", code: 6)
    }
    if current == (desired ? 1 : 0) { return "already-set" }
    if role == "AXRadioButton", !desired {
        throw RequestError(message: "unsupported: a checked radio button cannot be unchecked directly", code: 4)
    }

    var pressed = false
    if performAXAction(element, "AXPress") {
        pressed = true
        if waitForCheckedState(element, desired: desired) { return "AXPress+verified" }
        // Some native and SwiftUI controls accept AXPress without dispatching it. Only fall back to a
        // physical click when the control is still observably in its original state; an unreadable or
        // re-rendered control must not be pressed a second time because that could toggle it back.
        if intAttribute(element, kAXValueAttribute) != current {
            throw RequestError(message: "action_failed: the checked state could not be verified after AXPress", code: 6)
        }
    }
    guard let clickFrame = frame(element) else {
        if pressed {
            throw RequestError(message: "action_failed: AXPress did not change the checked state", code: 6)
        }
        throw RequestError(message: "not_actionable: the checkbox or radio button does not support AXPress and has no clickable frame", code: 6)
    }
    _ = try clickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
    guard waitForCheckedState(element, desired: desired) else {
        throw RequestError(message: "action_failed: the checked state did not change to the requested value", code: 6)
    }
    return "CGEvent ref click+verified"
}

func firstDisclosureTriangle(in element: AXUIElement, depth: Int = 0) -> AXUIElement? {
    if depth > 4 { return nil }
    if string(element, kAXRoleAttribute) == "AXDisclosureTriangle" { return element }
    for child in children(element) {
        if let triangle = firstDisclosureTriangle(in: child, depth: depth + 1) { return triangle }
    }
    return nil
}

func visibleDirectMenuItems(of item: AXUIElement) -> [AXUIElement] {
    directMenuItems(of: item).filter { child in
        guard let childFrame = frame(child), childFrame.count == 4 else { return false }
        return childFrame[2] >= 8 && childFrame[3] >= 8
    }
}

func waitForVisibleSubmenu(_ item: AXUIElement, timeout: TimeInterval = 0.55) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if !visibleDirectMenuItems(of: item).isEmpty { return true }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return !visibleDirectMenuItems(of: item).isEmpty
}

func postMouseClick(_ point: CGPoint) -> Bool {
    let source = CGEventSource(stateID: .hidSystemState)
    guard let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: point, mouseButton: .left),
          let up = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: point, mouseButton: .left) else { return false }
    down.post(tap: .cghidEventTap)
    usleep(35_000)
    up.post(tap: .cghidEventTap)
    return true
}

func openMenuSubmenu(_ element: AXUIElement, pid: pid_t) -> String? {
    if waitForVisibleSubmenu(element, timeout: 0.05) { return "already-set" }
    if let itemFrame = frame(element), itemFrame.count == 4 {
        let point = centre(of: itemFrame)
        postMouseMove(point)
        if waitForVisibleSubmenu(element) { return "CGEvent submenu hover" }
        if postMouseClick(point), waitForVisibleSubmenu(element) { return "CGEvent submenu click" }
    }
    if postKey("right", to: pid), waitForVisibleSubmenu(element) { return "CGEvent submenu right" }
    return nil
}

func waitForTransientMenuDismissal(pid: pid_t, timeout: TimeInterval = 0.45) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if transientMenuWindowIDs(pid: pid).isEmpty { return true }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return transientMenuWindowIDs(pid: pid).isEmpty
}

func selectMenuSubmenuOption(_ spec: ActionSpec, element: AXUIElement, pid: pid_t) throws -> String {
    let desired = spec.values.map { collapse($0, limit: maxValueChars) }.filter { !$0.isEmpty }
    guard !desired.isEmpty else {
        throw RequestError(message: "invalid_argument: select_option requires at least one non-empty value", code: 4)
    }
    func matchingItem() -> AXUIElement? {
        let items = directMenuItems(of: element)
        for value in desired {
            let wanted = normalisedOptionTitle(value)
            if let item = items.first(where: { normalisedOptionTitle(menuTitle($0)) == wanted }) { return item }
        }
        return nil
    }
    func pick(_ item: AXUIElement) -> Bool {
        if performAXAction(item, "AXPick") || performAXAction(item, "AXPress") { return true }
        guard let itemFrame = frame(item), itemFrame.count == 4 else { return false }
        return postMouseClick(centre(of: itemFrame)) && waitForTransientMenuDismissal(pid: pid)
    }
    if let item = matchingItem(), bool(item, kAXEnabledAttribute) != false, pick(item) {
        return "AX submenu option"
    }
    guard openMenuSubmenu(element, pid: pid) != nil else {
        throw RequestError(message: "not_actionable: the menu item did not expose its submenu", code: 6)
    }
    guard let item = matchingItem() else {
        let available = directMenuItems(of: element).map { menuTitle($0) }.filter { !$0.isEmpty }.prefix(8).joined(separator: ", ")
        let suffix = available.isEmpty ? "" : "; available options include: \(available)"
        throw RequestError(message: "not_found: no submenu option exactly matches the requested value\(suffix)", code: 4)
    }
    if bool(item, kAXEnabledAttribute) == false {
        throw RequestError(message: "disabled: the matching submenu option is disabled", code: 6)
    }
    guard pick(item) else {
        throw RequestError(message: "action_failed: the submenu option did not become selected", code: 6)
    }
    return "AX submenu option"
}

func setExpanded(_ spec: ActionSpec, element: AXUIElement, pid: pid_t) throws -> String {
    guard let desired = spec.expanded else { throw RequestError(message: "invalid_argument: expand requires a boolean expanded value", code: 4) }
    let role = string(element, kAXRoleAttribute) ?? ""
    if expandedState(element, axRole: role) == desired { return "already-set" }
    if isMenuItem(element) {
        guard desired else { throw RequestError(message: "unsupported: a native submenu cannot be collapsed directly", code: 4) }
        if let method = openMenuSubmenu(element, pid: pid) { return method }
        throw RequestError(message: "not_actionable: the menu item did not expose its submenu", code: 6)
    }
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

func clickMenuBarItem(_ element: AXUIElement) -> Bool {
    guard let elementFrame = frame(element), elementFrame.count == 4, elementFrame[2] >= 1, elementFrame[3] >= 1 else { return false }
    let point = CGPoint(x: elementFrame[0] + elementFrame[2] / 2, y: elementFrame[1] + elementFrame[3] / 2)
    let source = CGEventSource(stateID: .hidSystemState)
    guard let move = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left),
          let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: point, mouseButton: .left),
          let up = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: point, mouseButton: .left) else { return false }
    move.post(tap: .cghidEventTap)
    usleep(30_000)
    down.post(tap: .cghidEventTap)
    usleep(30_000)
    up.post(tap: .cghidEventTap)
    usleep(120_000)
    return true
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
        // macOS menu items spell trailing ellipses as the single character U+2026, but agents
        // overwhelmingly type three ASCII dots copied from how the menu reads. Treat them as the
        // same text rather than spending a failed act and a re-read on the punctuation alone.
        let foldedPart = part.replacingOccurrences(of: "...", with: "…")
        current = choices.first {
            let title = menuTitle($0)
            return title.caseInsensitiveCompare(part) == .orderedSame
                || title.replacingOccurrences(of: "...", with: "…").caseInsensitiveCompare(foldedPart) == .orderedSame
        }
        guard current != nil else {
            throw RequestError(message: "not_found: menu path component '\(part)' was not found", code: 4)
        }
        if index == 0, let menuBarItem = current {
            _ = clickMenuBarItem(menuBarItem)
        }
    }
    guard let item = current else { throw RequestError(message: "not_found: menu item was not found", code: 4) }
    let submenuItems = directMenuItems(of: item)
    if !submenuItems.isEmpty {
        let leafItems = submenuItems.filter { !children($0).contains(where: { string($0, kAXRoleAttribute) == "AXMenu" }) }
        let names = (leafItems.isEmpty ? submenuItems : leafItems).map(menuTitle).filter { !$0.isEmpty }.prefix(12).joined(separator: ", ")
        throw RequestError(message: "invalid_argument: menu path names a submenu, not a command; choose a leaf item\(names.isEmpty ? "" : " (for example: \(names))")", code: 4)
    }
    if children(item).contains(where: { string($0, kAXRoleAttribute) == "AXMenu" }) {
        throw RequestError(message: "invalid_argument: menu path names a submenu, not a command; choose a leaf item", code: 4)
    }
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
    let surface_bounds: [Double]
    let crop: [Double]?
}

struct OnScreenWindow {
    let id: CGWindowID
    let pid: pid_t
    let layer: Int
    let rect: CGRect
    let owner: String
    let name: String
}

func isTransparentFullScreenSystemOverlay(_ window: OnScreenWindow) -> Bool {
    guard window.layer > 0 else { return false }
    guard ["Notification Center", "Dock", "Window Server"].contains(window.owner) else { return false }
    guard let screen = NSScreen.main else { return false }
    let frame = screen.frame
    return window.rect.width >= frame.width * 0.9 && window.rect.height >= frame.height * 0.9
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
        out.append(OnScreenWindow(
            id: CGWindowID(idNumber.uint32Value), pid: pid_t(pidNumber.int32Value), layer: layerNumber.intValue,
            rect: rect, owner: entry[kCGWindowOwnerName as String] as? String ?? "",
            name: entry[kCGWindowName as String] as? String ?? ""
        ))
    }
    return out
}

/// Visible GUI applications with their on-screen window titles. `NSWorkspace.runningApplications`
/// covers regular foreground apps even when every window is minimized or hidden; CGWindowList contributes
/// the titles. This is the fast replacement for per-application System Events enumeration.
func listRunningApps() -> AppListResult {
    var titlesByPid: [pid_t: [String]] = [:]
    for window in onScreenWindows() where window.layer == 0 && !window.name.isEmpty {
        titlesByPid[window.pid, default: []].append(window.name)
    }
    var out: [AppListEntry] = []
    for app in NSWorkspace.shared.runningApplications where app.activationPolicy == .regular {
        guard let name = app.localizedName, !name.isEmpty else { continue }
        var titles: [String] = []
        var seen = Set<String>()
        for title in titlesByPid[app.processIdentifier] ?? [] where !seen.contains(title) {
            seen.insert(title)
            titles.append(title)
            if titles.count == 3 { break }
        }
        out.append(AppListEntry(app: name, windows: titles))
    }
    out.sort { $0.app.localizedCaseInsensitiveCompare($1.app) == .orderedAscending }
    return AppListResult(apps: out)
}

func cgWindowIDsMatching(forPID pid: pid_t, axBounds: [Double], requireLayerZero: Bool) -> [CGWindowID] {
    guard axBounds.count == 4 else { return [] }
    return onScreenWindows().filter { candidate in
        candidate.pid == pid && (!requireLayerZero || candidate.layer == 0) && candidate.layer >= 0
            && abs(Double(candidate.rect.origin.x) - axBounds[0]) <= 2
            && abs(Double(candidate.rect.origin.y) - axBounds[1]) <= 2
            && abs(Double(candidate.rect.width) - axBounds[2]) <= 2
            && abs(Double(candidate.rect.height) - axBounds[3]) <= 2
    }.map(\.id)
}

/// The CG window id backing one AX window: the unique on-screen layer-0 window of the same process whose
/// bounds match the AX frame within 2pt. Ambiguity or absence fails closed — capture or coordinate input
/// must never silently bind to a sibling window.
func cgWindowID(forPID pid: pid_t, axBounds: [Double]) throws -> CGWindowID {
    guard axBounds.count == 4 else {
        throw RequestError(message: "invalid_bounds: the AX window frame is missing", code: 5)
    }
    var matches = cgWindowIDsMatching(forPID: pid, axBounds: axBounds, requireLayerZero: true)
    if matches.isEmpty {
        // Floating panels (Finder's Quick Look, inspectors, HUDs) live above layer 0. The same exact
        // same-process frame match still binds them uniquely; ambiguity keeps failing closed below.
        matches = cgWindowIDsMatching(forPID: pid, axBounds: axBounds, requireLayerZero: false)
    }
    guard matches.count == 1, let match = matches.first else {
        throw RequestError(message: "invalid_bounds: no unique on-screen window matches the AX window frame", code: 5)
    }
    return match
}

/// Attached sheets are part of the same logical interaction surface. They often have their own window-server
/// id even though `screencapture -l` composites them with the owner, so exact same-process geometry may
/// whitelist them for coordinate input. Ambiguous or absent matches simply do not widen the allowance.
func attachedSheetWindowIDs(forPID pid: pid_t, sheets: [AXUIElement]) -> Set<CGWindowID> {
    var out = Set<CGWindowID>()
    for sheet in sheets {
        guard let sheetFrame = frame(sheet) else { continue }
        let matches = cgWindowIDsMatching(forPID: pid, axBounds: sheetFrame, requireLayerZero: false)
        if matches.count == 1, let id = matches.first { out.insert(id) }
    }
    return out
}

func validateCoordinateCapture(_ spec: ActionSpec, app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t, actionName: String) throws -> (surfaceBounds: [Double], allowedWindowIDs: Set<CGWindowID>) {
    let sheets = attachedSheets(window)
    let surfaceBounds = interactionBounds(windowFrame: windowRect, sheets: sheets)
    guard surfaceBounds.count == 4 else {
        throw RequestError(message: "invalid_bounds: the captured interaction surface has no frame", code: 5)
    }
    guard let expectedPid = spec.expectedPid, expectedPid == pid else {
        throw RequestError(message: "stale_ref: the captured window belongs to a different process", code: 5)
    }
    guard spec.expectedWindowId != nil else {
        throw RequestError(message: "invalid_argument: \(actionName) requires --expected-window-id from a fresh screenshot", code: 4)
    }
    guard spec.expectedWindowBounds.count == 4,
          zip(spec.expectedWindowBounds, surfaceBounds).allSatisfy({ abs($0 - $1) <= 0.5 }) else {
        throw RequestError(message: "invalid_bounds: the window moved or resized since the screenshot was captured", code: 5)
    }
    guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
        throw RequestError(message: "unavailable: the captured window's application is not frontmost", code: 3)
    }
    guard focusedOnWindowOrAttachedSheet(app: app, window: window) else {
        throw RequestError(message: "unavailable: the captured window is no longer the focused window", code: 3)
    }
    let windowId = try cgWindowID(forPID: pid, axBounds: windowRect)
    guard windowId == spec.expectedWindowId else {
        throw RequestError(message: "stale_ref: the on-screen window changed since the screenshot was captured", code: 5)
    }
    var allowedWindowIDs = attachedSheetWindowIDs(forPID: pid, sheets: sheets)
    allowedWindowIDs.insert(windowId)
    return (surfaceBounds, allowedWindowIDs)
}

func validateUncoveredCoordinate(_ point: CGPoint, surfaceBounds: [Double], allowedWindowIDs: Set<CGWindowID>, pid: pid_t) throws {
    guard Double(point.x) >= surfaceBounds[0], Double(point.x) < surfaceBounds[0] + surfaceBounds[2],
          Double(point.y) >= surfaceBounds[1], Double(point.y) < surfaceBounds[1] + surfaceBounds[3] else {
        throw RequestError(message: "invalid_bounds: coordinates are outside the captured window", code: 4)
    }
    let covering = onScreenWindows().filter {
        $0.layer >= 0 && $0.rect.contains(point) && !isTransparentFullScreenSystemOverlay($0)
    }
    guard let coveringId = covering.first?.id, allowedWindowIDs.contains(coveringId) else {
        throw RequestError(message: "invalid_bounds: the target pixel is covered by another window", code: 5)
    }
}

/// Move a slider to an absolute value: set AXValue when it is settable, otherwise (or when the app
/// snaps the written value elsewhere) step with AXIncrement/AXDecrement until the value reaches or crosses
/// the target, keeping whichever of the last two positions is closer.
func setSliderValue(_ el: AXUIElement, target: Double) throws -> String {
    let low = number(el, "AXMinValue")?.doubleValue
    let high = number(el, "AXMaxValue")?.doubleValue
    if let low, let high, low <= high, target < low - 1e-9 || target > high + 1e-9 {
        throw RequestError(message: "invalid_argument: value \(formatSliderNumber(target)) is outside the slider range \(formatSliderNumber(low))–\(formatSliderNumber(high))", code: 4)
    }
    let tolerance = (low != nil && high != nil) ? max(1e-6, abs(high! - low!) / 1000) : 1e-6
    var settable: DarwinBoolean = false
    if AXUIElementIsAttributeSettable(el, kAXValueAttribute as CFString, &settable) == .success, settable.boolValue,
       setAttribute(el, kAXValueAttribute, NSNumber(value: target)) {
        usleep(60_000)
        if let now = number(el, kAXValueAttribute)?.doubleValue, abs(now - target) <= tolerance {
            return "AXValue set"
        }
    }
    guard var current = number(el, kAXValueAttribute)?.doubleValue else {
        throw RequestError(message: "not_actionable: the element exposes no numeric AXValue to adjust", code: 6)
    }
    if abs(current - target) <= tolerance { return "AXValue already at target" }
    var steps = 0
    var lastAction = ""
    while steps < 200 {
        let action = current < target ? "AXIncrement" : "AXDecrement"
        guard performAXAction(el, action) else { break }
        lastAction = action
        steps += 1
        usleep(15_000)
        guard let next = number(el, kAXValueAttribute)?.doubleValue else { break }
        if abs(next - current) <= 1e-12 { break }
        let crossed = (current < target) != (next < target) || abs(next - target) <= tolerance
        if crossed {
            if abs(current - target) < abs(next - target) {
                _ = performAXAction(el, action == "AXIncrement" ? "AXDecrement" : "AXIncrement")
            }
            break
        }
        current = next
    }
    guard steps > 0 else {
        throw RequestError(message: "not_actionable: the slider value is not settable and does not support AXIncrement/AXDecrement", code: 6)
    }
    return "\(lastAction) x\(steps) toward \(formatSliderNumber(target))"
}

/// One validated coordinate drag inside the captured window. Both endpoints are bound to the same
/// screenshot-time window identity before any mouse button is emitted.
func dragAtPoints(_ spec: ActionSpec, app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> String {
    guard let x = spec.x, let y = spec.y, let toX = spec.toX, let toY = spec.toY,
          x.isFinite, y.isFinite, toX.isFinite, toY.isFinite else {
        throw RequestError(message: "invalid_bounds: drag requires finite --x, --y, --to-x and --to-y", code: 4)
    }
    let captured = try validateCoordinateCapture(spec, app: app, window: window, windowRect: windowRect, pid: pid, actionName: "drag")
    let surfaceBounds = captured.surfaceBounds
    for pair in [(x, y), (toX, toY)] {
        guard pair.0 >= 0, pair.1 >= 0, pair.0 < surfaceBounds[2], pair.1 < surfaceBounds[3] else {
            throw RequestError(message: "invalid_bounds: drag coordinates are outside the captured window", code: 4)
        }
    }
    let start = CGPoint(x: surfaceBounds[0] + x, y: surfaceBounds[1] + y)
    let end = CGPoint(x: surfaceBounds[0] + toX, y: surfaceBounds[1] + toY)
    guard hypot(end.x - start.x, end.y - start.y) >= 3 else {
        throw RequestError(message: "invalid_argument: drag endpoints must be at least 3 points apart", code: 4)
    }
    try validateUncoveredCoordinate(start, surfaceBounds: surfaceBounds, allowedWindowIDs: captured.allowedWindowIDs, pid: pid)
    try validateUncoveredCoordinate(end, surfaceBounds: surfaceBounds, allowedWindowIDs: captured.allowedWindowIDs, pid: pid)

    let source = CGEventSource(stateID: .hidSystemState)
    guard let move = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: start, mouseButton: .left),
          let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: start, mouseButton: .left),
          let up = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: end, mouseButton: .left) else {
        throw RequestError(message: "action_failed: could not create the drag events", code: 6)
    }
    move.post(tap: .cghidEventTap)
    usleep(30_000)
    down.post(tap: .cghidEventTap)
    usleep(60_000)
    let steps = 12
    for step in 1...steps {
        let fraction = Double(step) / Double(steps)
        let point = CGPoint(x: start.x + (end.x - start.x) * fraction, y: start.y + (end.y - start.y) * fraction)
        guard let dragged = CGEvent(mouseEventSource: source, mouseType: .leftMouseDragged, mouseCursorPosition: point, mouseButton: .left) else {
            throw RequestError(message: "action_failed: could not create the drag motion events", code: 6)
        }
        dragged.post(tap: .cghidEventTap)
        usleep(18_000)
    }
    up.post(tap: .cghidEventTap)
    return "CGEvent drag"
}

/// One validated coordinate click inside the captured window. Every binding check compares against the
/// screenshot-time identity handed back in `--expected-*`: pid, window id and window bounds within half a
/// point. The event is posted without focusing or raising anything.
func clickAtPoint(_ spec: ActionSpec, app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> String {
    guard let x = spec.x, let y = spec.y, x.isFinite, y.isFinite else {
        throw RequestError(message: "invalid_bounds: click-at requires finite --x and --y", code: 4)
    }
    let sheets = attachedSheets(window)
    let surfaceBounds = interactionBounds(windowFrame: windowRect, sheets: sheets)
    guard surfaceBounds.count == 4 else {
        throw RequestError(message: "invalid_bounds: the captured interaction surface has no frame", code: 5)
    }
    guard x >= 0, y >= 0, x < surfaceBounds[2], y < surfaceBounds[3] else {
        throw RequestError(message: "invalid_bounds: coordinates (\(x), \(y)) are outside the captured window", code: 4)
    }
    guard let expectedPid = spec.expectedPid, expectedPid == pid else {
        throw RequestError(message: "stale_ref: the captured window belongs to a different process", code: 5)
    }
    guard let expectedId = spec.expectedWindowId else {
        throw RequestError(message: "invalid_argument: click-at requires --expected-window-id from a fresh screenshot", code: 4)
    }
    guard spec.expectedWindowBounds.count == 4,
          zip(spec.expectedWindowBounds, surfaceBounds).allSatisfy({ abs($0 - $1) <= 0.5 }) else {
        throw RequestError(message: "invalid_bounds: the window moved or resized since the screenshot was captured", code: 5)
    }
    guard NSWorkspace.shared.frontmostApplication?.processIdentifier == pid else {
        throw RequestError(message: "unavailable: the captured window's application is not frontmost", code: 3)
    }
    guard focusedOnWindowOrAttachedSheet(app: app, window: window) else {
        throw RequestError(message: "unavailable: the captured window is no longer the focused window", code: 3)
    }
    let windowId = try cgWindowID(forPID: pid, axBounds: windowRect)
    guard windowId == expectedId else {
        throw RequestError(message: "stale_ref: the on-screen window changed since the screenshot was captured", code: 5)
    }
    let point = CGPoint(x: surfaceBounds[0] + x, y: surfaceBounds[1] + y)
    // CGWindowListCopyWindowInfo is ordered front-to-back: the first window covering the target pixel
    // must be the captured one, otherwise the click would land on whatever occludes it.
    let covering = onScreenWindows().filter {
        $0.layer >= 0 && $0.rect.contains(point) && !isTransparentFullScreenSystemOverlay($0)
    }
    var allowedWindowIDs = attachedSheetWindowIDs(forPID: pid, sheets: sheets)
    allowedWindowIDs.insert(windowId)
    guard let coveringId = covering.first?.id, allowedWindowIDs.contains(coveringId) else {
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

func hitTestedElement(at point: CGPoint) -> AXUIElement? {
    let systemWide = AXUIElementCreateSystemWide()
    var hit: AXUIElement?
    guard AXUIElementCopyElementAtPosition(systemWide, Float(point.x), Float(point.y), &hit) == .success else { return nil }
    return hit
}

func hitTestValidatesElement(_ element: AXUIElement, at point: CGPoint, pid: pid_t) -> Bool {
    guard let hit = hitTestedElement(at: point) else { return false }
    var hitPID = pid_t(0)
    guard AXUIElementGetPid(hit, &hitPID) == .success, hitPID == pid else { return false }
    return CFEqual(hit, element) || isElementWithin(hit, ancestor: element)
}

func occludingWindow(at point: CGPoint, targetWindowId: CGWindowID) -> OnScreenWindow? {
    let covering = onScreenWindows().filter {
        $0.layer >= 0 && $0.rect.contains(point) && !isTransparentFullScreenSystemOverlay($0)
    }
    // The owner window itself is not occlusion. Every other frontmost window at the point — including an
    // attached sheet with its own window-server id — is evidence that input would not reach the reference.
    guard let first = covering.first, first.id != targetWindowId else { return nil }
    return first
}

func axWindowMatchingFrame(app: AXUIElement, rect: CGRect) -> AXUIElement? {
    axElements(app, kAXWindowsAttribute).first { window in
        guard let windowFrame = frame(window), windowFrame.count == 4 else { return false }
        return abs(Double(rect.origin.x) - windowFrame[0]) <= 2
            && abs(Double(rect.origin.y) - windowFrame[1]) <= 2
            && abs(Double(rect.width) - windowFrame[2]) <= 2
            && abs(Double(rect.height) - windowFrame[3]) <= 2
    }
}

func occlusionNextStep(_ covering: OnScreenWindow, targetWindowId: CGWindowID, targetPid: pid_t, app: AXUIElement) -> String {
    if covering.id == targetWindowId {
        return "a modal or overlay in the same window; next: commit or dismiss that modal, then retry"
    }
    if covering.pid == targetPid {
        if let match = axWindowMatchingFrame(app: app, rect: covering.rect) {
            let title = string(match, kAXTitleAttribute) ?? covering.name
            let kind = string(match, kAXSubroleAttribute) ?? string(match, kAXRoleAttribute) ?? "window"
            let modal = bool(match, "AXModal") ?? false
            let label = title.isEmpty ? "untitled" : title
            if modal || kind.localizedCaseInsensitiveContains("dialog") {
                return "application modal window '\(label)' (\(kind)); next: switch to that dialog and finish or dismiss it"
            }
            return "application window '\(label)' (\(kind)); next: switch to that window or raise the target again"
        }
        return "another window of the same application; next: switch to that window or raise the target again"
    }
    let name = covering.name.isEmpty ? covering.owner : "\(covering.owner) window '\(covering.name)'"
    return "\(name); next: raise the target window again or move aside the covering window"
}

/// Validate that a referenced element's centre is inside the captured logical surface, belongs to the
/// frontmost captured window, and is not visually occluded. Native popovers can be separate window-server
/// windows while their controls remain in the captured AX hierarchy; when AX hit-testing identifies the
/// referenced control at the point, that direct hit is stronger evidence than the window-id whitelist.
func validatedElementInteractionPoint(element: AXUIElement, elementFrame: [Double], app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> CGPoint {
    guard elementFrame.count == 4, elementFrame[2] >= 1, elementFrame[3] >= 1 else {
        throw RequestError(message: "invalid_bounds: the referenced element has no clickable frame", code: 5)
    }
    let sheets = attachedSheets(window)
    if !sheets.isEmpty && !elementIsInsideAnySheet(element, sheets: sheets) {
        throw RequestError(
            message: "invalid_bounds: the referenced element is blocked by a modal sheet; next: commit or dismiss the sheet, then retry",
            code: 5)
    }
    let surfaceBounds = interactionBounds(windowFrame: windowRect, sheets: sheets)
    guard surfaceBounds.count == 4 else {
        throw RequestError(message: "invalid_bounds: the interaction surface has no frame", code: 5)
    }
    let point = CGPoint(x: elementFrame[0] + elementFrame[2] / 2, y: elementFrame[1] + elementFrame[3] / 2)
    guard surfaceBounds[0] <= Double(point.x), Double(point.x) < surfaceBounds[0] + surfaceBounds[2],
          surfaceBounds[1] <= Double(point.y), Double(point.y) < surfaceBounds[1] + surfaceBounds[3] else {
        throw RequestError(message: "invalid_bounds: the referenced element is outside the interaction surface", code: 5)
    }
    guard activateAndWait(pid: pid) else {
        throw RequestError(message: "unavailable: the referenced window's application could not be activated", code: 3)
    }
    // Native editing popovers/panels can be key windows separate from the captured owner window.
    // If the exact control already hit-tests at its own point, that direct evidence is stronger than
    // owner-window focus and raising the owner would incorrectly fail or dismiss the editor.
    if !hitTestValidatesElement(element, at: point, pid: pid) {
        guard raiseWindowForInput(app: app, window: window) else {
            throw RequestError(message: "unavailable: the referenced window could not be activated", code: 3)
        }
        let windowId = try cgWindowID(forPID: pid, axBounds: windowRect)
        // Raising a window is asynchronous in the window server even after AX focus reports success.
        // Re-hit-test briefly; a normal sibling/other-app window can yield, while an app-modal dialog
        // remains on top and is reported with the useful next step instead of a bare refusal.
        let deadline = Date().addingTimeInterval(0.7)
        var covering: OnScreenWindow?
        repeat {
            if hitTestValidatesElement(element, at: point, pid: pid) {
                return point
            }
            covering = occludingWindow(at: point, targetWindowId: windowId)
            if covering == nil {
                return point
            }
            _ = performAXAction(window, "AXRaise")
            Thread.sleep(forTimeInterval: 0.06)
        } while Date() < deadline
        if let covering {
            throw RequestError(
                message: "invalid_bounds: the referenced element is covered by \(occlusionNextStep(covering, targetWindowId: windowId, targetPid: pid, app: app))",
                code: 5)
        }
    }
    return point
}

func clickElementCenterValidated(element: AXUIElement, elementFrame: [Double], app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t, flags: CGEventFlags = []) throws -> String {
    let point = try validatedElementInteractionPoint(element: element, elementFrame: elementFrame, app: app, window: window, windowRect: windowRect, pid: pid)
    let source = CGEventSource(stateID: .hidSystemState)
    guard let move = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left),
          let down = CGEvent(mouseEventSource: source, mouseType: .leftMouseDown, mouseCursorPosition: point, mouseButton: .left),
          let up = CGEvent(mouseEventSource: source, mouseType: .leftMouseUp, mouseCursorPosition: point, mouseButton: .left) else {
        throw RequestError(message: "action_failed: could not create the click event", code: 6)
    }
    if !flags.isEmpty {
        down.flags = flags
        up.flags = flags
    }
    move.post(tap: .cghidEventTap)
    usleep(30_000)
    down.post(tap: .cghidEventTap)
    usleep(30_000)
    up.post(tap: .cghidEventTap)
    return "CGEvent ref click"
}

func doubleClickElementCenterValidated(element: AXUIElement, elementFrame: [Double], app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> String {
    let point = try validatedElementInteractionPoint(element: element, elementFrame: elementFrame, app: app, window: window, windowRect: windowRect, pid: pid)
    let source = CGEventSource(stateID: .hidSystemState)
    func event(_ type: CGEventType, clickState: Int64) -> CGEvent? {
        let event = CGEvent(mouseEventSource: source, mouseType: type, mouseCursorPosition: point, mouseButton: .left)
        event?.setIntegerValueField(.mouseEventClickState, value: clickState)
        return event
    }
    guard let move = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .left),
          let down1 = event(.leftMouseDown, clickState: 1), let up1 = event(.leftMouseUp, clickState: 1),
          let down2 = event(.leftMouseDown, clickState: 2), let up2 = event(.leftMouseUp, clickState: 2) else {
        throw RequestError(message: "action_failed: could not create the double-click event", code: 6)
    }
    move.post(tap: .cghidEventTap)
    usleep(30_000)
    down1.post(tap: .cghidEventTap)
    usleep(35_000)
    up1.post(tap: .cghidEventTap)
    usleep(65_000)
    down2.post(tap: .cghidEventTap)
    usleep(35_000)
    up2.post(tap: .cghidEventTap)
    return "CGEvent ref double-click"
}

func rightClickElementCenterValidated(element: AXUIElement, elementFrame: [Double], app: AXUIElement, window: AXUIElement, windowRect: [Double], pid: pid_t) throws -> String {
    let point = try validatedElementInteractionPoint(element: element, elementFrame: elementFrame, app: app, window: window, windowRect: windowRect, pid: pid)
    let source = CGEventSource(stateID: .hidSystemState)
    guard let move = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: point, mouseButton: .right),
          let down = CGEvent(mouseEventSource: source, mouseType: .rightMouseDown, mouseCursorPosition: point, mouseButton: .right),
          let up = CGEvent(mouseEventSource: source, mouseType: .rightMouseUp, mouseCursorPosition: point, mouseButton: .right) else {
        throw RequestError(message: "action_failed: could not create the contextual-click event", code: 6)
    }
    move.post(tap: .cghidEventTap)
    usleep(30_000)
    down.post(tap: .cghidEventTap)
    usleep(30_000)
    up.post(tap: .cghidEventTap)
    return "CGEvent contextual click"
}

func menuIsVisibleInside(_ element: AXUIElement, depth: Int = 0) -> Bool {
    if depth > 4 { return false }
    let role = string(element, kAXRoleAttribute) ?? ""
    if role == "AXMenu", let menuFrame = frame(element), menuFrame.count == 4, menuFrame[2] >= 8, menuFrame[3] >= 8 {
        return true
    }
    if role == "AXMenuBar" || isMenuItem(element) { return false }
    return children(element).contains { menuIsVisibleInside($0, depth: depth + 1) }
}

func contextMenuVisible(app: AXUIElement) -> Bool {
    children(app).contains { child in
        let role = string(child, kAXRoleAttribute) ?? ""
        guard role != "AXMenuBar" else { return false }
        return menuIsVisibleInside(child)
    }
}

func transientMenuWindowIDs(pid: pid_t) -> Set<CGWindowID> {
    Set(onScreenWindows().compactMap { window in
        window.pid == pid && window.layer >= 100 && window.rect.width >= 20 && window.rect.height >= 20 ? window.id : nil
    })
}

func dismissTransientMenu(pid: pid_t, timeout: TimeInterval = 0.45) -> Bool {
    guard !transientMenuWindowIDs(pid: pid).isEmpty else { return true }
    _ = postKey("escape", to: pid)
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        if transientMenuWindowIDs(pid: pid).isEmpty { return true }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return transientMenuWindowIDs(pid: pid).isEmpty
}

func waitForContextMenu(app: AXUIElement, pid: pid_t, beforeWindowIDs: Set<CGWindowID>, hadVisibleMenu: Bool, timeout: TimeInterval = 0.9) -> Bool {
    let deadline = Date().addingTimeInterval(timeout)
    while Date() < deadline {
        let newWindow = onScreenWindows().contains {
            $0.pid == pid && $0.layer >= 0 && !beforeWindowIDs.contains($0.id)
                && $0.rect.width >= 20 && $0.rect.height >= 20
        }
        if newWindow || (!hadVisibleMenu && contextMenuVisible(app: app)) {
            // Native menu item titles/submenu state often materialise a beat after the menu window exists.
            Thread.sleep(forTimeInterval: 0.12)
            return true
        }
        Thread.sleep(forTimeInterval: 0.04)
    }
    return false
}

func actionPresentedWindowOrSheet(before: WindowState, after: WindowState) -> Bool {
    if after.windowCount > before.windowCount || after.sheetCount > before.sheetCount { return true }
    guard focusedWindowIdentityChanged(before.focusedWindow, after.focusedWindow), let focused = after.focusedWindow else { return false }
    let subrole = string(focused, kAXSubroleAttribute) ?? ""
    return (bool(focused, "AXModal") ?? false) || subrole.localizedCaseInsensitiveContains("dialog")
}

func performSpecifiedAction(_ spec: ActionSpec, app: AXUIElement, window: AXUIElement, windowRect: [Double], walker: Walker, pid: pid_t,
                            resolvedElement: AXUIElement? = nil, resolvedFrame: [Double]? = nil,
                            baselineWindowState: WindowState? = nil) throws -> (method: String, nodeUsed: Bool) {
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
        // Editable native controls often report AXPress success without focusing either their window or the
        // control. A semantic click on one means "put the caret here", so use real pointer input first.
        if editableRoles.contains(string(element, kAXRoleAttribute) ?? "") {
            let clickFrame = resolvedFrame ?? frame(element) ?? []
            return (try clickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid), true)
        }
        let controlLabel = (string(element, kAXTitleAttribute) ?? string(element, kAXDescriptionAttribute) ?? "").lowercased()
        let creationButton = string(element, kAXRoleAttribute) == "AXButton"
            && (["add", "new", "create", "+"].contains(controlLabel)
                || controlLabel.hasPrefix("add ") || controlLabel.hasPrefix("new ") || controlLabel.hasPrefix("create "))
        let beforeCreationWindow = creationButton ? readWindowState(app: app, window: window) : nil
        let pressError = axActionError(element, "AXPress")
        if pressError == .success {
            return (try selectionAfterPress(element, method: "AXPress", app: app, window: window, windowRect: windowRect, pid: pid), true)
        }
        if pressError != .actionUnsupported && pressError != .notImplemented {
            Thread.sleep(forTimeInterval: 0.15)
            let afterPressWindow = readWindowState(app: app, window: window)
            if let baselineWindowState, actionPresentedWindowOrSheet(before: baselineWindowState, after: afterPressWindow) {
                // Some native controls report an AXPress error after the press has already presented an
                // open/save/panel window. Falling back to a physical click then hits that new modal and
                // reports a false occlusion failure; the presentation itself is stronger outcome evidence.
                return ("AXPress+presented-window", true)
            }
            if creationButton, let beforeCreationWindow, windowStateChanged(beforeCreationWindow, afterPressWindow) {
                return ("AXPress+window-change", true)
            }
        }
        let confirmError = axActionError(element, "AXConfirm")
        if confirmError == .success {
            return (try selectionAfterPress(element, method: "AXConfirm", app: app, window: window, windowRect: windowRect, pid: pid), true)
        }
        var pickError: AXError? = nil
        if string(element, kAXRoleAttribute) == "AXMenuItem" {
            pickError = axActionError(element, "AXPick")
            if pickError == .success { return ("AXPick", true) }
        }
        let errors = [pressError, confirmError, pickError ?? .actionUnsupported]
        let unsupported = errors.allSatisfy { $0 == .actionUnsupported || $0 == .notImplemented }
        let clickableButton = (string(element, kAXRoleAttribute) ?? "") == "AXButton"
        if unsupported || clickableButton {
            let clickFrame = resolvedFrame ?? frame(element) ?? []
            return (try clickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid), true)
        }
        throw RequestError(message: "not_actionable: the element does not support AXPress", code: 6)
    case "show-menu":
        guard let element else { throw RequestError(message: "invalid_argument: context_menu requires --node", code: 4) }
        guard let clickFrame = resolvedFrame ?? frame(element) else {
            throw RequestError(message: "invalid_bounds: the element has no clickable frame for a contextual click", code: 5)
        }
        // A native popup menu can survive an earlier failed/cancelled interaction even though it is not
        // exposed in the owner window's AX children. Right-clicking while it is open toggles it closed,
        // which looks exactly like a failed contextual click. Dismiss that stale transient first, then
        // capture the baseline immediately before the real click.
        _ = dismissTransientMenu(pid: pid)
        let beforeWindowIDs = Set(onScreenWindows().filter { $0.pid == pid && $0.layer >= 0 }.map(\.id))
        let hadVisibleMenu = contextMenuVisible(app: app)
        var clickError: RequestError?
        do {
            _ = try rightClickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
            if waitForContextMenu(app: app, pid: pid, beforeWindowIDs: beforeWindowIDs, hadVisibleMenu: hadVisibleMenu) {
                return ("CGEvent contextual click+menu", true)
            }
        } catch let error as RequestError {
            clickError = error
        }
        if performAXAction(element, "AXShowMenu"),
           waitForContextMenu(app: app, pid: pid, beforeWindowIDs: beforeWindowIDs, hadVisibleMenu: hadVisibleMenu) {
            return ("AXShowMenu+verified", true)
        }
        if let clickError { throw clickError }
        throw RequestError(message: "action_failed: the contextual click did not open a menu", code: 6)
    case "adjust":
        guard let element else { throw RequestError(message: "invalid_argument: adjust requires --node", code: 4) }
        if let target = spec.setValue {
            return (try setSliderValue(element, target: target), true)
        }
        guard spec.amount != 0 else {
            throw RequestError(message: "invalid_argument: adjust amount must be a non-zero integer", code: 4)
        }
        let requestedAmount = min(abs(spec.amount), 50)
        let actionName = spec.amount > 0 ? "AXIncrement" : "AXDecrement"
        var performed = 0
        for _ in 0..<requestedAmount {
            guard performAXAction(element, actionName) else { break }
            performed += 1
            usleep(20_000)
        }
        guard performed > 0 else {
            throw RequestError(message: "not_actionable: the element does not support \(actionName)", code: 6)
        }
        return ("\(actionName) x\(performed)", true)
    case "type":
        guard let element else { return (try typeFocusedText(spec, app: app, window: window, windowRect: windowRect, walker: walker, pid: pid), false) }
        return (try typeText(spec, element: element, app: app, window: window, windowRect: windowRect, pid: pid), true)
    case "select":
        guard let element else { throw RequestError(message: "invalid_argument: select requires --node", code: 4) }
        if spec.additive {
            // Adding to a multi-selection is a Command-click in every native collection; AXSelected writes
            // replace the selection in some views and are ignored in Finder's icon view.
            guard let clickFrame = frame(element) else {
                throw RequestError(message: "invalid_bounds: the item has no frame for an additive selection", code: 5)
            }
            if bool(element, "AXSelected") == true { return ("already selected", true) }
            let method = try clickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid, flags: .maskCommand)
            _ = waitForSelectedState(element)
            return ("Command-" + method, true)
        }
        let wasSelected = bool(element, "AXSelected")
        let titleBefore = string(window, kAXTitleAttribute) ?? ""
        let method = try selectElement(element)
        // Some views accept the AXSelected write and ignore it (Finder icon view): fall back to a plain
        // validated click, which is what selecting an item means to the user.
        if attribute(element, "AXSelected") != nil, !waitForSelectedState(element, timeout: 0.3), let clickFrame = frame(element) {
            let clicked = try clickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
            if waitForSelectedState(element) { return (method + "+" + clicked, true) }
        }
        // A sidebar row navigates the window. Finder's sidebar accepts the AXSelected write, highlights the
        // row and never changes the folder shown; System Settings navigates on the write itself. When the
        // window keeps its title, click the row as a user would (sidebar rows have no click-to-rename).
        if wasSelected == false, let outline = enclosingOutline(element), isLeadingSidebar(outline, windowRect: windowRect),
           !waitForWindowTitleChange(window, from: titleBefore, timeout: 0.5), let clickFrame = frame(element) {
            let clicked = try clickElementCenterValidated(element: element, elementFrame: clickFrame, app: app, window: window, windowRect: windowRect, pid: pid)
            return (method + "+sidebar " + clicked, true)
        }
        return (method, true)
    case "select-option":
        guard let element else { throw RequestError(message: "invalid_argument: select_option requires --node", code: 4) }
        if isMenuItem(element) { return (try selectMenuSubmenuOption(spec, element: element, pid: pid), true) }
        return (try selectPopupOption(spec, element: element, pid: pid), true)
    case "set-checked":
        guard let element else { throw RequestError(message: "invalid_argument: set_checked requires --node", code: 4) }
        return (try setChecked(spec, element: element, app: app, window: window, windowRect: windowRect, pid: pid), true)
    case "expand":
        guard let element else { throw RequestError(message: "invalid_argument: expand requires --node", code: 4) }
        return (try setExpanded(spec, element: element, pid: pid), true)
    case "menu":
        _ = try focusTarget(window: window, element: nil, pid: pid)
        return (try pickMenuItem(app: app, path: spec.path), false)
    case "focus":
        return (try focusTarget(window: window, element: element, pid: pid), element != nil)
    case "scroll":
        _ = try focusTarget(window: window, element: nil, pid: pid)
        let rect = element.flatMap { resolvedFrame ?? frame($0) } ?? windowRect
        guard scrollAt(point: centre(of: rect), direction: spec.direction, pages: spec.pages, windowRect: windowRect) else {
            throw RequestError(message: "invalid_argument: scroll direction must be up, down, left or right", code: 4)
        }
        return ("CGEvent scroll", element != nil)
    case "key":
        _ = try focusTarget(window: window, element: element, pid: pid)
        guard spec.amount >= 0, spec.amount <= 100 else {
            throw RequestError(message: "invalid_argument: key amount must be between 1 and 100", code: 4)
        }
        let repetitions = max(1, spec.amount)
        for index in 0..<repetitions {
            guard postKey(spec.text, to: pid) else { throw RequestError(message: "invalid_argument: unsupported key chord \(spec.text)", code: 4) }
            if index + 1 < repetitions { Thread.sleep(forTimeInterval: 0.025) }
        }
        return (repetitions == 1 ? "CGEvent key" : "CGEvent key x\(repetitions)", element != nil)
    case "click-at":
        return (try clickAtPoint(spec, app: app, window: window, windowRect: windowRect, pid: pid), false)
    case "drag":
        return (try dragAtPoints(spec, app: app, window: window, windowRect: windowRect, pid: pid), false)
    default:
        throw RequestError(message: "unsupported: unknown AX action '\(spec.name)'", code: 4)
    }
}

// MARK: act phase timing

/// Phase timing for the act path, compiled in always but costing nothing when disabled:
/// the environment lookup runs once per process and every checkpoint is a no-op otherwise.
/// Enable with AXDUMP_ACT_TIMING=1; the breakdown is printed to stderr as one JSON line.
final class ActTimer {
    static let enabled: Bool = ProcessInfo.processInfo.environment["AXDUMP_ACT_TIMING"] == "1"
    private var marks: [(String, Double)] = []
    private var open: (String, Double)?

    func start(_ phase: String) {
        guard ActTimer.enabled else { return }
        open = (phase, ProcessInfo.processInfo.systemUptime)
    }

    func stop(_ phase: String) {
        guard ActTimer.enabled, let current = open, current.0 == phase else { return }
        marks.append((phase, (ProcessInfo.processInfo.systemUptime - current.1) * 1000))
        open = nil
    }

    func measure<T>(_ phase: String, _ body: () throws -> T) rethrows -> T {
        start(phase)
        defer { stop(phase) }
        return try body()
    }

    func emit(action: String, cacheHit: Bool) {
        guard ActTimer.enabled else { return }
        var object: [String: Any] = ["action": action, "cache_hit": cacheHit]
        var total = 0.0
        for (phase, ms) in marks {
            object[phase] = (ms * 100).rounded() / 100
            total += ms
        }
        object["total"] = (total * 100).rounded() / 100
        guard let payload = try? JSONSerialization.data(withJSONObject: ["act_timing": object]) else { return }
        FileHandle.standardError.write(payload)
        FileHandle.standardError.write(Data("\n".utf8))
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
    if opts.listApps {
        // Global running-app enumeration: window-server metadata plus workspace state, neither of which
        // needs the accessibility trust or a target application. One CGWindowList call replaces the
        // per-application System Events osascript round trips that cost seconds on a busy desktop.
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        return RequestOutput(data: try encoder.encode(listRunningApps()))
    }
    guard AXIsProcessTrusted() else {
        throw RequestError(message: """
        axdump needs the Accessibility permission. Open System Settings > Privacy & Security > Accessibility, \
        enable the terminal app you run this from, then run axdump again.
        """, code: 2)
    }
    if opts.action == nil && !opts.listWindows {
        // A full dump is the cache generation boundary: invalidate before any new binding work so a
        // failure mid-way never leaves a generation pointing at the previous window's elements.
        cache.invalidate()
    }
    let (pid, appName) = try findApp(opts)
    let app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 1.0)
    cache.applyManualAccessibilityOnce(app, pid: pid, enabled: opts.manualAccessibility)

    if opts.listWindows {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        return RequestOutput(data: try encoder.encode(WindowListResult(pid: pid, name: appName, windows: windowListEntries(app: app))))
    }

    if opts.activateOnly {
        guard let running = NSRunningApplication(processIdentifier: pid) else {
            throw RequestError(message: "no running app process for pid \(pid)", code: 3)
        }
        running.activate(options: [.activateIgnoringOtherApps])
        var frontmost = NSWorkspace.shared.frontmostApplication?.processIdentifier == pid
        if !frontmost {
            let deadline = Date().addingTimeInterval(0.8)
            while Date() < deadline {
                Thread.sleep(forTimeInterval: 0.05)
                if NSWorkspace.shared.frontmostApplication?.processIdentifier == pid {
                    frontmost = true
                    break
                }
            }
        }
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        return RequestOutput(data: try encoder.encode(ActivationResult(pid: pid, name: appName, frontmost: frontmost)))
    }

    var window: AXUIElement?
    var windowFrame: [Double]?
    var title = ""
    var cachedElement: AXUIElement?
    var cachedFrame: [Double]?
    var cachedWindowState: WindowState?
    var cacheHit = false
    let actTimer = ActTimer()
    actTimer.start("validate")
    if let spec = opts.action, !spec.node.isEmpty, !spec.cacheWalk.isEmpty,
       let validated = try validatedCachedActionElement(
           spec, cache: cache, pid: pid, requestedWindowTitle: opts.windowTitle,
           requireEnabled: spec.name != "window-info") {
        cachedElement = validated.snapshot.element
        cachedFrame = validated.frame
        cachedWindowState = validated.windowState
        cacheHit = true
        actTimer.stop("validate")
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

    let sheets = attachedSheets(window)
    let surfaceFrames = [windowFrame] + sheets.compactMap { frame($0) }
    var walker = Walker(window: windowFrame, visibilityFrames: surfaceFrames, windowTitle: title, opts: opts, deadline: Date().addingTimeInterval(opts.timeout))
    walker.windowElement = window
    if !cacheHit {
        if let action = opts.action, !action.node.isEmpty, let index = nodeIndex(action.node), index >= 0 {
            walker.stopAfterElement = index
        }
        if opts.action == nil {
            // (invalidation happens up front, before the app/window binding)
            let focus = focusedState(app: app, window: window, maxDepth: opts.maxDepth)
            walker.focusedElement = focus.focused
            walker.focusRegion = focus.region
        }
        if opts.action == nil || opts.action?.node.isEmpty == false {
            walker.visit(window, parentRole: nil, groupTitle: "", siblings: [], depth: 0)
            // Save/open panels are attached sheets, not independent application windows. They can be wider
            // than their owner and are not always present in the owner's AXChildren, so traverse them as
            // additional roots of the same interaction surface rather than clipping their controls away.
            for sheet in sheets {
                walker.visit(sheet, parentRole: nil, groupTitle: "", siblings: [], depth: 0)
            }
        }
    }
    let encoder = JSONEncoder()
    encoder.outputFormatting = [.sortedKeys]
    if let spec = opts.action, spec.name == "window-info" || spec.name == "click-at" || spec.name == "drag", !opts.windowTitle.isEmpty {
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
        let surfaceBounds = interactionBounds(windowFrame: windowFrame, sheets: attachedSheets(window))
        var output = RequestOutput(data: try encoder.encode(VisualWindow(pid: pid, window_id: windowId, bounds: windowFrame, surface_bounds: surfaceBounds, crop: crop)))
        output.cacheHit = cacheHit
        return output
    }
    if let spec = opts.action {
        guard !spec.name.isEmpty else { throw RequestError(message: "invalid_argument: --act requires an action name", code: 4) }
        let timer = actTimer
        let beforeWindow = timer.measure("before_window") {
            cachedWindowState ?? readWindowState(app: app, window: window)
        }
        let result = try timer.measure("perform") {
            try performSpecifiedAction(
                spec, app: app, window: window, windowRect: windowFrame, walker: walker, pid: pid,
                resolvedElement: cachedElement, resolvedFrame: cachedFrame, baselineWindowState: beforeWindow)
        }
        let afterWindow = timer.measure("after_window") {
            readWindowState(app: app, window: window)
        }
        let encoded = try timer.measure("encode") {
            try encoder.encode(ActionResult(
                action: spec.name, method: result.method,
                window_open: afterWindow.open, window_changed: windowStateChanged(beforeWindow, afterWindow)))
        }
        timer.emit(action: spec.name, cacheHit: cacheHit)
        var output = RequestOutput(data: encoded)
        output.cacheHit = cacheHit
        return output
    }
    let provider = LiveAXProvider()
    let elementIDs = walker.elementIDs
    let extractor = CollectionExtractor(provider: provider, deadline: walker.deadline,
                                        rowLimit: max(1, opts.maxRows),
                                        flatID: { node in
                                            elementIDs[AXKey(element: node as! AXUIElement)]
                                        })
    for (key, attrs) in walker.attrCache {
        extractor.seed(key.element as AnyObject, attrs: normalizeLiveAttrs(attrs))
    }
    var collections: [DumpCollection] = []
    var seenContainers = Set<AXKey>()
    for container in walker.collectionContainers {
        if Date() > walker.deadline { walker.partialTree = true; break }
        let key = AXKey(element: container.element)
        guard seenContainers.insert(key).inserted else { continue }
        if let collection = extractor.extract(container.element as AnyObject, axRole: container.role, index: collections.count) {
            collections.append(collection)
        } else if appName == "Finder", !walker.partialTree, Date() <= walker.deadline,
                  ["AXTable", "AXOutline", "AXList", "AXGrid"].contains(container.role),
                  let attrs = walker.attrCache[key] {
            // The generic extractor omits empty collections. Never infer an empty
            // destination from a missing list, an unsupported attribute or a timeout.
            let label = attrs.string(kAXTitleAttribute) ?? attrs.string(kAXDescriptionAttribute) ?? ""
            let identifier = attrs.string("AXIdentifier") ?? ""
            guard !label.lowercased().contains("sidebar"), !identifier.lowercased().contains("sidebar") else { continue }
            let listing = AXAttributes(container.element, names: ["AXRows", "AXVisibleRows", "AXRowCount"])
            guard listing.intValue("AXRowCount") == 0,
                  let rows = listing.value("AXRows") as? [AXUIElement], rows.isEmpty,
                  listing.axElements("AXVisibleRows").isEmpty else { continue }
            collections.append(DumpCollection(
                id: "mac-\(collections.count + 1)", kind: "list", label: label,
                columns: [DumpColumn(id: "items", label: "Items")], rows: [],
                coverage: ["seen": .number(0), "total": .number(0), "complete": .bool(true)]))
        }
    }
    let size = [Int(windowFrame[2]), Int(windowFrame[3])]
    let dump = Dump(viewport: size, docSize: size, title: title, app: appName, document: documentLocation(window),
                    documentEdited: windowDocumentEdited(window), origin: [windowFrame[0], windowFrame[1]],
                    elements: walker.elements, collections: collections, partialTree: walker.partialTree ? true : nil)
    var output = RequestOutput(data: try encoder.encode(dump))
    output.cacheWalk = cache.store(
        pid: pid, requestedWindowTitle: opts.windowTitle, windowTitle: title,
        windowFrame: windowFrame, window: window, windowState: readWindowState(app: app, window: window), walker: walker)
    return output
}


func windowDocumentEdited(_ window: AXUIElement) -> Bool? {
    guard let closeButton = axElement(window, "AXCloseButton") else { return nil }
    return bool(closeButton, "AXEdited")
}

func errorFrame(code: Int32, message: String, preDispatch: Bool = false) -> Data {
    var object: [String: Any] = ["ok": false, "code": Int(code), "error": message]
    if preDispatch { object["pre_dispatch"] = true }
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
                    frame = errorFrame(code: error.code, message: error.message, preDispatch: error.preDispatch)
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
    IPCCounter.report()
} catch let error as RequestError {
    if error.preDispatch {
        FileHandle.standardError.write(Data("pre_dispatch: true\n".utf8))
    }
    FileHandle.standardError.write(Data((error.message + "\n").utf8))
    exit(error.code)
} catch {
    FileHandle.standardError.write(Data(("encoding error: \(error.localizedDescription)\n").utf8))
    exit(6)
}
