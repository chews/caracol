// render-icon.swift — called by make-icons.sh. Reads one square source PNG
// (artwork on a rounded square that touches the canvas edges; whatever is in
// the four corners outside it is ignored) and writes three 1024 px PNGs:
//   fullbleed.png  the rounded square's colour fills the whole canvas (the
//                  layer for the macOS 26 Icon Composer icon; macOS masks it)
//   badge.png      the artwork clipped to a rounded square that fills the
//                  canvas, transparent corners (in-product logos, document
//                  badge)
//   appicon.png    Apple's macOS icon grid: the badge shape at 824/1024 in the
//                  centre, transparent margin, soft drop shadow (app icon for
//                  macOS < 26 and app.icns)
// Usage: render-icon <source.png> <output dir>
import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

let args = CommandLine.arguments
guard args.count == 3 else {
  FileHandle.standardError.write("usage: render-icon <source.png> <out dir>\n".data(using: .utf8)!)
  exit(2)
}
guard let src = CGImageSourceCreateWithURL(URL(fileURLWithPath: args[1]) as CFURL, nil),
      let source = CGImageSourceCreateImageAtIndex(src, 0, nil),
      source.width == source.height, source.width >= 256 else {
  FileHandle.standardError.write("source must be a square PNG of at least 256 px\n".data(using: .utf8)!)
  exit(1)
}
let outDir = URL(fileURLWithPath: args[2])
let space = CGColorSpace(name: CGColorSpace.sRGB)!
let n = source.width

// Read the source pixels.
var px = [UInt8](repeating: 0, count: n * n * 4)
let reader = CGContext(data: &px, width: n, height: n, bitsPerComponent: 8, bytesPerRow: n * 4,
                       space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
reader.draw(source, in: CGRect(x: 0, y: 0, width: n, height: n))
func pixel(_ x: Int, _ y: Int) -> [Int] {  // y = 0 is the top row
  let i = ((n - 1 - y) * n + x) * 4
  return [Int(px[i]), Int(px[i + 1]), Int(px[i + 2]), Int(px[i + 3])]
}
func differs(_ a: [Int], _ b: [Int]) -> Bool { zip(a, b).contains { abs($0 - $1) > 24 } }

// Background = the colour in the middle of the top edge. Corner radius of the
// source's rounded square = where the top row stops being the corner colour.
let bg = pixel(n / 2, 2)
let corner = pixel(0, 0)
var edgeStart = 0
if differs(corner, bg) {
  while edgeStart < n / 2 && differs(pixel(edgeStart, 0), bg) { edgeStart += 1 }
}
let sourceRadius = Double(edgeStart) / Double(n)  // fraction of the side
print("background rgba \(bg), source corner radius \(String(format: "%.3f", sourceRadius)) of the side")

let side = 1024
let bgColor = CGColor(colorSpace: space, components: bg.map { CGFloat($0) / 255 })!

func canvas() -> CGContext {
  CGContext(data: nil, width: side, height: side, bitsPerComponent: 8, bytesPerRow: 0,
            space: space, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
}
func roundedRect(_ rect: CGRect, _ radius: CGFloat) -> CGPath {
  CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
}
func save(_ image: CGImage, _ name: String) {
  let url = outDir.appendingPathComponent(name) as CFURL
  let dest = CGImageDestinationCreateWithURL(url, UTType.png.identifier as CFString, 1, nil)!
  CGImageDestinationAddImage(dest, image, nil)
  guard CGImageDestinationFinalize(dest) else { fatalError("cannot write \(name)") }
}

// 1. Full bleed: background everywhere, the source inside a rounded square a
//    little smaller than its own, so its corner colour never shows.
let full = CGRect(x: 0, y: 0, width: side, height: side)
let fb = canvas()
fb.interpolationQuality = .high
fb.setFillColor(bgColor)
fb.fill(full)
fb.addPath(roundedRect(full, CGFloat(sourceRadius * 1.1) * CGFloat(side) + 2))
fb.clip()
fb.draw(source, in: full)
let fullbleed = fb.makeImage()!
save(fullbleed, "fullbleed.png")

// 2. Badge: the full-bleed art in a rounded square (Apple's 0.2237 corner
//    ratio) that fills the canvas.
let appleRadius: CGFloat = 0.2237
let bd = canvas()
bd.interpolationQuality = .high
bd.addPath(roundedRect(full, appleRadius * CGFloat(side)))
bd.clip()
bd.draw(fullbleed, in: full)
let badge = bd.makeImage()!
save(badge, "badge.png")

// 3. App icon on Apple's grid: 824 px body centred in 1024, drop shadow.
let body = CGRect(x: 100, y: 100, width: 824, height: 824)
let ap = canvas()
ap.interpolationQuality = .high
ap.setShadow(offset: CGSize(width: 0, height: -10), blur: 20,
             color: CGColor(colorSpace: space, components: [0, 0, 0, 0.3])!)
ap.draw(badge, in: body)
save(ap.makeImage()!, "appicon.png")
