import Compression
import Foundation

/// Minimal PNG encoder for single-channel images: 16-bit depth in millimetres and 8-bit confidence (0/1/2).
/// Written by hand so the bytes are exactly what the backend expects (no colour management, no gamma chunk).
enum PNGWriter {
  static func gray16(_ px: [UInt16], width: Int, height: Int) throws -> Data {
    let stride = width * 2
    var raw = [UInt8](repeating: 0, count: height * (stride + 1))
    var prev = [UInt8](repeating: 0, count: stride)
    var cur = [UInt8](repeating: 0, count: stride)
    for y in 0..<height {
      for x in 0..<width {
        let v = px[y * width + x]
        cur[2 * x] = UInt8(v >> 8)  // PNG samples are big-endian
        cur[2 * x + 1] = UInt8(v & 0xFF)
      }
      let o = y * (stride + 1)
      raw[o] = 2  // filter "Up": depth maps are smooth, so this compresses well
      for i in 0..<stride { raw[o + 1 + i] = cur[i] &- prev[i] }
      swap(&prev, &cur)
    }
    return try encode(raw: raw, width: width, height: height, bitDepth: 16)
  }

  static func gray8(_ px: [UInt8], width: Int, height: Int) throws -> Data {
    var raw = [UInt8](repeating: 0, count: height * (width + 1))
    for y in 0..<height {
      let o = y * (width + 1)
      raw[o] = 0
      for x in 0..<width { raw[o + 1 + x] = px[y * width + x] }
    }
    return try encode(raw: raw, width: width, height: height, bitDepth: 8)
  }

  private static func encode(raw: [UInt8], width: Int, height: Int, bitDepth: UInt8) throws -> Data {
    var out = Data([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A])
    var ihdr = Data()
    ihdr.append(be32(UInt32(width)))
    ihdr.append(be32(UInt32(height)))
    ihdr.append(contentsOf: [bitDepth, 0, 0, 0, 0])  // greyscale, deflate, adaptive filters, no interlace
    chunk(&out, "IHDR", ihdr)
    chunk(&out, "IDAT", try zlib(raw))
    chunk(&out, "IEND", Data())
    return out
  }

  /// zlib stream (RFC 1950) around Apple's raw DEFLATE output (RFC 1951).
  private static func zlib(_ input: [UInt8]) throws -> Data {
    let capacity = input.count + input.count / 8 + 1024
    var dst = [UInt8](repeating: 0, count: capacity)
    let n = input.withUnsafeBufferPointer { src in
      dst.withUnsafeMutableBufferPointer { d in
        compression_encode_buffer(d.baseAddress!, capacity, src.baseAddress!, input.count, nil, COMPRESSION_ZLIB)
      }
    }
    guard n > 0 else { throw RecorderError.io("PNG compression failed") }
    var out = Data([0x78, 0x9C])
    out.append(contentsOf: dst[0..<n])
    out.append(be32(adler32(input)))
    return out
  }

  private static func adler32(_ d: [UInt8]) -> UInt32 {
    var a: UInt32 = 1
    var b: UInt32 = 0
    var i = 0
    while i < d.count {
      let end = min(i + 5552, d.count)  // largest block without UInt32 overflow
      while i < end {
        a += UInt32(d[i])
        b += a
        i += 1
      }
      a %= 65521
      b %= 65521
    }
    return (b << 16) | a
  }

  private static let crcTable: [UInt32] = (0..<256).map { n -> UInt32 in
    var c = UInt32(n)
    for _ in 0..<8 { c = (c & 1) != 0 ? 0xEDB8_8320 ^ (c >> 1) : c >> 1 }
    return c
  }

  private static func crc32(_ data: Data) -> UInt32 {
    var c: UInt32 = 0xFFFF_FFFF
    for byte in data { c = crcTable[Int((c ^ UInt32(byte)) & 0xFF)] ^ (c >> 8) }
    return c ^ 0xFFFF_FFFF
  }

  private static func chunk(_ out: inout Data, _ type: String, _ body: Data) {
    out.append(be32(UInt32(body.count)))
    var typed = Data(type.utf8)
    typed.append(body)
    out.append(typed)
    out.append(be32(crc32(typed)))
  }

  private static func be32(_ v: UInt32) -> Data {
    Data([UInt8(v >> 24), UInt8((v >> 16) & 0xFF), UInt8((v >> 8) & 0xFF), UInt8(v & 0xFF)])
  }
}

/// Converts ARKit scene depth to the bundle's PNGs.
enum DepthPNG {
  /// Float32 metres → UInt16 millimetres (0 = invalid).
  static func writeDepth(_ buffer: CVPixelBuffer, to url: URL) throws {
    guard CVPixelBufferGetPixelFormatType(buffer) == kCVPixelFormatType_DepthFloat32 else {
      throw RecorderError.io("unexpected depth pixel format")
    }
    CVPixelBufferLockBaseAddress(buffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
    guard let base = CVPixelBufferGetBaseAddress(buffer) else { throw RecorderError.io("depth buffer is empty") }
    let w = CVPixelBufferGetWidth(buffer)
    let h = CVPixelBufferGetHeight(buffer)
    let rowBytes = CVPixelBufferGetBytesPerRow(buffer)
    var mm = [UInt16](repeating: 0, count: w * h)
    for y in 0..<h {
      let row = base.advanced(by: y * rowBytes).assumingMemoryBound(to: Float32.self)
      for x in 0..<w {
        let d = row[x]
        if d.isFinite && d > 0 { mm[y * w + x] = UInt16(min(Float32(65535), (d * 1000).rounded())) }
      }
    }
    try PNGWriter.gray16(mm, width: w, height: h).write(to: url, options: .atomic)
  }

  /// ARConfidenceLevel bytes (0 low, 1 medium, 2 high) → 8-bit PNG.
  static func writeConfidence(_ buffer: CVPixelBuffer, to url: URL) throws {
    CVPixelBufferLockBaseAddress(buffer, .readOnly)
    defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
    guard let base = CVPixelBufferGetBaseAddress(buffer) else { throw RecorderError.io("confidence buffer is empty") }
    let w = CVPixelBufferGetWidth(buffer)
    let h = CVPixelBufferGetHeight(buffer)
    let rowBytes = CVPixelBufferGetBytesPerRow(buffer)
    var px = [UInt8](repeating: 0, count: w * h)
    for y in 0..<h {
      let row = base.advanced(by: y * rowBytes).assumingMemoryBound(to: UInt8.self)
      for x in 0..<w { px[y * w + x] = min(row[x], 2) }
    }
    try PNGWriter.gray8(px, width: w, height: h).write(to: url, options: .atomic)
  }
}
