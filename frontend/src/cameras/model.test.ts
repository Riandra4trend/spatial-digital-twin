import { describe, expect, it } from "vitest";

import type { CameraFull, StreamStatus } from "../api/cameras";
import { pushSocketUrl } from "../api/cameras";
import {
  cameraPhase, cameraPosition, checkStreamUrl, describeDevice, deviceLabel, deviceLink, isLocalHostname, streamNumbers, toPlanCamera,
} from "./model";

const stream = (s: Partial<StreamStatus>): StreamStatus => ({
  enabled: true, state: "running", fps: 5.84, detect_ms: 180, people: 3, last_frame_at: null, last_error: null,
  frame_size: [1280, 720], latency_ms: 240, detector: "yolox-s", has_file: true, settings: {}, ...s,
});

const cam = (c: Partial<CameraFull>): CameraFull => ({
  id: "c1", space_id: "s1", name: "Front door", source: "rtsp", external_id: null, level_id: "L0", image_size: [1280, 720],
  calibration: null, status: "uncalibrated", created_at: "2026-10-07T00:00:00Z", url_masked: null, coverage: null, stream: stream({}), ...c,
});

describe("cameraPhase", () => {
  it("names each state in plain words", () => {
    expect(cameraPhase(cam({})).phase).toBe("live");
    expect(cameraPhase(cam({})).hint).toBe("3 people in view");
    expect(cameraPhase(cam({ stream: stream({ people: 1 }) })).hint).toBe("1 person in view");
    expect(cameraPhase(cam({ stream: stream({ state: "connecting" }) })).tone).toContain("shimmer");
    expect(cameraPhase(cam({ stream: stream({ enabled: false, state: "stopped" }) })).phase).toBe("stopped");
    expect(cameraPhase(cam({ source: "file", stream: stream({ has_file: false, state: "idle" }) })).phase).toBe("needs_video");
    expect(cameraPhase(cam({ source: "browser", stream: stream({ state: "waiting_device" }) })).label).toBe("Waiting for device");
    const err = cameraPhase(cam({ stream: stream({ state: "error", last_error: "connection refused" }) }));
    expect(err).toMatchObject({ phase: "error", label: "Offline", detail: "connection refused" });
    expect(err.hint).toMatch(/retrying/);
    expect(cameraPhase(cam({ source: "prd1", stream: null })).phase).toBe("external");
  });
});

describe("numbers and links", () => {
  it("formats fps and latency", () => {
    expect(streamNumbers(stream({}))).toBe("5.8 fps · 240 ms");
    expect(streamNumbers(stream({ latency_ms: 1520, fps: null }))).toBe("1.5 s");
    expect(streamNumbers(null)).toBe("");
  });

  it("builds device links and push socket URLs", () => {
    expect(deviceLink("https://192.168.1.20:5173/", "abc", "t.k=n")).toBe("https://192.168.1.20:5173/device/abc?pair=t.k%3Dn");
    expect(deviceLink("http://localhost:5173", "abc")).toBe("http://localhost:5173/device/abc");
    expect(pushSocketUrl("abc", { pair: "p1", token: "jwt" }, { protocol: "https:", host: "10.0.0.2:5173" }))
      .toBe("wss://10.0.0.2:5173/api/v1/cameras/abc/push?pair=p1");
    expect(pushSocketUrl("abc", { token: "j w" }, { protocol: "http:", host: "localhost:5173" }))
      .toBe("ws://localhost:5173/api/v1/cameras/abc/push?token=j%20w");
  });

  it("recognises addresses a phone cannot reach", () => {
    expect(isLocalHostname("localhost")).toBe(true);
    expect(isLocalHostname("127.0.0.1")).toBe(true);
    expect(isLocalHostname("[::1]")).toBe(true);
    expect(isLocalHostname("192.168.1.20")).toBe(false);
    expect(isLocalHostname("twin.example.com")).toBe(false);
  });
});

describe("checkStreamUrl", () => {
  it("accepts camera URLs and explains what is wrong otherwise", () => {
    expect(checkStreamUrl("rtsp://admin:pw@192.168.1.64:554/Streaming/Channels/101")).toBeNull();
    expect(checkStreamUrl("https://cams.example.com/live/index.m3u8")).toBeNull();
    expect(checkStreamUrl("")).toMatch(/Enter/);
    expect(checkStreamUrl("rtsp://cam 1")).toMatch(/spaces/);
    expect(checkStreamUrl("file:///C:/Windows/win.ini")).toMatch(/rtsp/);
    expect(checkStreamUrl("192.168.1.64")).toMatch(/start with/);
  });
});

describe("describeDevice", () => {
  it("names common phones and laptops", () => {
    expect(describeDevice("Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1")).toBe("iPhone Safari");
    expect(describeDevice("Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0 Mobile Safari/537.36")).toBe("Android Chrome");
    expect(describeDevice("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0 Safari/537.36 Edg/154.0")).toBe("Windows Edge");
  });
});

describe("plan markers", () => {
  it("places an auto-calibrated camera at its pose and marks live cameras", () => {
    // camera at (4, 2, 3) looking along +y: world → camera R rows = x, down, forward
    const R = [[1, 0, 0], [0, 0, -1], [0, 1, 0]];
    const C = [4, 2, 3];
    const t = R.map((row) => -(row[0] * C[0] + row[1] * C[1] + row[2] * C[2]));
    const c = cam({ calibration: { pose: { R_wc: R, t_wc: t } }, coverage: [[3, 3], [5, 3], [6, 8], [2, 8]] });
    const pos = cameraPosition(c)!;
    expect(pos[0]).toBeCloseTo(4, 9);
    expect(pos[1]).toBeCloseTo(2, 9);
    expect(toPlanCamera(c)).toMatchObject({ id: "c1", name: "Front door", live: true, coverage: c.coverage });
    expect(cameraPosition(cam({}))).toBeNull();
  });
});

describe("deviceLabel", () => {
  it("names the camera facing in plain words", () => {
    expect(deviceLabel("Android Chrome · environment")).toBe("Android Chrome · back camera");
    expect(deviceLabel("iPhone Safari · user")).toBe("iPhone Safari · front camera");
    expect(deviceLabel("Windows Edge")).toBe("Windows Edge");
  });
});
