import AppKit
import ApplicationServices
import Foundation

// Only the system's visible, individual banners are eligible. The title and body
// identifiers are emitted by Notification Center on current macOS releases.
private protocol Node {
    func text(_ attribute: String) -> String?
    func children() throws -> [Self]
}

private enum ReadError: Error { case incomplete }

private struct LiveNode: Node {
    let element: AXUIElement

    func text(_ attribute: String) -> String? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success else { return nil }
        return value as? String
    }

    func elements(_ attribute: String) throws -> [LiveNode] {
        var value: CFTypeRef?
        let result = AXUIElementCopyAttributeValue(element, attribute as CFString, &value)
        if result == .attributeUnsupported || result == .noValue { return [] }
        guard result == .success, let items = value as? [AXUIElement] else { throw ReadError.incomplete }
        return items.map { LiveNode(element: $0) }
    }

    func children() throws -> [LiveNode] { try elements(kAXChildrenAttribute) }
}

private struct Message: Codable, Equatable {
    let id: String
    let group: String
    let text: String
}

private struct Diagnostics: Codable {
    var visible = 0
    var wechat = 0
    var unreadable = 0
    var matched = 0
}

private struct Snapshot: Codable {
    var status = "ok"
    var notifications: [Message] = []
    var diagnostics = Diagnostics()
}

private let wechatBundleID = "com.tencent.xinWeChat"
private let sourceSeparators = [" ", ", ", "，", "， ", "、", "、 "]
private let fieldSeparators = [",", "，", "、", "\n"]
private let placeholders: Set<String> = [
    "新消息", "你收到一条新消息", "你收到了一条新消息", "你收到了一条消息", "你收到一条消息", "[新消息]",
    "有一条新消息", "New message", "You received a message", "You received a new message",
    "[图片]", "[视频]", "[语音]", "[文件]", "[动画表情]",
]

private func exactSource(_ description: String, title: String, sources: Set<String>) -> Bool {
    // A raw prefix such as “WeChat” would also accept “WeChat Work”. Require
    // the system app label, the separately reported title and a field boundary.
    for app in sources {
        for separator in sourceSeparators {
            let prefix = app + separator + title
            if description == prefix { return true }
            if fieldSeparators.contains(where: { description.hasPrefix(prefix + $0) }) { return true }
        }
    }
    return false
}

private func incomplete(_ value: String) -> Bool {
    let summary = #"(?i)^\s*(?:(?:(?:通知|消息|信息)\s*)?(?:摘要|汇总|彙總)|(?:notification\s+)?summary|summari[sz]ed\b|\d+\s+(?:new\s+|more\s+)?(?:messages?|notifications?)\b|[【\[（(]?\d+\s*[条條則]\s*(?:[】\]）)]|(?:新|未读|未讀)?(?:消息|信息|通知)))"#
    return value.isEmpty || value.contains("…") || value.contains("...") ||
        placeholders.contains(value) || value.range(of: summary, options: .regularExpression) != nil
}

private func groupText(body: String, subtitle: String?) -> String? {
    let sender: String
    let text: String
    if let subtitle {
        sender = subtitle.trimmingCharacters(in: .whitespacesAndNewlines)
        text = body.trimmingCharacters(in: .whitespacesAndNewlines)
    } else {
        guard let colon = body.firstIndex(where: { $0 == ":" || $0 == "：" }) else { return nil }
        sender = body[..<colon].trimmingCharacters(in: .whitespaces)
        text = body[body.index(after: colon)...].trimmingCharacters(in: .whitespacesAndNewlines)
    }
    guard sender.count <= 64, sender.rangeOfCharacter(from: .newlines) == nil,
          !incomplete(sender), !incomplete(text) else { return nil }
    return text
}

private func consume<N: Node>(_ node: N, groups: Set<String>, sources: Set<String>, into result: inout Snapshot) throws {
    result.diagnostics.visible += 1
    // AX does not expose the originating app's bundle ID. This combined label
    // is read transiently to identify the app; other app labels never leave here.
    let description = node.text(kAXDescriptionAttribute) ?? ""
    guard sources.contains(where: { app in sourceSeparators.contains(where: { description.hasPrefix(app + $0) }) }) else { return }
    let fields = try node.children().filter { $0.text(kAXRoleAttribute) == kAXStaticTextRole }
    func uniqueField(_ id: String) -> String? {
        let matched = fields.filter { $0.text(kAXIdentifierAttribute) == id }
        guard matched.count == 1 else { return nil }
        return matched[0].text(kAXValueAttribute)
    }
    guard let title = uniqueField("title"), !incomplete(title), exactSource(description, title: title, sources: sources) else {
        result.diagnostics.unreadable += 1
        return
    }
    result.diagnostics.wechat += 1
    guard groups.contains(title) else { return }
    let subtitles = fields.filter { $0.text(kAXIdentifierAttribute) == "subtitle" }
    let subtitle = subtitles.first?.text(kAXValueAttribute)
    let hasSummaryField = fields.contains { ($0.text(kAXIdentifierAttribute) ?? "").lowercased().contains("summar") }
    guard subtitles.count <= 1, subtitles.isEmpty || subtitle != nil, !hasSummaryField,
          let rawID = node.text(kAXIdentifierAttribute), let id = UUID(uuidString: rawID),
          let body = uniqueField("body"), let message = groupText(body: body, subtitle: subtitle) else {
        result.diagnostics.unreadable += 1
        return
    }
    let row = Message(id: id.uuidString, group: title, text: message)
    if !result.notifications.contains(where: { $0.id == row.id }) { result.notifications.append(row) }
}

private func scan<N: Node>(_ windows: [N], groups: Set<String>, sources: Set<String>, otherNames: Set<String>) throws -> Snapshot {
    guard !sources.isEmpty else { return Snapshot(status: "wechat_not_running") }
    guard sources.isDisjoint(with: otherNames) else { return Snapshot(status: "ambiguous_source") }
    var result = Snapshot()
    var visited = 0
    func walk(_ node: N, depth: Int) throws {
        visited += 1
        guard visited <= 1800, depth <= 24 else { throw ReadError.incomplete }
        let subrole = node.text(kAXSubroleAttribute) ?? ""
        if subrole == "AXNotificationCenterBanner" || subrole == "AXNotificationCenterAlert" {
            try consume(node, groups: groups, sources: sources, into: &result)
            return
        }
        let identifier = node.text(kAXIdentifierAttribute) ?? ""
        // Opening Notification Center later must never replay yesterday's messages
        // as if they were posted today. Never expand or inspect stacks/history.
        if identifier == "AXNotificationListItems" || subrole.contains("Stack") { return }
        for child in try node.children() { try walk(child, depth: depth + 1) }
    }
    for window in windows where window.text(kAXSubroleAttribute) == "AXSystemDialog" {
        try walk(window, depth: 0)
    }
    result.diagnostics.matched = result.notifications.count
    return result
}

private func sample(_ groups: Set<String>) -> Snapshot {
    guard !groups.isEmpty else { return Snapshot() }
    let running = NSWorkspace.shared.runningApplications
    let wechat = running.filter { $0.bundleIdentifier == wechatBundleID }
    guard let client = wechat.first else { return Snapshot(status: "wechat_not_running") }
    guard wechat.count == 1 else { return Snapshot(status: "ambiguous_source") }
    let bundle = client.bundleURL.flatMap(Bundle.init(url:))
    // The static localized aliases are WeChat's published InfoPlist display names.
    let sources = Set(["微信", "WeChat", client.localizedName,
                       bundle?.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String].compactMap { $0 })
    let otherNames = Set(running.filter { $0.bundleIdentifier != wechatBundleID }.compactMap(\.localizedName))
    guard AXIsProcessTrusted() else { return Snapshot(status: "accessibility_denied") }
    let apps = NSRunningApplication.runningApplications(withBundleIdentifier: "com.apple.notificationcenterui")
    guard apps.count == 1 else { return Snapshot(status: "notification_center_unavailable") }
    let app = LiveNode(element: AXUIElementCreateApplication(apps[0].processIdentifier))
    AXUIElementSetMessagingTimeout(app.element, 0.8)
    do { return try scan(app.elements(kAXWindowsAttribute), groups: groups, sources: sources, otherNames: otherNames) }
    catch { return Snapshot(status: "read_failed") }
}

#if FIXTURE
// The fixture build reads a synthetic AX tree from stdin; it never contacts a running app.
private struct Fixture: Node, Decodable {
    let attributes: [String: String]
    let nodes: [Fixture]?
    func text(_ attribute: String) -> String? { attributes[attribute] }
    func children() throws -> [Fixture] { nodes ?? [] }
}
private struct FixtureInput: Decodable {
    let windows: [Fixture]
    let sources: Set<String>
    let otherNames: Set<String>
}
private let input = try JSONDecoder().decode(FixtureInput.self, from: FileHandle.standardInput.readDataToEndOfFile())
private let snapshot = try scan(input.windows, groups: Set(CommandLine.arguments.dropFirst()), sources: input.sources, otherNames: input.otherNames)
#else
private let snapshot = sample(Set(CommandLine.arguments.dropFirst()))
#endif
FileHandle.standardOutput.write(try JSONEncoder().encode(snapshot))
FileHandle.standardOutput.write(Data([10]))
