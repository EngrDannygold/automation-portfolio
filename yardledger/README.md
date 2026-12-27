# YardLedger

A construction site marshal has three vehicles at the materials gate and two more on the way. Who can enter, and what should the next shift see?

YardLedger is a React and TypeScript gate log for a simulated construction site in Lekki. Each gate has a designated marshal. The app keeps bookings, occupancy and shift handovers in sync as movements change. All records are local fixtures.

**[Download the complete YardLedger project](https://github.com/EngrDannygold/automation-portfolio/raw/refs/heads/main/yardledger/yardledger.zip)** · [Read the full-gate UI test](GateCapacityDemo.test.tsx) · [Both projects](../README.md)

The files shown here are selected source files for review. The ZIP preserves the working directory structure, all 21 test files, the dependency lockfile and the documentation.

## Requirements

- Node.js 20.19 or later in the Node 20 release line
- npm

## Run locally

Extract the source ZIP, then run these commands from the directory containing the extracted folder.

```sh
cd yardledger
npm ci
npm run dev
```

## Try a full gate

This React and TypeScript demo runs on [13 sample movements](fixtures.ts) across three gates. Reloading resets the movements. The browser remembers filter and sort preferences.

1. After [starting the app](#run-locally), clear any active filters. Under **Gate pressure**, select **Materials gate**. Five bookings are open, but only three vehicles occupy the gate.
2. Open **YL-121**, set **Status** to **At gate**, choose **Ada Okonkwo** as **Marshal** and select **Save update**. The gate now shows **4 occupying · full**.
3. Repeat with **YL-077** and enter a gate note. The fifth arrival is blocked. The form stays open with the note intact and **Retry update** available.
4. Close the form and select **Undo last update**. **YL-121** returns to **Expected**, **YL-077** remains **Expected** and one slot is free. The rejected arrival never replaced the last successful update.

## How an update works

```mermaid
flowchart LR
  A[React form] --> B{Gate rules pass?}
  B -->|Rejected| C[Keep draft and show reason]
  B -->|Accepted| D[Update ledger with undo snapshot]
  D --> E[Recalculate summaries]
  D -->|Undo| F[Restore previous ledger]
  F --> E
```

The [update rules](updates.ts) enforce status order, marshal assignment and [capacity](gateCapacity.ts). The [app](App.tsx) derives gate pressure, queue totals and marshal workload from one ledger. See the [capacity tests](gateCapacity.test.ts) and [UI tests](App.test.tsx).

## Verify

From the `yardledger` directory, run all checks or repeat the [full-gate walkthrough](GateCapacityDemo.test.tsx) alone.

```sh
npm run verify
npm test -- src/GateCapacityDemo.test.tsx
```

## Results and scope

All 62 tests passed on Node 20.19.0. Type checks, lint and the production build also passed. The [form](MovementUpdateForm.tsx) and [app tests](App.test.tsx) cover a different rejection when a marshal tries to turn a vehicle away without entering a note.

The example uses local fixtures. It has no live gate, payroll or camera connection. AI tools assisted with development and verification.
