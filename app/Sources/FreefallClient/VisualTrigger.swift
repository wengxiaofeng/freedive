import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

/// A bounded condition on a masked screenshot. No executable text, paths,
/// key combinations, element identifiers or native commands are accepted.
struct VisualTrigger {
    let timeoutMS: Int
    let startPlayback: Bool
    let pauseOnMatch: Bool
    private let region: CGRect
    private let color: Color
    private let tolerance: Double
    private let minRatio: Double

    init?(line: String) {
        let prefix = "watch_until "
        guard line.hasPrefix(prefix), line.utf8.count <= 1024, line.utf8.allSatisfy({ (32...126).contains($0) }) else { return nil }
        let payload = line.dropFirst(prefix.count)
        // Foundation permits trailing commas and silently collapses repeated
        // keys. No string in this grammar contains a colon, comma or bracket.
        let compact = payload.filter { !$0.isWhitespace }
        guard !compact.contains(",}"), !compact.contains(",]"),
              let spec = try? JSONSerialization.jsonObject(with: Data(payload.utf8)) as? [String: Any],
              Set(spec.keys).isSubset(of: ["condition", "start_action", "on_match", "timeout_ms"]),
              let condition = spec["condition"] as? [String: Any],
              Set(condition.keys).isSubset(of: ["type", "region", "color", "tolerance", "min_ratio"]),
              compact.filter({ $0 == ":" }).count == spec.count + condition.count,
              let start = (spec["start_action"] ?? "none") as? String, ["none", "play"].contains(start),
              let end = spec["on_match"] as? String, ["pause", "notify"].contains(end),
              start == "none" || end == "pause",
              let ms = Self.integer(spec["timeout_ms"]), (500...60_000).contains(ms),
              condition["type"] as? String == "color_ratio",
              let hex = condition["color"] as? String, hex.utf8.count == 7, hex.first == "#",
              hex.dropFirst().allSatisfy({ $0.isHexDigit }), let rgb = UInt32(hex.dropFirst(), radix: 16),
              let degrees = Self.integer(condition["tolerance"] ?? 20), (0...60).contains(degrees),
              let ratio = Self.number(condition["min_ratio"]), (0.01...1).contains(ratio),
              let box = (condition["region"] ?? [0, 0, 1, 1]) as? [Any], box.count == 4,
              let x = Self.number(box[0]), let y = Self.number(box[1]),
              let w = Self.number(box[2]), let h = Self.number(box[3]),
              x >= 0, y >= 0, x < 1, y < 1, w > 0, h > 0, x + w <= 1, y + h <= 1 else { return nil }
        timeoutMS = ms
        startPlayback = start == "play"
        pauseOnMatch = end == "pause"
        region = CGRect(x: x, y: y, width: w, height: h)
        color = Color(Double(rgb >> 16), Double((rgb >> 8) & 255), Double(rgb & 255))
        tolerance = Double(degrees)
        minRatio = ratio
    }

    private static func number(_ raw: Any?) -> Double? {
        guard let n = raw as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID(), n.doubleValue.isFinite else { return nil }
        return n.doubleValue
    }

    private static func integer(_ raw: Any?) -> Int? {
        guard let n = raw as? NSNumber, !CFNumberIsFloatType(n), let value = number(n) else { return nil }
        return Int(exactly: value)
    }

    private struct Color {
        let hue, saturation, value: Double

        init(_ r: Double, _ g: Double, _ b: Double) {
            value = max(r, g, b)
            let delta = value - min(r, g, b)
            saturation = value == 0 ? 0 : delta / value
            if delta == 0 { hue = 0 }
            else if value == r { hue = 60 * (g - b) / delta + (g < b ? 360 : 0) }
            else if value == g { hue = 60 * (b - r) / delta + 120 }
            else { hue = 60 * (r - g) / delta + 240 }
        }

        func matches(_ sample: Color, tolerance: Double) -> Bool {
            // Achromatic colors have no meaningful hue. Compare brightness
            // instead, allowing small JPEG quantization errors.
            if saturation < 0.15 || value < 12 {
                return (sample.saturation < 0.15 || sample.value < 12)
                    && abs(value - sample.value) <= max(4, tolerance)
            }
            let distance = abs(hue - sample.hue)
            return sample.saturation >= max(0.15, saturation * 0.4) && sample.value >= max(12, value * 0.32)
                && min(distance, 360 - distance) <= tolerance
        }
    }

    /// Use only the JPEG already prepared for sharing. ImageIO downscales
    /// while decoding. Keep more detail when the watched area is small.
    func matches(_ jpeg: Data) -> Bool? {
        let maxEdge = Int(min(2048, 192 / min(region.width, region.height)))
        let options: [CFString: Any] = [kCGImageSourceCreateThumbnailFromImageAlways: true,
                                         kCGImageSourceThumbnailMaxPixelSize: maxEdge]
        guard let source = CGImageSourceCreateWithData(jpeg as CFData, nil),
              CGImageSourceGetType(source) as String? == UTType.jpeg.identifier,
              CGImageSourceGetStatus(source) == .statusComplete,
              let image = CGImageSourceCreateThumbnailAtIndex(source, 0, options as CFDictionary),
              CGImageSourceGetStatusAtIndex(source, 0) == .statusComplete else { return nil }
        let w = CGFloat(image.width), h = CGFloat(image.height)
        let box = CGRect(x: region.minX * w, y: region.minY * h, width: region.width * w, height: region.height * h)
        guard let crop = image.cropping(to: box.integral), let space = CGColorSpace(name: CGColorSpace.sRGB) else { return nil }
        let width = min(crop.width, 128), height = min(crop.height, 128)
        let format = CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.noneSkipLast.rawValue
        guard let ctx = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                  bytesPerRow: width * 4, space: space, bitmapInfo: format),
              let data = ctx.data else { return nil }
        ctx.interpolationQuality = .none
        ctx.draw(crop, in: CGRect(x: 0, y: 0, width: width, height: height))
        defer { withExtendedLifetime(ctx) {} }
        let pixels = data.assumingMemoryBound(to: UInt8.self)
        let total = width * height, required = Int(ceil(minRatio * Double(total)))
        var hits = 0
        for i in 0..<total {
            let offset = i * 4
            let sample = Color(Double(pixels[offset]), Double(pixels[offset + 1]), Double(pixels[offset + 2]))
            if color.matches(sample, tolerance: tolerance) { hits += 1 }
            if hits >= required { return true }
            if total - i - 1 + hits < required { return false }
        }
        return false
    }
}
