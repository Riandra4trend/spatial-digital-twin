Pod::Spec.new do |s|
  s.name             = 'sdt_ar_capture'
  s.version          = '1.0.0'
  s.summary          = 'ARKit walkthrough recorder for the Spatial Digital Twin capture app.'
  s.description      = 'Records H.264 video, per-frame ARKit camera poses/intrinsics and LiDAR depth into a capture bundle.'
  s.homepage         = 'https://example.invalid/spatial-digital-twin'
  s.license          = { :type => 'Proprietary', :text => 'Copyright (c) Spatial Digital Twin authors.' }
  s.author           = { 'Spatial Digital Twin' => 'dev@example.invalid' }
  s.source           = { :path => '.' }
  s.source_files     = 'Classes/**/*'
  s.dependency 'Flutter'
  s.platform         = :ios, '13.0'
  s.frameworks       = 'ARKit', 'AVFoundation', 'SceneKit', 'CoreVideo'
  s.libraries        = 'compression'
  s.pod_target_xcconfig = { 'DEFINES_MODULE' => 'YES', 'EXCLUDED_ARCHS[sdk=iphonesimulator*]' => 'i386' }
  s.swift_version    = '5.0'
end
