import { describe, expect, it } from "vitest";

import { closeMessage, ema, frameSize, nextDelay } from "./devicePush";

describe("device push pacing", () => {
  it("scales frames down to the longest side, never up", () => {
    expect(frameSize(1280, 720, 960)).toEqual([960, 540]);
    expect(frameSize(720, 1280, 960)).toEqual([540, 960]);
    expect(frameSize(640, 480, 960)).toEqual([640, 480]);
    expect(frameSize(0, 480, 960)).toEqual([0, 0]);
  });

  it("waits out the frame interval after the last send", () => {
    expect(nextDelay(null, 1000, 333)).toBe(0);
    expect(nextDelay(1000, 1100, 333)).toBe(233);
    expect(nextDelay(1000, 2000, 333)).toBe(0);
  });

  it("smooths numbers from the first sample", () => {
    expect(ema(null, 200)).toBe(200);
    expect(ema(200, 300, 0.5)).toBe(250);
  });
});

describe("closeMessage", () => {
  it("explains refusals and does not retry them", () => {
    expect(closeMessage(4401, "pairing token expired")).toEqual({ fatal: true, message: expect.stringMatching(/expired.*fresh QR/) });
    expect(closeMessage(4401, "bad signature").message).toMatch(/not valid/);
    expect(closeMessage(4404, "camera not found")).toMatchObject({ fatal: true, message: "This camera was removed from the space." });
    expect(closeMessage(4409, "another device took over this camera")).toEqual({ fatal: true, message: "Another device took over this camera." });
    expect(closeMessage(4403, "missing permission: camera:manage").message).toMatch(/manager or technician/);
    expect(closeMessage(4403, "this camera does not take frames from a browser").message).toBe("This camera does not take frames from a browser.");
  });

  it("retries network drops", () => {
    expect(closeMessage(1006, "")).toEqual({ fatal: false, message: "Connection lost — reconnecting…" });
    expect(closeMessage(1011, "server error").fatal).toBe(false);
  });
});
