import { describe, expect, it } from "vitest";

import { fmtAgo, fmtDate, fmtDuration, parseApiDate, plural } from "./format";

describe("parseApiDate", () => {
  it("reads timestamps without a zone as UTC", () => {
    expect(parseApiDate("2026-10-06T16:37:00")?.toISOString()).toBe("2026-10-06T16:37:00.000Z");
    expect(parseApiDate("2026-10-06T16:37:00.273050")?.toISOString()).toBe("2026-10-06T16:37:00.273Z");
    expect(parseApiDate("2026-10-06 16:37")?.toISOString()).toBe("2026-10-06T16:37:00.000Z");
  });

  it("keeps explicit zones", () => {
    expect(parseApiDate("2026-10-06T16:37:00Z")?.toISOString()).toBe("2026-10-06T16:37:00.000Z");
    expect(parseApiDate("2026-10-06T23:37:00+07:00")?.toISOString()).toBe("2026-10-06T16:37:00.000Z");
    expect(parseApiDate("2026-10-06T16:37:00.5-02:00")?.toISOString()).toBe("2026-10-06T18:37:00.500Z");
  });

  it("accepts dates and epoch milliseconds and rejects junk", () => {
    const d = new Date("2026-01-01T00:00:00Z");
    expect(parseApiDate(d)).toBe(d);
    expect(parseApiDate(d.getTime())?.toISOString()).toBe("2026-01-01T00:00:00.000Z");
    expect(parseApiDate(null)).toBeNull();
    expect(parseApiDate("")).toBeNull();
    expect(parseApiDate("not a date")).toBeNull();
    expect(parseApiDate(Number.NaN)).toBeNull();
  });
});

describe("fmtAgo", () => {
  const now = Date.parse("2026-10-06T17:00:00Z");

  it("does not shift naive UTC timestamps by the local offset", () => {
    expect(fmtAgo("2026-10-06T16:59:30", now)).toBe("just now");
    expect(fmtAgo("2026-10-06T16:55:00", now)).toBe("5 min ago");
    expect(fmtAgo("2026-10-06T14:00:00", now)).toBe("3 h ago");
  });

  it("says yesterday, days, then the date", () => {
    expect(fmtAgo("2026-10-05T16:00:00Z", now)).toBe("yesterday");
    expect(fmtAgo("2026-10-03T16:00:00Z", now)).toBe("3 days ago");
    expect(fmtAgo("2026-09-01T16:00:00Z", now)).toBe(fmtDate("2026-09-01T16:00:00Z"));
  });

  it("handles the future and missing values", () => {
    expect(fmtAgo("2026-10-06T17:10:00Z", now)).toBe("in 10 min");
    expect(fmtAgo("2026-10-07T18:00:00Z", now)).toBe("tomorrow");
    expect(fmtAgo(null, now)).toBe("–");
  });
});

describe("fmtDuration and plural", () => {
  it("formats durations", () => {
    expect(fmtDuration(0.84)).toBe("0.8 s");
    expect(fmtDuration(42.4)).toBe("42 s");
    expect(fmtDuration(185)).toBe("3 min 05 s");
    expect(fmtDuration(4800)).toBe("1 h 20 min");
    expect(fmtDuration(null)).toBe("–");
    expect(fmtDuration(-1)).toBe("–");
  });

  it("pluralises", () => {
    expect(plural(1, "photo")).toBe("1 photo");
    expect(plural(38, "photo")).toBe("38 photos");
    expect(plural(2, "person", "people")).toBe("2 people");
  });
});
