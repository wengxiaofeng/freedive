import CoreGraphics
import CoreText
import Foundation
import ImageIO
import Testing
import UniformTypeIdentifiers
@testable import FreefallClient

/// Opt-in for Macs with the Vision models installed. Draw two known lines
/// in memory. No screen capture, image files, permissions or network.
@Suite(.enabled(if: ProcessInfo.processInfo.environment["FREEFALL_TEST_VISION"] == "1"))
struct VisionSmokeTests {
    @Test func appleVisionLocatesChineseAndEnglishLinesOnSyntheticJPEG() throws {
        let width = 960, height = 320
        let context = try #require(CGContext(data: nil, width: width, height: height, bitsPerComponent: 8,
                                             bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                             bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        context.setFillColor(CGColor(gray: 1, alpha: 1))
        context.fill(CGRect(x: 0, y: 0, width: width, height: height))
        context.setFillColor(CGColor(gray: 0, alpha: 1))
        let font = CTFontCreateWithName("PingFangSC-Regular" as CFString, 64, nil)
        for (text, y) in [("下载完成", 210), ("Download complete", 50)] {
            context.textPosition = CGPoint(x: 60, y: y)
            let line = NSAttributedString(string: text, attributes: [NSAttributedString.Key(kCTFontAttributeName as String): font])
            CTLineDraw(CTLineCreateWithAttributedString(line), context)
        }
        let data = NSMutableData()
        let encoder = try #require(CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil))
        CGImageDestinationAddImage(encoder, try #require(context.makeImage()), nil)
        try #require(CGImageDestinationFinalize(encoder))
        for (query, top) in [("完成", true), ("download", false)] {
            let match = try #require(try LocalTextWatch.find(data as Data, query))
            let pixel = try #require(LocalTextWatch.pixel(match, width: width, height: height))
            #expect((pixel.y < height / 2) == top)
            #expect(pixel.x > 60 && pixel.x < width / 2)
        }
    }
}
