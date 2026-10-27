// A menu-bar shell for the spine dashboard: a badge of what needs attention today,
// and a popover holding the dashboard itself.

import Cocoa
import WebKit

enum Config {
    static let dashboardURL = URL(string: "http://127.0.0.1:8791/")!
    static let todosURL = URL(string: "http://127.0.0.1:8791/api/todos")!
    static let badgePollSeconds: TimeInterval = 60
    static let requestTimeoutSeconds: TimeInterval = 3
    static let popoverSize = NSSize(width: 560, height: 720)
    static let idleSymbol = "spine"
    static let unreachableSymbol = "spine ·"
    static let attentionCountKey = "attention_count"
}

/// Reads the dashboard's day view for the one number the badge shows.
final class AttentionReader {
    private let session: URLSession

    init() {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.timeoutIntervalForRequest = Config.requestTimeoutSeconds
        session = URLSession(configuration: configuration)
    }

    /// nil means the dashboard did not answer, which the badge shows differently from zero.
    func readAttentionCount(completion: @escaping (Int?) -> Void) {
        let task = session.dataTask(with: Config.todosURL) { payload, _, _ in
            guard let payload,
                  let parsed = try? JSONSerialization.jsonObject(with: payload),
                  let fields = parsed as? [String: Any],
                  let count = fields[Config.attentionCountKey] as? Int
            else {
                completion(nil)
                return
            }
            completion(count)
        }
        task.resume()
    }
}

/// The dashboard in a popover, reloaded each time it opens so it is never stale.
final class DashboardPopover {
    private let popover = NSPopover()
    private let webView: WKWebView

    init() {
        webView = WKWebView(frame: NSRect(origin: .zero, size: Config.popoverSize))
        let controller = NSViewController()
        controller.view = webView
        popover.contentViewController = controller
        popover.contentSize = Config.popoverSize
        popover.behavior = .transient
    }

    var isShown: Bool { popover.isShown }

    func show(relativeTo button: NSStatusBarButton) {
        webView.load(URLRequest(url: Config.dashboardURL))
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        popover.contentViewController?.view.window?.makeKey()
    }

    func hide() {
        popover.performClose(nil)
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private let dashboard = DashboardPopover()
    private let reader = AttentionReader()
    private var badgeTimer: Timer?

    func applicationDidFinishLaunching(_: Notification) {
        NSApp.setActivationPolicy(.accessory)
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = Config.idleSymbol
        statusItem.button?.target = self
        statusItem.button?.action = #selector(togglePopover)
        statusItem.button?.sendAction(on: [.leftMouseUp, .rightMouseUp])
        refreshBadge()
        badgeTimer = Timer.scheduledTimer(
            withTimeInterval: Config.badgePollSeconds,
            repeats: true
        ) { [weak self] _ in
            self?.refreshBadge()
        }
    }

    @objc private func togglePopover() {
        if NSApp.currentEvent?.type == .rightMouseUp {
            showMenu()
            return
        }
        guard let button = statusItem.button else { return }
        if dashboard.isShown {
            dashboard.hide()
        } else {
            dashboard.show(relativeTo: button)
            refreshBadge()
        }
    }

    private func showMenu() {
        let menu = NSMenu()
        menu.addItem(
            withTitle: "Open in browser",
            action: #selector(openInBrowser),
            keyEquivalent: ""
        ).target = self
        menu.addItem(withTitle: "Refresh", action: #selector(refreshBadge), keyEquivalent: "")
            .target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "Quit", action: #selector(quit), keyEquivalent: "q").target = self
        statusItem.menu = menu
        statusItem.button?.performClick(nil)
        statusItem.menu = nil
    }

    @objc private func openInBrowser() {
        NSWorkspace.shared.open(Config.dashboardURL)
    }

    @objc private func quit() {
        NSApp.terminate(nil)
    }

    /// Shows the count when something is late or due, a dot when the server is down.
    @objc private func refreshBadge() {
        reader.readAttentionCount { [weak self] count in
            DispatchQueue.main.async {
                guard let button = self?.statusItem.button else { return }
                guard let count else {
                    button.title = Config.unreachableSymbol
                    return
                }
                button.title = count > 0 ? "\(Config.idleSymbol) \(count)" : Config.idleSymbol
            }
        }
    }
}

let application = NSApplication.shared
let delegate = AppDelegate()
application.delegate = delegate
application.run()
