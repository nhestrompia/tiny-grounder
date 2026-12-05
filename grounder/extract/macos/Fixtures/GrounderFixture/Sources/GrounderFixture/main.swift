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

final class FixtureController: NSObject, NSTableViewDataSource, NSTableViewDelegate, NSOutlineViewDataSource {
    let window: NSWindow
    let textField = NSTextField()
    let checkbox = NSButton(checkboxWithTitle: "Enable fixture mode", target: nil, action: nil)
    let radioA = NSButton(radioButtonWithTitle: "Choice Alpha", target: nil, action: nil)
    let radioB = NSButton(radioButtonWithTitle: "Choice Beta", target: nil, action: nil)
    let popup = NSPopUpButton()
    let statusLabel = NSTextField(labelWithString: "Status: initial")
    let tableView = NSTableView()
    let outlineView = NSOutlineView()
    let rows = (1...50).map { index in (name: "Fixture row \(index)", value: index) }
    let outlineRoots = [
        OutlineNode("Fixture parent", children: [OutlineNode("Fixture child one"), OutlineNode("Fixture child two")]),
        OutlineNode("Fixture sibling"),
    ]

    override init() {
        window = NSWindow(
            contentRect: NSRect(x: 160, y: 160, width: 700, height: 620),
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        super.init()
        configureWindow()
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
