import ARKit
import Flutter
import SceneKit
import UIKit

/// Creates the native camera preview (`ARSCNView`) that shares the recorder's `ARSession`.
final class ARPreviewFactory: NSObject, FlutterPlatformViewFactory {
  private let recorder: ARRecorder
  weak var current: ARPreview?

  init(recorder: ARRecorder) {
    self.recorder = recorder
    super.init()
  }

  func create(withFrame frame: CGRect, viewIdentifier viewId: Int64, arguments args: Any?) -> FlutterPlatformView {
    let preview = ARPreview(frame: frame, session: recorder.session)
    current = preview
    return preview
  }

  func createArgsCodec() -> FlutterMessageCodec & NSObjectProtocol {
    FlutterStandardMessageCodec.sharedInstance()
  }
}

final class ARPreview: NSObject, FlutterPlatformView {
  let sceneView: ARSCNView
  private var markers: [SCNNode] = []
  private var line: SCNNode?

  init(frame: CGRect, session: ARSession) {
    sceneView = ARSCNView(frame: frame)
    super.init()
    sceneView.session = session
    sceneView.scene = SCNScene()
    sceneView.automaticallyUpdatesLighting = true
    sceneView.debugOptions = [ARSCNDebugOptions.showFeaturePoints]  // visual feedback: textured areas track well
    sceneView.autoresizingMask = [.flexibleWidth, .flexibleHeight]
  }

  func view() -> UIView { sceneView }

  /// Normalised (0–1) view position → world point on an estimated plane or feature point.
  func hitTest(nx: CGFloat, ny: CGFloat) -> [Double]? {
    let pt = CGPoint(x: nx * sceneView.bounds.width, y: ny * sceneView.bounds.height)
    if let query = sceneView.raycastQuery(from: pt, allowing: .estimatedPlane, alignment: .any),
       let hit = sceneView.session.raycast(query).first {
      let c = hit.worldTransform.columns.3
      return [Double(c.x), Double(c.y), Double(c.z)]
    }
    if let hit = sceneView.hitTest(pt, types: [.featurePoint]).first {
      let c = hit.worldTransform.columns.3
      return [Double(c.x), Double(c.y), Double(c.z)]
    }
    return nil
  }

  func addMarker(_ p: [Double]) {
    let sphere = SCNSphere(radius: 0.015)
    sphere.firstMaterial?.diffuse.contents = UIColor.systemOrange
    sphere.firstMaterial?.lightingModel = .constant
    let node = SCNNode(geometry: sphere)
    node.position = SCNVector3(Float(p[0]), Float(p[1]), Float(p[2]))
    sceneView.scene.rootNode.addChildNode(node)
    markers.append(node)
    if markers.count >= 2 {
      let a = markers[markers.count - 2].position
      let b = markers[markers.count - 1].position
      let geometry = SCNGeometry(sources: [SCNGeometrySource(vertices: [a, b])],
                                 elements: [SCNGeometryElement(indices: [Int32(0), Int32(1)], primitiveType: .line)])
      geometry.firstMaterial?.diffuse.contents = UIColor.systemOrange
      geometry.firstMaterial?.lightingModel = .constant
      line?.removeFromParentNode()
      let node = SCNNode(geometry: geometry)
      sceneView.scene.rootNode.addChildNode(node)
      line = node
    }
  }

  func clearMarkers() {
    markers.forEach { $0.removeFromParentNode() }
    markers.removeAll()
    line?.removeFromParentNode()
    line = nil
  }
}
