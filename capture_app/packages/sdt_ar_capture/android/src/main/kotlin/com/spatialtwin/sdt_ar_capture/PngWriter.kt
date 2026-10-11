package com.spatialtwin.sdt_ar_capture

import android.media.Image
import java.io.ByteArrayOutputStream
import java.io.DataOutputStream
import java.io.File
import java.io.FileOutputStream
import java.nio.ByteBuffer
import java.util.zip.CRC32
import java.util.zip.Deflater
import java.util.zip.DeflaterOutputStream

/** Minimal PNG encoder for single-channel images (16-bit depth in millimetres, 8-bit confidence). */
object PngWriter {
    fun gray16(file: File, width: Int, height: Int, px: ShortArray) {
        val stride = width * 2
        val raw = ByteArray(height * (stride + 1))
        var prev = ByteArray(stride)
        var cur = ByteArray(stride)
        for (y in 0 until height) {
            for (x in 0 until width) {
                val v = px[y * width + x].toInt() and 0xFFFF
                cur[2 * x] = (v ushr 8).toByte() // PNG samples are big-endian
                cur[2 * x + 1] = (v and 0xFF).toByte()
            }
            val o = y * (stride + 1)
            raw[o] = 2 // filter "Up": smooth depth compresses well
            for (i in 0 until stride) raw[o + 1 + i] = (cur[i] - prev[i]).toByte()
            val t = prev
            prev = cur
            cur = t
        }
        write(file, width, height, 16, raw)
    }

    fun gray8(file: File, width: Int, height: Int, px: ByteArray) {
        val raw = ByteArray(height * (width + 1))
        for (y in 0 until height) {
            val o = y * (width + 1)
            raw[o] = 0
            System.arraycopy(px, y * width, raw, o + 1, width)
        }
        write(file, width, height, 8, raw)
    }

    private fun write(file: File, width: Int, height: Int, bitDepth: Int, raw: ByteArray) {
        val deflater = Deflater(6)
        val idat = ByteArrayOutputStream(raw.size / 2 + 64)
        try {
            DeflaterOutputStream(idat, deflater).use { it.write(raw) } // zlib-wrapped (RFC 1950), as PNG requires
        } finally {
            deflater.end()
        }
        val zero: Byte = 0
        val ihdr = ByteBuffer.allocate(13).putInt(width).putInt(height)
            .put(bitDepth.toByte()).put(zero).put(zero).put(zero).put(zero).array() // greyscale, deflate, filters, no interlace
        val tmp = File(file.path + ".part")
        DataOutputStream(FileOutputStream(tmp).buffered()).use { out ->
            out.write(byteArrayOf(0x89.toByte(), 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A))
            chunk(out, "IHDR", ihdr)
            chunk(out, "IDAT", idat.toByteArray())
            chunk(out, "IEND", ByteArray(0))
        }
        if (!tmp.renameTo(file)) {
            tmp.delete()
            throw java.io.IOException("cannot write ${file.name}")
        }
    }

    private fun chunk(out: DataOutputStream, type: String, data: ByteArray) {
        val t = type.toByteArray(Charsets.US_ASCII)
        out.writeInt(data.size)
        out.write(t)
        out.write(data)
        val crc = CRC32()
        crc.update(t)
        crc.update(data)
        out.writeInt(crc.value.toInt())
    }
}

/** YUV_420_888 ⇄ packed I420 copies that honour row and pixel strides. */
object Yuv {
    fun toI420(img: Image, out: ByteArray) {
        val w = img.width
        val h = img.height
        val p = img.planes
        readPlane(p[0].buffer, p[0].rowStride, p[0].pixelStride, w, h, out, 0)
        readPlane(p[1].buffer, p[1].rowStride, p[1].pixelStride, w / 2, h / 2, out, w * h)
        readPlane(p[2].buffer, p[2].rowStride, p[2].pixelStride, w / 2, h / 2, out, w * h + (w / 2) * (h / 2))
    }

    fun fromI420(src: ByteArray, w: Int, h: Int, dst: Image) {
        val p = dst.planes
        writePlane(src, 0, w, h, p[0])
        writePlane(src, w * h, w / 2, h / 2, p[1])
        writePlane(src, w * h + (w / 2) * (h / 2), w / 2, h / 2, p[2])
    }

    private fun readPlane(src: ByteBuffer, rowStride: Int, pixelStride: Int, w: Int, h: Int, out: ByteArray, offset: Int) {
        val buf = src.duplicate()
        if (pixelStride == 1) {
            for (row in 0 until h) {
                buf.position(row * rowStride)
                buf.get(out, offset + row * w, w)
            }
            return
        }
        val line = ByteArray(rowStride)
        for (row in 0 until h) {
            val start = row * rowStride
            val len = minOf(rowStride, buf.limit() - start) // the last row is often shorter than rowStride
            buf.position(start)
            buf.get(line, 0, len)
            var o = offset + row * w
            var i = 0
            for (col in 0 until w) {
                out[o++] = line[i]
                i += pixelStride
            }
        }
    }

    private fun writePlane(src: ByteArray, offset: Int, w: Int, h: Int, plane: Image.Plane) {
        val buf = plane.buffer
        val rs = plane.rowStride
        val ps = plane.pixelStride
        for (row in 0 until h) {
            val base = row * rs
            if (ps == 1) {
                buf.position(base)
                buf.put(src, offset + row * w, w)
            } else {
                var o = offset + row * w
                var pos = base
                for (col in 0 until w) {
                    buf.put(pos, src[o++])
                    pos += ps
                }
            }
        }
    }
}
