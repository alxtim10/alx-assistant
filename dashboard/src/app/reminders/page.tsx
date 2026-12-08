"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Pause, Play, Plus, Trash2 } from "lucide-react";
import { AppShell } from "@/components/shell";
import { Badge, Button, Card, EmptyState, Field, Input, Modal, Select } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/format";

interface ReminderItem {
  id: number;
  title: string;
  message: string | null;
  schedule_type: "once" | "recurring";
  run_at: string | null;
  cron_expr: string | null;
  human_schedule: string;
  next_run_at: string | null;
  next_occurrences: { iso: string; label: string }[];
  last_run_at: string | null;
  status: "active" | "paused" | "done";
}

interface RunItem {
  id: number;
  ran_at: string;
  result: string;
  output: string | null;
}

export default function RemindersPage() {
  const [items, setItems] = useState<ReminderItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [editItem, setEditItem] = useState<ReminderItem | null>(null);
  const [title, setTitle] = useState("");
  const [message, setMessage] = useState("");
  const [stype, setStype] = useState<"once" | "recurring">("recurring");
  const [runAt, setRunAt] = useState("");
  const [cronExpr, setCronExpr] = useState("0 9 * * *");
  const [preview, setPreview] = useState<{ human_schedule: string; next_occurrences: { label: string }[] } | null>(null);
  const [previewErr, setPreviewErr] = useState<string | null>(null);

  const [runsFor, setRunsFor] = useState<ReminderItem | null>(null);
  const [runs, setRuns] = useState<RunItem[]>([]);

  const load = useCallback(async () => {
    const res = await api<{ items: ReminderItem[] }>("/api/reminders?page_size=50");
    setItems(res.items);
  }, []);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  useEffect(() => {
    if (!modalOpen || stype !== "recurring" || !cronExpr.trim()) {
      setPreview(null);
      setPreviewErr(null);
      return;
    }
    const timer = setTimeout(() => {
      api<{ human_schedule: string; next_occurrences: { label: string }[] }>(
        `/api/reminders/preview?cron_expr=${encodeURIComponent(cronExpr.trim())}`
      )
        .then((res) => {
          setPreview(res);
          setPreviewErr(null);
        })
        .catch((err) => {
          setPreview(null);
          setPreviewErr(err.message);
        });
    }, 250);
    return () => clearTimeout(timer);
  }, [modalOpen, stype, cronExpr]);

  const openCreate = () => {
    setEditItem(null);
    setTitle("");
    setMessage("");
    setStype("recurring");
    setRunAt("");
    setCronExpr("0 9 18 * *");
    setModalOpen(true);
  };

  const openEdit = (r: ReminderItem) => {
    setEditItem(r);
    setTitle(r.title);
    setMessage(r.message || "");
    setStype(r.schedule_type);
    setRunAt(r.run_at ? r.run_at.slice(0, 16) : "");
    setCronExpr(r.cron_expr || "0 9 * * *");
    setModalOpen(true);
  };

  const submitForm = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const payload: Record<string, unknown> = {
        title,
        message: message || null,
        run_at: stype === "once" ? (runAt.includes("+") ? runAt : `${runAt}:00+07:00`) : null,
        cron_expr: stype === "recurring" ? cronExpr : null,
      };
      if (editItem) {
        await api(`/api/reminders/${editItem.id}`, {
          method: "PATCH",
          body: JSON.stringify(payload),
        });
      } else {
        await api("/api/reminders", {
          method: "POST",
          body: JSON.stringify({ ...payload, schedule_type: stype }),
        });
      }
      setModalOpen(false);
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const togglePause = async (r: ReminderItem) => {
    await api(`/api/reminders/${r.id}/pause`, { method: "POST", body: JSON.stringify({}) });
    await load();
  };

  const remove = async (id: number) => {
    await api(`/api/reminders/${id}`, { method: "DELETE" });
    await load();
  };

  const openRuns = async (r: ReminderItem) => {
    setRunsFor(r);
    const res = await api<{ items: RunItem[] }>(`/api/reminders/${r.id}/runs`);
    setRuns(res.items);
  };

  return (
    <AppShell>
      <div className="space-y-6">
        <div className="flex items-center justify-between gap-4">
          <h1 className="text-[32px] font-semibold title-tight">Reminders</h1>
          <Button onClick={openCreate}>
            <Plus size={18} strokeWidth={1.5} />
            <span>Tambah Reminder</span>
          </Button>
        </div>

        {error && (
          <Card className="py-3">
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        {items.length === 0 ? (
          <Card>
            <EmptyState
              message="Belum ada reminder aktif."
              action={<Button onClick={openCreate}>Buat reminder</Button>}
            />
          </Card>
        ) : (
          <div className="space-y-4">
            {items.map((r) => (
              <Card key={r.id} className="space-y-3">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <h2 className="text-[17px] font-semibold">{r.title}</h2>
                      <Badge
                        tone={
                          r.status === "active" ? "positive" : r.status === "paused" ? "neutral" : "accent"
                        }
                      >
                        {r.status}
                      </Badge>
                    </div>
                    <p className="text-[14px] text-[var(--muted)]">{r.human_schedule}</p>
                    {r.next_run_at && (
                      <p className="text-[13px] text-[var(--muted)]">
                        Berikutnya: {formatDateTime(r.next_run_at)} WIB
                      </p>
                    )}
                  </div>

                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" variant="secondary" onClick={() => openEdit(r)}>
                      Ubah
                    </Button>
                    {r.status !== "done" && (
                      <Button size="sm" variant="secondary" onClick={() => togglePause(r)}>
                        {r.status === "paused" ? <Play size={15} strokeWidth={1.5} /> : <Pause size={15} strokeWidth={1.5} />}
                        <span>{r.status === "paused" ? "Resume" : "Pause"}</span>
                      </Button>
                    )}
                    <Button size="sm" variant="ghost" onClick={() => openRuns(r)}>
                      Riwayat
                    </Button>
                    <Button size="sm" variant="ghost" onClick={() => remove(r.id)}>
                      <Trash2 size={16} strokeWidth={1.5} className="text-[var(--negative)]" />
                    </Button>
                  </div>
                </div>
              </Card>
            ))}
          </div>
        )}
      </div>

      {/* Modal Form */}
      <Modal
        open={modalOpen}
        title={editItem ? `Ubah #r${editItem.id}` : "Tambah Reminder"}
        onClose={() => setModalOpen(false)}
      >
        <form onSubmit={submitForm} className="space-y-4">
          <Field label="Judul">
            <Input value={title} onChange={(e) => setTitle(e.target.value)} required />
          </Field>
          <Field label="Pesan tambahan (opsional)">
            <Input value={message} onChange={(e) => setMessage(e.target.value)} />
          </Field>
          {!editItem && (
            <Field label="Jenis jadwal">
              <Select value={stype} onChange={(e) => setStype(e.target.value as any)}>
                <option value="recurring">Berulang (cron WIB)</option>
                <option value="once">Sekali jalan</option>
              </Select>
            </Field>
          )}
          {stype === "once" ? (
            <Field label="Waktu (WIB)">
              <Input
                type="datetime-local"
                value={runAt}
                onChange={(e) => setRunAt(e.target.value)}
                required
              />
            </Field>
          ) : (
            <div className="space-y-2">
              <Field label="Cron 5-field (Asia/Jakarta)">
                <Input
                  value={cronExpr}
                  onChange={(e) => setCronExpr(e.target.value)}
                  placeholder="0 9 18 * *"
                  required
                />
              </Field>
              {preview && (
                <div className="rounded-xl bg-[var(--surface)] px-3.5 py-2.5 text-[13px] space-y-1">
                  <p className="font-medium">{preview.human_schedule}</p>
                  <p className="text-[var(--muted)]">
                    3 jadwal berikutnya: {preview.next_occurrences.map((o) => o.label).join(" · ")}
                  </p>
                </div>
              )}
              {previewErr && <p className="text-[13px] text-[var(--negative)]">{previewErr}</p>}
            </div>
          )}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setModalOpen(false)}>Batal</Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>

      {/* Modal Riwayat */}
      <Modal open={!!runsFor} title={`Riwayat #r${runsFor?.id}`} onClose={() => setRunsFor(null)}>
        {runs.length === 0 ? (
          <EmptyState message="Reminder ini belum pernah dijalankan." />
        ) : (
          <div className="divide-y divide-[var(--border)]/40">
            {runs.map((run) => (
              <div key={run.id} className="py-2.5 flex items-center justify-between text-[14px]">
                <span>{formatDateTime(run.ran_at)} WIB</span>
                <Badge tone={run.result === "ok" ? "positive" : "negative"}>{run.result}</Badge>
              </div>
            ))}
          </div>
        )}
      </Modal>
    </AppShell>
  );
}
