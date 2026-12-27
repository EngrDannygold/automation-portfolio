import { describe, expect, it } from "vitest";

import {
  formatRemainingSlots,
  GATE_OPEN_CAPACITY,
  isGateOverCapacity,
  remainingGateSlots,
  wouldExceedGateCapacity,
} from "./gateCapacity";
import type { Movement } from "./movement";

describe("gate capacity", () => {
  it("flags a gate when open movements exceed the plot limit", () => {
    expect(isGateOverCapacity({
      gateId: "materials",
      openCount: GATE_OPEN_CAPACITY,
      occupyingCount: 3,
      overdueCount: 0,
      onSiteCount: 1,
    })).toBe(false);
    expect(isGateOverCapacity({
      gateId: "materials",
      openCount: GATE_OPEN_CAPACITY + 1,
      occupyingCount: 4,
      overdueCount: 1,
      onSiteCount: 2,
    })).toBe(true);
    expect(remainingGateSlots(3)).toBe(1);
    expect(formatRemainingSlots(3)).toBe("1 slot left");
    expect(formatRemainingSlots(4)).toBe("full");
  });

  it("rejects a fifth occupying movement at the same gate", () => {
    const occupying: Movement[] = Array.from({ length: GATE_OPEN_CAPACITY }, (_, index) => ({
      id: `YL-cap-${index}`,
      kind: "delivery",
      status: "on-site",
      company: "Harbor Steel",
      purpose: "Rebar",
      vehicle: `HK-${index}`,
      gateId: "materials",
      marshalId: "m-ada",
      expectedAt: "2026-08-17T07:00:00.000Z",
      arrivedAt: "2026-08-17T07:10:00.000Z",
      departedAt: null,
      notes: [],
    }));
    const candidate: Movement = {
      ...occupying[0],
      id: "YL-cap-new",
      status: "at-gate",
      vehicle: "HK-new",
    };
    expect(wouldExceedGateCapacity(occupying, candidate)).toBe(true);
    expect(wouldExceedGateCapacity(occupying.slice(1), candidate)).toBe(false);
  });
});
