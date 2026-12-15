import Foundation
import AVFoundation
import CoreGraphics
import CoreText
import ImageIO
import UniformTypeIdentifiers

struct OutputPayload: Encodable {
    let ok: Bool
    let duration_secs: Double
    let width: Int
    let height: Int
    let sampled_frames: Int
    let timestamps: [Double]
    let grid_path: String?
    let has_audio: Bool
    let audio_path: String?
    let audio_duration_secs: Double?
    let audio_bytes: Int?
    let audio_skipped_reason: String?
    let error: String?
}

func emit(_ payload: OutputPayload, exitCode: Int32 = 0) -> Never {
    let encoder = JSONEncoder()
    if let data = try? encoder.encode(payload),
       let text = String(data: data, encoding: .utf8) {
        print(text)
    }
    exit(exitCode)
}

func fail(_ msg: String) -> Never {
    emit(OutputPayload(
        ok: false,
        duration_secs: 0,
        width: 0,
        height: 0,
        sampled_frames: 0,
        timestamps: [],
        grid_path: nil,
        has_audio: false,
        audio_path: nil,
        audio_duration_secs: nil,
        audio_bytes: nil,
        audio_skipped_reason: nil,
        error: msg
    ), exitCode: 1)
}

func formatTimestamp(_ secs: Double) -> String {
    let clamped = max(0.0, secs)
    let totalTenths = Int(round(clamped * 10.0))
    let mins = totalTenths / 600
    let remTenths = totalTenths % 600
    let wholeSecs = remTenths / 10
    let tenths = remTenths % 10
    return String(format: "%02d:%02d.%d", mins, wholeSecs, tenths)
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
    ctx.setFillColor(CGColor(red: 0.08, green: 0.08, blue: 0.1, alpha: 0.78))
    let path = CGPath(roundedRect: rect, cornerWidth: 5, cornerHeight: 5, transform: nil)
    ctx.addPath(path)
    ctx.fillPath()

    ctx.textMatrix = .identity
    ctx.textPosition = CGPoint(x: rect.minX + padX - bounds.minX, y: rect.minY + padY - bounds.minY)
    CTLineDraw(line, ctx)
    ctx.restoreGState()
}

func computeSampleTimes(duration: Double, maxFrames: Int) -> [Double] {
    if duration <= 0.05 {
        return [0.0]
    }
    let targetCount: Int
    if duration < 1.5 {
        targetCount = min(maxFrames, 4)
    } else if duration < 4.0 {
        targetCount = min(maxFrames, 6)
    } else {
        targetCount = maxFrames
    }
    let n = max(1, targetCount)
    if n == 1 {
        return [duration * 0.5]
    }
    let start = duration * 0.03
    let end = duration * 0.97
    let span = max(0.0, end - start)
    var out: [Double] = []
    out.reserveCapacity(n)
    for i in 0..<n {
        let t = start + span * Double(i) / Double(n - 1)
        out.append(t)
    }
    return out
}

func extractAudioTrack(
    asset: AVURLAsset,
    durationSecs: Double,
    audioOutPath: String?,
    maxAudioSecs: Double,
    maxAudioBytes: Int
) -> (hasAudio: Bool, path: String?, durationSecs: Double?, bytes: Int?, skippedReason: String?) {
    let audioTracks = asset.tracks(withMediaType: .audio)
    if audioTracks.isEmpty {
        return (false, nil, nil, nil, nil)
    }
    guard let outPath = audioOutPath, !outPath.isEmpty else {
        return (true, nil, nil, nil, nil)
    }
    if maxAudioSecs > 0 && durationSecs > maxAudioSecs {
        return (true, nil, nil, nil, "duration_exceeded")
    }

    let fm = FileManager.default
    let outURL = URL(fileURLWithPath: outPath)
    let parentDir = outURL.deletingLastPathComponent()
    try? fm.createDirectory(at: parentDir, withIntermediateDirectories: true)
    if fm.fileExists(atPath: outPath) {
        try? fm.removeItem(atPath: outPath)
    }

    // Build an audio-only composition so weird metadata/subtitle tracks do not break M4A export.
    var exportAsset: AVAsset = asset
    let comp = AVMutableComposition()
    if let srcTrack = audioTracks.first,
       let dstTrack = comp.addMutableTrack(withMediaType: .audio, preferredTrackID: kCMPersistentTrackID_Invalid) {
        let trackDur = CMTimeCompare(srcTrack.timeRange.duration, .zero) > 0 ? srcTrack.timeRange.duration : asset.duration
        let range = CMTimeRange(start: .zero, duration: trackDur)
        if (try? dstTrack.insertTimeRange(range, of: srcTrack, at: .zero)) != nil {
            exportAsset = comp
        }
    }

    guard let exporter = AVAssetExportSession(asset: exportAsset, presetName: AVAssetExportPresetAppleM4A) else {
        return (true, nil, nil, nil, "exporter_unavailable")
    }
    exporter.outputURL = outURL
    exporter.outputFileType = .m4a
    exporter.shouldOptimizeForNetworkUse = true
    if maxAudioBytes > 0 {
        exporter.fileLengthLimit = Int64(maxAudioBytes)
    }

    let sem = DispatchSemaphore(value: 0)
    exporter.exportAsynchronously {
        sem.signal()
    }
    let waitResult = sem.wait(timeout: .now() + 20.0)
    if waitResult == .timedOut {
        exporter.cancelExport()
        try? fm.removeItem(atPath: outPath)
        return (true, nil, nil, nil, "export_timeout")
    }

    guard exporter.status == .completed else {
        try? fm.removeItem(atPath: outPath)
        let reason = exporter.error?.localizedDescription ?? "status_\(exporter.status.rawValue)"
        return (true, nil, nil, nil, "export_failed: \(reason)")
    }

    guard let attrs = try? fm.attributesOfItem(atPath: outPath),
          let fileSize = (attrs[.size] as? NSNumber)?.intValue,
          fileSize > 0 else {
        try? fm.removeItem(atPath: outPath)
        return (true, nil, nil, nil, "empty_audio")
    }

    if maxAudioBytes > 0 && fileSize > maxAudioBytes {
        try? fm.removeItem(atPath: outPath)
        return (true, nil, nil, nil, "size_exceeded")
    }

    let exportedAsset = AVURLAsset(url: outURL)
    let exportedDur = CMTimeGetSeconds(exportedAsset.duration)
    let finalDur = (exportedDur.isFinite && exportedDur > 0) ? exportedDur : durationSecs
    return (true, outPath, round(finalDur * 100.0) / 100.0, fileSize, nil)
}

let args = CommandLine.arguments
if args.count < 3 {
    fail("Usage: madoka-video-frames <input_video> <output_png> [max_frames] [--audio-out <path.m4a>] [--max-audio-secs <secs>] [--max-audio-bytes <bytes>]")
}

let inputPath = args[1]
let outputPath = args[2]
var rawMaxFrames = 9
var audioOutPath: String? = nil
var maxAudioSecs: Double = 600.0
var maxAudioBytes: Int = 20 * 1024 * 1024

var argIdx = 3
if argIdx < args.count && !args[argIdx].hasPrefix("--") {
    rawMaxFrames = Int(args[argIdx]) ?? 9
    argIdx += 1
}
while argIdx < args.count {
    let flag = args[argIdx]
    if flag == "--audio-out", argIdx + 1 < args.count {
        audioOutPath = args[argIdx + 1]
        argIdx += 2
    } else if flag == "--max-audio-secs", argIdx + 1 < args.count {
        if let v = Double(args[argIdx + 1]), v.isFinite && v >= 0 {
            maxAudioSecs = v
        }
        argIdx += 2
    } else if flag == "--max-audio-bytes", argIdx + 1 < args.count {
        if let v = Int(args[argIdx + 1]), v >= 0 {
            maxAudioBytes = v
        }
        argIdx += 2
    } else {
        argIdx += 1
    }
}
let maxFrames = min(12, max(1, rawMaxFrames))

let inputURL = URL(fileURLWithPath: inputPath)
guard FileManager.default.fileExists(atPath: inputPath) else {
    fail("Input video does not exist")
}

let asset = AVURLAsset(url: inputURL)
let videoTracks = asset.tracks(withMediaType: .video)
guard let track = videoTracks.first else {
    fail("No video track found")
}

let durationSecs = CMTimeGetSeconds(asset.duration)
guard durationSecs.isFinite && durationSecs >= 0 else {
    fail("Invalid video duration")
}

// Guard against absurdly long videos (e.g. > 30 minutes)
let maxDurationSecs: Double = 1800.0
let effectiveDuration = min(durationSecs, maxDurationSecs)

let naturalSize = track.naturalSize.applying(track.preferredTransform)
let srcW = max(1, Int(round(abs(naturalSize.width))))
let srcH = max(1, Int(round(abs(naturalSize.height))))

let generator = AVAssetImageGenerator(asset: asset)
generator.appliesPreferredTrackTransform = true
generator.maximumSize = CGSize(width: 640, height: 640)
let tolSecs = effectiveDuration < 15.0 ? 0.12 : 0.35
let tolTime = CMTime(seconds: tolSecs, preferredTimescale: 600)
generator.requestedTimeToleranceBefore = tolTime
generator.requestedTimeToleranceAfter = tolTime

let sampleTimes = computeSampleTimes(duration: effectiveDuration, maxFrames: maxFrames)
var frames: [(Double, CGImage)] = []
frames.reserveCapacity(sampleTimes.count)

for t in sampleTimes {
    let reqTime = CMTime(seconds: t, preferredTimescale: 600)
    var actual = CMTime.zero
    if let img = try? generator.copyCGImage(at: reqTime, actualTime: &actual) {
        let actualSecs = CMTimeGetSeconds(actual)
        let shownSecs = (actualSecs.isFinite && actualSecs >= 0) ? actualSecs : t
        frames.append((shownSecs, img))
    }
}

if frames.isEmpty {
    // Fallback: try frame at 0.0 with generous tolerance
    generator.requestedTimeToleranceBefore = .positiveInfinity
    generator.requestedTimeToleranceAfter = .positiveInfinity
    if let img = try? generator.copyCGImage(at: .zero, actualTime: nil) {
        frames.append((0.0, img))
    }
}

guard !frames.isEmpty else {
    fail("Failed to decode any video frame")
}

let n = frames.count
let cols = n <= 3 ? n : (n <= 4 ? 2 : 3)
let rows = Int(ceil(Double(n) / Double(cols)))

let firstW = CGFloat(frames[0].1.width)
let firstH = CGFloat(frames[0].1.height)
let maxCellEdge: CGFloat = 480
let scale = min(1.0, maxCellEdge / max(firstW, firstH, 1.0))
let cellW = max(160, Int(round(firstW * scale)))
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

ctx.setFillColor(CGColor(red: 0.12, green: 0.12, blue: 0.14, alpha: 1.0))
ctx.fill(CGRect(x: 0, y: 0, width: totalW, height: totalH))
ctx.interpolationQuality = .high

for (i, (ts, img)) in frames.enumerated() {
    let r = i / cols
    let c = i % cols
    let x = CGFloat(pad + c * (cellW + gap))
    let y = CGFloat(totalH - pad - (r + 1) * cellH - r * gap)
    let cellRect = CGRect(x: x, y: y, width: CGFloat(cellW), height: CGFloat(cellH))

    ctx.setFillColor(CGColor(red: 0.05, green: 0.05, blue: 0.06, alpha: 1.0))
    ctx.fill(cellRect)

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

    ctx.setStrokeColor(CGColor(red: 0.35, green: 0.35, blue: 0.4, alpha: 1.0))
    ctx.setLineWidth(1.0)
    ctx.stroke(cellRect.insetBy(dx: 0.5, dy: 0.5))

    let label = "\(i + 1)/\(n) \(formatTimestamp(ts))"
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

let audioResult = extractAudioTrack(
    asset: asset,
    durationSecs: durationSecs,
    audioOutPath: audioOutPath,
    maxAudioSecs: maxAudioSecs,
    maxAudioBytes: maxAudioBytes
)

let roundedTs = frames.map { (round($0.0 * 100.0) / 100.0) }
emit(OutputPayload(
    ok: true,
    duration_secs: round(durationSecs * 100.0) / 100.0,
    width: srcW,
    height: srcH,
    sampled_frames: frames.count,
    timestamps: roundedTs,
    grid_path: outputPath,
    has_audio: audioResult.hasAudio,
    audio_path: audioResult.path,
    audio_duration_secs: audioResult.durationSecs,
    audio_bytes: audioResult.bytes,
    audio_skipped_reason: audioResult.skippedReason,
    error: nil
))
