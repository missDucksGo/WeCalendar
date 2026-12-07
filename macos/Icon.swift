import AppKit

// Draw the workbench's green calendar mark at each Finder and Dock resolution.
func renderIcon(pixels: Int, to url: URL) throws {
    let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: pixels, pixelsHigh: pixels,
                                  bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                  colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    let context = NSGraphicsContext(bitmapImageRep: bitmap)!
    NSGraphicsContext.current = context
    context.cgContext.scaleBy(x: CGFloat(pixels) / 1024, y: CGFloat(pixels) / 1024)
    func tile(_ x: Int, _ y: Int, _ w: Int, _ h: Int, _ radius: CGFloat, _ color: NSColor) {
        color.setFill()
        NSBezierPath(roundedRect: NSRect(x: x, y: y, width: w, height: h), xRadius: radius, yRadius: radius).fill()
    }
    let green = NSColor(srgbRed: 0.26, green: 0.44, blue: 0.39, alpha: 1)
    let paper = NSColor(srgbRed: 0.98, green: 0.97, blue: 0.93, alpha: 1)
    tile(80, 80, 864, 864, 190, green)
    tile(218, 240, 588, 496, 68, paper)
    tile(333, 684, 46, 110, 22, paper)
    tile(645, 684, 46, 110, 22, paper)
    tile(256, 590, 512, 22, 11, green)
    tile(291, 459, 230, 72, 22, NSColor(srgbRed: 0.57, green: 0.74, blue: 0.66, alpha: 1))
    tile(537, 354, 192, 72, 22, NSColor(srgbRed: 0.66, green: 0.68, blue: 0.83, alpha: 1))
    NSGraphicsContext.restoreGraphicsState()
    try bitmap.representation(using: .png, properties: [:])!.write(to: url)
}

let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let suffix = scale == 2 ? "@2x" : ""
        try renderIcon(pixels: size * scale, to: folder.appendingPathComponent("icon_\(size)x\(size)\(suffix).png"))
    }
}
