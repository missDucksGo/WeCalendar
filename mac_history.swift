import AppKit
import ApplicationServices
import Foundation

// WeChat 4.x exposes each rendered chat row as a direct child of this AX list.
// Keep traversal of UI controls separate from reading the verified list's contents.
private let listID = "chat_message_list"
private let sessionPrefix = "session_item_"
private enum Failure: String, Error {
    case accessibility_denied, wechat_not_running, ambiguous_source, window_unavailable, history_window_changed
    case chat_mismatch, ambiguous_chat, message_list_unavailable, chat_controls_unavailable, read_failed, invalid_request
}

private protocol Node: Equatable {
    var role: String { get }
    var id: String { get }
    var title: String { get }
    var value: String { get }
    var rect: CGRect? { get }
    var selected: Bool { get }
    var selection: [Self] { get }
    func children() throws -> [Self]
}

private func headerMatches(_ title: String, group: String) -> Bool {
    if title == group { return true }
    guard title.hasPrefix(group) else { return false }
    let tail = String(title.dropFirst(group.count))
    return tail.range(of: #"^\s*(?:\([0-9]+\)|（[0-9]+）)$"#, options: .regularExpression) != nil
}

private func verifiedList<N: Node>(_ window: N, group: String) throws -> N {
    var lists = [N](), labels = [N](), selectedNames = [String]()
    var targetSessions = 0, hasSidebar = false, count = 0
    func walk(_ node: N, _ depth: Int, _ inheritedSelection: Bool) throws {
        count += 1
        guard count <= 1800, depth < 36 else { throw Failure.read_failed }
        let id = node.id, role = node.role
        if id == listID {
            if role == "AXList" { lists.append(node) }
            return
        }
        if id == "chat_bubble_item_view" || id == "virtual_cell" { return }
        if id.hasPrefix(sessionPrefix) {
            hasSidebar = true
            let name = String(id.dropFirst(sessionPrefix.count))
            if name == group { targetSessions += 1 }
            if inheritedSelection || node.selected { selectedNames.append(name) }
            return
        }
        if role == "AXStaticText" || role == "AXHeading" || role == "AXButton" {
            labels.append(node)
            return
        }
        if ["AXTextArea", "AXTextField", "AXMenu", "AXSheet", "AXPopover", "AXScrollBar", "AXImage"].contains(role) { return }
        let selected = ["AXList", "AXTable", "AXOutline"].contains(role) ? node.selection : []
        let active = inheritedSelection || (["AXRow","AXCell"].contains(role) && node.selected)
        for child in try node.children() { try walk(child, depth + 1, active || selected.contains(child)) }
    }
    try walk(window, 0, false)
    guard targetSessions <= 1, selectedNames.count <= 1 else { throw Failure.ambiguous_chat }
    if lists.isEmpty, headerMatches(window.title, group: group) {
        let controls = try window.children()
        if (2...3).contains(controls.count), controls.allSatisfy({ $0.role == "AXButton" }) {
            throw Failure.chat_controls_unavailable
        }
    }
    guard lists.count == 1 else { throw Failure.message_list_unavailable }
    let list = lists[0]
    if let selected = selectedNames.first, selected != group { throw Failure.chat_mismatch }
    // The header is above, and aligned with, the conversation pane. Never
    // match a sidebar preview, message bubble, input, or an arbitrary label.
    var staticTitles = [String](), semanticTitles = [String](), matchedHeaders = 0
    if let bounds = list.rect {
        for node in labels {
            guard let frame = node.rect, frame.width > 0, frame.height > 0,
                  frame.minX >= bounds.minX - 1, frame.maxX <= bounds.maxX + 1,
                  frame.maxY <= bounds.minY + 2, bounds.minY - frame.minY <= 80 else { continue }
            let title = trimmed(node.title)
            let caption = title.isEmpty ? trimmed(node.value) : title
            guard !caption.isEmpty else { continue }
            if node.role == "AXStaticText" { staticTitles.append(caption) }
            if node.role == "AXHeading" || ["chat_title", "chat_title_label", "chat_header_title", "conversation_title"].contains(node.id) {
                semanticTitles.append(caption)
            }
            if headerMatches(caption, group: group) { matchedHeaders += 1 }
        }
    }
    // While a chat is changing the sidebar can update before the messages.
    // An identifiable contradictory pane header always invalidates the read.
    let titles = semanticTitles.isEmpty && staticTitles.count == 1 ? staticTitles : semanticTitles
    guard !titles.contains(where: { !headerMatches($0, group: group) }) else { throw Failure.chat_mismatch }
    if selectedNames.first == group || matchedHeaders == 1 { return list }
    // Separate chat windows have their own window title. The shared main
    // window's generic app name is never evidence of the active conversation.
    if !hasSidebar, !["微信", "WeChat", "Weixin"].contains(window.title),
       headerMatches(window.title, group: group) { return list }
    throw Failure.chat_mismatch
}

// An announcement, an empty main window and a detached chat can all be open.
// Resolve identity from window controls before reading any message list.
private func resolveChat<N: Node>(windows: [N], group: String, bound: N? = nil) throws -> (window: N, list: N) {
    if let bound {
        guard let window = windows.first(where: { $0 == bound }) else { throw Failure.history_window_changed }
        return (window, try verifiedList(window, group: group))
    }
    guard !windows.isEmpty else { throw Failure.window_unavailable }
    var match: (window: N, list: N)?
    var mismatched = false, unreadable = false, targetMissingList = false, targetMissingControls = false
    for window in windows {
        do {
            let list = try verifiedList(window, group: group)
            guard match == nil else { throw Failure.ambiguous_chat }
            match = (window, list)
        } catch Failure.chat_mismatch { mismatched = true }
        catch Failure.chat_controls_unavailable { targetMissingControls = true }
        catch Failure.message_list_unavailable {
            if headerMatches(window.title, group: group) { targetMissingList = true }
        }
        catch Failure.read_failed { unreadable = true }
    }
    if let match { return match }
    if targetMissingControls { throw Failure.chat_controls_unavailable }
    if targetMissingList { throw Failure.message_list_unavailable }
    if mismatched { throw Failure.chat_mismatch }
    if unreadable { throw Failure.read_failed }
    throw Failure.message_list_unavailable
}

private let media: Set<String> = ["图片","照片","文件","视频","语音","表情","动画表情","位置","链接","转账","红包","名片","音乐",
                                   "image","photo","file","video","voice message","sticker","location","link","transfer","red","contact","music"]
private func isMedia(_ text: String) -> Bool {
    let first = String(text.prefix(while: { !$0.isNewline }))
        .trimmingCharacters(in: CharacterSet(charactersIn: "[]【】 ")).lowercased()
    if media.contains(first) { return true }
    if first.range(of: #"\.[a-z0-9]{1,10}$"#, options: .regularExpression) != nil,
       let detail = text.split(whereSeparator: { $0.isNewline }).dropFirst().first,
       detail.trimmingCharacters(in: .whitespaces).range(
          of: #"^(?:(?:文件大小|file size|size)\s*[：:]?\s*)?\d+(?:[.,]\d+)?\s*(?:[kmgt]i?b|bytes?|b|字节)$"#,
          options: [.regularExpression, .caseInsensitive]) != nil { return true }
    return first.range(of: #"^(?:video|voice(?: message)?|视频|语音)\s*[：:]?\s*(?:[0-9]{1,2}:[0-5][0-9]|[0-9]+(?:秒|s|″|”))$"#,
                       options: .regularExpression) != nil
}

private func readRows<N: Node>(_ list: N, includeMediaAnchors: Bool = false) throws -> [Row] {
    var found = [(CGFloat, Row)]()
    let children = try list.children()
    guard children.count <= 20000 else { throw Failure.read_failed }
    for node in children {
        let id = node.id
        guard id != "virtual_cell", node.role != "AXScrollBar", let rect = node.rect, rect.height > 0 else { continue }
        let title = trimmed(node.title)
        let text = title.isEmpty ? trimmed(node.value) : title
        guard !text.isEmpty else { continue }
        let row: Row
        if id == "chat_bubble_item_view" {
            if isMedia(text) {
                guard includeMediaAnchors else { continue }
                row = Row(kind: "media", text: text)
            } else {
                guard includeMediaAnchors || text.utf8.count <= 60000 else { continue }
                row = Row(kind: "text", text: text)
            }
        } else {
            // Date separators and system notices lack the bubble identifier.
            // Unknown non-message rows are a date barrier. Never pass their
            // contents off as a message or carry a previous day across them.
            let possibleDate = text.count <= 80 && text.range(of: #"[0-9今天昨周星期月日上下午]|today|yesterday|monday|tuesday|wednesday|thursday|friday|saturday|sunday"#,
                                                              options: [.regularExpression, .caseInsensitive]) != nil
            row = Row(kind: "time", text: possibleDate ? text : "")
        }
        found.append((rect.minY, row))
    }
    return found.sorted { $0.0 < $1.0 }.map { $0.1 }
}

// Accept new rows only when a single suffix of the older page matches a prefix
// of the newer one. Repeated or missing anchors cannot establish chronology.
private func prepend(_ older: [Row], to recent: [Row]) -> [Row]? {
    guard !older.isEmpty, !recent.isEmpty else { return nil }
    let possible = (1...min(older.count, recent.count)).filter {
        older.suffix($0).elementsEqual(recent.prefix($0))
    }
    guard possible.count == 1, let n = possible.first, n >= 2, n < older.count else { return nil }
    return Array(older.dropLast(n)) + recent
}

private struct AXNode: Node {
    let element: AXUIElement
    static func == (lhs: Self, rhs: Self) -> Bool { CFEqual(lhs.element, rhs.element) }
    func attribute(_ name: String) -> CFTypeRef? {
        var value: CFTypeRef?
        return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
    }
    func one(_ name: String) -> AXNode? {
        guard let object = attribute(name), CFGetTypeID(object) == AXUIElementGetTypeID() else { return nil }
        return AXNode(element: (object as! AXUIElement))
    }
    var role: String { attribute(kAXRoleAttribute) as? String ?? "" }
    var id: String { attribute(kAXIdentifierAttribute) as? String ?? "" }
    var title: String { attribute(kAXTitleAttribute) as? String ?? "" }
    var value: String { attribute(kAXValueAttribute) as? String ?? "" }
    var selected: Bool { attribute(kAXSelectedAttribute) as? Bool ?? false }
    var selection: [AXNode] {
        ((attribute("AXSelectedRows") as? [AXUIElement] ?? []) + (attribute("AXSelectedChildren") as? [AXUIElement] ?? [])).map(AXNode.init)
    }
    var rect: CGRect? {
        guard let pos = attribute(kAXPositionAttribute), CFGetTypeID(pos) == AXValueGetTypeID(),
              let size = attribute(kAXSizeAttribute), CFGetTypeID(size) == AXValueGetTypeID() else { return nil }
        var point = CGPoint.zero, extent = CGSize.zero
        guard AXValueGetValue((pos as! AXValue), .cgPoint, &point),
              AXValueGetValue((size as! AXValue), .cgSize, &extent) else { return nil }
        return CGRect(origin: point, size: extent)
    }
    func children() throws -> [AXNode] {
        var object: CFTypeRef?
        let error = AXUIElementCopyAttributeValue(element, kAXChildrenAttribute as CFString, &object)
        if error == .attributeUnsupported || error == .noValue { return [] }
        guard error == .success, let nodes = object as? [AXUIElement] else { throw Failure.read_failed }
        return nodes.map(AXNode.init)
    }
    func owns(_ hit: AXNode) -> Bool {
        var current: AXNode? = hit
        for _ in 0..<25 {
            guard let node = current else { return false }
            if node == self { return true }
            current = node.one(kAXParentAttribute)
        }
        return false
    }
    private var scrollbar: AXNode? {
        let parent = one(kAXParentAttribute)
        return one("AXVerticalScrollBar") ?? (parent?.role == "AXScrollArea" ? parent?.one("AXVerticalScrollBar") : nil)
    }
    func atEdge(bottom: Bool) -> Bool {
        guard let bar = scrollbar, let pos = bar.attribute(kAXValueAttribute) as? Double,
              let low = bar.attribute(kAXMinValueAttribute) as? Double,
              let high = bar.attribute(kAXMaxValueAttribute) as? Double, high > low else { return false }
        return abs(pos - (bottom ? high : low)) <= (high - low) * 0.000001
    }
    func scroll(app: AXNode, pid: pid_t, bottom: Bool) -> Bool {
        if let bar = scrollbar, let upper = bar.attribute(kAXMaxValueAttribute) as? Double,
           let lower = bar.attribute(kAXMinValueAttribute) as? Double, upper > lower {
            if bottom {
                if AXUIElementSetAttributeValue(bar.element, kAXValueAttribute as CFString,
                                                NSNumber(value: upper)) == .success { return true }
            } else if let track = bar.rect, let thumb = bar.one("AXIndicator")?.rect,
                      thumb.height > 0, track.height > thumb.height,
                      let position = bar.attribute(kAXValueAttribute) as? Double, position > lower {
                let delta = (upper - lower) * 0.55 * thumb.height / (track.height - thumb.height)
                if AXUIElementSetAttributeValue(bar.element, kAXValueAttribute as CFString,
                                                NSNumber(value: max(lower, position - delta))) == .success { return true }
            }
        }
        var actions: CFArray?
        let action = bottom ? "AXScrollDownByPage" : "AXScrollUpByPage"
        if AXUIElementCopyActionNames(element, &actions) == .success,
           (actions as? [String] ?? []).contains(action),
           AXUIElementPerformAction(element, action as CFString) == .success { return true }
        // Qt views often expose no AX paging action. Address the wheel event
        // to WeChat's PID *only*, at a point hit-tested within the exact list.
        guard let r = rect, r.width > 10, r.height > 10 else { return false }
        let p = CGPoint(x: r.midX, y: r.midY)
        var hit: AXUIElement?
        guard AXUIElementCopyElementAtPosition(app.element, Float(p.x), Float(p.y), &hit) == .success,
              let hit, owns(AXNode(element: hit)),
              let event = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 1,
                                  wheel1: bottom ? -40000 : Int32(min(6000, r.height * 0.55)), wheel2: 0, wheel3: 0) else { return false }
        event.location = p
        event.postToPid(pid)
        return true
    }
}

private struct AXHistoryBatch {
    let request: HistoryRequest
    let windowKey: String?
    let newerTail: Int
    var visible: [Row]
    var merged: [Row]
    var progress = 0
    var warning = ""

    init?(request: HistoryRequest, windowKey: String?, start: [Row]) throws {
        self.request = request
        self.windowKey = windowKey
        visible = start
        merged = start
        if let saved = request.checkpoint {
            guard let windowKey, saved.cut > 0, saved.cut < start.count,
                  try HistoryCheckpoint.make(start, window: windowKey, group: request.group, cut: saved.cut) == saved.token else {
                return nil
            }
            newerTail = start.count - saved.cut
        } else { newerTail = 0 }
    }

    mutating func add(_ older: [Row]) -> Bool {
        if merged.isEmpty { merged = older }
        else {
            guard let joined = prepend(older, to: merged) else { return false }
            merged = joined
        }
        visible = older
        progress += 1
        return true
    }

    func finish(_ stop: HistoryStop, _ reason: String = "", more: Bool = false, start: Int = 0) -> ResultData {
        let rows = batchRows(merged, from: start, omittingLast: newerTail).filter { $0.kind != "media" }
        let partial = !warning.isEmpty || (stop != .dateBoundary && !(request.scope.isAll && stop == .top))
        return ResultData(rows: rows, partial: partial, reason: warning + reason, can_continue: more, stop_reason: stop)
    }

    func dateBoundary() -> ResultData? {
        guard let cut = request.scope.crossedBoundary(in: merged) else { return nil }
        // For dated reads the divider itself is already the requested context.
        return ResultData(rows: Array(merged[cut...]), partial: !warning.isEmpty,
                          reason: warning, stop_reason: .dateBoundary)
    }

    func chunk(forced: Bool) throws -> ResultData? {
        if request.scope.isAll, progress > 0, visible.count >= 2, let windowKey {
            let indices = 1..<visible.count
            let cut = indices.filter { visible[$0].kind == "time" }.min {
                abs($0 - visible.count / 2) < abs($1 - visible.count / 2)
            } ?? visible.count / 2
            if cut < merged.count - newerTail {
                var result = finish(.batchLimit, "本段已达到翻读上限。", more: true, start: cut)
                result.coverage_note = warning.isEmpty ? nil : warning
                result.checkpoint = try HistoryCheckpoint.make(visible, window: windowKey, group: request.group, cut: cut)
                return result
            }
        }
        guard forced else { return nil }
        return finish(request.scope.isAll ? .interrupted : .batchLimit,
                      "已到单次翻读上限，可保留微信当前位置继续补读。", more: true)
    }
}

private func windowCheckpointKey(_ window: AXNode, pid: pid_t) -> String? {
    guard let bounds = window.rect,
          let windows = CGWindowListCopyWindowInfo(.optionAll, kCGNullWindowID) as? [[String: Any]] else { return nil }
    let ids = windows.compactMap { entry -> CGWindowID? in
        guard entry[kCGWindowOwnerPID as String] as? pid_t == pid,
              let raw = entry[kCGWindowBounds as String] as? NSDictionary, let frame = CGRect(dictionaryRepresentation: raw),
              abs(frame.minX - bounds.minX) <= 2, abs(frame.minY - bounds.minY) <= 2,
              abs(frame.width - bounds.width) <= 2, abs(frame.height - bounds.height) <= 2 else { return nil }
        return entry[kCGWindowNumber as String] as? CGWindowID
    }
    return ids.count == 1 ? "ax/\(pid)/\(ids[0])" : nil
}

private func fetch(_ request: HistoryRequest) throws -> ResultData {
    let group = request.group
    guard AXIsProcessTrusted() else { throw Failure.accessibility_denied }
    let apps = NSRunningApplication.runningApplications(withBundleIdentifier: "com.tencent.xinWeChat")
    guard let client = apps.first else { throw Failure.wechat_not_running }
    guard apps.count == 1 else { throw Failure.ambiguous_source }
    let app = AXNode(element: AXUIElementCreateApplication(client.processIdentifier))
    AXUIElementSetMessagingTimeout(app.element, 0.7)
    func openWindows() -> [AXNode] {
        var windows = (app.attribute(kAXWindowsAttribute) as? [AXUIElement] ?? []).map(AXNode.init)
        for name in [kAXFocusedWindowAttribute, kAXMainWindowAttribute] {
            if let window = app.one(name), !windows.contains(window) { windows.append(window) }
        }
        return windows
    }
    let window = try resolveChat(windows: openWindows(), group: group).window
    func checked() throws -> AXNode {
        return try resolveChat(windows: openWindows(), group: group, bound: window).list
    }
    func page() throws -> [Row] {
        let list = try checked()
        let output = try readRows(list, includeMediaAnchors: request.scope.isAll)
        guard try checked() == list else { throw Failure.chat_mismatch }
        return output
    }
    let end = ProcessInfo.processInfo.systemUptime + 55
    // Stable output and an end-position scrollbar are independent evidence
    // that the latest page was reached. A stable viewport alone can mean
    // that WeChat ignored our targeted scroll while it was in the background.
    var upperWarning = request.fromCurrent && request.checkpoint == nil ? "本段从微信当前阅读位置接续。" : ""
    var visible = try page()
    if !request.fromCurrent {
        var confirmed = false
        for _ in 0..<4 {
            let list = try checked()
            if !list.atEdge(bottom: true), !list.scroll(app: app, pid: client.processIdentifier, bottom: true) { break }
            Thread.sleep(forTimeInterval: 0.24)
            let observed = try page()
            let stable = observed == visible
            visible = observed
            if try checked().atEdge(bottom: true), stable { confirmed = true; break }
            if stable { break }
        }
        if !confirmed {
            upperWarning = "无法确认已到最新一页。若需核对最近消息，请先在微信滑到底部再读取。"
        }
    }
    let key = request.scope.isAll ? windowCheckpointKey(window, pid: client.processIdentifier) : nil
    guard var batch = try AXHistoryBatch(request: request, windowKey: key, start: visible) else {
        return ResultData(status: "history_checkpoint_changed")
    }
    batch.warning = upperWarning
    if visible.isEmpty && !request.scope.isAll {
        return batch.finish(.stalled, "当前消息区没有可读取的文字记录。", more: true)
    }
    while true {
        if let finished = batch.dateBoundary() { return finished }
        let forced = batch.progress >= 120 || ProcessInfo.processInfo.systemUptime >= end || batch.merged.count > 3500 ||
            batch.merged.reduce(0, { $0 + $1.text.utf8.count }) > 3_000_000
        if forced || (request.scope.isAll && batch.progress >= 20) {
            if let result = try batch.chunk(forced: forced) { return result }
        }
        do {
            let list = try checked()
            if !list.scroll(app: app, pid: client.processIdentifier, bottom: false) {
                if list.atEdge(bottom: false) { return batch.finish(.top, "已到微信当前可加载记录的开头。") }
                return batch.finish(.interrupted, "微信未提供可用的翻页操作，可手动向上翻页后继续。", more: true)
            }
            var older = batch.visible
            for _ in 0..<5 {
                Thread.sleep(forTimeInterval: 0.16)
                older = try page()
                if !older.isEmpty && older != batch.visible { break }
            }
            if older == batch.visible || older.isEmpty {
                if try checked().atEdge(bottom: false) { return batch.finish(.top, "已到微信当前可加载记录的开头。") }
                return batch.finish(.stalled, "微信未加载更早的记录。可手动向上翻页后继续。", more: true)
            }
            guard batch.add(older) else {
                return batch.finish(.overlapGap, "两页缺少唯一的重叠记录。当前较早一页尚未加入，可从该位置继续补读。", more: true)
            }
        } catch {
            guard request.scope.isAll else { throw error }
            return batch.finish(.interrupted, "群窗口发生变化或读取中断，已保留此前确认的消息。", more: true)
        }
    }

}

#if FIXTURE
private final class Fixture: Node, Decodable {
    let role: String, id: String, title: String, value: String, selected: Bool
    let windowKey: String?
    let frame: [Double]?, nodes: [Fixture]
    static func == (lhs: Fixture, rhs: Fixture) -> Bool {
        if lhs.role == "AXWindow" && rhs.role == "AXWindow" { return lhs.windowKey == rhs.windowKey }
        return lhs === rhs
    }
    var rect: CGRect? { frame.map { CGRect(x: $0[0], y: $0[1], width: $0[2], height: $0[3]) } }
    var selection: [Fixture] { [] }
    func children() throws -> [Fixture] { nodes }
}
private struct Input: Decodable { let pages: [Fixture] }
private func run(_ request: HistoryRequest) throws -> ResultData {
    let input = try JSONDecoder().decode(Input.self, from: FileHandle.standardInput.readDataToEndOfFile())
    var batch: AXHistoryBatch?, bound: Fixture?
    for page in input.pages {
        let windows = page.role == "AXApplication" ? page.nodes : [page]
        let chat = try resolveChat(windows: windows, group: request.group, bound: bound)
        bound = chat.window
        let rows = try readRows(chat.list, includeMediaAnchors: request.scope.isAll)
        if batch == nil {
            batch = try AXHistoryBatch(request: request, windowKey: "fixture/ax/" + (chat.window.windowKey ?? ""), start: rows)
            if batch == nil { return ResultData(status: "history_checkpoint_changed") }
        } else if !batch!.add(rows) {
            return batch!.finish(.overlapGap, "页面未能对齐。", more: true)
        }
        if let result = batch?.dateBoundary() { return result }
        if request.scope.isAll, batch!.progress >= 20, let result = try batch?.chunk(forced: false) { return result }
    }
    return batch?.finish(.top, "模拟记录已读完。") ?? ResultData(rows: [], partial: true, stop_reason: .stalled)
}
#endif

private func readHistory() -> ResultData {
    let args = CommandLine.arguments
    guard let request = HistoryRequest(args) else { return ResultData(status: Failure.invalid_request.rawValue) }
    do {
        #if FIXTURE
        return try run(request)
        #else
        return try fetch(request)
        #endif
    } catch let failure as Failure { return ResultData(status: failure.rawValue) }
    catch { return ResultData(status: Failure.read_failed.rawValue) }
}

@main
private enum HistoryReader {
    static func main() throws {
        FileHandle.standardOutput.write(try JSONEncoder().encode(readHistory()))
        FileHandle.standardOutput.write(Data([10]))
    }
}
