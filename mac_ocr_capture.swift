import AppKit
import ApplicationServices
import CoreImage
import ScreenCaptureKit
import Vision

struct CaptureFailure: Error {
    let status: String
    init(_ status: String) { self.status = status }
}

private let wechatBundle = "com.tencent.xinWeChat"
private let mainTitles: Set<String> = ["微信", "WeChat", "Weixin"]

private func matchesGroup(_ title: String, _ group: String) -> Bool {
    if title == group { return true }
    guard title.hasPrefix(group) else { return false }
    let suffix = String(title.dropFirst(group.count))
    return suffix.range(of: #"^\s*(?:\([0-9]+\)|（[0-9]+）)$"#, options: .regularExpression) != nil
}

// ScreenCaptureKit delivers on a private queue. The CLI drives the page scanner synchronously.
private func receive<T>(_ request: (@escaping (T?, Error?) -> Void) -> Void) throws -> T {
    let finished = DispatchSemaphore(value: 0)
    var outcome: Result<T, Error>?
    request { value, error in
        if let value { outcome = .success(value) }
        else { outcome = .failure(error ?? CaptureFailure("ocr_capture_failed")) }
        finished.signal()
    }
    guard finished.wait(timeout: .now() + 8) == .success, let outcome else { throw CaptureFailure("ocr_capture_failed") }
    do { return try outcome.get() }
    catch {
        if !CGPreflightScreenCaptureAccess() { throw CaptureFailure("screen_recording_denied") }
        throw CaptureFailure("ocr_capture_failed")
    }
}

private func axValue(_ element: AXUIElement, _ attribute: CFString) -> CFTypeRef? {
    var result: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, attribute, &result) == .success ? result : nil
}

private func axFrame(_ window: AXUIElement) -> CGRect? {
    guard let p = axValue(window, kAXPositionAttribute as CFString), CFGetTypeID(p) == AXValueGetTypeID(),
          let s = axValue(window, kAXSizeAttribute as CFString), CFGetTypeID(s) == AXValueGetTypeID() else { return nil }
    var origin = CGPoint.zero, size = CGSize.zero
    guard AXValueGetValue(p as! AXValue, .cgPoint, &origin), AXValueGetValue(s as! AXValue, .cgSize, &size) else { return nil }
    return CGRect(origin: origin, size: size)
}

private func sameFrame(_ a: CGRect, _ b: CGRect) -> Bool {
    abs(a.minX - b.minX) <= 2 && abs(a.minY - b.minY) <= 2 &&
        abs(a.width - b.width) <= 2 && abs(a.height - b.height) <= 2
}

// The capture and WindowServer IDs refer to the same surface. AX also supplies
// a title on renderers which omit a window name from the capture metadata.
struct OCRWindowMetadata {
    let frame: CGRect
    let layer: Int
    let screenTitle: String
    let serverTitle: String
}

struct OCRAXMetadata {
    let frame: CGRect
    let title: String
}

struct OCRWindowBinding {
    let screenIndex: Int
    let axIndex: Int
    let shared: Bool
}

private func matchesRole(_ title: String, group: String, shared: Bool) -> Bool {
    shared ? mainTitles.contains(title) : !mainTitles.contains(title) && matchesGroup(title, group)
}

func bindOCRWindow(_ windows: [OCRWindowMetadata], ax: [OCRAXMetadata], group: String) throws -> OCRWindowBinding {
    for shared in [false, true] {
        let matches: (String) -> Bool = { matchesRole($0, group: group, shared: shared) }
        let candidates = windows.indices.filter { i in
            let w = windows[i]
            let names = [w.screenTitle, w.serverTitle].filter { !$0.isEmpty }
            return names.allSatisfy(matches) && (!names.isEmpty || ax.contains {
                sameFrame(w.frame, $0.frame) && matches($0.title)
            })
        }
        guard candidates.count <= 1 else { throw CaptureFailure("ambiguous_chat") }
        guard let i = candidates.first else { continue }
        let w = windows[i]
        let peers = ax.indices.filter { sameFrame(ax[$0].frame, w.frame) }
        let named = peers.filter { matches(ax[$0].title) }
        guard named.count <= 1 else { throw CaptureFailure("ambiguous_chat") }
        let candidateAX = named.first ?? (peers.count == 1 && ax[peers[0]].title.isEmpty ? peers[0] : nil)
        guard let j = candidateAX else { throw CaptureFailure("ocr_scroll_window_unverified") }
        // Without a surface title, a unique frame is the link from AX to the capture ID.
        if w.serverTitle.isEmpty || named.isEmpty {
            guard windows.filter({ sameFrame($0.frame, w.frame) }).count == 1, peers.count == 1 else {
                throw CaptureFailure("ambiguous_chat")
            }
        }
        // Subsequent checks use the current WindowServer and AX titles. A stale
        // capture-time title alone cannot establish the conversation on each page.
        if w.serverTitle.isEmpty && named.isEmpty { throw CaptureFailure("ocr_window_missing") }
        // A pinned chat can have a nonzero layer. Require its independent AX name.
        if w.layer != 0 && named.isEmpty { throw CaptureFailure("ocr_window_missing") }
        return OCRWindowBinding(screenIndex: i, axIndex: j, shared: shared)
    }
    throw CaptureFailure("ocr_window_missing")
}

private func appWindow(_ app: AXUIElement, _ attribute: CFString) -> AXUIElement? {
    guard let object = axValue(app, attribute), CFGetTypeID(object) == AXUIElementGetTypeID() else { return nil }
    return (object as! AXUIElement)
}

private func appWindows(_ app: AXUIElement) -> [AXUIElement] {
    var windows = axValue(app, kAXWindowsAttribute as CFString) as? [AXUIElement] ?? []
    for key in [kAXMainWindowAttribute, kAXFocusedWindowAttribute] {
        guard let window = appWindow(app, key as CFString) else { continue }
        if !windows.contains(where: { CFEqual($0, window) }) { windows.append(window) }
    }
    return windows
}

private func liveAXWindows(_ app: AXUIElement) -> [(element: AXUIElement, meta: OCRAXMetadata)] {
    appWindows(app).compactMap { w in
        guard let frame = axFrame(w), axValue(w, kAXMinimizedAttribute as CFString) as? Bool != true else { return nil }
        return (w, OCRAXMetadata(frame: frame, title: axValue(w, kAXTitleAttribute as CFString) as? String ?? ""))
    }
}

func ocrRecoveryWindow(titles: [String], mainIndex: Int?, group: String) throws -> Int {
    let exact = titles.indices.filter { matchesRole(titles[$0], group: group, shared: false) }
    guard exact.count < 2 else { throw CaptureFailure("ambiguous_chat") }
    if let target = exact.first { return target }
    guard let mainIndex, titles.indices.contains(mainIndex), mainTitles.contains(titles[mainIndex]) else {
        throw CaptureFailure("ocr_window_missing")
    }
    return mainIndex
}

// Minimized or hidden windows can still have an AX identity, even when
// ScreenCaptureKit and WindowServer omit them from their on-screen lists.
private func restoreOCRWindow(app: AXUIElement, client: NSRunningApplication, group: String) throws -> AXUIElement {
    let windows = appWindows(app).filter { axValue($0, kAXRoleAttribute as CFString) as? String == kAXWindowRole }
    let titles = windows.map { axValue($0, kAXTitleAttribute as CFString) as? String ?? "" }
    let main = appWindow(app, kAXMainWindowAttribute as CFString)
    let mainIndex = main.flatMap { main in windows.firstIndex { CFEqual($0, main) } }
    let target = windows[try ocrRecoveryWindow(titles: titles, mainIndex: mainIndex, group: group)]
    if client.isHidden { _ = client.unhide() }
    if axValue(target, kAXMinimizedAttribute as CFString) as? Bool == true {
        _ = AXUIElementSetAttributeValue(target, kAXMinimizedAttribute as CFString, kCFBooleanFalse)
    }
    _ = client.activate(options: [])
    _ = AXUIElementPerformAction(target, kAXRaiseAction as CFString)
    return target
}

private struct ServerWindow {
    let id: CGWindowID
    let frame: CGRect
    let title: String
}

private func liveServerWindows(pid: pid_t) -> [ServerWindow] {
    let entries = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    return entries.compactMap { item in
        guard item[kCGWindowOwnerPID as String] as? pid_t == pid,
              let id = item[kCGWindowNumber as String] as? CGWindowID,
              let bounds = item[kCGWindowBounds as String] as? NSDictionary,
              let frame = CGRect(dictionaryRepresentation: bounds), frame.width >= 260, frame.height >= 240 else { return nil }
        return ServerWindow(id: id, frame: frame, title: item[kCGWindowName as String] as? String ?? "")
    }
}

struct TextBox {
    let text: String
    let rect: CGRect  // local logical points, top-left origin
    let confidence: Double
}

private func textBoxes(_ image: CGImage, size: CGSize) throws -> [TextBox] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = true
    do { try VNImageRequestHandler(cgImage: image, orientation: .up).perform([request]) }
    catch { throw CaptureFailure("ocr_recognition_failed") }
    return (request.results ?? []).compactMap { observation in
        guard let candidate = observation.topCandidates(1).first, !candidate.string.isEmpty else { return nil }
        let r = observation.boundingBox
        return TextBox(text: candidate.string,
                       rect: CGRect(x: r.minX * size.width, y: (1 - r.maxY) * size.height,
                                    width: r.width * size.width, height: r.height * size.height),
                       confidence: Double(candidate.confidence))
    }
}

private func crop(_ image: CGImage, to rect: CGRect, size: CGSize) throws -> CGImage {
    let sx = CGFloat(image.width) / size.width, sy = CGFloat(image.height) / size.height
    let pixelRect = CGRect(x: rect.minX * sx, y: rect.minY * sy,
                           width: rect.width * sx, height: rect.height * sy).integral
    guard let clipped = image.cropping(to: pixelRect) else { throw CaptureFailure("ocr_layout_unavailable") }
    return clipped
}

// Locate the upper edge of the composer across the conversation pane. This also
// excludes an unsent draft when the composer has been dragged to an unusual height.
private func messageArea(_ image: CGImage, size: CGSize, left: CGFloat, headerBottom: CGFloat) throws -> CGRect {
    let width = Int(size.width.rounded()), height = Int(size.height.rounded())
    guard width > 200, height > 200, width <= 9000, height <= 9000, width * height < 24_000_000,
          let thumbnail = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                    bytesPerRow: width, space: CGColorSpaceCreateDeviceGray(),
                                    bitmapInfo: CGImageAlphaInfo.none.rawValue) else { throw CaptureFailure("ocr_layout_unavailable") }
    thumbnail.interpolationQuality = .medium
    thumbnail.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
    guard let pixels = thumbnail.data?.assumingMemoryBound(to: UInt8.self) else { throw CaptureFailure("ocr_layout_unavailable") }
    let x0 = Int(left.rounded(.up)), w = width - x0
    guard w > 185 else { throw CaptureFailure("ocr_layout_unavailable") }
    // Sample through the centre 88% of the pane, clear of avatars and rounded corners.
    let xs = (0..<45).map { x0 + Int(Double(w) * (0.06 + 0.88 * Double($0) / 44)) }
    func isRule(_ y: Int) -> Bool {
        var lighter = 0, darker = 0
        for x in xs {
            let mid = Int(pixels[y*width+x])
            let above = mid - Int(pixels[(y-2)*width+x]), below = mid - Int(pixels[(y+2)*width+x])
            if above >= 3 || below >= 3 { lighter += 1 }
            if above <= -3 || below <= -3 { darker += 1 }
        }
        return max(lighter, darker) >= 42
    }
    // WeChat places the composer (including its bottom toolbar) beneath the last
    // full-width divider. A bubble edge covers a smaller span of the window.
    let start = max(Int(headerBottom) + 82, height / 3)
    let end = height - 64
    guard start < end, let composer = (start..<end).last(where: isRule) else {
        throw CaptureFailure("ocr_layout_unavailable")
    }
    return CGRect(x: left, y: headerBottom, width: size.width - left,
                  height: CGFloat(composer) - headerBottom - 1)
}

// A Vision observation describes a line of glyphs. Connected runs of nearly
// identical background colour identify which lines share a rendered bubble.
// Colours are sampled from the window so the same code handles dark/light modes.
private final class ChatSurface {
    private let raster: CGContext
    private let pixels: UnsafeMutablePointer<UInt8>
    private let w: Int, h: Int
    private let scaleX: CGFloat, scaleY: CGFloat
    private var labels: [Int32]
    private var parts: [(bounds: CGRect, area: Int)] = [(.zero, 0)]
    private var canvas = Set<Int>()

    init?(image: CGImage, size: CGSize) {
        let factor = min(1, 900 / size.width, 800 / size.height)
        let w = max(1, Int(size.width * factor)), h = max(1, Int(size.height * factor))
        guard let ctx = CGContext(data: nil, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.premultipliedLast.rawValue),
              let bytes = ctx.data?.assumingMemoryBound(to: UInt8.self) else { return nil }
        self.w = w; self.h = h
        raster = ctx
        pixels = bytes
        scaleX = CGFloat(w) / size.width
        scaleY = CGFloat(h) / size.height
        labels = Array(repeating: 0, count: w * h)
        ctx.interpolationQuality = .medium
        ctx.draw(image, in: CGRect(x: 0, y: 0, width: w, height: h))
        for column in [2, w - 3] where column >= 0 && column < w {
            for i in [1, 2, 3] {
                let id = component(at: min(h - 1, h * i / 4) * w + column)
                let part = parts[id]
                if part.bounds.width > CGFloat(w) * 0.96 && part.bounds.height > CGFloat(h) * 0.55 {
                    canvas.insert(id)
                }
            }
        }
    }

    private func component(at seed: Int) -> Int {
        if labels[seed] != 0 { return Int(labels[seed]) }
        let id = parts.count, label = Int32(id)
        let p = seed * 4
        let r = Int(pixels[p]), g = Int(pixels[p+1]), b = Int(pixels[p+2])
        var stack = [seed], area = 0, x0 = w, y0 = h, x1 = 0, y1 = 0
        labels[seed] = label
        func visit(_ n: Int) {
            if labels[n] != 0 { return }
            let j = n * 4
            if abs(Int(pixels[j])-r) <= 4 && abs(Int(pixels[j+1])-g) <= 4 && abs(Int(pixels[j+2])-b) <= 4 {
                labels[n] = label
                stack.append(n)
            }
        }
        while let n = stack.popLast() {
            let x = n % w, y = n / w
            x0 = min(x0,x); x1 = max(x1,x); y0 = min(y0,y); y1 = max(y1,y); area += 1
            if x > 0 { visit(n-1) }
            if x+1 < w { visit(n+1) }
            if y > 0 { visit(n-w) }
            if y+1 < h { visit(n+w) }
        }
        parts.append((CGRect(x:x0,y:y0,width:x1-x0+1,height:y1-y0+1),area))
        return id
    }

    func membership(of box: CGRect) -> (bubble: Int?, divider: Bool?) {
        guard !canvas.isEmpty else { return (nil,nil) }
        let r = CGRect(x: box.minX * scaleX, y: box.minY * scaleY,
                       width: box.width * scaleX, height: box.height * scaleY)
        guard r.width >= 3, r.height >= 3 else { return (nil,nil) }
        var votes = [Int:Int]()
        // Samples just inside the bounds and along each text line let the
        // surrounding surface win over strokes, ligatures and antialiasing.
        for dy in [0.05, 0.3, 0.5, 0.72, 0.96] {
            for dx in [0.02, 0.15, 0.32, 0.49, 0.67, 0.84, 0.98] {
                let x = min(w-1, max(0, Int(r.minX + r.width*dx)))
                let y = min(h-1, max(0, Int(r.minY + r.height*dy)))
                votes[component(at: y*w+x), default: 0] += 1
            }
        }
        guard let vote = votes.max(by: { $0.value < $1.value }), vote.value >= 14 else { return (nil,nil) }
        if canvas.contains(vote.key) {
            return (nil, abs(r.midX - CGFloat(w)/2) <= max(12, CGFloat(w)*0.13))
        }
        let part = parts[vote.key], bounds = part.bounds
        guard bounds.width <= CGFloat(w) * 0.94, bounds.width >= r.width*0.92, bounds.height >= r.height*0.85,
              bounds.insetBy(dx:-2,dy:-2).contains(CGPoint(x:r.midX,y:r.midY)),
              CGFloat(part.area) >= bounds.width*bounds.height*0.42,
              bounds.width >= r.width+2 || bounds.height >= r.height+4 else { return (nil,nil) }
        return (vote.key,false)
    }
}

private func hasSidebarEdge(image: CGImage, size: CGSize, before title: CGFloat) -> Bool {
    // Check the local strip only. The main conversation begins at a vertical
    // separator extending from its header down alongside the composition area.
    let start = max(130, title - 40), end = title - 3
    guard end - start >= 6 else { return false }
    let rect = CGRect(x: start, y: 52, width: end-start, height: size.height-64)
    guard rect.height >= 100, let strip = try? crop(image, to: rect, size: size) else { return false }
    let w = Int(rect.width), h = 55
    guard let ctx = CGContext(data:nil, width:w, height:h, bitsPerComponent:8, bytesPerRow:w,
                              space:CGColorSpaceCreateDeviceGray(), bitmapInfo:CGImageAlphaInfo.none.rawValue),
          let color = ctx.data?.assumingMemoryBound(to:UInt8.self) else { return false }
    ctx.draw(strip, in:CGRect(x:0,y:0,width:w,height:h))
    for x in 2..<(w-2) {
        var strong = 0
        for y in 0..<h {
            let i = y*w + x
            let d1 = abs(Int(color[i-2]) - Int(color[i]))
            let d2 = abs(Int(color[i+2]) - Int(color[i]))
            let d3 = abs(Int(color[i-2]) - Int(color[i+2]))
            if max(d1,d2,d3) >= 5 { strong += 1 }
        }
        if strong >= h*4/5 { return true }
    }
    return false
}

struct ChatHeaderReading {
    let rect: CGRect
    let count: String
    let confidence: Double
}

// Window metadata uses the verbatim name. For pixels, accept a whole exact
// name followed by a member count, either in one observation or two adjacent
// observations. Preserve whitespace inside the name so distinct chats stay distinct.
func readChatHeader(_ boxes: [TextBox], group: String) -> ChatHeaderReading? {
    func memberCount(_ suffix: Substring) -> String? {
        let text = suffix.trimmingCharacters(in: .whitespaces)
        guard text.range(of: #"^(?:\([0-9]+\)|（[0-9]+）)$"#, options: .regularExpression) != nil else { return nil }
        return String(text.dropFirst().dropLast())
    }
    var candidates = [ChatHeaderReading]()
    for (i, name) in boxes.enumerated() where name.confidence >= 0.25 && name.text.hasPrefix(group) {
        let suffix = name.text.dropFirst(group.count)
        var parts = [(rect: CGRect, count: String, confidence: Double, suffixIndex: Int)]()
        if let count = memberCount(suffix) {
            parts.append((name.rect, count, name.confidence, i))
        } else if suffix.isEmpty {
            for (j, box) in boxes.enumerated() where j != i && box.confidence >= 0.25 {
                let gap = box.rect.minX - name.rect.maxX
                guard gap >= -1, gap <= min(14, name.rect.height),
                      abs(box.rect.midY - name.rect.midY) <= min(5, name.rect.height / 3),
                      let count = memberCount(box.text[...]) else { continue }
                parts.append((name.rect.union(box.rect), count, min(name.confidence, box.confidence), j))
            }
        }
        for part in parts {
            // Avoid accepting a substring such as the last characters of a
            // longer group that Vision happened to split into two boxes.
            let touchingText = boxes.enumerated().contains { j, other in
                guard j != i, j != part.suffixIndex, abs(other.rect.midY - name.rect.midY) < 5 else { return false }
                let distance = max(part.rect.minX - other.rect.maxX, other.rect.minX - part.rect.maxX)
                return distance < min(8, name.rect.height / 2)
            }
            if !touchingText {
                candidates.append(ChatHeaderReading(rect: part.rect, count: part.count, confidence: part.confidence))
            }
        }
    }
    return candidates.count == 1 ? candidates[0] : nil
}

func corroboratesChatHeader(_ first: ChatHeaderReading, _ second: ChatHeaderReading) -> Bool {
    let overlap = first.rect.intersection(second.rect)
    return first.count == second.count && max(first.confidence, second.confidence) >= 0.45 &&
        !overlap.isNull && overlap.width >= min(first.rect.width, second.rect.width) * 0.8 &&
        overlap.height >= min(first.rect.height, second.rect.height) * 0.6 &&
        abs(first.rect.midX - second.rect.midX) < 6 && abs(first.rect.midY - second.rect.midY) < 5
}

private func scrollSignature(_ body: CGImage, height: CGFloat) -> OCRScrollSignature? {
    let columns = 80, rows = min(1024, Int(ceil(height / 2)))
    guard rows >= 32, let context = CGContext(data: nil, width: columns, height: rows, bitsPerComponent: 8,
                                               bytesPerRow: columns, space: CGColorSpaceCreateDeviceGray(),
                                               bitmapInfo: CGImageAlphaInfo.none.rawValue),
          let pixels = context.data?.assumingMemoryBound(to: UInt8.self) else { return nil }
    context.interpolationQuality = .medium
    context.draw(body, in: CGRect(x: 0, y: 0, width: columns, height: rows))
    let grayscale = Array(UnsafeBufferPointer(start: pixels, count: rows * columns))
    return OCRScrollSignature(grayscale: grayscale, columns: columns, rows: rows, height: height)
}

func recognizeOCRPage(image: CGImage, size: CGSize, left: CGFloat, headerBottom: CGFloat) throws -> OCRPage {
    let body = try messageArea(image, size: size, left: left, headerBottom: headerBottom)
    let clipped = try crop(image, to: body, size: size)
    let boxes = try textBoxes(clipped, size: body.size)
    let surface = ChatSurface(image: clipped, size: body.size)
    return OCRPage(lines: boxes.map {
        let membership = surface?.membership(of: $0.rect)
        return OCRLine(text: $0.text, x: $0.rect.minX, y: $0.rect.minY,
                       width: $0.rect.width, height: $0.rect.height, confidence: $0.confidence,
                       bubble: membership?.bubble, divider: membership?.divider)
    }, width: body.width, height: body.height, signature: scrollSignature(clipped, height: body.height))
}

@available(macOS 14.0, *)
final class CaptureSession {
    private let group: String
    private let client: NSRunningApplication
    private let app: AXUIElement
    private let window: SCWindow
    private let boundAX: AXUIElement
    private let shared: Bool
    var checkpointWindow: String { "ocr/\(client.processIdentifier)/\(window.windowID)" }
    private var scrollRegion: CGRect?
    private var lastFrame: CGRect?
    private(set) var scrollIssue = ""
    private var attemptedFocus = false
    private var originalPointer: CGPoint?
    private var lastScrollPoint: CGPoint?
    private var pointerBeforeWheel: CGPoint?

    init(group: String, continuing: Bool = false) throws {
        guard AXIsProcessTrusted() else { throw CaptureFailure("accessibility_denied") }
        guard CGPreflightScreenCaptureAccess() || CGRequestScreenCaptureAccess() else {
            throw CaptureFailure("screen_recording_denied")
        }
        let clients = NSRunningApplication.runningApplications(withBundleIdentifier: wechatBundle)
        guard let client = clients.first else { throw CaptureFailure("wechat_not_running") }
        guard clients.count == 1 else { throw CaptureFailure("ambiguous_source") }
        self.group = group
        self.client = client
        app = AXUIElementCreateApplication(client.processIdentifier)
        AXUIElementSetMessagingTimeout(app, 0.6)
        // A verified continuation must respect a window the user has since hidden
        // or unfocused. Only a fresh read may restore and raise a chat.
        attemptedFocus = continuing
        let target = try continuing ? Self.visibleWindow(app: app, pid: client.processIdentifier, group: group)
                                    : Self.findWindow(app: app, client: client, group: group)
        window = target.window
        boundAX = target.ax
        shared = target.shared
        if shared {
            // Validate the cropped header before recognizing any chat messages.
            let size = window.frame.size
            _ = try Self.verifiedHeader(in: Self.capture(window, size: size), size: size, group: group)
        }
    }

    private typealias Target = (window: SCWindow, ax: AXUIElement, shared: Bool)

    private static func findWindow(app: AXUIElement, client: NSRunningApplication, group: String) throws -> Target {
        do {
            return try visibleWindow(app: app, pid: client.processIdentifier, group: group)
        } catch let failure as CaptureFailure where failure.status == "ocr_window_missing" {
            let restored = try restoreOCRWindow(app: app, client: client, group: group)
            // Dock animations and Space changes finish asynchronously. Accept
            // the recovered AX object only after it joins both capture lists.
            for delay in [0.12, 0.22, 0.35, 0.5] {
                Thread.sleep(forTimeInterval: delay)
                do {
                    let current = try visibleWindow(app: app, pid: client.processIdentifier, group: group)
                    if CFEqual(current.ax, restored) { return current }
                } catch let pending as CaptureFailure where ["ocr_window_missing", "ocr_scroll_window_unverified"].contains(pending.status) {
                    continue
                }
            }
            throw failure
        }
    }

    private static func visibleWindow(app: AXUIElement, pid: pid_t, group: String) throws -> Target {
        let content: SCShareableContent = try receive {
            SCShareableContent.getExcludingDesktopWindows(true, onScreenWindowsOnly: true, completionHandler: $0)
        }
        let server = liveServerWindows(pid: pid)
        let ax = liveAXWindows(app)
        let candidates = content.windows.compactMap { w -> (SCWindow, OCRWindowMetadata)? in
            guard w.owningApplication?.processID == pid,
                  w.owningApplication?.bundleIdentifier == wechatBundle,
                  let cg = server.first(where: { $0.id == w.windowID }), sameFrame(w.frame, cg.frame) else { return nil }
            return (w, OCRWindowMetadata(frame: cg.frame, layer: w.windowLayer,
                                         screenTitle: w.title ?? "", serverTitle: cg.title))
        }
        let binding = try bindOCRWindow(candidates.map(\.1), ax: ax.map(\.meta), group: group)
        return (candidates[binding.screenIndex].0, ax[binding.axIndex].element, binding.shared)
    }

    private static func capture(_ target: SCWindow, size: CGSize) throws -> CGImage {
        let filter = SCContentFilter(desktopIndependentWindow: target)
        let scale = min(2, max(1, CGFloat(filter.pointPixelScale)))
        let config = SCStreamConfiguration()
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        config.ignoreGlobalClipSingleWindow = true
        if #available(macOS 14.2, *) { config.includeChildWindows = false }
        config.width = max(1, Int((size.width * scale).rounded()))
        config.height = max(1, Int((size.height * scale).rounded()))
        return try receive { SCScreenshotManager.captureImage(contentFilter: filter, configuration: config, completionHandler: $0) }
    }

    private static func headerBand(size: CGSize) throws -> CGRect {
        // Only inspect window chrome, never the first chat row or sidebar conversation titles.
        guard size.width > 400, size.height >= 240 else { throw CaptureFailure("ocr_group_header_unverified") }
        return CGRect(x: 110, y: 0, width: size.width - 110, height: 59)
    }

    private static func verifiedHeader(in image: CGImage, size: CGSize, group: String) throws -> CGRect {
        let band = try headerBand(size: size)
        let headerImage = try crop(image, to: band, size: size)
        let boxes = try textBoxes(headerImage, size: band.size)
        guard let first = readChatHeader(boxes, group: group) else { throw CaptureFailure("ocr_group_header_unverified") }
        let title = first.rect.offsetBy(dx: band.minX, dy: band.minY)
        guard hasSidebarEdge(image: image, size: size, before: title.minX) else { throw CaptureFailure("ocr_group_header_unverified") }
        if first.confidence < 0.55 {
            // Small light-on-dark CJK headings can get a low score even when
            // recognized exactly. Ask Vision to re-read just the header band
            // in reversed contrast and require the same count and location.
            let inverted = CIImage(cgImage: headerImage).applyingFilter("CIColorInvert")
            guard let picture = headerContext.createCGImage(inverted, from: inverted.extent),
                  let second = readChatHeader(try textBoxes(picture, size: band.size), group: group),
                  corroboratesChatHeader(first, second) else { throw CaptureFailure("ocr_group_header_unverified") }
        }
        return title
    }

    private static let headerContext = CIContext(options: [.cacheIntermediates: false])

    private func geometry() throws -> CGRect {
        let server = liveServerWindows(pid: client.processIdentifier)
        guard !client.isTerminated, let entry = server.first(where: { $0.id == window.windowID }),
              entry.title.isEmpty || matchesRole(entry.title, group: group, shared: shared) else {
            throw CaptureFailure("ocr_window_changed")
        }
        let windows = liveAXWindows(app)
        guard let bound = windows.first(where: { CFEqual($0.element, boundAX) }),
              sameFrame(bound.meta.frame, entry.frame),
              bound.meta.title.isEmpty || matchesRole(bound.meta.title, group: group, shared: shared) else {
            throw CaptureFailure("ocr_window_changed")
        }
        if entry.title.isEmpty || bound.meta.title.isEmpty {
            guard !entry.title.isEmpty || !bound.meta.title.isEmpty,
                  server.filter({ sameFrame($0.frame, entry.frame) }).count == 1,
                  windows.filter({ sameFrame($0.meta.frame, entry.frame) }).count == 1 else {
                throw CaptureFailure("ocr_window_changed")
            }
        }
        return entry.frame
    }

    func verifyWindowOnly() throws -> String {
        let frame = try geometry()
        _ = try targetAXWindow(frame)
        if shared {
            let image = try Self.capture(window, size: frame.size)
            _ = try Self.verifiedHeader(in: image, size: frame.size, group: group)
            _ = try geometry()
        }
        return shared ? "微信主窗口中的群聊" : "独立群聊窗口"
    }

    private func sameSize(_ a: CGRect, _ b: CGRect) -> Bool {
        abs(a.width - b.width) <= 2 && abs(a.height - b.height) <= 2
    }

    func page() throws -> OCRPage {
        do { return try readPage() }
        catch let error as CaptureFailure where error.status == "ocr_window_resized" {
            Thread.sleep(forTimeInterval: 0.12)
            return try readPage()
        }
    }

    private func readPage() throws -> OCRPage {
        try autoreleasepool {
            let frame = try geometry(), size = frame.size
            let image = try Self.capture(window, size: size)
            let left: CGFloat, headerBottom: CGFloat
            if shared {
                let title = try Self.verifiedHeader(in: image, size: size, group: group)
                // The title starts inside the chat column. Using its left edge
                // keeps the chat sidebar out even if it has been resized.
                left = title.minX
                headerBottom = max(60, title.maxY + 12)
            } else {
                left = 0
                // Detached 4.x windows have a native title bar and a chat header.
                headerBottom = 80
            }
            let page = try recognizeOCRPage(image: image, size: size, left: left, headerBottom: headerBottom)
            let current = try geometry()
            guard sameSize(frame, current) else { throw CaptureFailure("ocr_window_resized") }
            scrollRegion = CGRect(x: left, y: headerBottom, width: page.width, height: page.height)
            lastFrame = current
            return page
        }
    }

    private func targetAXWindow(_ frame: CGRect) throws -> AXUIElement {
        let windows = liveAXWindows(app)
        guard let bound = windows.first(where: { CFEqual($0.element, boundAX) }), sameFrame(bound.meta.frame, frame),
              bound.meta.title.isEmpty || matchesRole(bound.meta.title, group: group, shared: shared) else {
            throw CaptureFailure("ocr_scroll_window_unverified")
        }
        return boundAX
    }

    private func ownsScreenPoint(_ point: CGPoint) -> Bool {
        // AppKit hit-tests event-receiving windows. The Dock can have a
        // transparent display-sized surface above a perfectly clickable chat.
        // Quartz coordinates have their origin at the top of the primary display.
        let screenPoint = CGPoint(x: point.x, y: CGDisplayBounds(CGMainDisplayID()).height - point.y)
        return NSWindow.windowNumber(at: screenPoint, belowWindowWithWindowNumber: 0) == Int(window.windowID)
    }

    private func hasFocus(_ target: AXUIElement) -> Bool {
        guard client.isActive, NSWorkspace.shared.frontmostApplication?.processIdentifier == client.processIdentifier,
              let focused = axValue(app, kAXFocusedWindowAttribute as CFString) else { return false }
        return CFEqual(focused, target)
    }

    deinit {
        if let original = originalPointer, let aimed = lastScrollPoint, client.isActive,
           let pointer = CGEvent(source: nil)?.location,
           hypot(pointer.x - aimed.x, pointer.y - aimed.y) < 2 {
            CGWarpMouseCursorPosition(original)
        }
    }

    func scroll(bottom: Bool) throws -> Bool {
        let frame = try geometry()
        guard let lastFrame, let body = scrollRegion, sameSize(lastFrame, frame) else {
            scrollIssue = "目标群窗口大小已变化。"
            return false
        }
        let target = try targetAXWindow(frame)
        let area = body.offsetBy(dx: frame.minX, dy: frame.minY).insetBy(dx: 8, dy: 8)
        let points = [0.5, 0.33, 0.72].map { CGPoint(x: area.minX + area.width * $0, y: area.midY) }
        if !attemptedFocus {
            attemptedFocus = true
            if !hasFocus(target) || !points.contains(where: ownsScreenPoint) {
                _ = client.activate(options: [])
                _ = AXUIElementSetAttributeValue(target, kAXMainAttribute as CFString, kCFBooleanTrue)
                _ = AXUIElementPerformAction(target, kAXRaiseAction as CFString)
                for _ in 0..<15 {
                    RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.06))
                    if hasFocus(target) && points.contains(where: ownsScreenPoint) { break }
                }
            }
        }
        // Respect a user switching windows or taking the pointer back. A later
        // page must never activate this chat over the user's newly selected window.
        guard hasFocus(target), let physical = CGEvent(source: nil)?.location else {
            scrollIssue = "目标群已失去焦点。"
            return false
        }
        // A synthetic wheel may leave the hardware pointer at its original
        // position, or WindowServer may move it to the event location.
        if let aimed = lastScrollPoint, let previous = pointerBeforeWheel,
           hypot(physical.x - aimed.x, physical.y - aimed.y) >= 2,
           hypot(physical.x - previous.x, physical.y - previous.y) >= 2 {
            scrollIssue = "检测到鼠标移动，自动翻页已暂停。"
            originalPointer = nil
            return false
        }
        let candidates = area.contains(physical) ? [physical] + points : points
        guard let point = candidates.first(where: ownsScreenPoint) else {
            scrollIssue = "聊天区域被其他窗口遮挡。"
            return false
        }
        if shared {
            let image = try Self.capture(window, size: frame.size)
            _ = try Self.verifiedHeader(in: image, size: frame.size, group: group)
        }
        guard let event = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 1,
                                  wheel1: bottom ? -14000 : Int32(min(240, body.height * 0.26)), wheel2: 0, wheel3: 0),
              let now = CGEvent(source: nil)?.location, hypot(now.x - physical.x, now.y - physical.y) < 2,
              sameFrame(frame, try geometry()), hasFocus(target), ownsScreenPoint(point) else {
            scrollIssue = "发送滚轮前检测到鼠标或窗口状态变化。"
            return false
        }
        // Process-posted scroll events do not acquire a valid in-window point
        // for remote AppKit windows. Let WindowServer resolve the wheel at the
        // exact frontmost, hit-tested point. Never post a click or a keystroke.
        event.location = point
        if lastScrollPoint == nil, hypot(point.x - physical.x, point.y - physical.y) >= 2 {
            originalPointer = physical
        }
        lastScrollPoint = point
        pointerBeforeWheel = physical
        event.post(tap: .cghidEventTap)
        return true
    }
}
