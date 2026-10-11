package com.spatialtwin.sdt_ar_capture

import android.os.Handler
import android.os.Looper
import io.flutter.embedding.engine.plugins.FlutterPlugin
import io.flutter.embedding.engine.plugins.activity.ActivityAware
import io.flutter.embedding.engine.plugins.activity.ActivityPluginBinding
import io.flutter.plugin.common.EventChannel
import io.flutter.plugin.common.MethodCall
import io.flutter.plugin.common.MethodChannel
import java.io.File

/** Method channel `sdt_ar_capture`, event channel `sdt_ar_capture/telemetry`, platform view `sdt_ar_capture/preview`. */
class SdtArCapturePlugin : FlutterPlugin, MethodChannel.MethodCallHandler, EventChannel.StreamHandler, ActivityAware {
    private lateinit var channel: MethodChannel
    private lateinit var events: EventChannel
    private lateinit var controller: ArController
    private val main = Handler(Looper.getMainLooper())

    @Volatile private var sink: EventChannel.EventSink? = null

    override fun onAttachedToEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        controller = ArController(binding.applicationContext) { message -> main.post { sink?.success(message) } }
        channel = MethodChannel(binding.binaryMessenger, "sdt_ar_capture")
        channel.setMethodCallHandler(this)
        events = EventChannel(binding.binaryMessenger, "sdt_ar_capture/telemetry")
        events.setStreamHandler(this)
        binding.platformViewRegistry.registerViewFactory("sdt_ar_capture/preview", ArPreviewFactory(controller))
    }

    override fun onDetachedFromEngine(binding: FlutterPlugin.FlutterPluginBinding) {
        channel.setMethodCallHandler(null)
        events.setStreamHandler(null)
        controller.release()
    }

    override fun onAttachedToActivity(binding: ActivityPluginBinding) {
        controller.attachActivity(binding.activity)
    }

    override fun onDetachedFromActivityForConfigChanges() {
        controller.detachActivity()
    }

    override fun onReattachedToActivityForConfigChanges(binding: ActivityPluginBinding) {
        controller.attachActivity(binding.activity)
    }

    override fun onDetachedFromActivity() {
        controller.detachActivity()
    }

    /** Completes a channel result on the main thread, exactly once. */
    private fun callback(result: MethodChannel.Result): ArController.Callback = object : ArController.Callback {
        private var done = false

        override fun success(value: Any?) {
            main.post {
                if (!done) {
                    done = true
                    result.success(value)
                }
            }
        }

        override fun error(code: String, message: String) {
            main.post {
                if (!done) {
                    done = true
                    result.error(code, message, null)
                }
            }
        }
    }

    override fun onMethodCall(call: MethodCall, result: MethodChannel.Result) {
        when (call.method) {
            "capabilities" -> result.success(controller.capabilities())
            "ensureInstalled" -> result.success(controller.ensureInstalled(call.argument<Boolean>("user_requested") ?: true))
            "startSession" -> controller.startSession(call.argument<Boolean>("depth") ?: true, callback(result))
            "stopSession" -> {
                controller.stopSession()
                result.success(null)
            }
            "startRecording" -> {
                val dir = call.argument<String>("directory")
                if (dir.isNullOrEmpty()) {
                    result.error("io_error", "directory is required", null)
                } else {
                    controller.startRecording(
                        File(dir),
                        call.argument<Boolean>("depth") ?: true,
                        call.argument<Int>("depth_every_nth") ?: 3,
                        callback(result),
                    )
                }
            }
            "stopRecording" -> controller.stopRecording(callback(result))
            "cancelRecording" -> controller.cancelRecording(callback(result))
            "hitTest" -> controller.hitTest(
                (call.argument<Number>("x") ?: 0.5).toFloat(),
                (call.argument<Number>("y") ?: 0.5).toFloat(),
                callback(result),
            )
            // Markers are drawn by the Flutter overlay; app-specific external storage is never backed up.
            "addMarker", "clearMarkers", "excludeFromBackup" -> result.success(null)
            "freeDiskBytes" -> result.success(controller.freeBytes(call.argument<String>("path")))
            else -> result.notImplemented()
        }
    }

    override fun onListen(arguments: Any?, events: EventChannel.EventSink?) {
        sink = events
    }

    override fun onCancel(arguments: Any?) {
        sink = null
    }
}
