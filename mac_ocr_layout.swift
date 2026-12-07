import Foundation

// All positions are logical points relative to the chat message area, with the
// origin at its upper left. The capture layer isolates window chrome and drafts.
struct OCRLine: Codable {
    let text: String
    let x, y, width, height, confidence: Double
    var bubble: Int? = nil
    var divider: Bool? = nil
}

struct OCRPage: Codable {
    let lines: [OCRLine]
    let width, height: Double
    var atBottom: Bool? = nil
    var atTop: Bool? = nil
    var signature: OCRScrollSignature? = nil
}

// Two 64-bit masks describe where a scanline becomes lighter or darker vertically.
// Discarding the grayscale values keeps each fingerprint compact and ignores flat
// backgrounds. Stationary sidebars, scrollbars and window borders are cropped out.
struct OCRScrollSignature: Codable {
    private struct Edges: Codable {
        var light: UInt64 = 0
        var dark: UInt64 = 0

        var count: Int { light.nonzeroBitCount + dark.nonzeroBitCount }
        func matches(_ other: Edges) -> Int {
            (light & other.light).nonzeroBitCount + (dark & other.dark).nonzeroBitCount
        }
    }

    private let lines: [Edges]
    private let height: Double
    private let columns: Int

    init(grayscale: [UInt8], columns: Int, rows: Int, height: Double) {
        self.height = height
        self.columns = columns
        guard (32...512).contains(columns), (32...2048).contains(rows),
              height > 0, height.isFinite, grayscale.count == columns * rows else {
            lines = []
            return
        }
        var edges = Array(repeating: Edges(), count: rows)
        let count = min(64, columns - 4)
        for y in 2..<(rows - 2) {
            for n in 0..<count {
                let x = 2 + n * (columns - 5) / (count - 1)
                let delta = Int(grayscale[(y + 1) * columns + x]) - Int(grayscale[(y - 1) * columns + x])
                let bit = UInt64(1) << n
                if delta >= 7 { edges[y].light |= bit }
                if delta <= -7 { edges[y].dark |= bit }
            }
            // A solid line across the pane usually belongs to the window chrome.
            if max(edges[y].light.nonzeroBitCount, edges[y].dark.nonzeroBitCount) > count * 7 / 8 {
                edges[y] = Edges()
            }
        }
        lines = edges
    }

    // The recent viewport's top moves down by this many points in the older page.
    // Comparing in both directions counts emerging/disappearing features as errors.
    func confirmedOffset(fromRecent recent: Self) -> Double? {
        guard let offset = matchingOffset(from: recent), offset > 4 else { return nil }
        return offset
    }

    func looksUnchanged(from previous: Self) -> Bool {
        guard let offset = matchingOffset(from: previous) else { return false }
        return offset == 0
    }

    private func matchingOffset(from recent: Self) -> Double? {
        let rows = lines.count
        guard rows >= 32, rows == recent.lines.count, columns == recent.columns,
              abs(height - recent.height) <= 1 else { return nil }
        let step = height / Double(rows)
        let limit = min(rows * 3 / 4, rows - 24)
        var scores = Array(repeating: 0.0, count: limit + 1)
        for offset in 0...limit {
            var exact = 0, close = 0, total = 0, supportedRows = 0
            var first = rows, last = 0, covered: UInt64 = 0
            for y in 3..<(rows - offset - 3) {
                let z = y + offset, a = lines[z], b = recent.lines[y]
                total += a.count + b.count
                let same = a.matches(b)
                exact += same
                // Half-sample scrolls move some antialiased strokes into the
                // neighboring row. Require substantial exact evidence as well.
                let bNear = Edges(light: recent.lines[y-1].light | b.light | recent.lines[y+1].light,
                                  dark: recent.lines[y-1].dark | b.dark | recent.lines[y+1].dark)
                let aNear = Edges(light: lines[z-1].light | a.light | lines[z+1].light,
                                  dark: lines[z-1].dark | a.dark | lines[z+1].dark)
                close += a.matches(bNear) + b.matches(aNear)
                if same >= 2 {
                    first = min(first, y)
                    last = y
                    supportedRows += 1
                    covered |= (a.light & b.light) | (a.dark & b.dark)
                }
            }
            guard exact >= 72, supportedRows >= 10, covered.nonzeroBitCount >= 8,
                  Double(last - first) * step >= 26 else { continue }
            scores[offset] = (Double(exact) + 0.5 * Double(close)) / Double(total)
        }
        guard let best = scores.indices.max(by: { scores[$0] < scores[$1] }),
              scores[best] >= 0.78 else { return nil }
        let alternative = scores.indices.filter { abs($0 - best) > 2 }.map { scores[$0] }.max() ?? 0
        guard scores[best] - alternative >= 0.10 else { return nil }
        return Double(best) * step
    }
}

private struct OCRBand {
    let first: OCRLine
    var parts: [OCRLine]

    // Vision can return the number, date or punctuation as a separate observation.
    // Bounds overlap sufficiently on the same baseline, even with smaller glyphs.
    func sharesBaseline(with line: OCRLine) -> Bool {
        let overlap = min(first.y + first.height, line.y + line.height) - max(first.y, line.y)
        let centers = abs((first.y + first.height / 2) - (line.y + line.height / 2))
        return overlap >= 0.55 * min(first.height, line.height) && centers <= max(first.height, line.height) * 0.48
    }

    var left: Double { parts.map(\.x).min()! }
    var right: Double { parts.map { $0.x + $0.width }.max()! }

    func joined() -> String {
        var result = ""
        var previous: OCRLine?
        for part in parts.sorted(by: { $0.x < $1.x }) {
            let text = part.text.trimmingCharacters(in: .whitespacesAndNewlines)
            if let previous, let last = result.last, let next = text.first {
                let gap = part.x - (previous.x + previous.width)
                let asciiWords = last.isASCII && next.isASCII && (last.isLetter || last.isNumber) && (next.isLetter || next.isNumber)
                if asciiWords || gap > max(7, part.height * 0.7) { result += " " }
            }
            result += text
            previous = part
        }
        return result
    }
}

private func bands(_ lines: [OCRLine]) -> [OCRBand] {
    var result = [OCRBand]()
    for line in lines.sorted(by: { $0.y == $1.y ? $0.x < $1.x : $0.y < $1.y }) {
        if let last = result.indices.last, result[last].sharesBaseline(with: line) {
            result[last].parts.append(line)
        } else {
            result.append(OCRBand(first: line, parts: [line]))
        }
    }
    return result
}

private func normalizedTime(_ raw: String) -> String {
    // Normalize only typography. Substituting a guessed digit could change both
    // the day assigned to messages and where the automatic scanner stops.
    raw.precomposedStringWithCompatibilityMapping
        .replacingOccurrences(of: #"(?<=\p{Han})\s+(?=\p{Han})"#, with: "", options: .regularExpression)
        .replacingOccurrences(of: #"\s*([:/.年月日号號])\s*"#, with: "$1", options: .regularExpression)
        .replacingOccurrences(of: #"(?<=\d)\s*-\s*(?=\d)"#, with: "-", options: .regularExpression)
        .replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
        .trimmingCharacters(in: .whitespacesAndNewlines)
}

// The stable colour-region ID is shared by all lines inside one bubble. A
// centred standalone date *inside* a bubble therefore stays in the message.
struct OCRPositionedRow {
    let y, bottom, x: Double
    let row: Row
}

func ocrPositionedRows(_ page: OCRPage) -> [OCRPositionedRow] {
    let visible = page.lines.filter {
        $0.width > 0 && $0.height > 0 && $0.y < page.height && $0.y + $0.height > 0 &&
        $0.x < page.width && $0.x + $0.width > 0 && !$0.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
    var bubbles = [Int: [OCRLine]](), canvas = [OCRLine]()
    for line in visible {
        if let id = line.bubble { bubbles[id, default: []].append(line) }
        else { canvas.append(line) }
    }
    var rows = [OCRPositionedRow]()
    for lines in bubbles.values {
        let linesByHeight = bands(lines)
        guard let first = linesByHeight.first else { continue }
        let text = linesByHeight.map { $0.joined() }.joined(separator: "\n")
        let bottom = lines.map { $0.y + $0.height }.max() ?? first.first.y
        rows.append(OCRPositionedRow(y: first.first.y, bottom: bottom, x: first.left,
                                     row: Row(kind: "text", text: text)))
    }

    let center = page.width / 2
    let tolerance = min(30, max(13, page.width * 0.04))
    for band in bands(canvas) {
        // Stay away from the left and right nickname/portrait columns, even
        // when an unrelated name happens to align horizontally with a timestamp.
        let centerParts = band.parts.filter {
            abs($0.x + $0.width / 2 - center) <= min(145, page.width * 0.24)
        }
        guard let first = centerParts.first else { continue }
        let candidate = OCRBand(first: first, parts: centerParts)
        guard abs((candidate.left + candidate.right) / 2 - center) <= tolerance else { continue }
        let label = centerParts.sorted { $0.x < $1.x }.map(\.text).joined(separator: " ")
        let text = normalizedTime(label)
        let reliable = centerParts.allSatisfy { $0.divider == true && $0.confidence >= 0.5 }
        let bottom = centerParts.reduce(first.y) { max($0, $1.y + $1.height) }
        if reliable {
            // The shared date parser decides which full labels are real dates.
            // Other system notices act as barriers to inheriting an old stamp.
            rows.append(OCRPositionedRow(y: first.y, bottom: bottom, x: candidate.left, row: Row(kind: "time", text: text)))
        } else if centerParts.contains(where: { $0.divider != false }) &&
                    text.range(of: #"[0-9昨今前周週星期月日]|today|yesterday|day|mon|tue|wed|thu|fri|sat|sun"#,
                               options: [.regularExpression, .caseInsensitive]) != nil {
            rows.append(OCRPositionedRow(y: first.y, bottom: bottom, x: candidate.left, row: Row(kind: "time", text: "")))
        }
    }
    return rows.sorted { $0.y == $1.y ? $0.x < $1.x : $0.y < $1.y }
}

func ocrRows(_ page: OCRPage) -> [Row] {
    ocrPositionedRows(page).map(\.row)
}
