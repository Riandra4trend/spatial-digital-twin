import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import { initials } from "./AppShell";
import { Logo, Orbi } from "./brand";
import { celebrate } from "./celebrate";
import { CAMERA_SOURCE_ICON, iconFor, SPACE_TYPE_ICON } from "./icons";
import { Chip, EmptyState, matchesAccept, PageHeader, Progress, ProgressRing, qrSvg, StatTile, StatusBadge, statusTone } from "./ui";

const html = (node: React.ReactNode) => renderToStaticMarkup(<MemoryRouter>{node}</MemoryRouter>);

describe("StatusBadge", () => {
  it("maps statuses to badge tones", () => {
    expect(html(<StatusBadge status="published" />)).toBe('<span class="badge ok">published</span>');
    expect(html(<StatusBadge status="calibration_failed" />)).toBe('<span class="badge err">calibration failed</span>');
    expect(html(<StatusBadge status="live" />)).toContain('class="badge live"');
    expect(html(<StatusBadge status="running" />)).toContain('class="badge info pulse"');
    expect(html(<StatusBadge status="waiting_device" />)).toContain(">waiting for device<");
    expect(html(<StatusBadge status="something_new" />)).toBe('<span class="badge">something new</span>');
    expect(html(<StatusBadge status="partial" label="Partly works" />)).toContain(">Partly works<");
  });

  it("covers every status the new pages use", () => {
    const expected: Record<string, string> = {
      running: "info pulse", live: "live", connecting: "info shimmer", offline: "", error: "err", stopped: "", waiting_device: "warn",
      idle: "", works: "ok", partial: "warn", pending: "", skipped: "", fetched: "info", loaded: "ok", not_fetched: "", loading: "info pulse",
      review: "warn", failed: "err", done: "ok",
    };
    for (const [status, tone] of Object.entries(expected)) expect(statusTone(status), status).toBe(tone);
  });
});

describe("new components", () => {
  it("renders chips, stat tiles and progress", () => {
    expect(html(<Chip tone="holo">AI</Chip>)).toBe('<span class="chip holo">AI</span>');
    expect(html(<Chip>plain</Chip>)).toBe('<span class="chip">plain</span>');
    const tile = html(<StatTile label="People inside" value={12} unit="people" tone="ok" hint="2 staff" />);
    expect(tile).toContain('class="stat ok"');
    expect(tile).toContain('<div class="stat-value">12<span class="stat-unit">people</span></div>');
    expect(tile).toContain("2 staff");
    expect(html(<Progress value={1.7} label="Uploading" shimmer />)).toContain('style="width:100%"');
    expect(html(<Progress value={0.42} />)).toContain('aria-valuenow="42"');
  });

  it("renders progress rings with clamped values and an indeterminate state", () => {
    const ring = html(<ProgressRing value={0.5} size={48} />);
    expect(ring).toContain('aria-valuenow="50"');
    expect(ring).toContain(">50%<");
    expect(html(<ProgressRing value={-1} />)).toContain('aria-valuenow="0"');
    expect(html(<ProgressRing value={null} />)).toContain("ring indeterminate");
    expect(html(<ProgressRing value={0.3} size={28} />)).not.toContain("ring-label");
  });

  it("renders empty states with built-in art or a custom node", () => {
    const camera = html(<EmptyState art="camera" title="No cameras yet" actions={<button>Add</button>}>Connect one.</EmptyState>);
    expect(camera).toContain("empty-art holo");
    expect(camera).toContain("<h3>No cameras yet</h3>");
    expect(camera).toContain('<div class="empty-state-actions"><button>Add</button></div>');
    expect(html(<EmptyState title="Hi" />)).toContain("orbi orbi-idle");
    expect(html(<EmptyState art={<Orbi mood="sad" />} title="Oops" />)).toContain("orbi orbi-sad");
  });

  it("renders page headers with breadcrumbs", () => {
    const h = html(<PageHeader title="Samples" subtitle="Real data" crumbs={[{ label: "Spaces", to: "/" }, { label: "Samples" }]} actions={<button>Go</button>} />);
    expect(h).toMatch(/<a href="\/"[^>]*>Spaces<\/a>/);
    expect(h).toContain('aria-current="page">Samples</span>');
    expect(h).toContain("<h1>Samples</h1>");
    expect(h).toContain('<p class="page-sub">Real data</p>');
  });
});

describe("brand", () => {
  it("draws every Orbi mood", () => {
    for (const mood of ["idle", "thinking", "happy", "sad", "wave", "curious"] as const) {
      const svg = html(<Orbi mood={mood} size={64} />);
      expect(svg).toContain(`orbi-${mood}`);
      expect(svg).toContain('width="64"');
    }
    expect(html(<Orbi mood="wave" />)).toContain("orbi-arm");
    expect(html(<Orbi mood="idle" />)).not.toContain("orbi-arm");
  });

  it("uses unique gradient ids per instance", () => {
    const svg = html(<><Logo /><Logo compact /></>);
    const ids = [...svg.matchAll(/id="([^"]+)"/g)].map((m) => m[1]);
    expect(new Set(ids).size).toBe(ids.length);
    expect(svg).toContain("Spatial <b>Twin</b>");
  });
});

describe("helpers", () => {
  it("matches accept lists like the file picker does", () => {
    const jpg = { name: "IMG_0001.JPG", type: "image/jpeg" };
    const mov = { name: "walk.mov", type: "video/quicktime" };
    expect(matchesAccept(jpg, "image/*")).toBe(true);
    expect(matchesAccept(jpg, ".jpg,.png")).toBe(true);
    expect(matchesAccept(mov, "image/*,.mp4")).toBe(false);
    expect(matchesAccept(mov, "video/quicktime")).toBe(true);
    expect(matchesAccept(mov, "")).toBe(true);
  });

  it("builds initials for the avatar", () => {
    expect(initials("Ayu Admin")).toBe("AA");
    expect(initials("Citra")).toBe("C");
    expect(initials("  maria  de la cruz ")).toBe("MC");
    expect(initials("", "zed@demo.local")).toBe("Z");
  });

  it("maps icons with fallbacks", () => {
    expect(iconFor(SPACE_TYPE_ICON, "cafe")).toBe(SPACE_TYPE_ICON.cafe);
    expect(iconFor(CAMERA_SOURCE_ICON, "nope", SPACE_TYPE_ICON.other)).toBe(SPACE_TYPE_ICON.other);
    expect(iconFor(CAMERA_SOURCE_ICON, null)).toBeTruthy();
  });

  it("renders QR codes as SVG", async () => {
    const svg = await qrSvg("https://192.168.1.20:5173/device/abc?pair=xyz");
    expect(svg.startsWith("<svg")).toBe(true);
    expect(svg).toContain("#1F130E");
  });

  it("celebrate() is a no-op without a DOM", () => {
    expect(() => celebrate({ x: 10, y: 10 })).not.toThrow();
  });
});
