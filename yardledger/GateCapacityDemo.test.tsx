import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it } from "vitest";
import { App } from "./App";

it("holds a fifth arrival, keeps the draft and undoes the fourth", async () => {
  const user = userEvent.setup();
  render(<App />);
  const button = (name: string | RegExp) => screen.getByRole("button", { name });
  const load = button("Show Materials gate movements");
  expect(load).toHaveTextContent("3 occupying · 1 slot left");
  await user.click(load);
  const prepare = async (id: string) => {
    await user.click(button(new RegExp("Open " + id + ":")));
    const dialog = within(screen.getByRole("dialog"));
    await user.selectOptions(dialog.getByLabelText("Status"), "At gate");
    await user.selectOptions(dialog.getByLabelText("Marshal"), "Ada Okonkwo");
    return dialog;
  };
  const first = await prepare("YL-121");
  await user.click(first.getByRole("button", { name: "Save update" }));
  expect(load).toHaveTextContent("4 occupying · full");
  const second = await prepare("YL-077");
  await user.type(second.getByLabelText("Gate note"), "Ticket ready");
  await user.click(second.getByRole("button", { name: "Save update" }));
  expect(second.getByRole("alert")).toHaveTextContent("materials gate is at capacity. Hold this booking until a vehicle clears.");
  expect(second.getByLabelText("Gate note")).toHaveValue("Ticket ready");
  expect(second.getByRole("button", { name: "Retry update" })).toBeEnabled();
  await user.click(button("Close movement details"));
  await user.click(button("Undo last update"));
  expect(load).toHaveTextContent("3 occupying · 1 slot left");
  for (const id of ["YL-121", "YL-077"]) {
    expect(button(new RegExp("Open " + id + ":")).closest("tr")).toHaveTextContent("Expected");
  }
});
