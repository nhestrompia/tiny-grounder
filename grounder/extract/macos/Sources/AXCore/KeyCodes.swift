import CoreGraphics
import Foundation

/// macOS virtual key codes for the small, explicit key-chord vocabulary exposed by the desktop adapter.
/// Named punctuation aliases exist because agents cannot always express punctuation as a single token.
public func keyCode(for token: String) -> CGKeyCode? {
    let folded = token.lowercased()
    let named: [String: CGKeyCode] = [
        "return": 36, "enter": 36, "keypadenter": 76, "kpenter": 76, "escape": 53, "esc": 53, "delete": 51, "backspace": 51,
        "forwarddelete": 117, "tab": 48, "space": 49, "left": 123, "right": 124,
        "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
        "period": 47, "dot": 47, "fullstop": 47,
        "comma": 43, "semicolon": 41, "slash": 44, "quote": 39, "apostrophe": 39,
        "leftbracket": 33, "rightbracket": 30, "backslash": 42,
        "minus": 27, "hyphen": 27, "equals": 24, "equal": 24, "backtick": 50, "grave": 50,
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
    let punctuation: [Character: CGKeyCode] = [
        ".": 47, ",": 43, ";": 41, "/": 44, "'": 39,
        "[": 33, "]": 30, "\\": 42, "-": 27, "=": 24, "`": 50,
    ]
    guard let character = folded.first, folded.count == 1 else { return nil }
    return letters[character] ?? digits[character] ?? punctuation[character]
}

/// Hardware-key spelling for one printable character, including the Shift modifier where needed.
/// Unicode input remains the primary path; this vocabulary is the compatibility fallback for native
/// apps that ignore synthetic Unicode key events.
public func keyChordForCharacter(_ character: Character) -> String? {
    let text = String(character)
    if text == " " { return "space" }
    if text == "\n" || text == "\r" { return "return" }
    if text == "\t" { return "tab" }
    if text.count == 1, text.lowercased() != text, text.rangeOfCharacter(from: .letters) != nil, keyCode(for: text.lowercased()) != nil {
        return "shift+" + text.lowercased()
    }
    let shifted: [Character: String] = [
        "!": "shift+1", "@": "shift+2", "#": "shift+3", "$": "shift+4", "%": "shift+5",
        "^": "shift+6", "&": "shift+7", "*": "shift+8", "(": "shift+9", ")": "shift+0",
        "_": "shift+-", "+": "shift+=", ":": "shift+;", "\"": "shift+'", "<": "shift+,",
        ">": "shift+.", "?": "shift+/", "|": "shift+\\", "~": "shift+`",
        "{": "shift+[", "}": "shift+]",
    ]
    if let chord = shifted[character] { return chord }
    guard keyCode(for: text) != nil else { return nil }
    return text
}


/// One piece of text to type: a run of characters sent as Unicode, or a key that must be pressed.
public enum TypedTextSegment: Equatable {
    case text(String)
    case key(String)
}

/// Split typed text so line breaks and tabs become Return and Tab key presses. "\r\n" is one Return.
public func typedTextSegments(_ text: String) -> [TypedTextSegment] {
    var segments: [TypedTextSegment] = []
    var run = ""
    for character in text {
        let chord: String?
        switch character {
        case "\n", "\r", "\r\n": chord = "return"
        case "\t": chord = "tab"
        default: chord = nil
        }
        if let chord {
            if !run.isEmpty { segments.append(.text(run)); run = "" }
            segments.append(.key(chord))
        } else {
            run.append(character)
        }
    }
    if !run.isEmpty { segments.append(.text(run)) }
    return segments
}
