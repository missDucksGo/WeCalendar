import AppKit
import WebKit
import UniformTypeIdentifiers

@MainActor
final class CalendarApp: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate {
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1180, height: 780),
                                  styleMask: [.titled, .closable, .miniaturizable, .resizable],
                                  backing: .buffered, defer: false)
    private let web = WKWebView()
    private var service: Process?
    private var address: URL?

    func applicationDidFinishLaunching(_ notification: Notification) {
        installMenus()
        window.title = "WeCalendar"
        window.minSize = NSSize(width: 540, height: 440)
        window.isReleasedWhenClosed = false
        window.center()
        window.setFrameAutosaveName("WeCalendar Main Window")
        web.navigationDelegate = self
        web.uiDelegate = self
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        openCalendar()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if window.isMiniaturized { window.deminiaturize(nil) }
        window.makeKeyAndOrderFront(nil)
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let service = service, service.isRunning { service.interrupt() }
    }

    private func installMenus() {
        let bar = NSMenu()
        func menu(_ title: String) -> NSMenu {
            let item = bar.addItem(withTitle: title, action: nil, keyEquivalent: "")
            let submenu = NSMenu(title: title)
            item.submenu = submenu
            return submenu
        }
        let app = menu("WeCalendar")
        app.addItem(withTitle: "关于 WeCalendar", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(.separator())
        app.addItem(withTitle: "隐藏 WeCalendar", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        app.addItem(withTitle: "退出 WeCalendar", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

        let edit = menu("编辑")
        for (name, action, key) in [("撤销", "undo:", "z"), ("重做", "redo:", "Z"),
                                    ("剪切", "cut:", "x"), ("复制", "copy:", "c"),
                                    ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")] {
            edit.addItem(withTitle: name, action: Selector(action), keyEquivalent: key)
        }
        let windows = menu("窗口")
        windows.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        windows.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windows.addItem(withTitle: "重新连接日历", action: #selector(openCalendar), keyEquivalent: "r").target = self
        NSApp.windowsMenu = windows
        NSApp.mainMenu = bar
    }

    private func showStatus(_ text: String, retry: Bool) {
        let label = NSTextField(wrappingLabelWithString: text)
        label.alignment = .center
        let stack = NSStackView(views: [label])
        stack.orientation = .vertical
        stack.spacing = 16
        if retry {
            stack.addArrangedSubview(NSButton(title: "重新连接", target: self, action: #selector(openCalendar)))
        }
        let view = NSView()
        stack.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(stack)
        NSLayoutConstraint.activate([stack.centerXAnchor.constraint(equalTo: view.centerXAnchor),
                                     stack.centerYAnchor.constraint(equalTo: view.centerYAnchor),
                                     stack.widthAnchor.constraint(lessThanOrEqualTo: view.widthAnchor, multiplier: 0.8)])
        window.contentView = view
    }

    @objc private func openCalendar() {
        if let service = service, service.isRunning {
            if let address = address { load(web.url ?? address) }
            return
        }
        guard let script = Bundle.main.url(forResource: "app", withExtension: "py", subdirectory: "service") else {
            showStatus("应用中缺少日历服务，请重新安装 WeCalendar。", retry: false)
            return
        }
        showStatus("正在打开日历…", retry: false)
        address = nil
        let process = Process()
        let output = Pipe()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = ["-B", script.path, "--print-url"]
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = output
        process.standardError = output
        do {
            try process.run()
        } catch {
            showStatus("无法启动日历服务。\(error.localizedDescription)", retry: true)
            return
        }
        service = process
        // The same handshake covers a new service and an existing browser session.
        Task {
            var diagnostic = ""
            do {
                for try await line in output.fileHandleForReading.bytes.lines {
                    guard service === process else { continue }
                    if address == nil, let url = URL(string: line), url.scheme == "http",
                       url.host == "127.0.0.1", let port = url.port, (1...65535).contains(port) {
                        address = url
                        load(url)
                    } else {
                        diagnostic = String(line.prefix(300))
                    }
                }
            } catch {
                diagnostic = error.localizedDescription
            }
            if service === process && address == nil {
                showStatus(diagnostic.isEmpty ? "本机日历尚未就绪，请重新连接。" : diagnostic, retry: true)
            }
        }
    }

    private func load(_ url: URL) {
        window.contentView = web
        web.load(URLRequest(url: url))
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        window.makeFirstResponder(web)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled {
            showStatus("无法连接本机日历。\(error.localizedDescription)", retry: true)
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if let address = address, url.scheme == address.scheme, url.host == address.host, url.port == address.port {
            return decisionHandler(.allow)
        }
        if action.navigationType == .linkActivated,
           url.absoluteString == "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture" {
            NSWorkspace.shared.open(url)
        }
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.plainText]
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { response in
            completionHandler(response == .OK ? panel.urls : nil)
        }
    }
}

@main
struct WeCalendar {
    @MainActor static func main() {
        let application = NSApplication.shared
        let delegate = CalendarApp()
        application.delegate = delegate
        application.setActivationPolicy(.regular)
        withExtendedLifetime(delegate) { application.run() }
    }
}
