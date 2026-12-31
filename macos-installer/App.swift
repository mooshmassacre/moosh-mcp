import AppKit
import Foundation

let mainBundleID = "net.maxon.cinema4d"
if CommandLine.arguments.contains("--check-running") {
    let paths = NSWorkspace.shared.runningApplications.filter { $0.bundleIdentifier == mainBundleID }.map { $0.bundleURL?.path ?? "Cinema 4D" }
    let data = try! JSONSerialization.data(withJSONObject: paths)
    print(String(decoding: data, as: UTF8.self))
    exit(0)
}

typealias JSONObject = [String: Any]

struct Target {
    let prefs: String
    let plugins: String
    let version: String
    let label: String
    let supported: Bool
    let installed: String?
    let verified: Bool
    init(_ row: JSONObject) {
        prefs = row["prefs"] as? String ?? ""
        plugins = row["plugins"] as? String ?? ""
        version = row["version"] as? String ?? "Unknown"
        label = row["label"] as? String ?? prefs
        supported = row["supported"] as? Bool ?? false
        installed = row["installed"] as? String
        verified = row["active_verified"] as? Bool ?? false
    }
}

final class Installer: NSObject, NSApplicationDelegate {
    private var window: NSWindow!
    private let versions = NSTextField(wrappingLabelWithString: "")
    private let status = NSTextField(wrappingLabelWithString: "Finding Cinema 4D…")
    private let destination = NSTextField(wrappingLabelWithString: "")
    private let note = NSTextField(wrappingLabelWithString: "")
    private let targetMenu = NSPopUpButton(frame: .zero, pullsDown: false)
    private let browsePrefs = NSButton(title: "Choose preferences…", target: nil, action: nil)
    private let browsePlugins = NSButton(title: "Custom plugins…", target: nil, action: nil)
    private let refresh = NSButton(title: "Refresh", target: nil, action: nil)
    private let installButton = NSButton(title: "Install", target: nil, action: nil)
    private var targets: [Target] = []
    private var prefs: String?
    private var plugins: String?
    private var custom = false
    private var currentPlan: JSONObject?
    private var busy = false
    private let fixture: String?
    private var releaseVersion: String { Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "Unknown" }
    init(fixture: String?) { self.fixture = fixture; super.init() }

    private var payload: URL { Bundle.main.resourceURL!.appendingPathComponent("Payload") }

    private func descriptionLabel(_ label: NSTextField, font: NSFont = .systemFont(ofSize: 12), color: NSColor = .secondaryLabelColor) {
        label.font = font
        label.textColor = color
        label.maximumNumberOfLines = 0
        label.lineBreakMode = .byWordWrapping
        label.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 600, height: 480),
                          styleMask: [.titled, .closable, .miniaturizable], backing: .buffered, defer: false)
        window.title = "Moosh MCP Installer"
        window.isReleasedWhenClosed = false
        window.center()
        let root = NSStackView()
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 13
        root.translatesAutoresizingMaskIntoConstraints = false
        let content = window.contentView!
        content.addSubview(root)
        NSLayoutConstraint.activate([
            root.leadingAnchor.constraint(equalTo: content.leadingAnchor, constant: 24),
            root.trailingAnchor.constraint(equalTo: content.trailingAnchor, constant: -24),
            root.topAnchor.constraint(equalTo: content.topAnchor, constant: 22),
            root.bottomAnchor.constraint(lessThanOrEqualTo: content.bottomAnchor, constant: -18)
        ])

        let image = NSImageView()
        image.image = NSImage(named: NSImage.applicationIconName)
        image.imageScaling = .scaleProportionallyUpOrDown
        image.widthAnchor.constraint(equalToConstant: 65).isActive = true
        image.heightAnchor.constraint(equalToConstant: 65).isActive = true
        let heading = NSTextField(labelWithString: "Moosh MCP")
        heading.font = .systemFont(ofSize: 24, weight: .semibold)
        let subtitle = NSTextField(labelWithString: "Installer \(releaseVersion)  ·  macOS Apple Silicon")
        subtitle.font = .systemFont(ofSize: 13)
        subtitle.textColor = .secondaryLabelColor
        let text = NSStackView(views: [heading, subtitle])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 5
        let head = NSStackView(views: [image, text])
        head.orientation = .horizontal
        head.spacing = 13
        head.alignment = .centerY
        root.addArrangedSubview(head)

        descriptionLabel(versions)
        root.addArrangedSubview(versions)
        versions.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true
        let separator = NSBox()
        separator.boxType = .separator
        root.addArrangedSubview(separator)
        separator.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true

        let selectorLabel = NSTextField(labelWithString: "Cinema 4D destination")
        selectorLabel.font = .systemFont(ofSize: 13, weight: .semibold)
        root.addArrangedSubview(selectorLabel)
        targetMenu.target = self
        targetMenu.action = #selector(selectTarget)
        root.addArrangedSubview(targetMenu)
        targetMenu.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true
        browsePrefs.target = self
        browsePrefs.action = #selector(choosePreferences)
        browsePlugins.target = self
        browsePlugins.action = #selector(choosePlugins)
        let pathButtons = NSStackView(views: [browsePrefs, browsePlugins])
        pathButtons.orientation = .horizontal
        pathButtons.spacing = 8
        root.addArrangedSubview(pathButtons)
        descriptionLabel(destination, font: .monospacedSystemFont(ofSize: 11, weight: .regular))
        destination.isSelectable = true
        root.addArrangedSubview(destination)
        destination.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true
        descriptionLabel(note)
        root.addArrangedSubview(note)
        note.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true

        // Status and action buttons are native AppKit controls.
        descriptionLabel(status, color: .labelColor)
        root.addArrangedSubview(status)
        status.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true
        refresh.target = self
        refresh.action = #selector(scan)
        installButton.target = self
        installButton.action = #selector(installNow)
        installButton.keyEquivalent = "\r"
        installButton.isEnabled = false
        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let controls = NSStackView(views: [refresh, spacer, installButton])
        controls.distribution = .fill
        controls.orientation = .horizontal
        controls.spacing = 10
        root.addArrangedSubview(controls)
        controls.widthAnchor.constraint(equalTo: root.widthAnchor).isActive = true

        if fixture == nil {
            window.makeKeyAndOrderFront(nil)
            NSApp.activate(ignoringOtherApps: true)
        }
        scan()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    private func run(_ action: String, prefs: String? = nil, plugins: String? = nil, manual: Bool = false, completion: @escaping (JSONObject) -> Void) {
        let payload = self.payload
        let fixture = self.fixture
        DispatchQueue.global(qos: .userInitiated).async {
            let p = Process()
            p.executableURL = payload.appendingPathComponent("python/bin/python3")
            p.currentDirectoryURL = payload
            var args = ["-I", "-B", payload.appendingPathComponent("installer_backend.py").path, action]
            if let prefs = prefs { args += ["--prefs", prefs] }
            if let plugins = plugins { args += ["--plugins", plugins] }
            if manual { args.append("--manual") }
            if let fixture = fixture { args += ["--fixture-root", fixture] }
            p.arguments = args
            var env = ProcessInfo.processInfo.environment.filter { !$0.key.hasPrefix("PYTHON") }
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            p.environment = env
            let pipe = Pipe()
            p.standardOutput = pipe
            p.standardError = FileHandle.nullDevice
            var result: JSONObject
            do {
                try p.run()
                let bytes = pipe.fileHandleForReading.readDataToEndOfFile()
                p.waitUntilExit()
                result = (try JSONSerialization.jsonObject(with: bytes)) as? JSONObject ?? ["error":"Installer returned an invalid response."]
            } catch { result = ["error":"The installer could not start its bundled runtime: \(error.localizedDescription)"] }
            DispatchQueue.main.async { completion(result) }
        }
    }

    private func lock(_ value: Bool) {
        busy = value
        targetMenu.isEnabled = !value
        browsePrefs.isEnabled = !value
        browsePlugins.isEnabled = !value && prefs != nil
        refresh.isEnabled = !value
        installButton.isEnabled = !value && currentPlan != nil && !(currentPlan?["cinema_running"] as? Bool ?? true)
    }

    @objc private func scan() {
        lock(true)
        status.stringValue = "Finding Cinema 4D…"
        run("discover") { result in
            if let error = result["error"] as? String { self.status.stringValue = error; self.currentPlan = nil; self.lock(false); self.smokeComplete(false); return }
            let apps = (result["apps"] as? [JSONObject] ?? []).map { $0["version"] as? String ?? "Unknown" }
            self.versions.stringValue = apps.isEmpty ? "No Cinema 4D application was found." : "Detected applications: " + apps.joined(separator: ", ") + "  ·  2027 supported"
            let previousPrefs = self.prefs
            self.targets = (result["targets"] as? [JSONObject] ?? []).map(Target.init)
            self.targetMenu.removeAllItems()
            self.targetMenu.menu?.autoenablesItems = false
            self.targetMenu.addItem(withTitle: "Choose a destination")
            self.targetMenu.item(at: 0)?.isEnabled = false
            for t in self.targets {
                self.targetMenu.addItem(withTitle: t.label + (t.supported ? (t.verified ? "  • Active" : "") : "  • Not supported"))
                self.targetMenu.lastItem?.isEnabled = t.supported
            }
            let compatible = self.targets.indices.filter { self.targets[$0].supported }
            if let i = compatible.first(where: { self.targets[$0].prefs == previousPrefs }) ?? compatible.first(where: { self.targets[$0].verified }) ?? (compatible.count == 1 ? compatible.first : nil) {
                self.targetMenu.selectItem(at: i + 1)
                self.prefs = self.targets[i].prefs
                self.plugins = self.targets[i].plugins
                self.custom = false
                self.updatePlan()
            } else {
                self.targetMenu.selectItem(at: 0)
                self.prefs = nil; self.plugins = nil; self.currentPlan = nil
                self.destination.stringValue = ""
                self.note.stringValue = "Select the actual preferences folder. Only one destination will be installed."
                self.status.stringValue = compatible.isEmpty ? "Open Cinema 4D 2027 once, or choose its custom preferences folder." : "Choose which Cinema 4D 2027 preferences to use."
                self.lock(false)
                self.smokeComplete(false)
            }
        }
    }

    @objc private func selectTarget() {
        let i = targetMenu.indexOfSelectedItem - 1
        guard i >= 0 && i < targets.count && targets[i].supported else { return }
        prefs = targets[i].prefs; plugins = targets[i].plugins; custom = false
        updatePlan()
    }

    private func selectFolder(title: String) -> String? {
        let panel = NSOpenPanel()
        panel.message = title
        panel.prompt = "Choose"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.allowsMultipleSelection = false
        return panel.runModal() == .OK ? panel.url?.path : nil
    }

    @objc private func choosePreferences() {
        let title = "In Cinema 4D 2027: Preferences → Open Preferences Folder. Choose that folder (or its plugins subfolder)."
        guard let path = selectFolder(title: title) else { return }
        if !confirm(title: "Use this custom preferences folder?", text: "Confirm that this is the preferences folder of Cinema 4D 2027, not the application installation.\n\n" + path, action: "Use Folder") { return }
        prefs = path; plugins = nil; custom = true
        targetMenu.selectItem(at: 0)
        updatePlan()
    }

    @objc private func choosePlugins() {
        guard prefs != nil, let path = selectFolder(title: "Choose an additional plugin search path already configured in Cinema 4D 2027.") else { return }
        if !confirm(title: "Use this plugin search path?", text: "The installer cannot verify arbitrary additional paths in Cinema 4D. Confirm that this folder is already listed in Cinema 4D Preferences → Plugins.\n\n" + path, action: "Use Folder") { return }
        plugins = path; custom = true; updatePlan()
    }

    private func updatePlan() {
        guard let prefs = prefs else { return }
        currentPlan = nil
        lock(true)
        status.stringValue = "Checking destination…"
        run("plan", prefs: prefs, plugins: plugins, manual: custom) { result in
            if let error = result["error"] as? String {
                self.status.stringValue = error
                self.destination.stringValue = ""
                self.note.stringValue = "No changes made."
                self.lock(false); self.smokeComplete(false); return
            }
            self.currentPlan = result
            self.prefs = result["prefs"] as? String
            self.plugins = result["plugins"] as? String
            self.destination.stringValue = result["destination"] as? String ?? ""
            let existing = result["existing"] as? String
            let updates = result["git_updates"] as? Bool ?? false
            let installText = existing.map { "Existing Moosh MCP \($0) will be backed up." } ?? "Moosh MCP is not installed in this folder."
            self.note.stringValue = installText + (updates ? " Existing Git checkout retained." : " Offline runtime included. Future versions use a new installer.") +
                "\nMCP starts in edit mode; full and persistent Python stay off. A connected client’s ordinary tool call may open Cinema 4D."
            let isRunning = result["cinema_running"] as? Bool ?? true
            let unknown = result["running_check_unknown"] as? Bool ?? false
            self.status.stringValue = unknown ? "Cannot verify that Cinema 4D is closed. Refresh to retry." : isRunning ? "Cinema 4D is running. Save and quit it yourself, then Refresh." : "Ready to install. No administrator access or download required."
            self.lock(false); self.smokeComplete(true)
        }
    }

    private func confirm(title: String, text: String, action: String) -> Bool {
        let alert = NSAlert()
        alert.messageText = title
        alert.informativeText = text
        alert.addButton(withTitle: action)
        alert.addButton(withTitle: "Cancel")
        return alert.runModal() == .alertFirstButtonReturn
    }

    @objc private func installNow() {
        guard !busy, let plan = currentPlan, (plan["cinema_running"] as? Bool) == false, let prefs = prefs else { return }
        let target = plan["destination"] as? String ?? ""
        let method = plan["method"] as? String ?? ""
        if !confirm(title: "Install Moosh MCP \(releaseVersion)?", text: "Destination:\n\(target)\n\nMethod: \(method). Existing Moosh MCP files will be backed up. No clients will be changed and Cinema 4D will not restart.\n\nOn its next launch, Moosh MCP starts automatically with scene editing on. A connected client’s ordinary tool call can open Cinema 4D when closed. Full and persistent Python remain disabled until local approval; forced restart requires an on-screen decision.", action: "Install") { return }
        lock(true)
        status.stringValue = "Installing…"
        run("install", prefs: prefs, plugins: plugins, manual: custom) { result in
            self.currentPlan = nil
            self.lock(false)
            if let error = result["error"] as? String { self.status.stringValue = error; return }
            self.status.stringValue = "Installed. Open Cinema 4D 2027 and use Extensions → Moosh MCP → Panel."
            let migration = result["client_migration_may_be_needed"] as? Bool ?? false
            self.note.stringValue = migration ? "Clients were not changed. If a client points to a previous standalone adapter, replace its Moosh MCP entry with the copied configuration from the new panel." : "The installer did not configure or restart any client. Use the panel to connect Codex or Claude."
            self.installButton.isEnabled = false
            let alert = NSAlert()
            alert.messageText = "Moosh MCP installed"
            alert.informativeText = "Your previous plugin, if present, has been backed up. Open Cinema 4D manually.\n\n" + (result["destination"] as? String ?? target)
            alert.addButton(withTitle: "Done")
            alert.runModal()
        }
    }

    private func smokeComplete(_ ok: Bool) {
        guard let fixture = fixture else { return }
        // Exercise the native layout and discovery-to-plan path without requesting any installation.
        window.contentView?.layoutSubtreeIfNeeded()
        if let view = window.contentView, let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) {
            view.cacheDisplay(in: view.bounds, to: rep)
            if let image = rep.representation(using: .png, properties: [:]) {
                try? image.write(to: URL(fileURLWithPath: fixture).appendingPathComponent("ui-preview.png"))
            }
        }
        print("UI smoke: \(ok ? "OK" : "FAILED") — \(status.stringValue)")
        exit(ok ? 0 : 1)
    }
}

let smokeIndex = CommandLine.arguments.firstIndex(of: "--smoke-ui")
let fixture = smokeIndex.flatMap { $0+1 < CommandLine.arguments.count ? CommandLine.arguments[$0+1] : nil }
let app = NSApplication.shared
app.setActivationPolicy(fixture == nil ? .regular : .accessory)
let delegate = Installer(fixture: fixture)
app.delegate = delegate
app.run()
