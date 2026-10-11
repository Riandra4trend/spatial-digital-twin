package com.spatialtwin.sdt_ar_capture

import android.app.Activity
import android.app.Application
import android.content.Context
import android.hardware.display.DisplayManager
import android.opengl.GLSurfaceView
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.StatFs
import android.view.Display
import android.view.WindowManager
import com.google.ar.core.ArCoreApk
import com.google.ar.core.Camera
import com.google.ar.core.CameraConfig
import com.google.ar.core.CameraConfigFilter
import com.google.ar.core.Config
import com.google.ar.core.DepthPoint
import com.google.ar.core.Frame
import com.google.ar.core.LightEstimate
import com.google.ar.core.Plane
import com.google.ar.core.Point
import com.google.ar.core.Session
import com.google.ar.core.TrackingFailureReason
import com.google.ar.core.TrackingState
import com.google.ar.core.exceptions.CameraNotAvailableException
import com.google.ar.core.exceptions.DeadlineExceededException
import com.google.ar.core.exceptions.NotYetAvailableException
import com.google.ar.core.exceptions.ResourceExhaustedException
import com.google.ar.core.exceptions.SessionPausedException
import com.google.ar.core.exceptions.UnavailableApkTooOldException
import com.google.ar.core.exceptions.UnavailableArcoreNotInstalledException
import com.google.ar.core.exceptions.UnavailableDeviceNotCompatibleException
import com.google.ar.core.exceptions.UnavailableSdkTooOldException
import com.google.ar.core.exceptions.UnavailableUserDeclinedInstallationException
import java.io.BufferedWriter
import java.io.File
import java.io.IOException
import java.nio.ByteOrder
import java.util.EnumSet
import java.util.Locale
import java.util.concurrent.ConcurrentLinkedQueue
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.abs

private fun f6(v: Double) = String.format(Locale.US, "%.6f", v) // Locale.US: never a decimal comma in JSON
private fun f4(v: Double) = String.format(Locale.US, "%.4f", v)

/**
 * ARCore session + capture writer. `update` runs on the GL thread of the preview; method-channel calls arrive on the
 * main thread; finalising runs on a worker thread.
 *
 * Invariant: line *i* of frames.jsonl describes the *i*-th frame submitted to the encoder.
 */
class ArController(private val context: Context, private val emit: (Map<String, Any?>) -> Unit) {
    interface Callback {
        fun success(value: Any?)
        fun error(code: String, message: String)
    }

    private sealed class Outcome {
        class Ok(val summary: Map<String, Any?>) : Outcome()
        class Err(val code: String, val message: String) : Outcome()
    }

    private class Recording(val dir: File, val jsonl: BufferedWriter, depth: Boolean, val depthEveryNth: Int) {
        var encoder: VideoEncoder? = null
        var width = 0
        var height = 0
        var frames = 0
        var depthFrames = 0
        var dropped = 0
        var firstTs = -1L
        var lastTs = -1L
        var depthEnabled = depth
        var depthChecked = false
        var depthWidth = 0
        var depthHeight = 0
        var depthDisabledReason: String? = null
        val io: ExecutorService = Executors.newSingleThreadExecutor()

        @Volatile var failure: String? = null
    }

    private class HitRequest(val x: Float, val y: Float, val cb: Callback) {
        val done = AtomicBoolean(false)
    }

    private val main = Handler(Looper.getMainLooper())
    private val sessionLock = Any()
    private val recLock = Any()
    private val hitRequests = ConcurrentLinkedQueue<HitRequest>()

    private var activity: Activity? = null
    private var glView: GLSurfaceView? = null
    private var session: Session? = null
    @Volatile private var resumed = false
    @Volatile private var sessionStarted = false
    private var depthSupported = false
    private var cachedDepthSupport: Boolean? = null
    @Volatile private var boundTexture = -1
    @Volatile private var displayDirty = true
    @Volatile private var viewW = 1
    @Volatile private var viewH = 1
    private var lastFrameTs = 0L
    private var lastTelemetryNs = 0L
    private var lastFreeCheckNs = 0L
    private var freeBytesCache: Long? = null

    // Guarded by recLock.
    private var rec: Recording? = null
    private var finishing = false
    private var pendingResult: Outcome? = null
    private val waiters = mutableListOf<Callback>()

    private val lifecycle = object : Application.ActivityLifecycleCallbacks {
        override fun onActivityPaused(a: Activity) {
            if (a === activity) onHostPause()
        }

        override fun onActivityResumed(a: Activity) {
            if (a === activity) onHostResume()
        }

        override fun onActivityCreated(a: Activity, savedInstanceState: Bundle?) {}
        override fun onActivityStarted(a: Activity) {}
        override fun onActivityStopped(a: Activity) {}
        override fun onActivitySaveInstanceState(a: Activity, outState: Bundle) {}
        override fun onActivityDestroyed(a: Activity) {}
    }

    // ---------------------------------------------------------------- activity / view wiring

    fun attachActivity(a: Activity) {
        detachActivity()
        activity = a
        a.application.registerActivityLifecycleCallbacks(lifecycle)
    }

    fun detachActivity() {
        activity?.application?.unregisterActivityLifecycleCallbacks(lifecycle)
        activity = null
    }

    fun attachView(v: GLSurfaceView) {
        glView = v
    }

    fun detachView(v: GLSurfaceView) {
        if (glView === v) glView = null
        boundTexture = -1
    }

    /** GL thread: a new GL context means a new camera texture. */
    fun onSurfaceCreated() {
        boundTexture = -1
    }

    fun onSurfaceChanged(width: Int, height: Int) {
        viewW = width
        viewH = height
        displayDirty = true
    }

    private fun onHostPause() {
        autoStop("Recording stopped because the app went to the background.")
        synchronized(sessionLock) {
            if (resumed) {
                session?.pause()
                resumed = false
            }
        }
        glView?.onPause()
    }

    private fun onHostResume() {
        if (sessionStarted) {
            try {
                synchronized(sessionLock) {
                    session?.resume()
                    resumed = session != null
                    displayDirty = true
                }
            } catch (e: CameraNotAvailableException) {
                emit(mapOf("type" to "error", "message" to "The camera is in use by another app."))
            } catch (e: Exception) {
                emit(mapOf("type" to "error", "message" to (e.message ?: "The AR session could not resume.")))
            }
        }
        glView?.onResume()
    }

    fun release() {
        stopSession()
        detachActivity()
    }

    // ---------------------------------------------------------------- capabilities / install

    fun capabilities(): Map<String, Any?> {
        val availability = ArCoreApk.getInstance().checkAvailability(context)
        val supported = availability.isSupported || availability.isTransient
        if (cachedDepthSupport == null) {
            cachedDepthSupport = session?.isDepthModeSupported(Config.DepthMode.AUTOMATIC)
                ?: if (availability == ArCoreApk.Availability.SUPPORTED_INSTALLED) {
                    try {
                        val s = Session(context)
                        val r = s.isDepthModeSupported(Config.DepthMode.AUTOMATIC)
                        s.close()
                        r
                    } catch (e: Exception) {
                        null
                    }
                } else {
                    null
                }
        }
        return mapOf(
            "platform" to "android",
            "ar_supported" to supported,
            "has_lidar" to false,
            "has_depth_api" to (cachedDepthSupport ?: false),
            "model" to "${Build.MANUFACTURER} ${Build.MODEL}",
            "os" to "Android ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT})",
            "arcore" to availability.name,
            "unsupported_reason" to if (supported) null else "ARCore is not supported on this device (${availability.name}).",
        )
    }

    /** Main thread. Opens the Play Store when Google Play Services for AR is missing or too old. */
    fun ensureInstalled(userRequested: Boolean): String {
        val a = activity ?: return "unsupported"
        return try {
            when (ArCoreApk.getInstance().requestInstall(a, userRequested)) {
                ArCoreApk.InstallStatus.INSTALLED -> "ready"
                ArCoreApk.InstallStatus.INSTALL_REQUESTED -> "install_requested"
            }
        } catch (e: UnavailableUserDeclinedInstallationException) {
            "declined"
        } catch (e: Exception) {
            "unsupported"
        }
    }

    // ---------------------------------------------------------------- session

    /** Main thread. */
    fun startSession(depth: Boolean, cb: Callback) {
        try {
            synchronized(sessionLock) {
                val s = session ?: Session(context).also { session = it }
                if (resumed) {
                    s.pause()
                    resumed = false
                }
                val filter = CameraConfigFilter(s)
                    .setFacingDirection(CameraConfig.FacingDirection.BACK)
                    .setTargetFps(EnumSet.of(CameraConfig.TargetFps.TARGET_FPS_30))
                pickCameraConfig(s.getSupportedCameraConfigs(filter))?.let { s.cameraConfig = it }
                depthSupported = s.isDepthModeSupported(Config.DepthMode.AUTOMATIC)
                cachedDepthSupport = depthSupported
                val config = Config(s).apply {
                    focusMode = Config.FocusMode.AUTO
                    updateMode = Config.UpdateMode.LATEST_CAMERA_IMAGE
                    planeFindingMode = Config.PlaneFindingMode.HORIZONTAL
                    lightEstimationMode = Config.LightEstimationMode.AMBIENT_INTENSITY
                    depthMode = if (depth && depthSupported) Config.DepthMode.AUTOMATIC else Config.DepthMode.DISABLED
                }
                s.configure(config)
                s.resume()
                resumed = true
                displayDirty = true
            }
            sessionStarted = true
            activity?.window?.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
            cb.success(null)
        } catch (e: UnavailableArcoreNotInstalledException) {
            cb.error("arcore_not_installed", "Install Google Play Services for AR to record with AR.")
        } catch (e: UnavailableApkTooOldException) {
            cb.error("arcore_not_installed", "Update Google Play Services for AR to record with AR.")
        } catch (e: UnavailableUserDeclinedInstallationException) {
            cb.error("arcore_not_installed", "Google Play Services for AR is required to record with AR.")
        } catch (e: UnavailableSdkTooOldException) {
            cb.error("unsupported", "This app version is too old for the installed ARCore; update the app.")
        } catch (e: UnavailableDeviceNotCompatibleException) {
            cb.error("unsupported", "This device does not support ARCore.")
        } catch (e: CameraNotAvailableException) {
            cb.error("camera_unavailable", "The camera is in use by another app.")
        } catch (e: SecurityException) {
            cb.error("camera_permission", "Camera permission is required.")
        } catch (e: Exception) {
            cb.error("session_failed", e.message ?: e.javaClass.simpleName)
        }
    }

    /** 30 fps back camera; prefer the largest 4:3 CPU image ≥ 1280 px (depth maps are 4:3), never wider than 1920. */
    private fun pickCameraConfig(configs: List<CameraConfig>): CameraConfig? {
        val ok = configs.filter { it.imageSize.width <= 1920 }
        val fourThree = ok.filter {
            abs(it.imageSize.width.toDouble() / it.imageSize.height - 4.0 / 3.0) < 0.02 && it.imageSize.width >= 1280
        }
        return fourThree.ifEmpty { ok }.maxByOrNull { it.imageSize.width * it.imageSize.height } ?: configs.firstOrNull()
    }

    /** Main thread. Drops any recording in progress. */
    fun stopSession() {
        synchronized(recLock) {
            rec?.let { r ->
                rec = null
                Thread({ discardFiles(r) }, "sdt-capture-discard").start()
            }
        }
        synchronized(sessionLock) {
            try {
                session?.pause()
                session?.close()
            } catch (_: Exception) {
            }
            session = null
            resumed = false
            boundTexture = -1
        }
        sessionStarted = false
        main.post { activity?.window?.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON) }
    }

    private fun displayRotation(): Int {
        val dm = context.getSystemService(Context.DISPLAY_SERVICE) as DisplayManager
        return dm.getDisplay(Display.DEFAULT_DISPLAY)?.rotation ?: 0
    }

    /** GL thread: advances the session; returns the frame to draw or null. */
    fun update(textureId: Int): Frame? {
        synchronized(sessionLock) {
            val s = session ?: return null
            if (!resumed) return null
            if (textureId != boundTexture) {
                s.setCameraTextureName(textureId)
                boundTexture = textureId
            }
            if (displayDirty) {
                s.setDisplayGeometry(displayRotation(), viewW, viewH)
                displayDirty = false
            }
            val frame = try {
                s.update()
            } catch (e: CameraNotAvailableException) {
                emit(mapOf("type" to "error", "message" to "The camera is not available."))
                return null
            } catch (e: SessionPausedException) {
                return null
            } catch (e: Exception) {
                return null
            }
            onFrame(s, frame)
            return frame
        }
    }

    private fun onFrame(s: Session, frame: Frame) {
        val camera = frame.camera
        answerHitTests(frame)
        val ts = frame.timestamp
        if (ts == 0L || ts == lastFrameTs) return // LATEST_CAMERA_IMAGE: the GL loop runs faster than the camera
        lastFrameTs = ts
        synchronized(recLock) { rec?.let { record(it, frame, camera, ts) } }
        if (ts - lastTelemetryNs >= 100_000_000L) {
            lastTelemetryNs = ts
            telemetry(s, frame, camera, ts)
        }
    }

    // ---------------------------------------------------------------- recording

    /** Main thread. */
    fun startRecording(dir: File, depth: Boolean, everyNth: Int, cb: Callback) {
        if (session == null || !resumed) {
            cb.error("session_failed", "The AR session is not running.")
            return
        }
        synchronized(recLock) {
            if (rec != null || finishing) {
                cb.error("already_recording", "A recording is already in progress.")
                return
            }
            try {
                if (!dir.exists() && !dir.mkdirs()) throw IOException("cannot create ${dir.path}")
                val withDepth = depth && depthSupported
                if (withDepth && !File(dir, "depth").let { it.exists() || it.mkdirs() }) {
                    throw IOException("cannot create ${dir.path}/depth")
                }
                discardPendingLocked()
                rec = Recording(dir, File(dir, "frames.jsonl").bufferedWriter(), withDepth, maxOf(1, everyNth))
                cb.success(null)
            } catch (e: Exception) {
                cb.error("io_error", e.message ?: "cannot write to ${dir.path}")
            }
        }
    }

    /** GL thread, holding recLock. */
    private fun record(r: Recording, frame: Frame, camera: Camera, ts: Long) {
        if (r.failure != null) return
        if (r.lastTs >= 0 && ts - r.lastTs < 26_000_000L) return // cap at ~30 fps
        val image = try {
            frame.acquireCameraImage()
        } catch (e: NotYetAvailableException) {
            return
        } catch (e: DeadlineExceededException) {
            r.dropped++
            return
        } catch (e: ResourceExhaustedException) {
            r.dropped++
            return
        }
        image.use { img ->
            var enc = r.encoder
            if (enc == null) {
                enc = try {
                    VideoEncoder(File(r.dir, "video.mp4"), img.width, img.height, 30) { msg ->
                        r.failure = msg
                        emit(mapOf("type" to "recording_failed", "message" to "Video encoding failed: $msg"))
                    }
                } catch (e: Exception) {
                    fail(r, "Could not start the H.264 encoder for ${img.width}×${img.height}: ${e.message}")
                    return
                }
                r.encoder = enc
                r.width = img.width
                r.height = img.height
            }
            if (img.width != r.width || img.height != r.height) {
                r.dropped++
                return
            }
            val buf = enc.obtainBuffer()
            if (buf == null) {
                r.dropped++ // encoder busy
                return
            }
            Yuv.toI420(img, buf)
            val first = if (r.firstTs < 0) ts else r.firstTs
            if (!enc.submit(buf, (ts - first) / 1000L)) {
                r.dropped++
                return
            }
            r.firstTs = first
        }
        r.lastTs = ts
        val i = r.frames++

        val pose = FloatArray(16)
        camera.pose.toMatrix(pose, 0) // column-major, OpenGL camera axes, relative to the CPU image orientation
        val intr = camera.imageIntrinsics
        val dims = intr.imageDimensions
        val sx = if (dims[0] > 0) r.width.toDouble() / dims[0] else 1.0
        val sy = if (dims[1] > 0) r.height.toDouble() / dims[1] else 1.0
        val f = intr.focalLength
        val c = intr.principalPoint
        val (tracking, reason) = trackingOf(camera)
        val sb = StringBuilder(720)
        sb.append("{\"i\":").append(i)
            .append(",\"t\":").append(f6((ts - r.firstTs) / 1e9))
            .append(",\"ts\":").append(f6(ts / 1e9))
            .append(",\"pose\":[")
        for (k in 0 until 16) {
            if (k > 0) sb.append(',')
            sb.append(f6(pose[k].toDouble()))
        }
        sb.append("],\"intrinsics\":[").append(f4(f[0] * sx)).append(',').append(f4(f[1] * sy)).append(',')
            .append(f4(c[0] * sx)).append(',').append(f4(c[1] * sy))
            .append("],\"image_size\":[").append(r.width).append(',').append(r.height)
            .append("],\"tracking\":\"").append(tracking).append('"')
        if (reason != null) sb.append(",\"tracking_reason\":\"").append(reason).append('"')
        if (r.depthEnabled && i % r.depthEveryNth == 0) {
            depth(r, frame, i)?.let { sb.append(",\"depth\":\"").append(it).append('"') }
        }
        sb.append("}\n")
        try {
            r.jsonl.write(sb.toString())
        } catch (e: IOException) {
            fail(r, "Could not write frames.jsonl (is the storage full?)")
        }
    }

    /** GL thread: copies the smoothed ARCore depth (mm) and writes the PNG on the recording's IO thread. */
    private fun depth(r: Recording, frame: Frame, i: Int): String? {
        val image = try {
            frame.acquireDepthImage16Bits()
        } catch (e: NotYetAvailableException) {
            return null
        } catch (e: Exception) {
            return null
        }
        image.use { d ->
            val w = d.width
            val h = d.height
            if (!r.depthChecked) {
                r.depthChecked = true
                val camAspect = r.width.toDouble() / r.height
                if (abs(camAspect - w.toDouble() / h) / camAspect > 0.02) {
                    // The pipeline scales colour intrinsics to the depth size, which needs the same field of view.
                    r.depthEnabled = false
                    r.depthDisabledReason = "depth ${w}×$h does not match the camera image ${r.width}×${r.height}"
                    return null
                }
                r.depthWidth = w
                r.depthHeight = h
            }
            if (w != r.depthWidth || h != r.depthHeight) return null
            val plane = d.planes[0]
            val buf = plane.buffer.order(ByteOrder.LITTLE_ENDIAN)
            val rs = plane.rowStride
            val ps = plane.pixelStride
            val px = ShortArray(w * h)
            for (y in 0 until h) {
                val base = y * rs
                for (x in 0 until w) px[y * w + x] = buf.getShort(base + x * ps)
            }
            val name = String.format(Locale.US, "depth/%06d.png", i)
            val file = File(r.dir, name)
            r.io.execute {
                try {
                    PngWriter.gray16(file, w, h, px)
                } catch (e: Exception) {
                    file.delete()
                }
            }
            r.depthFrames++
            return name
        }
    }

    /** Holding recLock: mark the recording failed; Dart cancels it. */
    private fun fail(r: Recording, message: String) {
        if (r.failure != null) return
        r.failure = message
        emit(mapOf("type" to "recording_failed", "message" to message))
    }

    /** Main thread. */
    fun stopRecording(cb: Callback) {
        val r: Recording
        synchronized(recLock) {
            if (finishing) {
                waiters.add(cb)
                return
            }
            val current = rec
            if (current == null) {
                val p = pendingResult
                pendingResult = null
                if (p != null) deliver(p, listOf(cb)) else cb.error("not_recording", "No recording is in progress.")
                return
            }
            rec = null
            finishing = true
            r = current
        }
        Thread({ finalize(r, cb) }, "sdt-capture-finalize").start()
    }

    /** Main thread. */
    fun cancelRecording(cb: Callback) {
        var r: Recording? = null
        synchronized(recLock) {
            r = rec
            rec = null
            discardPendingLocked()
        }
        val toDiscard = r
        Thread({
            if (toDiscard != null) discardFiles(toDiscard)
            cb.success(null)
        }, "sdt-capture-cancel").start()
    }

    private fun autoStop(message: String) {
        val r: Recording
        synchronized(recLock) {
            r = rec ?: return
            rec = null
            finishing = true
        }
        Thread({
            finalize(r, null) { emit(mapOf("type" to "interrupted", "auto_stopped" to true, "message" to message)) }
        }, "sdt-capture-autostop").start()
    }

    private fun finalize(r: Recording, cb: Callback?, after: (() -> Unit)? = null) {
        val outcome = try {
            finishFiles(r)
        } catch (e: Exception) {
            r.dir.deleteRecursively()
            Outcome.Err("io_error", e.message ?: "finalising the capture failed")
        }
        val targets: List<Callback>
        synchronized(recLock) {
            finishing = false
            targets = listOfNotNull(cb) + waiters
            waiters.clear()
            if (targets.isEmpty()) pendingResult = outcome
        }
        deliver(outcome, targets)
        after?.invoke()
    }

    private fun finishFiles(r: Recording): Outcome {
        try {
            r.jsonl.close()
        } catch (_: IOException) {
        }
        r.io.shutdown()
        r.io.awaitTermination(60, TimeUnit.SECONDS)
        val enc = r.encoder
        val failure = r.failure
        if (failure != null) {
            enc?.cancel()
            r.dir.deleteRecursively()
            return Outcome.Err("encoder_failed", failure)
        }
        if (enc == null || r.frames == 0) {
            enc?.cancel()
            r.dir.deleteRecursively()
            return Outcome.Err("no_frames", "Nothing was recorded — wait until tracking has started.")
        }
        val err = enc.finish()
        if (err != null) {
            r.dir.deleteRecursively()
            return Outcome.Err("encoder_failed", "The video could not be finalised: $err")
        }
        val duration = (r.lastTs - r.firstTs) / 1e9 + 1.0 / 30
        val summary = hashMapOf<String, Any?>(
            "directory" to r.dir.path,
            "video_file" to "video.mp4",
            "frames" to r.frames,
            "depth_frames" to r.depthFrames,
            "duration_s" to duration,
            "width" to r.width,
            "height" to r.height,
            "fps" to r.frames / maxOf(duration, 0.001),
            "codec" to "h264",
            "dropped" to r.dropped,
            "depth_every_nth" to r.depthEveryNth,
            "depth_disabled_reason" to r.depthDisabledReason,
        )
        if (r.depthFrames > 0) {
            summary["depth_source"] = "arcore_depth"
            summary["depth_width"] = r.depthWidth
            summary["depth_height"] = r.depthHeight
        }
        return Outcome.Ok(summary)
    }

    private fun discardFiles(r: Recording) {
        try {
            r.jsonl.close()
        } catch (_: IOException) {
        }
        r.io.shutdownNow()
        r.encoder?.cancel()
        r.dir.deleteRecursively()
    }

    /** Holding recLock. */
    private fun discardPendingLocked() {
        val p = pendingResult
        if (p is Outcome.Ok) (p.summary["directory"] as? String)?.let { File(it).deleteRecursively() }
        pendingResult = null
    }

    private fun deliver(outcome: Outcome, targets: List<Callback>) {
        for (cb in targets) {
            when (outcome) {
                is Outcome.Ok -> cb.success(outcome.summary)
                is Outcome.Err -> cb.error(outcome.code, outcome.message)
            }
        }
    }

    // ---------------------------------------------------------------- hit tests (scale reference)

    /** Main thread. Answered on the next GL frame, or null after 2 s. */
    fun hitTest(nx: Float, ny: Float, cb: Callback) {
        if (session == null || !resumed) {
            cb.success(null)
            return
        }
        val req = HitRequest(nx, ny, cb)
        hitRequests.add(req)
        main.postDelayed({ if (req.done.compareAndSet(false, true)) cb.success(null) }, 2000)
    }

    private fun answerHitTests(frame: Frame) {
        while (true) {
            val req = hitRequests.poll() ?: break
            if (!req.done.compareAndSet(false, true)) continue
            val hits = try {
                frame.hitTest(req.x * viewW, req.y * viewH)
            } catch (e: Exception) {
                emptyList()
            }
            val hit = hits.firstOrNull { h ->
                when (val t = h.trackable) {
                    is Plane -> t.isPoseInPolygon(h.hitPose)
                    is Point -> t.orientationMode == Point.OrientationMode.ESTIMATED_SURFACE_NORMAL
                    is DepthPoint -> true
                    else -> false
                }
            } ?: hits.firstOrNull()
            val p = hit?.hitPose
            req.cb.success(p?.let { listOf(it.tx().toDouble(), it.ty().toDouble(), it.tz().toDouble()) })
        }
    }

    // ---------------------------------------------------------------- telemetry

    private fun trackingOf(camera: Camera): Pair<String, String?> = when (camera.trackingState) {
        TrackingState.TRACKING -> "normal" to null
        TrackingState.PAUSED -> "limited" to when (camera.trackingFailureReason) {
            TrackingFailureReason.EXCESSIVE_MOTION -> "excessive_motion"
            TrackingFailureReason.INSUFFICIENT_FEATURES -> "insufficient_features"
            TrackingFailureReason.INSUFFICIENT_LIGHT -> "insufficient_light"
            TrackingFailureReason.CAMERA_UNAVAILABLE -> "camera_unavailable"
            TrackingFailureReason.BAD_STATE -> "bad_state"
            else -> "initializing"
        }
        else -> "not_available" to null
    }

    private fun telemetry(s: Session, frame: Frame, camera: Camera, ts: Long) {
        val pose = FloatArray(16)
        camera.pose.toMatrix(pose, 0)
        val intr = camera.imageIntrinsics
        val f = intr.focalLength
        val c = intr.principalPoint
        val dims = intr.imageDimensions
        val (tracking, reason) = trackingOf(camera)
        val m = HashMap<String, Any?>()
        m["type"] = "telemetry"
        m["ts"] = ts / 1e9
        m["pose"] = pose.map { it.toDouble() }
        m["intrinsics"] = listOf(f[0].toDouble(), f[1].toDouble(), c[0].toDouble(), c[1].toDouble())
        m["image_size"] = listOf(dims[0], dims[1])
        m["tracking"] = tracking
        if (reason != null) m["tracking_reason"] = reason
        val le = frame.lightEstimate
        if (le.state == LightEstimate.State.VALID) m["light"] = le.pixelIntensity.toDouble()
        m["light_unit"] = "pixel_intensity"
        synchronized(recLock) {
            val r = rec
            m["recording"] = r != null
            if (r != null) {
                m["frames"] = r.frames
                m["depth_frames"] = r.depthFrames
                m["dropped"] = r.dropped
                if (r.firstTs >= 0) m["t"] = (r.lastTs - r.firstTs) / 1e9
            }
        }
        floorY(s, pose[13])?.let { m["floor_y"] = it }
        points(frame)?.let { m["points"] = it }
        thermal()?.let { m["thermal"] = it }
        if (ts - lastFreeCheckNs > 2_000_000_000L) {
            lastFreeCheckNs = ts
            freeBytesCache = freeBytes(null)
        }
        freeBytesCache?.let { m["free_bytes"] = it }
        emit(m)
    }

    /** Lowest tracked upward-facing plane at least 0.9 m below the camera (table tops are higher). */
    private fun floorY(s: Session, camY: Float): Double? {
        var best: Float? = null
        for (p in s.getAllTrackables(Plane::class.java)) {
            if (p.trackingState != TrackingState.TRACKING || p.subsumedBy != null) continue
            if (p.type != Plane.Type.HORIZONTAL_UPWARD_FACING) continue
            val y = p.centerPose.ty()
            if (y < camY - 0.9f && (best == null || y < best)) best = y
        }
        return best?.toDouble()
    }

    private fun points(frame: Frame): List<Double>? = try {
        frame.acquirePointCloud().use { pc ->
            val b = pc.points // x, y, z, confidence
            val base = b.position()
            val n = b.remaining() / 4
            if (n == 0) {
                null
            } else {
                val step = maxOf(1, n / 64)
                val out = ArrayList<Double>(minOf(n, 64) * 3)
                var k = 0
                while (k < n && out.size < 64 * 3) {
                    val o = base + k * 4
                    if (b.get(o + 3) >= 0.3f) {
                        out.add(b.get(o).toDouble())
                        out.add(b.get(o + 1).toDouble())
                        out.add(b.get(o + 2).toDouble())
                    }
                    k += step
                }
                out
            }
        }
    } catch (e: Exception) {
        null
    }

    private fun thermal(): String? {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return null
        val pm = context.getSystemService(Context.POWER_SERVICE) as PowerManager
        return when (pm.currentThermalStatus) {
            PowerManager.THERMAL_STATUS_NONE, PowerManager.THERMAL_STATUS_LIGHT -> "nominal"
            PowerManager.THERMAL_STATUS_MODERATE -> "fair"
            PowerManager.THERMAL_STATUS_SEVERE -> "serious"
            else -> "critical"
        }
    }

    fun freeBytes(path: String?): Long? = try {
        StatFs(path ?: context.filesDir.path).availableBytes
    } catch (e: Exception) {
        null
    }
}
