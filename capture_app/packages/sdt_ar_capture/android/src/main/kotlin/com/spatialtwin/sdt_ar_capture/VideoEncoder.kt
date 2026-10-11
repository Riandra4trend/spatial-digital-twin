package com.spatialtwin.sdt_ar_capture

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.MediaMuxer
import java.io.File
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * H.264 MP4 encoder fed with packed I420 frames on its own thread.
 *
 * The caller takes a buffer with [obtainBuffer] (null = encoder busy → drop the frame), fills it and [submit]s it.
 * Every submitted frame is encoded, so frame *i* submitted is frame *i* in the file.
 */
class VideoEncoder(
    private val file: File,
    val width: Int,
    val height: Int,
    fps: Int,
    private val onError: (String) -> Unit,
) {
    private class Pending(val data: ByteArray, val ptsUs: Long)

    private val codec: MediaCodec
    private val muxer: MediaMuxer
    private val free = ArrayBlockingQueue<ByteArray>(POOL)
    private val queue = ArrayBlockingQueue<Pending>(POOL)
    private val done = CountDownLatch(1)
    private var track = -1
    private var muxerStarted = false
    private var lastPtsUs = 0L
    private var samples = 0

    @Volatile private var stopping = false
    @Volatile private var cancelled = false
    @Volatile var failure: String? = null
        private set

    init {
        val bitrate = (width.toLong() * height * fps * 12 / 100).coerceIn(4_000_000L, 20_000_000L).toInt()
        val format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height).apply {
            setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible)
            setInteger(MediaFormat.KEY_BIT_RATE, bitrate)
            setInteger(MediaFormat.KEY_FRAME_RATE, fps)
            setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
        }
        codec = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
        try {
            codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
            codec.start()
        } catch (e: Exception) {
            codec.release()
            throw e
        }
        file.delete()
        muxer = MediaMuxer(file.path, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
        repeat(POOL) { free.offer(ByteArray(width * height * 3 / 2)) }
        Thread({ loop() }, "sdt-video-encoder").start()
    }

    fun obtainBuffer(): ByteArray? = if (stopping || failure != null) null else free.poll()

    fun submit(data: ByteArray, ptsUs: Long): Boolean {
        if (stopping || failure != null || !queue.offer(Pending(data, ptsUs))) {
            free.offer(data)
            return false
        }
        return true
    }

    /** Flushes and closes the file; blocks (call off the GL thread). Returns an error message or null. */
    fun finish(timeoutS: Long = 60): String? {
        stopping = true
        if (!done.await(timeoutS, TimeUnit.SECONDS)) return "the video encoder did not finish in time"
        return failure ?: if (samples == 0) "no video frames were encoded" else null
    }

    /** Stops without finalising and deletes the file. */
    fun cancel() {
        cancelled = true
        stopping = true
        done.await(5, TimeUnit.SECONDS)
        file.delete()
    }

    private fun loop() {
        val info = MediaCodec.BufferInfo()
        try {
            while (!cancelled) {
                val p = queue.poll(10, TimeUnit.MILLISECONDS)
                if (p != null) {
                    feed(p, info)
                    free.offer(p.data)
                } else if (stopping) {
                    break
                }
                drain(info, false)
            }
            if (!cancelled) {
                var idx = codec.dequeueInputBuffer(10_000)
                var tries = 0
                while (idx < 0) {
                    drain(info, false)
                    if (++tries > 300) throw IllegalStateException("encoder input stalled at end of stream")
                    idx = codec.dequeueInputBuffer(10_000)
                }
                codec.queueInputBuffer(idx, 0, 0, lastPtsUs + 1, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                drain(info, true)
            }
        } catch (e: Exception) {
            val msg = e.message ?: e.javaClass.simpleName
            failure = msg
            if (!cancelled) onError(msg)
        } finally {
            release()
            done.countDown()
        }
    }

    private fun feed(p: Pending, info: MediaCodec.BufferInfo) {
        var idx = codec.dequeueInputBuffer(10_000)
        var tries = 0
        while (idx < 0) {
            drain(info, false)
            if (++tries > 300) throw IllegalStateException("encoder input stalled") // ~3 s
            idx = codec.dequeueInputBuffer(10_000)
        }
        val image = codec.getInputImage(idx)
        val size = width * height * 3 / 2
        if (image != null) {
            Yuv.fromI420(p.data, width, height, image)
        } else {
            val buf = codec.getInputBuffer(idx) ?: throw IllegalStateException("no encoder input buffer")
            buf.clear()
            buf.put(p.data, 0, size)
        }
        codec.queueInputBuffer(idx, 0, size, p.ptsUs, 0)
        lastPtsUs = p.ptsUs
    }

    private fun drain(info: MediaCodec.BufferInfo, endOfStream: Boolean) {
        var idle = 0
        while (true) {
            val idx = codec.dequeueOutputBuffer(info, if (endOfStream) 10_000 else 0)
            when {
                idx == MediaCodec.INFO_TRY_AGAIN_LATER -> {
                    if (!endOfStream) return
                    if (++idle > 500) throw IllegalStateException("encoder did not finish") // ~5 s
                }
                idx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                    check(!muxerStarted) { "output format changed twice" }
                    track = muxer.addTrack(codec.outputFormat)
                    muxer.start()
                    muxerStarted = true
                }
                idx >= 0 -> {
                    val out = codec.getOutputBuffer(idx) ?: throw IllegalStateException("no encoder output buffer")
                    if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) info.size = 0
                    if (info.size > 0 && muxerStarted) {
                        out.position(info.offset)
                        out.limit(info.offset + info.size)
                        muxer.writeSampleData(track, out, info)
                        samples++
                    }
                    codec.releaseOutputBuffer(idx, false)
                    if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) return
                }
            }
        }
    }

    private fun release() {
        try {
            codec.stop()
        } catch (_: Exception) {
        }
        codec.release()
        try {
            if (muxerStarted) muxer.stop()
        } catch (e: Exception) {
            if (failure == null && !cancelled) failure = "could not finalise the MP4: ${e.message}"
        }
        muxer.release()
    }

    private companion object {
        const val POOL = 4
    }
}
