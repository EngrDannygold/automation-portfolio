import { useState, type FormEvent } from "react";

import { coveringMarshals } from "../domain/marshalOperations";
import { statusLabel, type Marshal, type Movement } from "../domain/movement";
import {
  availableStatusTransitions,
  type MovementUpdateDraft,
} from "../domain/updates";

interface MovementUpdateFormProps {
  movement: Movement;
  marshals: readonly Marshal[];
  onSubmit: (draft: MovementUpdateDraft) => void | Promise<void>;
}

export function MovementUpdateForm({
  movement,
  marshals,
  onSubmit,
}: MovementUpdateFormProps) {
  const [status, setStatus] = useState(movement.status);
  const [marshalId, setMarshalId] = useState(movement.marshalId ?? "");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const selectableMarshals = coveringMarshals(
    marshals,
    movement.gateId,
    movement.marshalId,
  );
  const hasChanges = status !== movement.status
    || marshalId !== (movement.marshalId ?? "")
    || note.trim().length > 0;

  async function submitUpdate(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!hasChanges || isSaving) return;

    setError(null);
    setIsSaving(true);
    try {
      await onSubmit({ status, marshalId: marshalId || null, note });
      setNote("");
    } catch (reason) {
      setError(reason instanceof Error
        ? reason.message
        : "The movement update could not be saved. Try again.");
    } finally {
      setIsSaving(false);
    }
  }

  return (
    <form className="update-form" onSubmit={submitUpdate} aria-labelledby="update-title">
      <div className="update-heading">
        <div>
          <p className="eyebrow">Gate workflow</p>
          <h3 id="update-title">Update movement</h3>
        </div>
        <span>Saved locally</span>
      </div>
      <div className="update-fields">
        <label>
          <span>Status</span>
          <select
            value={status}
            onChange={(event) => setStatus(event.target.value as Movement["status"])}
          >
            {availableStatusTransitions(movement.status).map((nextStatus) => (
              <option key={nextStatus} value={nextStatus}>{statusLabel(nextStatus)}</option>
            ))}
          </select>
        </label>
        <label>
          <span>Marshal</span>
          <select
            value={marshalId}
            onChange={(event) => setMarshalId(event.target.value)}
          >
            <option value="">Unassigned</option>
            {selectableMarshals.map((marshal) => (
              <option key={marshal.id} value={marshal.id}>{marshal.name}</option>
            ))}
          </select>
        </label>
        <label className="note-field">
          <span>Gate note</span>
          <textarea
            value={note}
            rows={3}
            placeholder="Add context for the next marshal"
            onChange={(event) => setNote(event.target.value)}
          />
        </label>
      </div>
      {error ? <p className="update-error" role="alert">{error}</p> : null}
      <button className="primary-button" type="submit" disabled={!hasChanges || isSaving}>
        {isSaving ? "Saving update..." : error ? "Retry update" : "Save update"}
      </button>
    </form>
  );
}
