import { FIXTURE_NOW, marshals, movements as seedMovements } from "./data/fixtures";
import { summarizeGateLoad, summarizeLedger, type LedgerFilters } from "./domain/ledger";
import { summarizeMarshalLoad } from "./domain/marshalOperations";
import { gateLabel, statusLabel, type GateId, type Movement, type MovementStatus } from "./domain/movement";
import { formatShiftBriefing } from "./domain/shiftBriefing";
import { applyMovementUpdate, type MovementUpdateDraft } from "./domain/updates";
import { GateLoadList } from "./components/GateLoadList";
import { LedgerSummaryCards } from "./components/LedgerSummaryCards";
import { MarshalWorkload } from "./components/MarshalWorkload";
import { MovementQueue } from "./components/MovementQueue";
import { useLedgerPreferences } from "./hooks/useLedgerPreferences";
import { useLedgerRefresh } from "./hooks/useLedgerRefresh";
import { copyText } from "./lib/copyText";
import { useState } from "react";

const ACTOR = "Ada Okonkwo";

export function App() {
  const [movements, setMovements] = useState<readonly Movement[]>(() => seedMovements);
  const [lastUpdate, setLastUpdate] = useState<{
    movements: readonly Movement[];
    movementId: string;
  } | null>(null);
  const [preferences, setPreferences] = useLedgerPreferences();
  const { announce, announcement, isRefreshing, refreshLedger } = useLedgerRefresh();
  const summary = summarizeLedger(movements, FIXTURE_NOW);
  const gateLoad = summarizeGateLoad(movements, FIXTURE_NOW);
  const marshalLoad = summarizeMarshalLoad(marshals, movements, FIXTURE_NOW);
  const activeGateId = preferences.filters.gates[0] ?? null;
  const activeMarshalId = preferences.filters.marshalId;

  function updateFilters(filters: LedgerFilters) {
    setPreferences((current) => ({ ...current, filters }));
  }

  function updateMovement(movementId: string, draft: MovementUpdateDraft) {
    const current = movements.find((movement) => movement.id === movementId);
    if (!current) {
      throw new Error(`Unknown movement ${movementId}.`);
    }

    const nextMovement = applyMovementUpdate(
      current,
      draft,
      marshals,
      FIXTURE_NOW.toISOString(),
      ACTOR,
      movements,
    );

    setLastUpdate({ movements, movementId });
    setMovements((ledger) =>
      ledger.map((movement) => (movement.id === movementId ? nextMovement : movement)),
    );
    announce(`${movementId} updated successfully.`);
  }

  function undoLastUpdate() {
    if (!lastUpdate) return;
    setMovements(lastUpdate.movements);
    announce(`${lastUpdate.movementId} restored to the previous gate state.`);
    setLastUpdate(null);
  }

  function selectGate(gateId: GateId) {
    const alreadySelected = activeGateId === gateId;
    const nextGates = alreadySelected ? [] : [gateId];
    updateFilters({ ...preferences.filters, gates: nextGates });
    announce(
      nextGates.length === 0
        ? "Showing movements for all gates."
        : `Showing ${gateLabel(gateId)} movements.`,
    );
  }

  function selectMarshal(marshalId: string) {
    const alreadySelected = activeMarshalId === marshalId;
    const marshal = marshals.find((item) => item.id === marshalId);
    updateFilters({
      ...preferences.filters,
      marshalId: alreadySelected ? null : marshalId,
      assignment: alreadySelected ? "all" : "assigned",
    });
    announce(
      alreadySelected || !marshal
        ? "Showing movements for all marshals."
        : `Showing movements assigned to ${marshal.name}.`,
    );
  }

  function selectOverdue() {
    const alreadySelected = preferences.filters.attention === "overdue";
    updateFilters({
      ...preferences.filters,
      attention: alreadySelected ? "all" : "overdue",
      statuses: [],
    });
    announce(
      alreadySelected
        ? "Showing movements for every status."
        : "Showing overdue arrivals.",
    );
  }

  function selectStatus(status: Extract<MovementStatus, "expected" | "at-gate" | "on-site">) {
    const alreadySelected = preferences.filters.attention === "all"
      && preferences.filters.statuses.length === 1
      && preferences.filters.statuses[0] === status;
    updateFilters({
      ...preferences.filters,
      attention: "all",
      statuses: alreadySelected ? [] : [status],
    });
    announce(
      alreadySelected
        ? "Showing movements for every status."
        : `Showing ${statusLabel(status).toLocaleLowerCase()} movements.`,
    );
  }

  async function copyShiftBriefing() {
    const briefing = formatShiftBriefing(movements, FIXTURE_NOW);
    await copyText(briefing);
    announce("Copied the 09:42 shift briefing.");
  }

  return (
    <div className="app-frame">
      <a className="skip-link" href="#main-content">Skip to gate log</a>
      <aside className="sidebar" aria-label="Primary navigation">
        <a className="brand" href="#main-content">
          <span className="brand-mark" aria-hidden="true">Y</span>
          <span>
            <strong>YardLedger</strong>
            <small>Site gate log</small>
          </span>
        </a>
        <nav className="primary-nav" aria-label="Workspace">
          <p>Today</p>
          <a className="nav-link active" href="#main-content" aria-current="page">
            Movements
          </a>
          <a className="nav-link" href="#gates">
            Gates
          </a>
          <a className="nav-link" href="#marshals">
            Marshals
          </a>
        </nav>
        <div className="sidebar-footer">
          <div className="profile-card">
            <span className="avatar" aria-hidden="true">AO</span>
            <span>
              <strong>Ada Okonkwo</strong>
              <small>Materials marshal</small>
            </span>
          </div>
        </div>
      </aside>

      <div className="workspace">
        <header className="topbar">
          <p className="queue-current">Ledger current as of 09:42</p>
          <div className="topbar-actions">
            <button
              className="secondary-button"
              type="button"
              onClick={undoLastUpdate}
              disabled={lastUpdate === null}
            >
              Undo last update
            </button>
            <button
              className="secondary-button"
              type="button"
              onClick={() => void copyShiftBriefing()}
            >
              Copy shift briefing
            </button>
            <button
              className="secondary-button"
              type="button"
              onClick={refreshLedger}
              disabled={isRefreshing}
            >
              {isRefreshing ? "Refreshing…" : "Refresh queue"}
            </button>
          </div>
        </header>
        <main id="main-content" className="main-content" tabIndex={-1}>
          <div className="page-heading">
            <div>
              <p className="eyebrow">Monday, 17 August · Plot 12, Lekki</p>
              <h1>Good morning, Ada</h1>
              <p>Booked vehicles, inspectors, and plant still moving through the hoarding.</p>
            </div>
          </div>
          <p className="sr-only" role="status" aria-live="polite">
            {announcement}
          </p>
          <LedgerSummaryCards
            summary={summary}
            filters={preferences.filters}
            onSelectOverdue={selectOverdue}
            onSelectStatus={selectStatus}
          />
          <MovementQueue
            movements={movements}
            now={FIXTURE_NOW}
            filters={preferences.filters}
            sort={preferences.sort}
            onFiltersChange={updateFilters}
            onSortChange={(sort) => setPreferences((current) => ({ ...current, sort }))}
            onAnnounce={announce}
            onUpdateMovement={updateMovement}
          />
          <div className="operations-grid" id="gates">
            <GateLoadList
              loads={gateLoad}
              activeGateId={activeGateId}
              onSelectGate={selectGate}
            />
            <div id="marshals">
              <MarshalWorkload
                loads={marshalLoad}
                activeMarshalId={activeMarshalId}
                onSelectMarshal={selectMarshal}
              />
            </div>
          </div>
        </main>
      </div>
    </div>
  );
}

export default App;
