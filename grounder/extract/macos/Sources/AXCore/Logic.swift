import Foundation

public let maxTextChars = 80
public let maxContextChars = 120
public let maxValueChars = 200

/// Actions that make an accessibility element worth keeping.
public let actionableActions: Set<String> = [
    "AXPress", "AXConfirm", "AXPick", "AXShowMenu", "AXIncrement", "AXDecrement", "AXShowDefaultUI", "AXShowAlternateUI",
]
/// Roles that take input and are kept even without an action.
public let editableRoles: Set<String> = ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXSlider"]
/// Text roles that can hold a caret or editing session. Sliders are editable but are not text input.
public let textInputRoles: Set<String> = ["AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"]

/// How a text target can enter an editing session. A non-focusable text cell inside a collection is
/// display chrome until the row's edit gesture creates a real editor; writing its AXValue directly only
/// changes what is painted, so that state must take the inline-editor path or fail.
public enum TextEditEntryPlan: Equatable {
    case alreadyEditing
    case clickControlThenKeyboard
    case inlineCollectionEditor
    case unavailable
}

public func textEditEntryPlan(axRole: String, focusedWithin: Bool, acceptsAXFocus: Bool, insideCollection: Bool) -> TextEditEntryPlan {
    guard textInputRoles.contains(axRole) else { return .unavailable }
    if focusedWithin { return .alreadyEditing }
    if insideCollection && !acceptsAXFocus { return .inlineCollectionEditor }
    return .clickControlThenKeyboard
}

/// Geometry/value association for the transient editor created by a collection row edit gesture.
/// Editors may be detached from the row in the AX parent chain, but they appear over the target cell and
/// initially expose the same value. A non-empty initial value must match exactly; geometry always must.
public func inlineEditorCandidateMatches(
    targetFrame: [Double], editorFrame: [Double], initialValue: String, editorValue: String?, tolerance: Double = 8.0
) -> Bool {
    guard targetFrame.count == 4, editorFrame.count == 4,
          targetFrame[2] > 0, targetFrame[3] > 0, editorFrame[2] > 0, editorFrame[3] > 0 else { return false }
    if !initialValue.isEmpty && editorValue != initialValue { return false }
    let centreX = editorFrame[0] + editorFrame[2] / 2
    let centreY = editorFrame[1] + editorFrame[3] / 2
    let verticalTolerance = max(tolerance, 20)
    return centreX >= targetFrame[0] - tolerance && centreX <= targetFrame[0] + targetFrame[2] + tolerance
        && centreY >= targetFrame[1] - verticalTolerance && centreY <= targetFrame[1] + targetFrame[3] + verticalTolerance
}
/// Control roles are kept even when an app fails to advertise their actions; several macOS template pickers do this.
private let controlRoles: Set<String> = [
    "AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuItem", "AXMenuButton",
    "AXIncrementor", "AXDisclosureTriangle",
]

private let roleMap: [String: String] = [
    "AXButton": "button", "AXLink": "link", "AXTextField": "textbox", "AXTextArea": "textbox",
    "AXSearchField": "searchbox", "AXCheckBox": "checkbox", "AXRadioButton": "radio",
    "AXPopUpButton": "combobox", "AXComboBox": "combobox", "AXMenuItem": "menuitem",
    "AXMenuButton": "button", "AXSlider": "slider", "AXIncrementor": "slider", "AXDateTimeArea": "textbox",
    "AXDisclosureTriangle": "button", "AXStaticText": "text", "AXImage": "image",
]
/// Container roles that only count when something can be done with them.
private let containerRoles: Set<String> = ["AXGroup", "AXCell", "AXRow"]

public func isActionable(_ actions: [String]) -> Bool {
    actions.contains { actionableActions.contains($0) }
}

/// The record role for an AX role, or nil when the element is not interesting.
/// `parentRole` turns radio buttons inside a tab group into tabs; groups, cells and rows are
/// kept (as button / other) only when they have an action.
public func mapRole(_ axRole: String, parentRole: String?, actions: [String]) -> String? {
    if axRole == "AXRadioButton" && parentRole == "AXTabGroup" { return "tab" }
    if containerRoles.contains(axRole) {
        guard isActionable(actions) else { return nil }
        return axRole == "AXGroup" && actions.contains("AXPress") ? "button" : "other"
    }
    if let role = roleMap[axRole] { return role }
    return isActionable(actions) ? "other" : nil
}


/// Parse a time-only edit for a native date/time control, preserving the control's existing date.
/// Supports 24-hour `HH:mm`, 12-hour `h:mm AM/PM`, and compact digits such as `642` for 6:42.
public func parseTimeOnlyText(_ text: String, relativeTo base: Date, calendar: Calendar = Calendar.current) -> Date? {
    let original = text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        .replacingOccurrences(of: ",", with: "")
    // Numeric calendar dates preserve the control's existing time. ISO order is year-first;
    // slash dates use the month/day/year ordering of the en-US macOS benchmark/session locale.
    if original.contains("/") || original.contains("-") {
        let datePart = original.split(whereSeparator: { $0 == " " || $0 == "t" || $0 == "T" }).first.map(String.init) ?? original
        let separator: Character = datePart.contains("/") ? "/" : "-"
        let parts = datePart.split(separator: separator, omittingEmptySubsequences: false).map(String.init)
        if parts.count == 3, let first = Int(parts[0]), let second = Int(parts[1]), let third = Int(parts[2]) {
            var year = 0, month = 0, day = 0
            if parts[0].count == 4 {
                year = first; month = second; day = third
            } else if parts[2].count == 4 {
                month = first; day = second; year = third
            }
            if year > 0, (1...12).contains(month), (1...31).contains(day) {
                var components = calendar.dateComponents([.year, .month, .day, .hour, .minute, .second], from: base)
                components.year = year; components.month = month; components.day = day; components.nanosecond = 0
                if let parsed = calendar.date(from: components) {
                    let check = calendar.dateComponents([.year, .month, .day], from: parsed)
                    if check.year == year, check.month == month, check.day == day {
                        var remainder = original.dropFirst(datePart.count).trimmingCharacters(in: .whitespacesAndNewlines)
                        if remainder.hasPrefix("t") { remainder = String(remainder.dropFirst()) }
                        if remainder.isEmpty { return parsed }
                        return parseTimeOnlyText(String(remainder), relativeTo: parsed, calendar: calendar)
                    }
                }
            }
        }
    }
    var body = original
        .replacingOccurrences(of: ".", with: "")
        .replacingOccurrences(of: " ", with: "")
    var meridiem: String? = nil
    if body.hasSuffix("am") || body.hasSuffix("pm") {
        meridiem = String(body.suffix(2))
        body = String(body.dropLast(2))
    }
    var hour: Int? = nil
    var minute: Int? = nil
    if body.contains(":") {
        let parts = body.split(separator: ":", omittingEmptySubsequences: false).map(String.init)
        guard parts.count >= 2, let parsedHour = Int(parts[0]) else { return nil }
        let minuteText = parts[1]
        guard minuteText.allSatisfy({ $0.isNumber }), let parsedMinute = Int(minuteText) else { return nil }
        hour = parsedHour
        minute = parsedMinute
    } else {
        guard !body.isEmpty, body.allSatisfy({ $0.isNumber }) else { return nil }
        let digits = body
        if digits.count <= 2 {
            hour = Int(digits)
            minute = 0
        } else if digits.count <= 4 {
            let split = digits.index(digits.endIndex, offsetBy: -2)
            hour = Int(digits[..<split])
            minute = Int(digits[split...])
        } else {
            return nil
        }
    }
    guard var finalHour = hour, let finalMinute = minute, (0..<60).contains(finalMinute) else { return nil }
    if let meridiem {
        guard (1...12).contains(finalHour) else { return nil }
        if meridiem == "am" {
            if finalHour == 12 { finalHour = 0 }
        } else if finalHour != 12 {
            finalHour += 12
        }
    } else {
        guard (0..<24).contains(finalHour) else { return nil }
    }
    var components = calendar.dateComponents([.year, .month, .day], from: base)
    components.hour = finalHour
    components.minute = finalMinute
    components.second = 0
    components.nanosecond = 0
    return calendar.date(from: components)
}

/// Roles that hold a collection of items (cards, rows, tiles).
public let collectionRoles: Set<String> = [
    "AXList", "AXTable", "AXOutline", "AXGrid", "AXCollection", "AXCollectionView", "AXBrowser",
]
/// Item containers that many SwiftUI/Catalyst apps make clickable by mouse without advertising an action.
public let cardRoles: Set<String> = ["AXGroup", "AXUnknown", "AXCell"]

/// A non-actionable card inside a collection that a user can still click: it carries its own text and has a
/// clickable size, but is not a whole region (at most 80% of the window in each dimension).
public func isCollectionCard(axRole: String, actions: [String], inCollection: Bool, insideCard: Bool,
                             text: String, rect: [Double], window: [Double]) -> Bool {
    guard inCollection, !insideCard, cardRoles.contains(axRole), !isActionable(actions),
          !text.trimmingCharacters(in: .whitespaces).isEmpty else { return false }
    return rect[2] >= 40 && rect[3] >= 24 && rect[2] <= window[2] * 0.8 + 1 && rect[3] <= window[3] * 0.8 + 1
}

/// A table/outline/list row is a user target even when the app fails to advertise AXPick or a press action.
public func isCollectionRow(axRole: String, inCollection: Bool, text: String, rect: [Double]) -> Bool {
    guard axRole == "AXRow", inCollection, !text.trimmingCharacters(in: .whitespaces).isEmpty else { return false }
    return rect[2] >= 20 && rect[3] >= 12
}

/// Keep an element when it has an action, takes input, or is a control even if the app omits its action list.
/// Static text is also a semantic readout on native surfaces; without it values such as Calculator's display
/// are observable only through screenshots, which the privacy-sensitive desktop adapter intentionally avoids.
/// Images remain context only unless they are actionable.
public func isKept(axRole: String, actions: [String]) -> Bool {
    isActionable(actions) || editableRoles.contains(axRole) || controlRoles.contains(axRole) || axRole == "AXStaticText"
}

/// Finder-style status-bar readouts are window chrome rather than task records. Their free-space text can
/// change while an action is being validated, so keeping them would make otherwise stable surfaces perpetually stale.
public func isVolatileStatusChrome(axRole: String, identifier: String?) -> Bool {
    axRole == "AXStaticText" && identifier == "statusBarText"
}

/// System window controls are genuine buttons, but they are window management chrome rather than
/// application task controls. Extraction marks them so projections can rank them behind content.
public func isWindowChrome(axRole: String, subrole: String?) -> Bool {
    axRole == "AXButton" && ["AXCloseButton", "AXMinimizeButton", "AXZoomButton", "AXFullScreenButton"].contains(subrole)
}

/// Human-readable fallback for system window controls whose AX title/help is empty in some apps.
public func windowChromeText(subrole: String?) -> String {
    switch subrole {
    case "AXCloseButton": return "close window"
    case "AXMinimizeButton": return "minimize window"
    case "AXZoomButton": return "zoom window"
    case "AXFullScreenButton": return "full screen window"
    default: return ""
    }
}

public func collapse(_ s: String, limit: Int) -> String {
    let flat = s.split(whereSeparator: { $0.isWhitespace }).joined(separator: " ")
    return String(flat.prefix(limit))
}

/// AX checkboxes and radio buttons expose 0, 1 and 2 for off, on and mixed.
public enum CheckedState: Equatable {
    case off, on, mixed

    public var jsonValue: JSONValue {
        switch self {
        case .off: return .bool(false)
        case .on: return .bool(true)
        case .mixed: return .string("mixed")
        }
    }
}

/// Secure text can appear either as the element role or as a text-field subrole.
public func isSecureTextRole(_ role: String?, subrole: String?) -> Bool {
    role == "AXSecureTextField" || subrole == "AXSecureTextField"
}

public func checkedState(_ value: Int?) -> CheckedState? {
    switch value {
    case 0: return .off
    case 1: return .on
    case 2: return .mixed
    default: return nil
    }
}

/// Editable values are capped without whitespace rewriting: newlines and spacing can be user data.
public func cappedValue(_ value: String?, limit: Int = maxValueChars) -> String? {
    guard let value else { return nil }
    return String(value.prefix(limit))
}

/// Position fallback for a native row with no identifier. The index disambiguates display-identical rows.
public func fallbackRowKey(firstText: String, index: Int) -> String {
    let text = collapse(firstText, limit: maxTextChars)
    return text.isEmpty ? "row-\(index + 1)" : "\(text)@\(index + 1)"
}

/// Stable column id derived from a header label, or a positional id when the label is absent.
public func columnID(_ label: String, index: Int) -> String {
    var slug = label.lowercased().map { $0.isLetter || $0.isNumber ? String($0) : "-" }.joined()
    while slug.contains("--") { slug = slug.replacingOccurrences(of: "--", with: "-") }
    slug = slug.trimmingCharacters(in: CharacterSet(charactersIn: "-"))
    return slug.isEmpty ? "column-\(index + 1)" : slug
}

public func uniqueColumnIDs(_ labels: [String]) -> [String] {
    var counts: [String: Int] = [:]
    return labels.enumerated().map { index, label in
        let base = columnID(label, index: index)
        let count = counts[base, default: 0]
        counts[base] = count + 1
        return count == 0 ? base : "\(base)-\(count + 1)"
    }
}

private func captureGroups(_ pattern: String, in text: String) -> [String]? {
    guard let regex = try? NSRegularExpression(pattern: pattern) else { return nil }
    let range = NSRange(text.startIndex..., in: text)
    guard let match = regex.firstMatch(in: text, range: range) else { return nil }
    return (1..<match.numberOfRanges).compactMap { index in
        let group = match.range(at: index)
        guard group.location != NSNotFound, let swiftRange = Range(group, in: text) else { return nil }
        return String(text[swiftRange])
    }
}

private func decimalNumber(_ s: String) -> Double? {
    Double(s.replacingOccurrences(of: ",", with: ""))
}

/// Parse a whole cell as a number plus a simple currency/percent/unit suffix. Text with trailing words stays text.
public func parseNumberUnit(_ text: String) -> (value: Double?, unit: String) {
    let s = collapse(text, limit: maxValueChars)
    if let m = captureGroups(#"^([$€£¥])\s*(-?\d[\d,]*(?:\.\d+)?)$"#, in: s), let value = decimalNumber(m[1]) {
        return (value, m[0])
    }
    if let m = captureGroups(#"^(-?\d[\d,]*(?:\.\d+)?)\s*([$€£¥])$"#, in: s), let value = decimalNumber(m[0]) {
        return (value, m[1])
    }
    if let m = captureGroups(#"^(-?\d[\d,]*(?:\.\d+)?)\s*%$"#, in: s), let value = decimalNumber(m[0]) {
        return (value, "%")
    }
    if let m = captureGroups(#"^(-?\d[\d,]*(?:\.\d+)?)\s*([A-Za-z][A-Za-z/]{0,5})$"#, in: s), let value = decimalNumber(m[0]) {
        return (value, m[1])
    }
    if let m = captureGroups(#"^(-?\d[\d,]*(?:\.\d+)?)$"#, in: s), let value = decimalNumber(m[0]) {
        return (value, "")
    }
    return (nil, "")
}

/// First non-empty of title, description, value, help, placeholder (in that order).
/// `value` is used only when it is a string and the field is not a secure text field.
public func pickText(title: String?, description: String?, value: String?, help: String?,
                     placeholder: String?, isSecure: Bool) -> String {
    let candidates = [title, description, isSecure ? nil : value, help, placeholder]
    for candidate in candidates {
        let text = collapse(candidate ?? "", limit: maxTextChars)
        if !text.isEmpty { return text }
    }
    return ""
}

/// Visible label provenance for evaluation tags: title, non-secure value, or an associated static label.
/// This is separate from `pickText`, whose accessibility fallbacks are not visible text.
public func pickVisibleText(title: String?, value: String?, staticLabel: String?, isSecure: Bool) -> String {
    let candidates = [title, isSecure ? nil : value, staticLabel]
    for candidate in candidates {
        let text = collapse(candidate ?? "", limit: maxTextChars)
        if !text.isEmpty { return text }
    }
    return ""
}

/// Non-visual label provenance for evaluation tags: accessibility description first, then help/tooltip.
public func pickNonvisualText(description: String?, help: String?) -> String {
    let candidates = [description, help]
    for candidate in candidates {
        let text = collapse(candidate ?? "", limit: maxTextChars)
        if !text.isEmpty { return text }
    }
    return ""
}

public struct LabelledFrame: Equatable {
    public let text: String
    public let frame: [Double]

    public init(text: String, frame: [Double]) {
        self.text = text
        self.frame = frame
    }
}

/// Nearest static label on the same horizontal row immediately to the left of a control.
/// Native inspectors often expose several identically-labelled date/time or text controls with all row
/// labels merely as siblings; positional labelling preserves the distinction without app-specific rules.
public func nearestRowLabel(for rect: [Double], candidates: [LabelledFrame], maxHorizontalGap: Double = 140) -> String? {
    guard rect.count == 4 else { return nil }
    let controlY = rect[1] + rect[3] / 2
    var best: (text: String, gap: Double)?
    for candidate in candidates where candidate.frame.count == 4 {
        let text = collapse(candidate.text, limit: maxTextChars)
        guard !text.isEmpty else { continue }
        let frame = candidate.frame
        let labelY = frame[1] + frame[3] / 2
        let verticalTolerance = max(8, min(rect[3], frame[3]) * 0.75)
        guard abs(labelY - controlY) <= verticalTolerance else { continue }
        let gap = rect[0] - (frame[0] + frame[2])
        guard gap >= -4, gap <= maxHorizontalGap else { continue }
        if best == nil || gap < best!.gap {
            best = (text, gap)
        }
    }
    return best?.text
}

/// Row title of a label-less switch or checkbox: the settings-row text to its left on the same row, at any
/// horizontal distance (SwiftUI forms put the title at the leading edge and the switch at the trailing one).
/// A two-line row (title over a description) yields the upper line. Nil when no sibling text shares the row.
public func switchRowLabel(for rect: [Double], candidates: [LabelledFrame]) -> String? {
    guard rect.count == 4 else { return nil }
    let controlTop = rect[1], controlBottom = rect[1] + rect[3]
    let controlY = (controlTop + controlBottom) / 2
    let tolerance = max(10, rect[3] * 0.75)
    var best: (text: String, top: Double)?
    for candidate in candidates where candidate.frame.count == 4 {
        let text = collapse(candidate.text, limit: maxTextChars)
        guard !text.isEmpty else { continue }
        let frame = candidate.frame
        guard frame[0] + frame[2] <= rect[0] + 4 else { continue }
        let labelY = frame[1] + frame[3] / 2
        guard abs(labelY - controlY) <= tolerance else { continue }
        if best == nil || frame[1] < best!.top {
            best = (text, frame[1])
        }
    }
    return best?.text
}

/// Context: window title, nearest titled ancestor group, optional positional row label, then sibling
/// static texts; own text and duplicate fragments are removed; at most 120 chars.
public func buildContext(windowTitle: String, groupTitle: String, siblingTexts: [String], ownText: String, leadingText: String = "") -> String {
    var seen = Set<String>()
    let leading = collapse(leadingText, limit: maxTextChars)
    let siblings = siblingTexts.map { collapse($0, limit: maxTextChars) }.filter { !$0.isEmpty && $0 != ownText && $0 != leading }
    var parts = [windowTitle, groupTitle, leading, siblings.joined(separator: " ")]
        .map { collapse($0, limit: maxContextChars) }
        .filter { !$0.isEmpty && $0 != ownText }
    parts = parts.filter { seen.insert($0).inserted }
    return String(parts.joined(separator: " · ").prefix(maxContextChars))
}

/// [x/ww, y/wh, w/ww, h/wh] relative to the window; screen-point rects are [x, y, w, h].
public func normalisedBox(_ rect: [Double], window: [Double]) -> [Double] {
    let (wx, wy, ww, wh) = (window[0], window[1], window[2], window[3])
    func r(_ v: Double) -> Double { (v * 10_000).rounded() / 10_000 }
    return [r((rect[0] - wx) / ww), r((rect[1] - wy) / wh), r(rect[2] / ww), r(rect[3] / wh)]
}

/// True when the rect has area and overlaps the window frame.
public func isVisible(_ rect: [Double], window: [Double]) -> Bool {
    guard rect[2] >= 1, rect[3] >= 1 else { return false }
    return rect[0] < window[0] + window[2] && rect[0] + rect[2] > window[0]
        && rect[1] < window[1] + window[3] && rect[1] + rect[3] > window[1]
}

/// True when the rect has area and overlaps any frame in an interaction surface. macOS sheets can be
/// wider or lower than their owner window even though they are logically part of that window's UI.
public func isVisibleInFrames(_ rect: [Double], frames: [[Double]]) -> Bool {
    frames.contains { frame in frame.count == 4 && isVisible(rect, window: frame) }
}

/// Smallest rectangle containing every valid frame. Invalid entries are ignored; with none the result is empty.
public func unionRects(_ rects: [[Double]]) -> [Double] {
    let valid = rects.filter { $0.count == 4 && $0[2] >= 0 && $0[3] >= 0 }
    guard let first = valid.first else { return [] }
    var left = first[0], top = first[1], right = first[0] + first[2], bottom = first[1] + first[3]
    for rect in valid.dropFirst() {
        left = min(left, rect[0])
        top = min(top, rect[1])
        right = max(right, rect[0] + rect[2])
        bottom = max(bottom, rect[1] + rect[3])
    }
    return [left, top, right - left, bottom - top]
}

// MARK: - cached-action validation decisions

/// Whether an element may use the cached-element fast path at all. Borrowed-label elements (collection
/// rows, cells, cards and their descendants) are excluded because their visible text cannot be
/// revalidated exactly with one batched read; they always fall back to the fresh walk.
public func cacheableOwnText(ownText: String, inCollectionContext: Bool, secure: Bool = false) -> Bool {
    // Secure text is never cache-eligible: validating the hit would require reading the protected value.
    !ownText.isEmpty && !inCollectionContext && !secure
}

/// Exact own-text comparison for a cache hit, with no empty escape: a cleared or changed label
/// invalidates the hit just as much as a wrong one.
public func cachedTextMatches(freshText: String, recordedText: String) -> Bool {
    freshText == recordedText
}

/// Pure part of the window drift signal: structural changes that must set window_changed even when the
/// target window itself was not focused before the action. Focused-window identity is compared by the
/// caller because element handles are not pure values.
public func windowDrifted(
    openBefore: Bool, openAfter: Bool,
    titleBefore: String, titleAfter: String,
    focusLost: Bool,
    windowCountBefore: Int, windowCountAfter: Int,
    sheetCountBefore: Int, sheetCountAfter: Int,
    frameBefore: [Double], frameAfter: [Double],
    tolerance: Double = 0.5
) -> Bool {
    if openBefore != openAfter || titleBefore != titleAfter || focusLost { return true }
    if windowCountBefore != windowCountAfter || sheetCountBefore != sheetCountAfter { return true }
    guard frameBefore.count == 4, frameAfter.count == 4 else { return frameBefore.count != frameAfter.count }
    return zip(frameBefore, frameAfter).contains { abs($0 - $1) > tolerance }
}

/// Enabled-state transition rules for a cache hit: missing AXEnabled means enabled (matching the
/// walker default); an actionable-but-disabled target is a deterministic pre-dispatch failure.
public enum CachedEnabledDecision: Equatable {
    case proceed
    case rejectMismatch
    case failDisabled
}

public func cachedEnabledDecision(current: Bool?, recorded: Bool, requireEnabled: Bool) -> CachedEnabledDecision {
    let value = current ?? true
    if requireEnabled && !value { return .failDisabled }
    return value == recorded ? .proceed : .rejectMismatch
}

/// Attributes re-read in one batched IPC when validating a cached element before dispatch. AXIdentifier
/// is part of the identity: an element whose identifier appears, disappears or changes is not the same
/// target, so it must always be in this list.
public let cacheValidationAttributeNames = [
    "AXRole", "AXSubrole", "AXIdentifier", "AXTitle", "AXDescription",
    "AXValue", "AXHelp", "AXPlaceholderValue",
    "AXPosition", "AXSize", "AXEnabled", "AXWindow",
]


/// Compact slider number: integers without a decimal point, otherwise up to three decimals.
public func formatSliderNumber(_ value: Double) -> String {
    guard value.isFinite else { return "" }
    if abs(value - value.rounded()) < 1e-9 { return String(Int64(value.rounded())) }
    var text = String(format: "%.3f", value)
    while text.hasSuffix("0") { text.removeLast() }
    if text.hasSuffix(".") { text.removeLast() }
    return text
}

/// Slider state as one readable value: "0.5 (min 0, max 1)", or the bare number when the range is unknown.
/// End labels the app publishes for the extremes ("Long"/"Short", "Off"/"Fast") follow their number, so
/// a goal phrased in the control's own words ("longest delay") maps to an end without guessing direction.
public func sliderValueText(value: Double?, min: Double?, max: Double?,
                            minLabel: String? = nil, maxLabel: String? = nil) -> String? {
    guard let value, value.isFinite else { return nil }
    let shown = formatSliderNumber(value)
    if let min, let max, min.isFinite, max.isFinite, min <= max {
        func end(_ number: Double, _ label: String?) -> String {
            let text = collapse(label ?? "", limit: 24)
            return text.isEmpty ? formatSliderNumber(number) : "\(formatSliderNumber(number)) = \(text)"
        }
        return "\(shown) (min \(end(min, minLabel)), max \(end(max, maxLabel)))"
    }
    return shown
}

/// Extreme labels from a slider's AXCustomContent entries (label, value) where the value is a position
/// such as "0%" / "100%". Returns (minLabel, maxLabel); either is nil when the app names no such end.
public func sliderEndLabels(_ entries: [(label: String, value: String)]) -> (String?, String?) {
    func percent(_ text: String) -> Double? {
        let trimmed = text.trimmingCharacters(in: .whitespaces)
        guard trimmed.hasSuffix("%") else { return nil }
        return Double(trimmed.dropLast().trimmingCharacters(in: .whitespaces))
    }
    var low: String?
    var high: String?
    for entry in entries {
        let label = collapse(entry.label, limit: 24)
        guard !label.isEmpty, let position = percent(entry.value) else { continue }
        if abs(position) < 1e-9 { low = low ?? label }
        if abs(position - 100) < 1e-9 { high = high ?? label }
    }
    return (low, high)
}
