import { wouldExceedGateCapacity } from "./gateCapacity";
import {
  gateLabel,
  isOpenMovement,
  type Marshal,
  type Movement,
  type MovementNote,
  type MovementStatus,
} from "./movement";

export interface MovementUpdateDraft {
  status: MovementStatus;
  marshalId: string | null;
  note: string;
}

export class MovementUpdateError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "MovementUpdateError";
  }
}

const nextStatuses: Record<MovementStatus, readonly MovementStatus[]> = {
  expected: ["expected", "at-gate", "turned-away"],
  "at-gate": ["at-gate", "on-site", "turned-away"],
  "on-site": ["on-site", "cleared"],
  cleared: ["cleared"],
  "turned-away": ["turned-away"],
};

export function canTransitionStatus(from: MovementStatus, to: MovementStatus): boolean {
  return nextStatuses[from].includes(to);
}

export function availableStatusTransitions(status: MovementStatus): readonly MovementStatus[] {
  return nextStatuses[status];
}

export function hasOpenVehicleConflict(
  movements: readonly Movement[],
  candidate: Movement,
): boolean {
  const plate = candidate.vehicle.trim().toLocaleLowerCase();
  if (!plate || !isOpenMovement(candidate)) return false;
  return movements.some((movement) => (
    movement.id !== candidate.id
    && isOpenMovement(movement)
    && movement.vehicle.trim().toLocaleLowerCase() === plate
  ));
}

export function applyMovementUpdate(
  movement: Movement,
  draft: MovementUpdateDraft,
  marshals: readonly Marshal[],
  nowIso: string,
  actor: string,
  ledger: readonly Movement[] = [],
): Movement {
  if (!canTransitionStatus(movement.status, draft.status)) {
    throw new MovementUpdateError(
      `Cannot move ${movement.id} from ${movement.status} to ${draft.status}.`,
    );
  }

  if (draft.marshalId && !marshals.some((marshal) => marshal.id === draft.marshalId)) {
    throw new MovementUpdateError(`Unknown marshal: ${draft.marshalId}`);
  }

  if (draft.status === "at-gate" && !draft.marshalId) {
    throw new MovementUpdateError("A marshal must take the vehicle at the gate.");
  }

  if (draft.status === "at-gate" && draft.marshalId) {
    const marshal = marshals.find((item) => item.id === draft.marshalId);
    if (marshal && marshal.gateId !== movement.gateId) {
      throw new MovementUpdateError(
        `${marshal.name} covers ${gateLabel(marshal.gateId)}, not ${gateLabel(movement.gateId)}.`,
      );
    }
  }

  if (
    draft.status === "on-site"
    && !movement.arrivedAt
    && !draft.marshalId
    && !movement.marshalId
  ) {
    throw new MovementUpdateError("On-site movements must keep a marshal on record.");
  }

  const noteText = draft.note.trim();
  if (draft.status === "on-site" && movement.kind === "plant" && !noteText) {
    throw new MovementUpdateError("Plant entering the plot needs a banksman note.");
  }
  if (draft.status === "on-site" && movement.kind === "visitor" && !noteText) {
    throw new MovementUpdateError("Visitor movements going on site need an escort note.");
  }
  if (draft.status === "on-site" && movement.kind === "waste" && !noteText) {
    throw new MovementUpdateError("Waste movements going on site need a skip ticket note.");
  }
  if (draft.status === "turned-away" && !noteText) {
    throw new MovementUpdateError("Turned-away movements need a gate note.");
  }
  const notes: MovementNote[] = noteText
    ? [
        ...movement.notes,
        {
          id: `${movement.id}-n${movement.notes.length + 1}`,
          recordedAt: nowIso,
          actor,
          summary: noteText,
        },
      ]
    : [...movement.notes];

  const statusChanged = draft.status !== movement.status;
  const marshalChanged = draft.marshalId !== movement.marshalId;
  if (!statusChanged && !marshalChanged && !noteText) {
    return movement;
  }

  const arrivedAt =
    movement.arrivedAt
    ?? (draft.status === "at-gate" || draft.status === "on-site" ? nowIso : null);
  const departedAt =
    movement.departedAt
    ?? (draft.status === "cleared" || draft.status === "turned-away" ? nowIso : null);

  const next: Movement = {
    ...movement,
    status: draft.status,
    marshalId: draft.marshalId,
    arrivedAt,
    departedAt,
    notes,
  };

  if (hasOpenVehicleConflict(ledger, next)) {
    throw new MovementUpdateError(
      `${next.vehicle} is already open on another movement.`,
    );
  }

  if (wouldExceedGateCapacity(ledger, next)) {
    throw new MovementUpdateError(
      `${next.gateId} gate is at capacity. Hold this booking until a vehicle clears.`,
    );
  }

  if (!isOpenMovement(next) && next.status === "cleared" && !next.arrivedAt) {
    throw new MovementUpdateError("A movement cannot clear without an arrival time.");
  }

  return next;
}
