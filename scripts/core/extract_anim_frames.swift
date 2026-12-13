import Foundation
import ImageIO
import CoreGraphics
import CoreText
import UniformTypeIdentifiers

struct OutputPayload: Encodable {
    let animated: Bool
    let frame_count: Int
    let sampled_indices: [Int]
    let grid_path: String?
}

func emit(_ payload: OutputPayload) -> Never {
    let encoder = JSONEncoder()
    if let data = try? encoder.encode(payload),
       let text = String(data: data, encoding: .utf8) {
        print(text)
    }
    exit(0)
}

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write(Data((msg + "\n").utf8))
    exit(1)
}

func pickIndices(total: Int, maxFrames: Int) -> [Int] {
    if total <= 0 { return [] }
    let n = min(total, max(1, maxFrames))
    if n == 1 { return [0] }
    if n == total { return Array(0..<total) }
    var out: [Int] = []
    out.reserveCapacity(n)
    for i in 0..<n {
        let idx = Int(round(Double(i) * Double(total - 1) / Double(n - 1)))
        if out.last != idx {
            out.append(idx)
        }
    }
    return out
}

func drawBadge(ctx: CGContext, text: String, x: CGFloat, y: CGFloat) {
    let font = CTFontCreateWithName("Helvetica-Bold" as CFString, 15, nil)
    let attrs: [NSAttributedString.Key: Any] = [
        NSAttributedString.Key(kCTFontAttributeName as String): font,
        NSAttributedString.Key(kCTForegroundColorAttributeName as String): CGColor(red: 1, green: 1, blue: 1, alpha: 1)
    ]
    let attrStr = NSAttributedString(string: text, attributes: attrs)
    let line = CTLineCreateWithAttributedString(attrStr)
    let bounds = CTLineGetBoundsWithOptions(line, .useOpticalBounds)
    let padX: CGFloat = 6
    let padY: CGFloat = 3
    let boxW = ceil(bounds.width) + padX * 2
    let boxH = ceil(bounds.height) + padY * 2
    let rect = CGRect(x: x, y: y - boxH, width: boxW, height: boxH)

    ctx.saveGState()
    ctx.setFillColor(CGColor(red: 0.1, green: 0.1, blue: 0.1, alpha: 0.72))
    let path = CGPath(roundedRect: rect, cornerWidth: 5, cornerHeight: 5, transform: nil)
    ctx.addPath(path)
    ctx.fillPath()

    ctx.textMatrix = .identity
    ctx.textPosition = CGPoint(x: rect.minX + padX - bounds.minX, y: rect.minY + padY - bounds.minY)
    CTLineDraw(line, ctx)
    ctx.restoreGState()
}

let args = CommandLine.arguments
if args.count < 3 {
    fail("Usage: madoka-anim-frames <input_image> <output_png> [max_frames]")
}

let inputPath = args[1]
let outputPath = args[2]
let maxFrames = args.count >= 4 ? (Int(args[3]) ?? 6) : 6

let inputURL = URL(fileURLWithPath: inputPath)
guard let source = CGImageSourceCreateWithURL(inputURL as CFURL, nil) else {
    emit(OutputPayload(animated: false, frame_count: 0, sampled_indices: [], grid_path: nil))
}

let count = CGImageSourceGetCount(source)
if count <= 1 {
    emit(OutputPayload(animated: false, frame_count: count, sampled_indices: [], grid_path: nil))
}

let indices = pickIndices(total: count, maxFrames: maxFrames)
var images: [(Int, CGImage)] = []
let opts: [CFString: Any] = [
    kCGImageSourceShouldCacheImmediately: true
]
for idx in indices {
    if let img = CGImageSourceCreateImageAtIndex(source, idx, opts as CFDictionary) {
        images.append((idx, img))
    }
}

if images.count <= 1 {
    emit(OutputPayload(animated: false, frame_count: count, sampled_indices: [], grid_path: nil))
}

let n = images.count
let cols = n <= 3 ? n : (n <= 4 ? 2 : 3)
let rows = Int(ceil(Double(n) / Double(cols)))

let firstW = CGFloat(images[0].1.width)
let firstH = CGFloat(images[0].1.height)
let maxCellEdge: CGFloat = 380
let scale = min(1.0, maxCellEdge / max(firstW, firstH, 1.0))
let cellW = max(120, Int(round(firstW * scale)))
let cellH = max(120, Int(round(firstH * scale)))
let gap = 8
let pad = 8

let totalW = pad * 2 + cols * cellW + (cols - 1) * gap
let totalH = pad * 2 + rows * cellH + (rows - 1) * gap

let colorSpace = CGColorSpaceCreateDeviceRGB()
guard let ctx = CGContext(
    data: nil,
    width: totalW,
    height: totalH,
    bitsPerComponent: 8,
    bytesPerRow: 0,
    space: colorSpace,
    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
) else {
    fail("Failed to create CGContext")
}

// Clean light neutral background so transparent GIFs remain legible
ctx.setFillColor(CGColor(red: 0.96, green: 0.96, blue: 0.97, alpha: 1.0))
ctx.fill(CGRect(x: 0, y: 0, width: totalW, height: totalH))
ctx.interpolationQuality = .high

for (i, (origIdx, img)) in images.enumerated() {
    let r = i / cols
    let c = i % cols
    let x = CGFloat(pad + c * (cellW + gap))
    // Flip row to top-to-bottom in CG bottom-left coordinates
    let y = CGFloat(totalH - pad - (r + 1) * cellH - r * gap)
    let cellRect = CGRect(x: x, y: y, width: CGFloat(cellW), height: CGFloat(cellH))

    ctx.setFillColor(CGColor(red: 1, green: 1, blue: 1, alpha: 1))
    ctx.fill(cellRect)

    // Aspect-fit inside cell
    let iw = CGFloat(img.width)
    let ih = CGFloat(img.height)
    let fit = min(cellRect.width / max(iw, 1), cellRect.height / max(ih, 1))
    let dw = iw * fit
    let dh = ih * fit
    let drawRect = CGRect(
        x: cellRect.minX + (cellRect.width - dw) / 2.0,
        y: cellRect.minY + (cellRect.height - dh) / 2.0,
        width: dw,
        height: dh
    )
    ctx.draw(img, in: drawRect)

    ctx.setStrokeColor(CGColor(red: 0.82, green: 0.82, blue: 0.85, alpha: 1.0))
    ctx.setLineWidth(1.0)
    ctx.stroke(cellRect.insetBy(dx: 0.5, dy: 0.5))

    let label = "\(i + 1)/\(n) (#\(origIdx + 1))"
    drawBadge(ctx: ctx, text: label, x: cellRect.minX + 6, y: cellRect.maxY - 6)
}

guard let gridImg = ctx.makeImage() else {
    fail("Failed to make grid CGImage")
}

let outURL = URL(fileURLWithPath: outputPath)
guard let dest = CGImageDestinationCreateWithURL(
    outURL as CFURL,
    UTType.png.identifier as CFString,
    1,
    nil
) else {
    fail("Failed to create PNG destination")
}
CGImageDestinationAddImage(dest, gridImg, nil)
if !CGImageDestinationFinalize(dest) {
    fail("Failed to write PNG")
}

emit(OutputPayload(
    animated: true,
    frame_count: count,
    sampled_indices: indices,
    grid_path: outputPath
))
