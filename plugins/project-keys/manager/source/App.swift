import AppKit
import WebKit
import Security

let keychainService = "local.codex-project-keys.credentials"

func keychainCommand(_ action: String, account: String) -> Int32 {
    let base: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: keychainService, kSecAttrAccount as String: account]
    if action == "get" {
        var query = base
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        if status == errSecItemNotFound { return 44 }
        guard status == errSecSuccess, let data = result as? Data else { return 1 }
        FileHandle.standardOutput.write(data)
        return 0
    }
    if action == "delete" {
        let status = SecItemDelete(base as CFDictionary)
        return status == errSecSuccess || status == errSecItemNotFound ? 0 : 1
    }
    if action == "put" {
        let data = FileHandle.standardInput.readDataToEndOfFile()
        let update = [kSecValueData as String: data]
        let status = SecItemUpdate(base as CFDictionary, update as CFDictionary)
        if status == errSecSuccess { return 0 }
        if status != errSecItemNotFound { return 1 }
        var add = base
        add[kSecValueData as String] = data
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        return SecItemAdd(add as CFDictionary, nil) == errSecSuccess ? 0 : 1
    }
    return 1
}

if CommandLine.arguments.count == 3 && CommandLine.arguments[1].hasPrefix("--keychain-") {
    let action = String(CommandLine.arguments[1].dropFirst("--keychain-".count))
    exit(keychainCommand(action, account: CommandLine.arguments[2]))
}

class AppDelegate: NSObject, NSApplicationDelegate, WKScriptMessageHandler, WKNavigationDelegate, WKUIDelegate {
    var window: NSWindow!
    var web: WKWebView!
    let queue = DispatchQueue(label: "codex-project-keys.backend", qos: .userInitiated)
    var python: String?

    func applicationDidFinishLaunching(_ notification: Notification) {
        let candidates = [
            Bundle.main.object(forInfoDictionaryKey: "CPKPython") as? String ?? "",
            NSHomeDirectory() + "/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3",
            "/opt/homebrew/bin/python3.13", "/opt/homebrew/bin/python3.12", "/opt/homebrew/bin/python3.11"
        ]
        python = candidates.first { FileManager.default.isExecutableFile(atPath: $0) }
        let configuration = WKWebViewConfiguration()
        if ProcessInfo.processInfo.environment["CPK_SCREENSHOT"] != nil {
            configuration.websiteDataStore = .nonPersistent()
        }
        configuration.userContentController.add(self, name: "native")
        web = WKWebView(frame: .zero, configuration: configuration)
        web.navigationDelegate = self
        web.uiDelegate = self
        web.setValue(false, forKey: "drawsBackground")
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1120, height: 760),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "Codex Project Keys"
        window.minSize = NSSize(width: 880, height: 650)
        window.contentView = web
        // Place the standalone manager on the right side of the display,
        // beside the Codex conversation window.
        if let screen = NSScreen.main {
            let area = screen.visibleFrame
            let x = max(area.minX + 20, area.maxX - window.frame.width - 28)
            let y = max(area.minY + 20, area.midY - window.frame.height / 2)
            window.setFrameOrigin(NSPoint(x: x, y: y))
        } else {
            window.center()
        }
        window.makeKeyAndOrderFront(nil)
        let menu = NSMenu()
        let item = NSMenuItem()
        menu.addItem(item)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "退出 Codex Project Keys", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        item.submenu = appMenu
        let editItem = NSMenuItem()
        let edit = NSMenu(title: "编辑")
        edit.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit
        menu.addItem(editItem)
        NSApplication.shared.mainMenu = menu
        let path = Bundle.main.resourceURL!.appendingPathComponent("source/index.html")
        web.loadFileURL(path, allowingReadAccessTo: path.deletingLastPathComponent())
        NSApplication.shared.activate(ignoringOtherApps: true)
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard frame.isMainFrame, frame.request.url?.isFileURL == true else {
            completionHandler(false)
            return
        }
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "继续")
        alert.addButton(withTitle: "取消")
        alert.beginSheetModal(for: window) { result in completionHandler(result == .alertFirstButtonReturn) }
    }

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame,
              message.frameInfo.request.url?.isFileURL == true,
              let body = message.body as? [String: Any],
              let id = body["requestId"] as? Int,
              let payload = body["payload"] as? [String: Any] else { return }
        queue.async { [weak self] in
            guard let self = self else { return }
            var answer: [String: Any]
            if let python = self.python {
                let process = Process()
                let stdin = Pipe(), stdout = Pipe(), stderr = Pipe()
                process.executableURL = URL(fileURLWithPath: python)
                process.arguments = ["-E", "-s", "-B", Bundle.main.resourceURL!.appendingPathComponent("source/backend.py").path]
                var env = ProcessInfo.processInfo.environment
                env["CPK_EXECUTABLE"] = Bundle.main.executablePath!
                env["PYTHONDONTWRITEBYTECODE"] = "1"
                process.environment = env
                process.standardInput = stdin
                process.standardOutput = stdout
                process.standardError = stderr
                do {
                    try process.run()
                    stdin.fileHandleForWriting.write(try JSONSerialization.data(withJSONObject: payload))
                    try? stdin.fileHandleForWriting.close()
                    let data = stdout.fileHandleForReading.readDataToEndOfFile()
                    process.waitUntilExit()
                    answer = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
                        ?? ["ok": false, "error": "无法读取配置，请确认 Codex 配置文件有效。"]
                } catch {
                    answer = ["ok": false, "error": "配置服务未启动，请检查 Python 运行环境。"]
                }
            } else {
                answer = ["ok": false, "error": "需要 Python 3.11 或更新版本。当前电脑未找到支持的运行环境。"]
            }
            answer["requestId"] = id
            let data = try! JSONSerialization.data(withJSONObject: answer, options: [.sortedKeys])
            let encoded = data.base64EncodedString()
            DispatchQueue.main.async {
                self.web.evaluateJavaScript("window.receiveNative(JSON.parse(new TextDecoder().decode(Uint8Array.from(atob('\(encoded)'), c => c.charCodeAt(0)))))", completionHandler: nil)
            }
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if navigationAction.request.url?.isFileURL == true { decisionHandler(.allow) }
        else { decisionHandler(.cancel) }
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard let output = ProcessInfo.processInfo.environment["CPK_SCREENSHOT"] else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 4) {
            webView.takeSnapshot(with: nil) { image, _ in
                if let data = image?.tiffRepresentation, let bitmap = NSBitmapImageRep(data: data),
                   let png = bitmap.representation(using: .png, properties: [:]) {
                    try? png.write(to: URL(fileURLWithPath: output))
                }
            }
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
