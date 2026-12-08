import AppKit

/// Deterministic native controls used only by tiny-grounder live tests. The app has no documents,
/// persistence, network access or access to user data.
final class OutlineNode: NSObject {
    let title: String
    let children: [OutlineNode]

    init(_ title: String, children: [OutlineNode] = []) {
        self.title = title
        self.children = children
    }
}

/// Two visually distinct hit regions drawn inside one custom view. The regions are intentionally
/// not separate accessibility elements, so coordinate vision is the only way to choose between them.
final class IconCanvas: NSView {
    var onSelect: ((String) -> Void)?

    override var isFlipped: Bool { true }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        NSColor.controlBackgroundColor.setFill()
        dirtyRect.fill()
        drawBadge(at: NSPoint(x: 24, y: 28), label: "GRID", color: .systemBlue)
        drawBadge(at: NSPoint(x: 96, y: 28), label: "PULSE", color: .systemPurple)
    }

    func drawBadge(at point: NSPoint, label: String, color: NSColor) {
        let rect = NSRect(x: point.x, y: point.y, width: 56, height: 56)
        color.setFill()
        NSBezierPath(ovalIn: rect).fill()
        let attributes: [NSAttributedString.Key: Any] = [
            .font: NSFont.systemFont(ofSize: 9, weight: .bold),
            .foregroundColor: NSColor.white,
        ]
        label.draw(in: rect.insetBy(dx: 5, dy: 20), withAttributes: attributes)
    }

    override func mouseUp(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        if NSRect(x: 24, y: 28, width: 56, height: 56).contains(point) {
            onSelect?("grid")
        } else if NSRect(x: 96, y: 28, width: 56, height: 56).contains(point) {
            onSelect?("pulse")
        }
    }
}

final class FixtureController: NSObject, NSTableViewDataSource, NSTableViewDelegate, NSOutlineViewDataSource {
    let window: NSWindow
    let textField = NSTextField()
    let checkbox = NSButton(checkboxWithTitle: "Enable fixture mode", target: nil, action: nil)
    let radioA = NSButton(radioButtonWithTitle: "Choice Alpha", target: nil, action: nil)
    let radioB = NSButton(radioButtonWithTitle: "Choice Beta", target: nil, action: nil)
    let popup = NSPopUpButton()
    let statusLabel = NSTextField(labelWithString: "Status: initial")
    let iconWindow: NSWindow
    let iconStatusLabel = NSTextField(labelWithString: "Icon status: initial")
    let tableView = NSTableView()
    let outlineView = NSOutlineView()
    let rows = (1...50).map { index in (name: "Fixture row \(index)", value: index) }
    let outlineRoots = [
        OutlineNode("Fixture parent", children: [OutlineNode("Fixture child one"), OutlineNode("Fixture child two")]),
        OutlineNode("Fixture sibling"),
    ]

    override init() {
        window = NSWindow(
            contentRect: NSRect(x: 40, y: 160, width: 620, height: 620),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        iconWindow = NSWindow(
            contentRect: NSRect(x: 700, y: 220, width: 500, height: 180),
            styleMask: [.titled, .closable, .miniaturizable],
            backing: .buffered,
            defer: false
        )
        super.init()
        configureWindow()
        configureIconWindow()
    }

    func configureWindow() {
        window.title = "GrounderFixture"
        window.isReleasedWhenClosed = false

        textField.placeholderString = "Fixture text"
        textField.stringValue = ""
        textField.setAccessibilityLabel("Fixture text")
        checkbox.setAccessibilityLabel("Enable fixture mode")
        radioA.setAccessibilityLabel("Choice Alpha")
        radioB.setAccessibilityLabel("Choice Beta")
        radioA.state = .on
        radioB.state = .off
        popup.addItems(withTitles: ["Popup One", "Popup Two", "Popup Three"])
        popup.setAccessibilityLabel("Fixture popup")

        let sheetButton = NSButton(title: "Open Fixture Sheet", target: self, action: #selector(openSheet))
        sheetButton.setAccessibilityLabel("Open Fixture Sheet")

        configureTable()
        configureOutline()

        let scrollTable = NSScrollView(frame: .zero)
        scrollTable.documentView = tableView
        scrollTable.hasVerticalScroller = true
        scrollTable.heightAnchor.constraint(equalToConstant: 170).isActive = true

        let scrollOutline = NSScrollView(frame: .zero)
        scrollOutline.documentView = outlineView
        scrollOutline.hasVerticalScroller = true
        scrollOutline.heightAnchor.constraint(equalToConstant: 115).isActive = true

        let radioBox = NSStackView(views: [radioA, radioB])
        radioBox.orientation = .horizontal
        radioBox.spacing = 16

        let stack = NSStackView(views: [
            NSTextField(labelWithString: "Text input"), textField,
            checkbox, radioBox,
            NSTextField(labelWithString: "Popup"), popup,
            NSTextField(labelWithString: "Expandable outline"), scrollOutline,
            NSTextField(labelWithString: "50-row table"), scrollTable,
            sheetButton, statusLabel,
        ])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 10
        stack.translatesAutoresizingMaskIntoConstraints = false
        textField.widthAnchor.constraint(equalToConstant: 280).isActive = true
        scrollTable.widthAnchor.constraint(equalToConstant: 620).isActive = true
        scrollOutline.widthAnchor.constraint(equalToConstant: 620).isActive = true

        let content = NSView()
        content.addSubview(stack)
        window.contentView = content
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 16),
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 16),
            stack.trailingAnchor.constraint(lessThanOrEqualTo: content.trailingAnchor, constant: -16),
            stack.bottomAnchor.constraint(lessThanOrEqualTo: content.bottomAnchor, constant: -16),
        ])
    }

    func configureTable() {
        let nameColumn = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("name"))
        nameColumn.title = "Name"
        nameColumn.width = 300
        let valueColumn = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("value"))
        valueColumn.title = "Value"
        valueColumn.width = 160
        tableView.addTableColumn(nameColumn)
        tableView.addTableColumn(valueColumn)
        tableView.dataSource = self
        tableView.delegate = self
        tableView.rowSizeStyle = .small
        tableView.setAccessibilityLabel("Fixture rows")
    }

    func configureOutline() {
        let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("outline"))
        column.title = "Outline"
        column.width = 420
        outlineView.addTableColumn(column)
        outlineView.outlineTableColumn = column
        outlineView.dataSource = self
        outlineView.setAccessibilityLabel("Fixture outline")
    }

    func numberOfRows(in tableView: NSTableView) -> Int {
        rows.count
    }

    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?, row: Int) -> NSView? {
        let identifier = tableColumn?.identifier ?? NSUserInterfaceItemIdentifier("name")
        let view = NSTextField(labelWithString: "")
        if identifier.rawValue == "value" {
            view.stringValue = String(rows[row].value)
        } else {
            view.stringValue = rows[row].name
        }
        return view
    }

    func outlineView(_ outlineView: NSOutlineView, numberOfChildrenOfItem item: Any?) -> Int {
        item == nil ? outlineRoots.count : (item as? OutlineNode)?.children.count ?? 0
    }

    func outlineView(_ outlineView: NSOutlineView, child index: Int, ofItem item: Any?) -> Any {
        guard let node = item as? OutlineNode else { return outlineRoots[index] }
        return node.children[index]
    }

    func outlineView(_ outlineView: NSOutlineView, isItemExpandable item: Any) -> Bool {
        !((item as? OutlineNode)?.children.isEmpty ?? true)
    }

    func outlineView(_ outlineView: NSOutlineView, objectValueFor tableColumn: NSTableColumn?, byItem item: Any?) -> Any? {
        (item as? OutlineNode)?.title
    }

    func configureIconWindow() {
        iconWindow.title = "GrounderFixture Icons"
        iconWindow.isReleasedWhenClosed = false
        // Subview (and therefore AX traversal) order is canonical, while each frame uses a different visual
        // position. No control receives AXHelp or an accessibility label: these are true unnamed-icon cases.
        let symbols = [
            ("bold", "bold"),
            ("brush", "paintbrush"),
            ("star", "star"),
            ("tag", "tag"),
            ("share", "square.and.arrow.up"),
            ("archive", "archivebox"),
        ]
        let visualPositions = ["share": 0, "bold": 1, "archive": 2, "star": 3, "brush": 4, "tag": 5]
        let buttons = NSView()
        buttons.translatesAutoresizingMaskIntoConstraints = false
        for (index, item) in symbols.enumerated() {
            let button = NSButton(title: "", target: self, action: #selector(iconButtonAction(_:)))
            button.image = NSImage(systemSymbolName: item.1, accessibilityDescription: nil)
            button.image?.accessibilityDescription = nil
            button.isBordered = false
            button.tag = index
            button.setAccessibilityLabel(nil)
            button.translatesAutoresizingMaskIntoConstraints = false
            buttons.addSubview(button)
            let position = CGFloat(visualPositions[item.0] ?? index)
            NSLayoutConstraint.activate([
                button.leadingAnchor.constraint(equalTo: buttons.leadingAnchor, constant: position * 44),
                button.topAnchor.constraint(equalTo: buttons.topAnchor),
                button.widthAnchor.constraint(equalToConstant: 32),
                button.heightAnchor.constraint(equalToConstant: 32),
            ])
        }
        buttons.widthAnchor.constraint(equalToConstant: 6 * 44).isActive = true
        buttons.heightAnchor.constraint(equalToConstant: 32).isActive = true
        let canvas = IconCanvas()
        canvas.frame = NSRect(x: 0, y: 0, width: 170, height: 90)
        canvas.onSelect = { [weak self] key in self?.performIconAction(key) }
        let canvasWrap = NSStackView(views: [canvas])
        canvas.widthAnchor.constraint(equalToConstant: 170).isActive = true
        canvas.heightAnchor.constraint(equalToConstant: 90).isActive = true
        let stack = NSStackView(views: [buttons, canvasWrap, iconStatusLabel])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 12
        stack.translatesAutoresizingMaskIntoConstraints = false
        let content = NSView()
        content.addSubview(stack)
        iconWindow.contentView = content
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: content.topAnchor, constant: 16),
            stack.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 16),
        ])
    }

    func performIconAction(_ key: String) {
        iconStatusLabel.stringValue = "Icon status: \(key)-done"
    }

    @objc func iconButtonAction(_ sender: NSButton) {
        let keys = ["bold", "brush", "star", "tag", "share", "archive"]
        guard sender.tag >= 0 && sender.tag < keys.count else { return }
        performIconAction(keys[sender.tag])
    }

    @objc func iconMenuAction(_ sender: NSMenuItem) {
        if let key = sender.representedObject as? String {
            performIconAction(key)
        }
    }

    @objc func openSheet() {
        let sheet = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 320, height: 130),
            styleMask: [.titled],
            backing: .buffered,
            defer: false
        )
        sheet.title = "Fixture Modal Sheet"
        let label = NSTextField(labelWithString: "Fixture modal sheet")
        let close = NSButton(title: "Close Sheet", target: self, action: #selector(closeSheet(_:)))
        close.setAccessibilityLabel("Close Sheet")
        let stack = NSStackView(views: [label, close])
        stack.orientation = .vertical
        stack.spacing = 14
        stack.translatesAutoresizingMaskIntoConstraints = false
        sheet.contentView?.addSubview(stack)
        if let content = sheet.contentView {
            NSLayoutConstraint.activate([
                stack.centerXAnchor.constraint(equalTo: content.centerXAnchor),
                stack.centerYAnchor.constraint(equalTo: content.centerYAnchor),
            ])
        }
        window.beginSheet(sheet)
    }

    @objc func closeSheet(_ sender: NSButton) {
        if let sheet = sender.window {
            window.endSheet(sheet)
            sheet.orderOut(nil)
        }
    }

    @objc func markReady() {
        statusLabel.stringValue = "Status: ready"
    }
}

final class FixtureApplicationDelegate: NSObject, NSApplicationDelegate {
    let controller = FixtureController()
    private var didPresent = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        presentFixtureUI()
    }

    func presentFixtureUI() {
        guard !didPresent else { return }
        didPresent = true
        configureMenus()
        controller.window.center()
        controller.window.makeKeyAndOrderFront(nil)
        controller.iconWindow.makeKeyAndOrderFront(nil)
        NSApplication.shared.activate(ignoringOtherApps: true)
        controller.window.makeFirstResponder(controller.textField)
    }

    func configureMenus() {
        let mainMenu = NSMenu()
        let appItem = NSMenuItem()
        let appMenu = NSMenu(title: "GrounderFixture")
        appMenu.addItem(withTitle: "Quit GrounderFixture", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        mainMenu.addItem(appItem)

        let fixtureItem = NSMenuItem(title: "Fixture", action: nil, keyEquivalent: "")
        let fixtureMenu = NSMenu(title: "Fixture")
        let markReadyItem = NSMenuItem(title: "Mark Ready", action: #selector(FixtureController.markReady), keyEquivalent: "")
        markReadyItem.target = controller
        fixtureMenu.addItem(markReadyItem)
        let openSheetItem = NSMenuItem(title: "Open Fixture Sheet", action: #selector(FixtureController.openSheet), keyEquivalent: "")
        openSheetItem.target = controller
        fixtureMenu.addItem(openSheetItem)
        for (title, key) in [
            ("Icon Bold", "bold"), ("Icon Brush", "brush"), ("Icon Star", "star"), ("Icon Tag", "tag"),
            ("Icon Share", "share"), ("Icon Archive", "archive"), ("Icon Grid", "grid"), ("Icon Pulse", "pulse"),
        ] {
            let item = NSMenuItem(title: title, action: #selector(FixtureController.iconMenuAction(_:)), keyEquivalent: "")
            item.target = controller
            item.representedObject = key
            fixtureMenu.addItem(item)
        }
        fixtureItem.submenu = fixtureMenu
        mainMenu.addItem(fixtureItem)
        NSApplication.shared.mainMenu = mainMenu
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }
}

let application = NSApplication.shared
application.setActivationPolicy(.regular)
let delegate = FixtureApplicationDelegate()
application.delegate = delegate
// Command-line fixture processes do not always deliver applicationDidFinishLaunching before tests probe AX;
// presenting once here is idempotent with the delegate callback.
delegate.presentFixtureUI()
application.run()
