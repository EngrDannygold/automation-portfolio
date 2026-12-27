import type { GateLoad } from "./ledger";
import { occupiesGate, type Movement } from "./movement";

export const GATE_OPEN_CAPACITY = 4;

export function isGateOverCapacity(load: GateLoad): boolean {
  return load.openCount > GATE_OPEN_CAPACITY;
}

export function remainingGateSlots(occupyingCount: number): number {
  return Math.max(0, GATE_OPEN_CAPACITY - occupyingCount);
}

export function formatRemainingSlots(occupyingCount: number): string {
  const remaining = remainingGateSlots(occupyingCount);
  if (remaining === 0) return "full";
  if (remaining === 1) return "1 slot left";
  return `${remaining} slots left`;
}

export function occupyingCountAtGate(
  ledger: readonly Movement[],
  gateId: Movement["gateId"],
  exceptId?: string,
): number {
  return ledger.filter((movement) => (
    movement.gateId === gateId
    && movement.id !== exceptId
    && occupiesGate(movement)
  )).length;
}

export function wouldExceedGateCapacity(
  ledger: readonly Movement[],
  candidate: Movement,
): boolean {
  if (!occupiesGate(candidate)) return false;
  return occupyingCountAtGate(ledger, candidate.gateId, candidate.id) + 1
    > GATE_OPEN_CAPACITY;
}
