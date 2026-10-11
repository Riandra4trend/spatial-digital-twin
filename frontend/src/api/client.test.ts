import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError, errorHint, forgetUpload, isHeic, photoExt, photoUploadName, unfinishedUploads, uploadFingerprint, uploadPhotos,
  uploadScan, uploadVideo, videoUploadName, type UploadProgress,
} from "./client";

// ---------------------------------------------------------------------------------------------- browser stand-ins
const storage = new Map<string, string>();
const fakeStorage: Storage = {
  get length() { return storage.size; },
  clear: () => storage.clear(),
  getItem: (k) => storage.get(k) ?? null,
  key: (i) => [...storage.keys()][i] ?? null,
  removeItem: (k) => void storage.delete(k),
  setItem: (k, v) => void storage.set(k, String(v)),
};

interface FakeScan { id: string; kind: string; status: string; files: { name: string; size: number }[]; got: Map<string, number>; body: any }
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

/** In-memory implementation of the scan upload API (app/api/scans.py) with knobs for failure cases. */
class FakeServer {
  scans = new Map<string, FakeScan>();
  calls: string[] = [];
  inFlight = 0;
  maxInFlight = 0;
  putsDone = 0;
  onPut: ((n: number) => void) | null = null;
  afterCreate: ((scan: FakeScan) => void) | null = null;
  failPuts = 0; // next N PUTs answer 503
  completeError: { status: number; detail: unknown } | null = null;
  chunkSize = 8 * 1024 * 1024;
  private seq = 0;

  fetch = async (input: RequestInfo | URL, init: RequestInit = {}): Promise<Response> => {
    if (init.signal?.aborted) throw new DOMException("aborted", "AbortError");
    const url = new URL(String(input), "http://test");
    const method = init.method ?? "GET";
    const path = url.pathname.replace(/^\/api\/v1/, "");
    this.calls.push(`${method} ${path}${url.search}`);
    let m: RegExpExecArray | null;
    if (method === "POST" && (m = /^\/spaces\/([^/]+)\/scans$/.exec(path))) {
      const body = JSON.parse(String(init.body));
      const id = `scan${++this.seq}`;
      const scan: FakeScan = { id, kind: body.kind, status: "uploading", files: body.files, got: new Map(), body };
      this.scans.set(id, scan);
      const reply = json(201, { scan: this.out(scan), upload: this.session(scan) });
      this.afterCreate?.(scan);
      return reply;
    }
    if ((m = /^\/scans\/([^/]+)(\/[a-z]+)?$/.exec(path)) && method !== "PUT") {
      const scan = this.scans.get(m[1]);
      if (!scan) return json(404, { detail: "scan not found" });
      const action = m[2] ?? "";
      if (method === "GET" && action === "") return json(200, this.out(scan));
      if (method === "GET" && action === "/upload") return json(200, this.session(scan));
      if (method === "POST" && action === "/cancel") {
        scan.status = "cancelled";
        return json(200, this.out(scan));
      }
      if (method === "POST" && action === "/complete") {
        if (scan.status !== "uploading") return json(409, { detail: { code: "not_uploading", message: `scan is ${scan.status}` } });
        if (this.completeError) return json(this.completeError.status, { detail: this.completeError.detail });
        const missing = scan.files.filter((f) => (scan.got.get(f.name) ?? 0) !== f.size).map((f) => f.name);
        if (missing.length) return json(409, { detail: { code: "incomplete", message: "files are incomplete", files: missing } });
        scan.status = "queued";
        return json(200, this.out(scan));
      }
    }
    if (method === "PUT" && (m = /^\/scans\/([^/]+)\/files\/([^/]+)$/.exec(path))) {
      this.inFlight += 1;
      this.maxInFlight = Math.max(this.maxInFlight, this.inFlight);
      try {
        await new Promise((r) => setTimeout(r, 1));
        if (init.signal?.aborted) throw new DOMException("aborted", "AbortError");
        if (this.failPuts > 0) {
          this.failPuts -= 1;
          return json(503, { detail: "busy" });
        }
        const scan = this.scans.get(m[1])!;
        const name = decodeURIComponent(m[2]);
        const decl = scan.files.find((f) => f.name === name)!;
        const offset = Number(url.searchParams.get("offset"));
        const have = scan.got.get(name) ?? 0;
        if (offset !== have) return json(409, { detail: { code: "offset_mismatch", message: "offset", received: have } });
        const n = (await (init.body as Blob).arrayBuffer()).byteLength;
        if (n > this.chunkSize) return json(413, { detail: { code: "chunk_too_large", message: "too big" } });
        scan.got.set(name, have + n);
        this.putsDone += 1;
        this.onPut?.(this.putsDone);
        return json(200, { name, size: decl.size, received: have + n, complete: have + n === decl.size });
      } finally {
        this.inFlight -= 1;
      }
    }
    return json(404, { detail: `no route ${method} ${path}` });
  };

  out(scan: FakeScan) {
    return { id: scan.id, space_id: "sp1", twin_id: null, kind: scan.kind, status: scan.status, stage: null, progress: 0, quality: {}, error: null };
  }

  session(scan: FakeScan) {
    return { chunk_size: this.chunkSize, files: scan.files.map((f) => ({ name: f.name, size: f.size, received: scan.got.get(f.name) ?? 0 })) };
  }
}

const photo = (name: string, size: number, type = "image/jpeg", lastModified = 1_700_000_000_000) =>
  new File([new Uint8Array(size)], name, { type, lastModified });

let server: FakeServer;

beforeEach(() => {
  storage.clear();
  server = new FakeServer();
  vi.stubGlobal("localStorage", fakeStorage);
  vi.stubGlobal("window", { location: { origin: "http://test", protocol: "http:", host: "test" } });
  vi.stubGlobal("fetch", server.fetch);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

// ---------------------------------------------------------------------------------------------- pure helpers
describe("upload names", () => {
  it("renames photos in order with the extension the API expects", () => {
    expect(photoUploadName(1, { name: "IMG_1234.JPG", type: "image/jpeg" })).toBe("photo_0001.jpg");
    expect(photoUploadName(42, { name: "scan.jpeg", type: "" })).toBe("photo_0042.jpg");
    expect(photoUploadName(7, { name: "x.png", type: "image/png" })).toBe("photo_0007.png");
    expect(photoUploadName(600, { name: "frame", type: "image/webp" })).toBe("photo_0600.webp");
    expect(photoUploadName(3, { name: "IMG_1.HEIC", type: "image/heic" })).toBeNull();
    expect(photoUploadName(3, { name: "a.gif", type: "image/gif" })).toBeNull();
    expect(photoUploadName(0, { name: "a.jpg" })).toBeNull();
    expect(photoUploadName(10_000, { name: "a.jpg" })).toBeNull();
    // every generated name passes the API's file-name rule
    const rule = /^photo_[0-9]{4}\.(jpe?g|png|webp)$/i;
    for (const n of [1, 9, 10, 99, 100, 999, 1000, 9999]) expect(photoUploadName(n, { type: "image/png" })).toMatch(rule);
  });

  it("recognises HEIC and photo formats", () => {
    expect(isHeic({ name: "IMG_0001.HEIC", type: "" })).toBe(true);
    expect(isHeic({ name: "a.jpg", type: "image/heif" })).toBe(true);
    expect(isHeic({ name: "a.jpg", type: "image/jpeg" })).toBe(false);
    expect(photoExt({ name: "A.JPEG" })).toBe("jpg");
    expect(photoExt({ name: "a.tiff", type: "image/tiff" })).toBeNull();
  });

  it("names plain videos by type, then by extension", () => {
    expect(videoUploadName({ name: "blob", type: "video/webm;codecs=vp8" })).toBe("video.webm");
    expect(videoUploadName({ name: "IMG_0001.MOV", type: "video/quicktime" })).toBe("video.mov");
    expect(videoUploadName({ name: "walk.mp4", type: "video/mp4" })).toBe("video.mp4");
    expect(videoUploadName({ name: "walk.M4V", type: "" })).toBe("video.mp4");
    expect(videoUploadName({ name: "walk.webm", type: "" })).toBe("video.webm");
    expect(videoUploadName({ name: "walk.mkv", type: "video/x-matroska" })).toBeNull();
    expect(videoUploadName({ name: "walk.avi", type: "video/x-msvideo" })).toBeNull();
  });

  it("fingerprints uploads by space, kind and file identity", () => {
    const a = [{ name: "photo_0001.jpg" as const, file: photo("a.jpg", 10) }];
    const b = [{ name: "photo_0001.jpg" as const, file: photo("a.jpg", 11) }];
    expect(uploadFingerprint("s1", "photo_set", a)).toBe(uploadFingerprint("s1", "photo_set", a));
    expect(uploadFingerprint("s1", "photo_set", a)).not.toBe(uploadFingerprint("s1", "photo_set", b));
    expect(uploadFingerprint("s1", "photo_set", a)).not.toBe(uploadFingerprint("s2", "photo_set", a));
    expect(uploadFingerprint("s1", "photo_set", a).length).toBeLessThan(60);
  });

  it("reads structured error hints", () => {
    expect(errorHint(new ApiError(422, "x", { code: "photo_unreadable", hint: "Export as JPEG" }, "photo_unreadable"))).toBe("Export as JPEG");
    expect(errorHint(new ApiError(422, "x", "plain"))).toBeNull();
    expect(errorHint(new Error("x"))).toBeNull();
  });
});

// ---------------------------------------------------------------------------------------------- protocol
describe("uploadPhotos", () => {
  it("uploads a photo set three files at a time and completes it", async () => {
    const photos = Array.from({ length: 8 }, (_, i) => photo(`IMG_${i}.jpg`, 1000 + i));
    const progress: UploadProgress[] = [];
    const scan = await uploadPhotos("sp1", photos, { captureHints: { source: "upload", camera_height_m: 1.4 }, onProgress: (p) => progress.push(p) });
    expect(scan.status).toBe("queued");
    const created = [...server.scans.values()][0];
    expect(created.kind).toBe("photo_set");
    expect(created.body.owner_consent).toBe(true);
    expect(created.body.capture_hints).toEqual({ source: "upload", camera_height_m: 1.4 });
    expect(created.files.map((f) => f.name)).toEqual(photos.map((_, i) => `photo_000${i + 1}.jpg`));
    expect(created.files.every((f) => created.got.get(f.name) === f.size)).toBe(true);
    expect(server.maxInFlight).toBe(3);
    const last = progress[progress.length - 1];
    expect(last).toMatchObject({ phase: "done", filesDone: 8, filesTotal: 8, scanId: scan.id });
    expect(last.sent).toBe(last.total);
    expect(progress.map((p) => p.phase)).toContain("verifying");
    expect(unfinishedUploads("sp1")).toEqual([]);
  });

  it("rejects HEIC photos before sending anything", async () => {
    await expect(uploadPhotos("sp1", [photo("a.jpg", 10), photo("IMG_0002.HEIC", 10, "image/heic")])).rejects.toThrow(/HEIC.*JPEG/);
    expect(server.calls).toEqual([]);
  });

  it("splits large files into chunks", async () => {
    const big = photo("big.jpg", 9 * 1024 * 1024 + 5);
    await uploadPhotos("sp1", [big]);
    expect(server.calls.filter((c) => c.startsWith("PUT")).length).toBe(3); // 4 MiB chunks
  });
});

describe("uploadScan resume", () => {
  it("pauses on abort and resumes the same scan from the server's offsets", async () => {
    const photos = Array.from({ length: 6 }, (_, i) => photo(`p${i}.jpg`, 500 + i));
    const pause = new AbortController();
    server.onPut = (n) => n === 2 && pause.abort();
    await expect(uploadPhotos("sp1", photos, { signal: pause.signal })).rejects.toMatchObject({ name: "AbortError" });
    const pending = unfinishedUploads("sp1");
    expect(pending).toHaveLength(1);
    expect(pending[0]).toMatchObject({ kind: "photo_set", files: 6, bytes: photos.reduce((s, p) => s + p.size, 0) });
    const scanId = pending[0].scanId;
    const before = server.scans.get(scanId)!;
    const sentBefore = [...before.got.values()].reduce((s, n) => s + n, 0);
    const completeBefore = before.files.filter((f) => before.got.get(f.name) === f.size).length;
    expect(sentBefore).toBeGreaterThan(0);
    expect(completeBefore).toBeLessThan(6);

    server.onPut = null;
    server.calls = [];
    const progress: UploadProgress[] = [];
    const scan = await uploadPhotos("sp1", photos, { onProgress: (p) => progress.push(p) });
    expect(scan.id).toBe(scanId);
    expect(server.calls.some((c) => c === "POST /spaces/sp1/scans")).toBe(false);
    expect(progress[0].resumed).toBe(true);
    expect(server.calls.filter((c) => c.startsWith("PUT")).length).toBe(6 - completeBefore);
    expect(before.files.every((f) => before.got.get(f.name) === f.size)).toBe(true);
    expect(unfinishedUploads("sp1")).toEqual([]);
  });

  it("continues from the server's count after an offset mismatch", async () => {
    // the server already holds 1500 bytes that the browser does not know about (e.g. a lost chunk reply)
    server.afterCreate = (scan) => scan.got.set("photo_0001.jpg", 1500);
    await uploadPhotos("sp1", [photo("a.jpg", 4000)]);
    const scan = [...server.scans.values()][0];
    expect(scan.status).toBe("queued");
    expect(scan.got.get("photo_0001.jpg")).toBe(4000);
    expect(server.calls.filter((c) => c.startsWith("PUT"))).toEqual([
      "PUT /scans/scan1/files/photo_0001.jpg?offset=0",
      "PUT /scans/scan1/files/photo_0001.jpg?offset=1500",
    ]);
  });

  it("aborts at once when the signal is already aborted", async () => {
    await expect(uploadPhotos("sp1", [photo("a.jpg", 10)], { signal: AbortSignal.abort() })).rejects.toMatchObject({ name: "AbortError" });
    expect(server.scans.size).toBe(0);
  });

  it("retries transient server errors with backoff", async () => {
    vi.useFakeTimers();
    server.failPuts = 2;
    let settled = false;
    const run = uploadVideo("sp1", photo("walk.webm", 2000, "video/webm")).finally(() => { settled = true; });
    while (!settled) await vi.advanceTimersByTimeAsync(500);
    const scan = await run;
    expect(scan.status).toBe("queued");
    expect(server.calls.filter((c) => c.startsWith("PUT")).length).toBe(3);
    expect([...server.scans.values()][0].files[0].name).toBe("video.webm");
  });

  it("returns the scan when it was completed earlier and only the response was lost", async () => {
    const files = [photo("a.jpg", 100)];
    const pause = new AbortController();
    server.onPut = () => pause.abort();
    await uploadPhotos("sp1", files, { signal: pause.signal }).catch(() => undefined);
    const scan = [...server.scans.values()][0];
    scan.got.set("photo_0001.jpg", 100);
    scan.status = "processing"; // another tab finished it
    server.onPut = null;
    server.calls = [];
    const result = await uploadPhotos("sp1", files);
    expect(result.id).toBe(scan.id);
    expect(server.calls).toEqual([`GET /scans/${scan.id}`]);
  });

  it("treats 'not uploading' at completion as success", async () => {
    server.onPut = () => {
      const s = [...server.scans.values()][0];
      s.got.set("photo_0001.jpg", 100);
      s.status = "queued";
    };
    const result = await uploadPhotos("sp1", [photo("a.jpg", 100)]);
    expect(result.status).toBe("queued");
  });

  it("gives up on files the API cannot use, cancels the scan and keeps the hint", async () => {
    server.completeError = { status: 422, detail: { code: "photo_too_small", message: "photo_0001.jpg is 320×240", hint: "Use photos of at least 480 px" } };
    const error = await uploadPhotos("sp1", [photo("a.jpg", 100)]).catch((e) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(422);
    expect(error.code).toBe("photo_too_small");
    expect(errorHint(error)).toBe("Use photos of at least 480 px");
    await vi.waitFor(() => expect([...server.scans.values()][0].status).toBe("cancelled"));
    expect(unfinishedUploads("sp1")).toEqual([]);
  });

  it("starts a new scan when the remembered one was cancelled", async () => {
    const files = [photo("a.jpg", 100)];
    const pause = new AbortController();
    server.onPut = () => pause.abort();
    await uploadPhotos("sp1", files, { signal: pause.signal }).catch(() => undefined);
    const old = [...server.scans.values()][0];
    old.status = "cancelled";
    server.onPut = null;
    const result = await uploadPhotos("sp1", files);
    expect(result.id).not.toBe(old.id);
  });

  it("drops legacy and expired resume entries, and forgets discarded uploads", async () => {
    storage.set("sdt.upload.resume", JSON.stringify({ "sp1|video.mp4:10:0": "legacyScan", old: { id: "x", at: 1, space: "sp1" } }));
    expect(unfinishedUploads("sp1")).toEqual([]);
    const pause = new AbortController();
    server.onPut = () => pause.abort();
    await uploadPhotos("sp1", [photo("a.jpg", 100), photo("b.jpg", 100)], { signal: pause.signal }).catch(() => undefined);
    const [entry] = unfinishedUploads("sp1");
    expect(entry.scanId).toBe("scan1");
    forgetUpload("scan1");
    expect(unfinishedUploads("sp1")).toEqual([]);
    expect(storage.has("sdt.upload.resume")).toBe(false);
  });

  it("refuses an empty upload", async () => {
    await expect(uploadScan("sp1", [], { kind: "photo_set" })).rejects.toThrow(/at least one/);
  });
});
