/** Uploaded CSV / Excel tables of a files source: list, upload (click or drop), delete with confirmation. */
import { useRef, useState, type DragEvent } from "react";

import { ApiError } from "../lib/api/client";
import { files as filesApi } from "../lib/api/endpoints";
import type { SourceFile } from "../lib/api/types";
import { bytes, integer, relativeTime } from "../lib/format";
import { useResource } from "../lib/useResource";
import "./FilesPanel.css";
import { Button, ErrorNote, Loading, Modal, Notice } from "./ui/ui";

const ACCEPT = ".csv,.tsv,.xlsx,text/csv,text/tab-separated-values,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

/** Friendlier copy for the upload error statuses. The server message is kept when it's specific. */
export function uploadErrorMessage(e: unknown): string {
  if (!(e instanceof ApiError)) return "The upload failed. Check your connection and try again.";
  switch (e.status) {
    case 413:
      return e.message || "The file is larger than the upload limit.";
    case 415:
      return e.message || "Only .csv, .tsv and .xlsx files can be uploaded.";
    case 411:
      return "Your browser didn't send the file size. Try again, or use another browser.";
    case 409:
      return e.message || "That conflicts with another upload. Try again.";
    default:
      return e.message || "The file couldn't be read.";
  }
}

export function FilesPanel({
  sourceId,
  onChanged,
}: {
  sourceId: string;
  /** After an upload or delete (the backend has refreshed the schema by then). */
  onChanged?: (files: SourceFile[], uploaded: SourceFile[]) => void;
}) {
  const list = useResource(() => filesApi.list(sourceId), [sourceId]);
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [drag, setDrag] = useState(false);
  const [toDelete, setToDelete] = useState<SourceFile | null>(null);

  const upload = async (chosen: File[]) => {
    if (!chosen.length) return;
    setError(null);
    setMessage(null);
    const added: SourceFile[] = [];
    for (const file of chosen) {
      setBusy(`Uploading ${file.name}`);
      try {
        added.push(...(await filesApi.upload(sourceId, file)));
      } catch (e) {
        setError(`${file.name}: ${uploadErrorMessage(e)}`);
        break;
      }
    }
    setBusy(null);
    if (added.length) {
      // The list endpoint doesn't include row counts; keep the ones the upload returned.
      const listed = await filesApi.list(sourceId).catch(() => [...(list.data ?? []), ...added]);
      const fresh = listed.map((f) => ({ ...f, rows: f.rows ?? added.find((a) => a.id === f.id)?.rows ?? null }));
      list.setData(fresh);
      setMessage(`Added ${added.map((f) => f.table_name).join(", ")}.`);
      onChanged?.(fresh, added);
    }
  };

  const remove = async (f: SourceFile) => {
    setToDelete(null);
    setBusy(`Deleting ${f.table_name}`);
    setError(null);
    setMessage(null);
    try {
      await filesApi.remove(sourceId, f.id);
      const fresh = (list.data ?? []).filter((x) => x.id !== f.id);
      list.setData(fresh);
      setMessage(`Deleted ${f.table_name}.`);
      onChanged?.(fresh, []);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Couldn't delete the file.");
    } finally {
      setBusy(null);
    }
  };

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDrag(false);
    if (!busy) void upload([...e.dataTransfer.files]);
  };

  return (
    <div className="files">
      <div
        className={`files-drop${drag ? " is-drag" : ""}${busy ? " is-busy" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDrag(true);
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={onDrop}
      >
        <div>
          <div className="files-drop-title">{busy ?? "Drop .csv, .tsv or .xlsx files here"}</div>
          <div className="muted files-drop-sub">
            Each CSV becomes one table; each sheet of a workbook becomes its own table. The first row must hold the column names.
          </div>
        </div>
        <input
          ref={input}
          type="file"
          accept={ACCEPT}
          multiple
          hidden
          aria-label="Choose files to upload"
          onChange={(e) => {
            const chosen = [...(e.target.files ?? [])];
            e.target.value = "";
            void upload(chosen);
          }}
        />
        <Button variant="primary" busy={!!busy} onClick={() => input.current?.click()}>
          Choose files
        </Button>
      </div>

      {error && <Notice tone="warning">{error}</Notice>}
      {message && <Notice>{message}</Notice>}
      <ErrorNote error={list.error} />
      {list.loading && !list.data && <Loading />}

      {!!list.data?.length && (
        <div className="table-wrap">
          <table className="hairline-table">
            <thead>
              <tr>
                <th>Table</th>
                <th>From</th>
                <th className="num">Rows</th>
                <th className="num">Size</th>
                <th>Added</th>
                <th aria-label="Actions" />
              </tr>
            </thead>
            <tbody>
              {list.data.map((f) => (
                <tr key={f.id}>
                  <td className="mono">{f.table_name}</td>
                  <td className="muted">
                    {f.filename}
                    {f.sheet ? ` · ${f.sheet}` : ""}
                  </td>
                  <td className="num tabular">{f.rows === null || f.rows === undefined ? "—" : integer(f.rows)}</td>
                  <td className="num tabular muted">{bytes(f.size_bytes)}</td>
                  <td className="muted">{relativeTime(f.created_at)}</td>
                  <td className="num">
                    <button type="button" className="text-btn" onClick={() => setToDelete(f)} disabled={!!busy} aria-label={`Delete ${f.table_name}`}>
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {list.data?.length === 0 && <p className="muted files-empty">No files yet.</p>}

      <Modal
        open={!!toDelete}
        onClose={() => setToDelete(null)}
        title="Delete file"
        footer={
          <>
            <Button onClick={() => setToDelete(null)}>Cancel</Button>
            <Button variant="danger" onClick={() => toDelete && void remove(toDelete)}>
              Delete table
            </Button>
          </>
        }
      >
        <p style={{ fontSize: 14 }}>
          Delete <strong className="mono">{toDelete?.table_name}</strong>? Its data is removed and the AI can no longer use it. Past answers keep
          their results.
        </p>
      </Modal>
    </div>
  );
}
