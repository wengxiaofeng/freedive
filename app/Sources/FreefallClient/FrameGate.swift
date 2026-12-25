import CoreGraphics
import Foundation
import FreefallCore

/// Cheap change detection for screen frames: a dense 256 x 160 luma sample
/// grid per frame (one point every ~5 px of a 1280 px frame); a frame counts
/// as changed when any point moves by more than `threshold`. Returns the
/// changed region in frame pixels. Pure, unit tested.
///
/// The grid used to be 32 x 20 with four points per cell, which missed small
/// changes such as a few typed characters or a label update. ScreenCaptureKit
/// then stops delivering frames for the idle screen, so the brain planned and
/// verified on a frame from before the action until something else moved.
public struct FrameGate {
    public static let cols = FrameChanges.columns, rows = FrameChanges.rows
    public var threshold: Int
    public private(set) var last: [UInt8]?
    public private(set) var changes: FrameChanges?

    public init(threshold: Int = 6) { self.threshold = threshold }

    /// Sample luma, or three planes of color for changes at equal luma.
    /// Changing mode starts a fresh baseline in feed, just like a resize.
    public static func grid(bytes: UnsafeRawPointer, width: Int, height: Int, bytesPerRow: Int,
                            color: Bool = false) -> [UInt8] {
        let plane = cols * rows
        var out = [UInt8](repeating: 0, count: plane * (color ? 3 : 1))
        let p = bytes.assumingMemoryBound(to: UInt8.self)
        // Sample at cell centers so a cell's point is not always its first pixel.
        let xs = (0..<cols).map { min(width - 1, ($0 * width + width / 2) / cols) * 4 }
        for r in 0..<rows {
            let row = p + min(height - 1, (r * height + height / 2) / rows) * bytesPerRow
            for c in 0..<cols {
                let o = xs[c]
                let i = r * cols + c
                if color {
                    out[i] = row[o]
                    out[i + plane] = row[o + 1]
                    out[i + 2 * plane] = row[o + 2]
                } else {
                    out[i] = UInt8((Int(row[o]) * 29 + Int(row[o + 1]) * 150 + Int(row[o + 2]) * 77) >> 8)
                }
            }
        }
        return out
    }

    /// Feed a grid; returns nil when unchanged, else the changed rect
    /// `[x, y, w, h]` in a `width` x `height` frame.
    public mutating func feed(_ grid: [UInt8], width: Int, height: Int) -> [Int]? {
        changes = nil
        guard let prev = last, prev.count == grid.count else {
            // A change of sampling mode still sends a new baseline. Compare
            // the common luminance plane locally rather than invalidating
            // every click merely because a task started or finished.
            if let prev = last, let a = Self.luma(prev), let b = Self.luma(grid) {
                var delta = FrameChanges()
                for i in a.indices where abs(Int(a[i]) - Int(b[i])) > threshold { delta.mark(i) }
                changes = delta
            }
            last = grid
            return [0, 0, width, height]
        }
        var delta = FrameChanges()
        var minC = Int.max, minR = Int.max, maxC = -1, maxR = -1
        for i in 0..<grid.count where abs(Int(grid[i]) - Int(prev[i])) > threshold {
            let r = (i / Self.cols) % Self.rows, c = i % Self.cols
            delta.mark(r * Self.cols + c)
            minC = min(minC, c); maxC = max(maxC, c); minR = min(minR, r); maxR = max(maxR, r)
        }
        guard maxC >= 0 else { return nil }
        changes = delta
        // Keep the baseline until a change is reported so successive small
        // updates can accumulate instead of disappearing into heartbeats.
        last = grid
        let cw = Double(width) / Double(Self.cols), rh = Double(height) / Double(Self.rows)
        let x = Int(Double(minC) * cw), y = Int(Double(minR) * rh)
        return [x, y, Int(Double(maxC + 1) * cw) - x, Int(Double(maxR + 1) * rh) - y]
    }

    private static func luma(_ grid: [UInt8]) -> [UInt8]? {
        let plane = cols * rows
        if grid.count == plane { return grid }
        guard grid.count == 3 * plane else { return nil }
        return (0..<plane).map { i in
            let blue = Int(grid[i]) * 29, green = Int(grid[i + plane]) * 150, red = Int(grid[i + 2 * plane]) * 77
            return UInt8((blue + green + red) >> 8)
        }
    }

    public mutating func reset() { last = nil; changes = nil }
}
