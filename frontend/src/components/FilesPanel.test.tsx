import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../lib/api/client";
import { files } from "../lib/api/endpoints";
import { FilesPanel, uploadErrorMessage } from "./FilesPanel";

const row = { id: "f1", filename: "orders.csv", table_name: "orders", path: "files.orders", sheet: null, content_type: "text/csv", size_bytes: 2048, created_at: new Date().toISOString(), rows: 3, columns: [] };

afterEach(() => vi.restoreAllMocks());

describe("<FilesPanel>", () => {
  it("uploads a chosen file and reports the new table", async () => {
    const list = vi.spyOn(files, "list").mockResolvedValueOnce([]).mockResolvedValueOnce([row]);
    const upload = vi.spyOn(files, "upload").mockResolvedValue([row]);
    const onChanged = vi.fn();
    render(<FilesPanel sourceId="s1" onChanged={onChanged} />);
    expect(await screen.findByText("No files yet.")).toBeInTheDocument();
    const file = new File(["id,total\n1,2\n"], "orders.csv", { type: "text/csv" });
    await userEvent.upload(screen.getByLabelText("Choose files to upload"), file);
    expect(upload).toHaveBeenCalledWith("s1", file);
    expect(await screen.findByText("Added orders.")).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "orders" })).toBeInTheDocument();
    expect(onChanged).toHaveBeenCalledWith([row], [row]);
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("shows upload errors and confirms deletes", async () => {
    vi.spyOn(files, "list").mockResolvedValue([row]);
    vi.spyOn(files, "upload").mockRejectedValue(new ApiError(415, "unsupported", "Only .csv, .tsv and .xlsx files can be uploaded."));
    const remove = vi.spyOn(files, "remove").mockResolvedValue(undefined);
    render(<FilesPanel sourceId="s1" />);
    await screen.findByRole("cell", { name: "orders" });
    await userEvent.upload(screen.getByLabelText("Choose files to upload"), new File(["x"], "a.csv"));
    expect(await screen.findByText(/a\.csv: Only \.csv/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Delete orders" }));
    await userEvent.click(screen.getByRole("button", { name: "Delete table" }));
    expect(remove).toHaveBeenCalledWith("s1", "f1");
    expect(await screen.findByText("Deleted orders.")).toBeInTheDocument();
  });

  it("explains a missing Content-Length", () => {
    expect(uploadErrorMessage(new ApiError(411, "length_required", "x"))).toMatch(/file size/);
  });
});
