import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { App } from "./App";

describe("App", () => {
  it("renders the operations overview through accessible landmarks", () => {
    render(<App />);
    expect(screen.getByRole("link", { name: "Skip to gate log" })).toHaveAttribute("href", "#main-content");
    expect(screen.getByRole("heading", { name: "Good morning, Ada" })).toBeVisible();
    expect(screen.getByRole("navigation", { name: "Workspace" })).toBeVisible();
    expect(screen.getByRole("table", { name: "Movements requiring attention" })).toBeVisible();
    expect(screen.getByRole("search", { name: "Filter open movements" })).toBeVisible();
    expect(screen.getByText(/72 min late/)).toBeVisible();
    expect(screen.getAllByText(/long dwell/).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Copy shift briefing" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Undo last update" })).toBeDisabled();
    expect(screen.getByText(/1 slot left/)).toBeVisible();
    expect(screen.getByRole("region", { name: "Operational pressure" })).toBeVisible();
    expect(screen.getByRole("region", { name: "Marshal workload" })).toBeVisible();
    expect(screen.getByText("Mobile crane for slab pour")).toBeVisible();
  });

  it("announces the queue refresh result", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Refresh queue" }));
    expect(screen.getByRole("status")).toHaveTextContent("Refreshing gate log");
    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(
      "Ledger refreshed. No new overdue plant movements.",
    ));
  });

  it("applies a gate arrival across the ledger and summary", async () => {
    const user = userEvent.setup();
    render(<App />);

    await user.click(screen.getByRole("button", { name: /Open YL-104:/ }));
    const dialog = screen.getByRole("dialog");
    await user.selectOptions(within(dialog).getByLabelText("Status"), "At gate");
    await user.selectOptions(within(dialog).getByLabelText("Marshal"), "Rui Santos");
    await user.click(within(dialog).getByRole("button", { name: "Save update" }));

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("YL-104 updated successfully.");
    expect(screen.getByRole("region", { name: "Queue summary" })).toHaveTextContent("At gate");
  });

  it("keeps the update form open after a rejected turn-away", async () => {
    const user = userEvent.setup();
    render(<App />);

    await user.click(screen.getByRole("button", { name: /Open YL-104:/ }));
    const dialog = screen.getByRole("dialog");
    await user.selectOptions(within(dialog).getByLabelText("Status"), "Turned away");
    await user.click(within(dialog).getByRole("button", { name: "Save update" }));

    expect(screen.getByRole("dialog")).toBeVisible();
    expect(screen.getByRole("alert")).toHaveTextContent("Turned-away movements need a gate note.");
    expect(within(dialog).getByRole("button", { name: "Retry update" })).toBeEnabled();
  });

  it("announces copied movement IDs", async () => {
    const user = userEvent.setup();
    render(<App />);

    await user.click(screen.getByRole("checkbox", { name: "Select YL-104" }));
    await user.click(screen.getByRole("button", { name: "Copy selected IDs" }));

    expect(screen.getByRole("status")).toHaveTextContent("Copied 1 movement ID: YL-104.");
  });

  it("filters the ledger from a gate pressure row", async () => {
    const user = userEvent.setup();
    render(<App />);

    await user.click(screen.getByRole("button", { name: "Show Materials gate movements" }));

    expect(screen.getByRole("status")).toHaveTextContent("Showing Materials gate movements.");
    expect(screen.getByLabelText("Gate")).toHaveValue("materials");
    expect(screen.queryByRole("button", { name: /Open YL-104:/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Open YL-121:/ })).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Showing Materials gate movements" }));
    expect(screen.getByRole("status")).toHaveTextContent("Showing movements for all gates.");
    expect(screen.getByRole("button", { name: /Open YL-104:/ })).toBeVisible();
  });

  it("announces a copied shift briefing", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Copy shift briefing" }));
    expect(screen.getByRole("status")).toHaveTextContent("Copied the 09:42 shift briefing.");
  });

  it("filters overdue arrivals from the summary card", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Show overdue arrivals" }));
    expect(screen.getByRole("status")).toHaveTextContent("Showing overdue arrivals.");
    expect(screen.getByLabelText("Attention")).toHaveValue("overdue");
    expect(screen.getByRole("button", { name: /Open YL-104:/ })).toBeVisible();
    expect(screen.queryByRole("button", { name: /Open YL-118:/ })).not.toBeInTheDocument();
  });

  it("filters the ledger from a marshal workload row", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Show movements assigned to Ada Okonkwo" }));
    expect(screen.getByRole("status")).toHaveTextContent("Showing movements assigned to Ada Okonkwo.");
    expect(screen.queryByRole("button", { name: /Open YL-104:/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Open YL-101:/ })).toBeVisible();
  });

  it("restores the previous gate state after undo", async () => {
    const user = userEvent.setup();
    render(<App />);

    await user.click(screen.getByRole("button", { name: /Open YL-104:/ }));
    const dialog = screen.getByRole("dialog");
    await user.selectOptions(within(dialog).getByLabelText("Status"), "At gate");
    await user.selectOptions(within(dialog).getByLabelText("Marshal"), "Rui Santos");
    await user.click(within(dialog).getByRole("button", { name: "Save update" }));
    await user.click(screen.getByRole("button", { name: "Undo last update" }));

    expect(screen.getByRole("status")).toHaveTextContent(
      "YL-104 restored to the previous gate state.",
    );
    expect(screen.getByRole("button", { name: /Open YL-104:/ }).closest("tr")).toHaveTextContent("Expected");
    expect(screen.getByRole("button", { name: "Undo last update" })).toBeDisabled();
  });

  it("shows minutes remaining for expected arrivals", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(screen.getByRole("button", { name: "Show expected movements" }));
    expect(screen.getByText(/due in 78 min/)).toBeVisible();
  });
});
