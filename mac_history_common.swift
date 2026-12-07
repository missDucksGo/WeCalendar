import Foundation
import CryptoKit

struct Row: Codable, Equatable {
    let kind: String
    let text: String
}

enum HistoryStop: String, Encodable {
    case top, stalled, interrupted
    case batchLimit = "batch_limit"
    case overlapGap = "overlap_gap"
    case dateBoundary = "date_boundary"
}

struct ResultData: Encodable {
    var status = "ok"
    var rows: [Row] = []
    var partial = false
    var reason = ""
    var can_continue = false
    var stop_reason: HistoryStop?
    var checkpoint: String?
    var coverage_note: String?
}

func trimmed(_ value: String) -> String {
    value.trimmingCharacters(in: .whitespacesAndNewlines)
}

// A full-history read uses no calendar date as a substitute for the beginning
// of the chat. Keep dated reads available to older dashboard clients.
enum HistoryScope {
    case all
    case since(DateRange)

    init?(_ argument: String) {
        if argument == "--all" { self = .all }
        else if let range = DateRange(since: argument) { self = .since(range) }
        else { return nil }
    }

    func crossedBoundary(in rows: [Row]) -> Int? {
        if case let .since(range) = self { return range.crossedBoundary(in: rows) }
        return nil
    }

    var isAll: Bool {
        if case .all = self { return true }
        return false
    }
}

// The token contains a seam and a digest only. Recompute it from the same
// native window and viewport before moving anything on a continuation.
struct HistoryCheckpoint {
    let cut: Int
    let token: String
    let evidence: Data?

    init?(_ token: String) {
        guard token.utf8.count <= 12_000 else { return nil }
        let parts = token.split(separator: ".", omittingEmptySubsequences: false)
        guard (2...3).contains(parts.count), let cut = Int(parts[0]), (0...100_000).contains(cut),
              parts[1].count == 64, parts[1].allSatisfy({ $0.isHexDigit }) else { return nil }
        if parts.count == 3 {
            guard let data = Data(base64Encoded: String(parts[2])), data.count <= 8000 else { return nil }
            evidence = data
        } else { evidence = nil }
        self.cut = cut
        self.token = parts[..<2].joined(separator: ".")
    }

    static func hashText(_ text: String) -> String {
        SHA256.hash(data: Data(text.utf8)).prefix(12).map { String(format: "%02x", $0) }.joined()
    }

    static func make<T: Encodable>(_ viewport: T, window: String, group: String, cut: Int) throws -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = .sortedKeys
        var hash = SHA256()
        hash.update(data: try encoder.encode([window, group, String(cut)]))
        hash.update(data: try encoder.encode(viewport))
        return String(cut) + "." + hash.finalize().map { String(format: "%02x", $0) }.joined()
    }
}

struct HistoryRequest {
    let group: String
    let scope: HistoryScope
    let fromCurrent: Bool
    let checkpoint: HistoryCheckpoint?

    init?(_ args: [String]) {
        guard (3...5).contains(args.count), !args[1].isEmpty,
              let scope = HistoryScope(args[2]), args.count == 3 || args[3] == "current" else { return nil }
        if args.count == 5 {
            guard scope.isAll, let saved = HistoryCheckpoint(args[4]) else { return nil }
            checkpoint = saved
        } else { checkpoint = nil }
        self.scope = scope
        group = args[1]
        fromCurrent = args.count >= 4
    }
}

// A section can start after its date divider. Keep the preceding divider
// context without duplicating any message when the next batch resumes.
func batchRows(_ rows: [Row], from start: Int, omittingLast tail: Int) -> [Row] {
    let end = rows.count - tail
    guard start >= 0, start < end else { return [] }
    var result = Array(rows[start..<end])
    if start > 0, result.first(where: { $0.kind != "media" })?.kind == "text" {
        result.insert(contentsOf: rows[..<start].filter { $0.kind == "time" }, at: 0)
    }
    return result
}

// All comparisons are local civil dates, using a single reference day for the scan.
struct DateRange {
    let since: Date
    let today: Date
    let calendar: Calendar

    init?(since raw: String, now: Date = Date()) {
        var cal = Calendar(identifier: .gregorian)
        cal.timeZone = .current
        let parts = raw.split(separator: "-", omittingEmptySubsequences: false)
        guard raw.range(of: #"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"#, options: .regularExpression) != nil,
              parts.count == 3, let y = Int(parts[0]), let m = Int(parts[1]), let d = Int(parts[2]),
              let start = Self.date(y, m, d, cal) else { return nil }
        let reference = cal.startOfDay(for: now)
        guard start <= reference else { return nil }
        calendar = cal
        today = reference
        since = start
    }

    private static func date(_ y: Int, _ m: Int, _ d: Int, _ cal: Calendar) -> Date? {
        guard y >= 1, let day = cal.date(from: DateComponents(year: y, month: m, day: d)) else { return nil }
        let parts = cal.dateComponents([.year, .month, .day], from: day)
        guard parts.year == y, parts.month == m, parts.day == d else { return nil }
        return day
    }

    private static let weekdays = [
        ["周日","周天","星期日","星期天","礼拜日","礼拜天","sunday","sun"],
        ["周一","星期一","礼拜一","monday","mon"], ["周二","星期二","礼拜二","tuesday","tue"],
        ["周三","星期三","礼拜三","wednesday","wed"], ["周四","星期四","礼拜四","thursday","thu"],
        ["周五","星期五","礼拜五","friday","fri"], ["周六","星期六","礼拜六","saturday","sat"]
    ]

    func dividerDay(_ row: Row) -> Date? {
        guard row.kind == "time", !row.text.isEmpty else { return nil }
        var label = row.text.precomposedStringWithCompatibilityMapping.lowercased()
            .replacingOccurrences(of: "週", with: "周").replacingOccurrences(of: "禮拜", with: "礼拜")
            .replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
        label = trimmed(label)
        let clock = #"(?<![0-9])(?:(?:上午|下午|早上|凌晨|中午|晚上|am|pm)\s*)?(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\s*(?:am|pm)?$"#
        if let suffix = label.range(of: clock, options: .regularExpression) {
            label = String(label[..<suffix.lowerBound]).trimmingCharacters(in: CharacterSet(charactersIn: " ,"))
            if label.hasSuffix("t") { label.removeLast() }
        }
        if let offset = ["今天":0, "今日":0, "today":0, "昨天":1, "昨日":1, "yesterday":1, "前天":2][label] {
            return calendar.date(byAdding: .day, value: -offset, to: today)
        }
        if let weekday = Self.weekdays.firstIndex(where: { $0.contains(label) }) {
            let back = (calendar.component(.weekday, from: today) - 1 - weekday + 7) % 7
            return back == 0 ? nil : calendar.date(byAdding: .day, value: -back, to: today)
        }
        var weekdayCheck: Int?
        if let suffix = label.range(of: #"\s*\(?(?:周|星期|礼拜)[一二三四五六日天]\)?$"#, options: .regularExpression) {
            let word = String(label[suffix]).trimmingCharacters(in: CharacterSet(charactersIn: " ()"))
            weekdayCheck = Self.weekdays.firstIndex { $0.contains(word) }
            label = trimmed(String(label[..<suffix.lowerBound]))
        }
        let chinese = #"^(?:[0-9]{4}年)?[0-9]{1,2}月[0-9]{1,2}[日号號]?$"#
        let numeric = #"^(?:[0-9]{4}[-/.])?[0-9]{1,2}[-/.][0-9]{1,2}$"#
        guard label.range(of: chinese, options: .regularExpression) != nil ||
                label.range(of: numeric, options: .regularExpression) != nil else { return nil }
        let numbers = label.split(whereSeparator: { !$0.isNumber }).compactMap { Int($0) }
        guard numbers.count == 2 || numbers.count == 3 else { return nil }
        let month = numbers[numbers.count - 2], day = numbers[numbers.count - 1]
        let current = calendar.dateComponents([.year, .month, .day], from: today)
        var year = numbers.count == 3 ? numbers[0] : current.year!
        if numbers.count == 2, (month, day) > (current.month!, current.day!) { year -= 1 }
        guard let date = Self.date(year, month, day, calendar), date <= today,
              weekdayCheck == nil || calendar.component(.weekday, from: date) - 1 == weekdayCheck else { return nil }
        return date
    }

    // Return the last confirmed divider *before* the requested day. Retain
    // that divider as context for Python's per-message date/time inference.
    func crossedBoundary(in rows: [Row]) -> Int? {
        var lastDate: Date?, before: Int?
        for (index, row) in rows.enumerated() {
            guard let day = dividerDay(row) else { continue }
            if let lastDate, day < lastDate { return nil }
            lastDate = day
            if day < since { before = index }
        }
        return before
    }
}
