import Foundation

private protocol OCRSource {
    var scrollIssue: String { get }
    var checkpointWindow: String { get }
    func page() throws -> OCRPage
    func scroll(bottom: Bool) throws -> Bool
}

#if OCR_FIXTURE
extension OCRSource {
    fileprivate var scrollIssue: String { "" }
    fileprivate var checkpointWindow: String { "fixture/ocr" }
}
private struct FixtureInput: Decodable {
    let pages: [OCRPage]
    var bottomIndex: Int?
    var startIndex: Int?
    var rejectScroll: Bool?
    var failAt: Int?
}

private struct FixtureError: Error {}
private final class FixtureSource: OCRSource {
    let input: FixtureInput
    var index: Int
    init(_ input: FixtureInput) {
        self.input = input
        index = input.startIndex ?? 0
    }
    func page() throws -> OCRPage {
        guard input.pages.indices.contains(index), index != input.failAt else { throw FixtureError() }
        return input.pages[index]
    }
    func scroll(bottom: Bool) throws -> Bool {
        if input.rejectScroll == true { return false }
        index = bottom ? (input.bottomIndex ?? 0) : min(index + 1, input.pages.count - 1)
        return true
    }
}
#else
@available(macOS 14.0, *)
extension CaptureSession: OCRSource {}
#endif

// Word wrapping, row clipping and OCR jitter make whole-message matching at
// page boundaries unreliable. Align the overlapping *lines* first; only then
// form complete messages. Y increases downwards in each window snapshot.
private struct Anchor {
    let older: Int
    let recent: Int
    let delta: Double
    let key: String
}

private func anchorText(_ line: OCRLine) -> String {
    return line.text.precomposedStringWithCompatibilityMapping.filter { !$0.isWhitespace }
}

private func key(_ line: OCRLine) -> String {
    guard line.confidence >= 0.5, line.bubble != nil || line.divider == true else { return "" }
    return anchorText(line)
}

private func centerY(_ line: OCRLine) -> Double { line.y + line.height / 2 }

private func reposition(_ line: OCRLine, dy: Double, bubble: Int?) -> OCRLine {
    OCRLine(text: line.text, x: line.x, y: line.y + dy, width: line.width, height: line.height,
            confidence: line.confidence, bubble: bubble, divider: line.divider)
}

private func comparable(_ a: OCRPage, _ b: OCRPage) -> Bool {
    abs(a.width - b.width) <= 2 && abs(a.height - b.height) <= 2
}

private func unchanged(_ a: OCRPage, _ b: OCRPage) -> Bool {
    guard comparable(a, b), a.lines.count == b.lines.count else { return false }
    if a.lines.isEmpty, let first = a.signature, let second = b.signature {
        return first.looksUnchanged(from: second)
    }
    return zip(a.lines, b.lines).allSatisfy { x, y in
        x.text == y.text && abs(x.x - y.x) <= 3 && abs(x.y - y.y) <= 3
    }
}

// Surface colours can be ambiguous on cards or clipped bubbles. Their text
// can still establish how far the entire chat moved without assigning it a
// semantic role. Only accept one displacement supported by separate baselines.
private func geometricAlignment(older: OCRPage, recent: OCRPage) -> [Anchor]? {
    let oldIndices = Dictionary(grouping: older.lines.indices, by: { anchorText(older.lines[$0]) })
    let newIndices = Dictionary(grouping: recent.lines.indices, by: { anchorText(recent.lines[$0]) })
    var anchors = [Anchor]()
    for (word, indices) in oldIndices {
        guard word.count >= 2, indices.count == 1, let peers = newIndices[word], peers.count == 1 else { continue }
        let i = indices[0], j = peers[0], a = older.lines[i], b = recent.lines[j]
        let delta = centerY(a) - centerY(b)
        guard min(a.confidence, b.confidence) >= 0.75,
              a.y >= 1, a.y + a.height < older.height, b.y >= 1, b.y + b.height < recent.height,
              abs(a.x - b.x) <= 6, abs(a.width - b.width) <= max(6, b.width * 0.04),
              abs(a.height - b.height) <= max(3, b.height * 0.15),
              delta > 4, delta < older.height - 9 else { continue }
        if (a.bubble != nil && b.divider == true) || (b.bubble != nil && a.divider == true) { return nil }
        anchors.append(Anchor(older: i, recent: j, delta: delta, key: word))
    }
    guard anchors.count >= 2, let minDelta = anchors.map(\.delta).min(), let maxDelta = anchors.map(\.delta).max(),
          maxDelta - minDelta <= 5 else { return nil }
    let matchedLines = anchors.map { older.lines[$0.older] }.sorted { centerY($0) < centerY($1) }
    var baselines = [OCRLine]()
    for line in matchedLines {
        if let last = baselines.last, centerY(line) - centerY(last) <= max(6, max(line.height, last.height) * 0.65) { continue }
        baselines.append(line)
    }
    if baselines.count >= 3 { return anchors }
    // A long, distinctive caption plus a separately recognised bubble also
    // occurs on media-heavy pages. Timestamps and numeric labels alone are
    // too common to stand in for that caption.
    guard baselines.count == 2 else { return nil }
    let strong = anchors.filter { min(older.lines[$0.older].confidence, recent.lines[$0.recent].confidence) >= 0.9 }
    for caption in strong where caption.key.count >= 8 && caption.key.filter(\.isLetter).count >= 4 {
        let a = older.lines[caption.older], b = recent.lines[caption.recent]
        guard a.bubble == nil, a.divider != true, b.bubble == nil, b.divider != true else { continue }
        if strong.contains(where: { candidate in
            let body = older.lines[candidate.older]
            return body.bubble != nil && recent.lines[candidate.recent].bubble != nil &&
                abs(centerY(a) - centerY(body)) > max(8, max(a.height, body.height))
        }) { return anchors }
    }
    return nil
}

private func alignment(older: OCRPage, recent: OCRPage) -> [Anchor]? {
    guard comparable(older, recent) else { return nil }
    let oldKeys = older.lines.map(key), recentKeys = recent.lines.map(key)
    let oldCounts = oldKeys.reduce(into: [String:Int]()) { $0[$1, default: 0] += 1 }
    let recentIndices = Dictionary(grouping: recentKeys.indices, by: { recentKeys[$0] })
    var candidates = [Anchor]()
    for (i, word) in oldKeys.enumerated() {
        guard word.count >= 2, let indices = recentIndices[word], indices.count <= 16 else { continue }
        let oldLine = older.lines[i]
        for j in indices {
            let line = recent.lines[j]
            let delta = centerY(oldLine) - centerY(line)
            guard (oldLine.bubble != nil) == (line.bubble != nil),
                  oldLine.divider == line.divider,
                  abs(line.x - oldLine.x) <= 6, abs(line.width - oldLine.width) <= max(10, line.width * 0.08),
                  delta > 4, delta < older.height - 9 else { continue }
            candidates.append(Anchor(older: i, recent: j, delta: delta, key: word))
        }
    }
    // Generate hypotheses from distinctive lines only. Repeated acknowledgments,
    // names and timestamps alone cannot prove two captures overlap.
    let seeds = candidates.filter { oldCounts[$0.key] == 1 && recentIndices[$0.key]?.count == 1 }
    // A sparse page can share just a short reply and the nickname immediately
    // above its bubble. Use the nickname only to corroborate that reply; it
    // must never become a seam, a timestamp, or a message in the preview.
    func nickname(above body: OCRLine, in page: OCRPage) -> OCRLine? {
        guard let id = body.bubble, body.confidence >= 0.8,
              !page.lines.contains(where: { $0.bubble == id && $0.y < body.y - body.height / 2 }) else { return nil }
        let labels = page.lines.filter { line in
            let gap = body.y - (line.y + line.height)
            return line.bubble == nil && line.divider == false && line.confidence >= 0.8 &&
                line.y >= 1 && gap >= 0 && gap <= max(24, body.height * 2) &&
                abs(line.x - body.x) <= max(24, body.height * 1.6)
        }
        guard labels.count == 1, let label = labels.first, label.text.count >= 3, label.text != body.text,
              page.lines.filter({ $0.text == label.text }).count == 1 else { return nil }
        return label
    }
    func matchingNickname(_ seed: Anchor) -> Bool {
        guard let a = nickname(above: older.lines[seed.older], in: older),
              let b = nickname(above: recent.lines[seed.recent], in: recent) else { return false }
        return a.text == b.text && abs(a.x - b.x) <= 6 && abs(a.width - b.width) <= 6 &&
            abs(centerY(a) - centerY(b) - seed.delta) <= 4
    }
    var groups = [(center: Double, anchors: [Anchor])]()
    for seed in seeds {
        if groups.contains(where: { abs($0.center - seed.delta) < 6 }) { continue }
        let matching = candidates.filter { abs($0.delta - seed.delta) <= 4 }
        let distinct = Set(matching.map(\.key))
        guard distinct.count >= 2 || seed.key.count >= 8 || matchingNickname(seed) else { continue }
        groups.append((seed.delta, matching))
    }
    if groups.count == 1 { return groups[0].anchors }
    guard groups.isEmpty, let geometry = geometricAlignment(older: older, recent: recent) else { return nil }
    let deltas = geometry.map(\.delta).sorted(), displacement = deltas[deltas.count / 2]
    // Keep the classified matches at this proven offset for bubble remapping.
    return geometry + candidates.filter { abs($0.delta - displacement) <= 4 }
}

private struct Timeline {
    // recent is the last visited viewport with timeline-wide bubble IDs.
    var recent: OCRPage
    var page: OCRPage
    var nextBubble: Int

    init(_ start: OCRPage) {
        recent = start
        page = start
        nextBubble = (start.lines.compactMap(\.bubble).max() ?? -1) + 1
    }

    mutating func prepend(_ older: OCRPage) -> Bool {
        guard comparable(older, recent) else { return false }
        let anchors: [Anchor]
        let dy: Double
        if let textMatches = alignment(older: older, recent: recent) {
            anchors = textMatches
            let ordered = anchors.map(\.delta).sorted()
            dy = ordered[ordered.count / 2]
        } else if let previous = recent.signature,
                  let distance = older.signature?.confirmedOffset(fromRecent: previous) {
            // A unique displacement of the rendered chat can corroborate even a
            // short repeated reply. Use only lines at that measured position.
            dy = distance
            anchors = older.lines.indices.compactMap { i in
                let old = older.lines[i], word = anchorText(old)
                guard !word.isEmpty else { return nil }
                let matches = recent.lines.indices.filter { j in
                    let line = recent.lines[j]
                    return abs(centerY(old) - centerY(line) - dy) <= 4 &&
                        abs(old.x - line.x) <= 6 && (old.bubble != nil) == (line.bubble != nil) &&
                        (old.divider == true) == (line.divider == true) && anchorText(line) == word
                }
                guard matches.count == 1, let j = matches.first else { return nil }
                return Anchor(older: i, recent: j, delta: centerY(old) - centerY(recent.lines[j]), key: word)
            }
        } else { return false }
        var bubbleMap = [Int: Int](), reverseMap = [Int: Int]()
        for anchor in anchors {
            if let a = older.lines[anchor.older].bubble, let b = recent.lines[anchor.recent].bubble {
                if let known = bubbleMap[a], known != b { return false }
                if let known = reverseMap[b], known != a { return false }
                bubbleMap[a] = b
                reverseMap[b] = a
            }
        }
        // Choose the anchor furthest from both clipped edges.
        let middle = (older.height + dy) / 2
        let oldSeam: Double, newSeam: Double
        if let anchor = anchors.min(by: { abs(centerY(older.lines[$0.older]) - middle) < abs(centerY(older.lines[$1.older]) - middle) }) {
            oldSeam = centerY(older.lines[anchor.older])
            newSeam = centerY(recent.lines[anchor.recent])
        } else {
            // With image-only overlap, join in whitespace between whole bubbles.
            // Do not split a long message if Vision disagrees on every line.
            func spans(_ lines: [OCRLine], shift: Double) -> [ClosedRange<Double>] {
                let grouped = Dictionary(grouping: lines.compactMap { l in l.bubble.map { ($0, l) } }, by: { $0.0 })
                var ranges = grouped.values.map { parts in
                    (parts.map { $0.1.y }.min()! + shift - 4)...(parts.map { $0.1.y + $0.1.height }.max()! + shift + 4)
                }
                ranges += lines.filter { $0.bubble == nil }.map { ($0.y + shift - 4)...($0.y + $0.height + shift + 4) }
                return ranges
            }
            let occupied = spans(older.lines, shift: 0) + spans(recent.lines, shift: dy)
            let gaps = stride(from: dy + 6, through: older.height - 6, by: 4).filter { y in
                !occupied.contains(where: { $0.contains(y) })
            }
            guard let seam = gaps.min(by: { abs($0 - middle) < abs($1 - middle) }) else { return false }
            oldSeam = seam
            newSeam = seam - dy
        }
        let remapped = older.lines.map { line -> OCRLine in
            guard let old = line.bubble else { return line }
            if bubbleMap[old] == nil {
                bubbleMap[old] = nextBubble
                nextBubble += 1
            }
            return reposition(line, dy: 0, bubble: bubbleMap[old])
        }
        let retained = page.lines.filter { centerY($0) >= newSeam - 2 }
        let lines = remapped.filter { centerY($0) < oldSeam - 2 } + retained.map { reposition($0, dy: dy, bubble: $0.bubble) }
        page = OCRPage(lines: lines, width: page.width, height: page.height + dy)
        recent = OCRPage(lines: remapped, width: older.width, height: older.height, atBottom: older.atBottom, atTop: older.atTop, signature: older.signature)
        return true
    }
}

private func pause(_ seconds: Double) {
    #if !OCR_FIXTURE
    Thread.sleep(forTimeInterval: seconds)
    #endif
}

// The first half of this viewport belongs to the older batch. Both captures
// must show the same gap between whole messages, including any bubble that
// extended below the viewport and was reassembled in the timeline.
private func batchCut(in page: OCRPage, stitched: [OCRPositionedRow]) -> Int? {
    let viewport = ocrPositionedRows(page)
    guard viewport.count >= 2 else { return nil }
    var choices: [(cut: Int, divider: Bool)] = []
    for (prior, next) in zip(viewport, viewport.dropFirst()) {
        let y = Int(((prior.bottom + next.y) / 2).rounded())
        guard prior.bottom + 2 < Double(y), Double(y) + 2 < next.y,
              y >= 8, Double(y) < page.height - 8,
              !stitched.contains(where: { $0.y - 2 <= Double(y) && $0.bottom + 2 >= Double(y) }) else { continue }
        choices.append((y, next.row.kind == "time"))
    }
    return choices.min { a, b in
        if a.divider != b.divider { return a.divider }
        return abs(Double(a.cut) - page.height / 2) < abs(Double(b.cut) - page.height / 2)
    }?.cut
}

private struct OCRCheckpointView: Encodable {
    let width: Int, height: Int
    let lines: [[String]]
    let signature: OCRScrollSignature?

    init(_ page: OCRPage) {
        width = Int(page.width.rounded())
        height = Int(page.height.rounded())
        lines = page.lines.map { line in
            [line.text, String(Int(line.x.rounded())), String(Int(line.y.rounded())),
             line.bubble != nil ? "text" : (line.divider == true ? "divider" : "other")]
        }.sorted { $0.lexicographicallyPrecedes($1) }
        signature = page.signature
    }
}

private struct OCRLocationAnchor: Codable {
    let tag: String
    let x, y, width, height, role: Int
    let long: Bool

    func atSameLocation(as other: Self) -> Bool {
        tag == other.tag && role == other.role && abs(y - other.y) <= 3 && abs(x - other.x) <= 4 &&
            abs(width - other.width) <= 5 && abs(height - other.height) <= 3
    }

    static func unique(in page: OCRPage, cut: Int) -> [Self] {
        let byText = Dictionary(grouping: page.lines, by: anchorText)
        let keys = byText.compactMap { word, lines -> Self? in
            guard word.count >= 2, lines.count == 1, let line = lines.first, line.confidence >= 0.45,
                  line.y >= 2, line.y + line.height < page.height - 2 else { return nil }
            return Self(tag: HistoryCheckpoint.hashText(word), x: Int(line.x.rounded()),
                        y: Int(centerY(line).rounded()), width: Int(line.width.rounded()),
                        height: Int(line.height.rounded()), role: line.bubble != nil ? 1 : (line.divider == true ? 2 : 0),
                        long: word.count >= 5)
        }.sorted { a, b in
            let da = abs(cut - a.y), db = abs(cut - b.y)
            return da == db ? a.tag < b.tag : da < db
        }
        return Array(keys.filter { $0.y < cut }.prefix(8)) + Array(keys.filter { $0.y > cut }.prefix(8))
    }
}

private struct OCRContinuation: Codable {
    let exact: String
    let width, height: Int
    let anchors: [OCRLocationAnchor]

    static func token(page: OCRPage, window: String, group: String, cut: Int) throws -> String {
        let exact = try HistoryCheckpoint.make(OCRCheckpointView(page), window: window, group: group, cut: cut)
        let record = Self(exact: exact, width: Int(page.width.rounded()), height: Int(page.height.rounded()),
                          anchors: OCRLocationAnchor.unique(in: page, cut: cut))
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        let payload = try encoder.encode(record)
        let binding = try HistoryCheckpoint.make(payload, window: window, group: group, cut: cut)
        return binding + "." + payload.base64EncodedString()
    }

    static func matches(_ saved: HistoryCheckpoint, page: OCRPage, window: String, group: String) throws -> Bool {
        let exact = try HistoryCheckpoint.make(OCRCheckpointView(page), window: window, group: group, cut: saved.cut)
        guard let payload = saved.evidence else { return exact == saved.token }
        guard try HistoryCheckpoint.make(payload, window: window, group: group, cut: saved.cut) == saved.token,
              let record = try? JSONDecoder().decode(Self.self, from: payload),
              record.width == Int(page.width.rounded()), record.height == Int(page.height.rounded()) else { return false }
        if record.exact == exact { return true }

        // An avatar, hover state or scrollbar can change without the chat
        // moving. Confirm the same text above and below the same gap instead.
        let cut = saved.cut, rows = ocrPositionedRows(page)
        guard rows.contains(where: { $0.bottom + 2 < Double(cut) }),
              rows.contains(where: { $0.y - 2 > Double(cut) }),
              !rows.contains(where: { $0.y - 2 <= Double(cut) && $0.bottom + 2 >= Double(cut) }) else { return false }
        let current = Dictionary(uniqueKeysWithValues: OCRLocationAnchor.unique(in: page, cut: cut).map { ($0.tag, $0) })
        let shared = record.anchors.compactMap { prior in current[prior.tag].map { (prior, $0) } }
        // A distinctive word reappearing elsewhere in the viewport contradicts
        // the alignment, even when a few other short words happen to line up.
        guard shared.allSatisfy({ abs($0.0.y - $0.1.y) <= 3 }) else { return false }
        let matches = shared.filter { $0.0.atSameLocation(as: $0.1) }.map { $0.0 }
        guard let upper = matches.filter({ $0.y < cut }).map(\.y).min(),
              let lower = matches.filter({ $0.y > cut }).map(\.y).max(),
              lower - upper >= 18, matches.contains(where: { $0.role == 1 }) else { return false }
        var baselines: [Int] = []
        for y in matches.map(\.y).sorted() where baselines.last.map({ y - $0 > 6 }) ?? true { baselines.append(y) }
        return (baselines.count >= 3 && matches.contains(where: { $0.long })) ||
            (matches.filter { $0.long && $0.role != 0 }.count >= 2)
    }
}

private func scan(_ source: OCRSource, request: HistoryRequest) throws -> ResultData {
    let deadline = ProcessInfo.processInfo.systemUptime + 155
    var visible = try source.page()
    var note = ""
    if let saved = request.checkpoint {
        guard saved.cut > 0, Double(saved.cut) < visible.height,
              try OCRContinuation.matches(saved, page: visible, window: source.checkpointWindow, group: request.group) else {
            return ResultData(status: "history_checkpoint_changed")
        }
    } else if request.fromCurrent {
        note = "本段从微信当前阅读位置接续。"
    } else {
        var stable = false
        for _ in 0..<4 {
            if visible.atBottom == true { break }
            if try !source.scroll(bottom: true) { break }
            pause(0.23)
            var latest = try source.page()
            if unchanged(visible, latest), latest.atBottom != true {
                pause(0.55)
                latest = try source.page()
            }
            stable = unchanged(visible, latest)
            visible = latest
            if stable { break }
        }
        if visible.atBottom != true {
            note = stable ? "已向下定位到画面稳定处，无法独立确认这是群内最新一页。" :
                "无法确认已到最新一页。需要核对最近消息时，请先在群里滑到底部。"
        }
    }
    let initialHeight = visible.height
    var timeline = Timeline(visible), progress = 0

    func retainedRows(_ positioned: [OCRPositionedRow], from lower: Int = 0) -> [Row] {
        let upper = request.checkpoint.map { Double($0.cut) + timeline.page.height - initialHeight }
        let count = upper.map { y in positioned.prefix(while: { $0.y < y }).count } ?? positioned.count
        let start = positioned.prefix(while: { $0.y < Double(lower) && lower > 0 }).count
        return batchRows(positioned.map(\.row), from: start, omittingLast: positioned.count - count)
    }
    func result(_ rows: [Row], _ reason: String, stop: HistoryStop, more: Bool = false) -> ResultData {
        let reachedAll = request.scope.isAll && stop == .top
        return ResultData(rows: rows, partial: !note.isEmpty || (!reachedAll && !reason.isEmpty),
                          reason: note + reason, can_continue: more, stop_reason: stop)
    }
    func fromStartDate(_ rows: [Row]) -> ResultData? {
        guard let index = request.scope.crossedBoundary(in: rows) else { return nil }
        return ResultData(rows: Array(rows[index...]), partial: !note.isEmpty,
                          reason: "已翻到早于所选起始日期的聊天记录。" + note, stop_reason: .dateBoundary)
    }
    func chunk(_ positioned: [OCRPositionedRow], forced: Bool) throws -> ResultData? {
        let message = "本段已达到翻读上限。"
        if request.scope.isAll, progress > 0, let cut = batchCut(in: visible, stitched: positioned) {
            let rows = retainedRows(positioned, from: cut)
            let token = try OCRContinuation.token(page: visible, window: source.checkpointWindow,
                                                  group: request.group, cut: cut)
            return ResultData(rows: rows, partial: true, reason: note + message, can_continue: true,
                              stop_reason: .batchLimit, checkpoint: token, coverage_note: note.isEmpty ? nil : note)
        }
        guard forced else { return nil }
        let status: HistoryStop = request.scope.isAll ? .interrupted : .batchLimit
        return result(retainedRows(positioned), message + "可保留微信当前位置继续补读。", stop: status, more: true)
    }
    while true {
        let positioned = ocrPositionedRows(timeline.page)
        let rows = retainedRows(positioned)
        if let finished = fromStartDate(rows) { return finished }
        if visible.atTop == true { return result(rows, "已到微信当前可加载记录的开头。", stop: .top) }
        let forced = progress >= 100 || ProcessInfo.processInfo.systemUptime >= deadline || timeline.page.lines.count > 3200 ||
            timeline.page.lines.reduce(0, { $0 + $1.text.utf8.count }) > 3_000_000
        if forced || (request.scope.isAll && progress >= 20) {
            if let batch = try chunk(positioned, forced: forced) { return batch }
        }
        let older: OCRPage
        do {
            guard try source.scroll(bottom: false) else {
                return result(rows, source.scrollIssue + "未能向目标群窗口翻页。可从当前位置继续。", stop: .interrupted, more: true)
            }
            pause(0.24)
            var capture = try source.page()
            if unchanged(capture, visible) {
                pause(0.55)
                capture = try source.page()
            }
            older = capture
        } catch {
            guard request.scope.isAll else { throw error }
            return result(rows, "群窗口发生变化或本机读取中断，已保留此前确认的消息。", stop: .interrupted, more: true)
        }
        if unchanged(older, visible) {
            if older.atTop == true { return result(rows, "已到微信当前可加载记录的开头。", stop: .top) }
            let stalled = rows.isEmpty ? "画面中没有识别出聊天文字，继续向上翻页后也没有检测到可辨认的变化。" :
                "继续向上翻页后，微信画面没有变化。可能已经到达可加载记录的开头。"
            return result(rows, stalled, stop: .stalled, more: true)
        }
        if positioned.isEmpty && request.checkpoint == nil {
            if !note.contains("无可辨认文字") { note += "部分画面无可辨认文字。" }
            timeline = Timeline(older)
        } else if !timeline.prepend(older) {
            return result(rows, "两页之间缺少能确认重叠的内容。本批保留到上一页，可从当前位置继续。",
                          stop: .overlapGap, more: true)
        }
        visible = older
        progress += 1
    }
}

@main
struct OCRHistoryReader {
    static func run() -> ResultData {
        let args = CommandLine.arguments
        #if !OCR_FIXTURE
        if args.count == 3, args[2] == "--check-window", !args[1].isEmpty {
            guard #available(macOS 14.0, *) else { return ResultData(status: "ocr_os_unsupported") }
            do {
                let kind = try CaptureSession(group: args[1]).verifyWindowOnly()
                return ResultData(reason: "已定位「" + args[1] + "」的" + kind + "。可以点「开始补读」。")
            } catch let failure as CaptureFailure { return ResultData(status: failure.status) }
            catch { return ResultData(status: "ocr_read_failed") }
        }
        #endif
        guard let request = HistoryRequest(args) else { return ResultData(status: "invalid_request") }
        do {
            #if OCR_FIXTURE
            let input = try JSONDecoder().decode(FixtureInput.self, from: FileHandle.standardInput.readDataToEndOfFile())
            return try scan(FixtureSource(input), request: request)
            #else
            guard #available(macOS 14.0, *) else { return ResultData(status: "ocr_os_unsupported") }
            return try scan(CaptureSession(group: request.group, continuing: request.checkpoint != nil), request: request)
            #endif
        } catch {
            #if !OCR_FIXTURE
            if let failure = error as? CaptureFailure { return ResultData(status: failure.status) }
            #endif
            return ResultData(status: "ocr_read_failed")
        }
    }

    static func main() throws {
        FileHandle.standardOutput.write(try JSONEncoder().encode(run()))
        FileHandle.standardOutput.write(Data([10]))
    }
}
