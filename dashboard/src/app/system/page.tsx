"use client";

import React, { useCallback, useEffect, useState } from "react";
import { RotateCcw, Trash2 } from "lucide-react";
import { BarChart } from "@/components/bar-chart";
import { AppShell } from "@/components/shell";
import { Badge, Button, Card, EmptyState, Field, Input, Select } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDateTime, formatRupiah } from "@/lib/format";

interface TrashItem {
  entity: "transaction" | "reminder" | "note" | "user_fact";
  id: number;
  title: string;
  detail: string;
  deleted_at: string;
}

interface AuditItem {
  id: number;
  at: string;
  module: string;
  action: string;
  entity: string;
  entity_id: number | null;
  source: string;
}

interface GeminiCostData {
  usd_idr_rate: number;
  totals: { requests: number; input_tokens: number; output_tokens: number; thinking_tokens: number; cost_usd: number; cost_idr: number };
  daily: { date: string; label: string; requests: number; input_tokens: number; output_tokens: number; thinking_tokens: number; cost_usd: number; cost_idr: number }[];
  cycles: { cycle_start: string; label: string; requests: number; input_tokens: number; output_tokens: number; thinking_tokens: number; cost_usd: number; cost_idr: number }[];
}

interface SettingsData {
  default_account_id: number | null;
  recap_hour: number;
  confirm_threshold_idr: number;
  gemini_model: string;
  gemini_model_advisor?: string;
  holiday_overrides?: { id: number; date: string; note: string }[];
}

interface HealthData {
  status: string;
  scheduler_last_tick: string | null;
  scheduler_stale: boolean | null;
  prompt_tokens_est: number | null;
  jobs: { name: string; cron_expr: string; last_run_at: string | null; last_status: string | null; next_run_at: string | null }[];
  latest_backup: { filename: string; size_bytes: number; modified_at: string } | null;
}

interface CalendarStatusData {
  configured: boolean;
  connected: boolean;
  status: string;
  sync_installments: boolean;
  last_error: string | null;
  redirect_uri: string;
}

export default function SystemPage() {
  const [tab, setTab] = useState<"trash" | "audit" | "cost" | "settings" | "health">("cost");
  const [trash, setTrash] = useState<TrashItem[]>([]);
  const [audit, setAudit] = useState<AuditItem[]>([]);
  const [auditMod, setAuditMod] = useState("");
  const [auditAction, setAuditAction] = useState("");
  const [auditSource, setAuditSource] = useState("");
  const [cost, setCost] = useState<GeminiCostData | null>(null);
  const [settings, setSettings] = useState<SettingsData | null>(null);
  const [accounts, setAccounts] = useState<{ id: number; name: string }[]>([]);
  const [health, setHealth] = useState<HealthData | null>(null);
  const [calStatus, setCalStatus] = useState<CalendarStatusData | null>(null);
  const [calNotice, setCalNotice] = useState<string | null>(null);
  const [savedNotice, setSavedNotice] = useState<string | null>(null);
  const [holDate, setHolDate] = useState("");
  const [holNote, setHolNote] = useState("Cuti bersama");

  useEffect(() => {
    const sp = new URLSearchParams(window.location.search);
    if (sp.get("tab") === "settings") setTab("settings");
    if (sp.get("calendar") === "connected") {
      setCalNotice("Google Calendar berhasil terhubung.");
    }
  }, []);

  const loadAll = useCallback(async () => {
    const aParams = new URLSearchParams({ page_size: "50" });
    if (auditMod) aParams.set("module", auditMod);
    if (auditAction) aParams.set("action", auditAction);
    if (auditSource) aParams.set("source", auditSource);

    const [tRes, aRes, cRes, sRes, accRes, hRes, calRes] = await Promise.all([
      api<{ items: TrashItem[] }>("/api/system/trash"),
      api<{ items: AuditItem[] }>(`/api/system/audit-log?${aParams.toString()}`),
      api<GeminiCostData>("/api/system/gemini-cost"),
      api<SettingsData>("/api/system/settings"),
      api<{ items: { id: number; name: string; is_active: boolean }[] }>("/api/finance/accounts"),
      api<HealthData>("/api/system/health"),
      api<CalendarStatusData>("/api/calendar/status"),
    ]);
    setTrash(tRes.items);
    setAudit(aRes.items);
    setCost(cRes);
    setSettings(sRes);
    setAccounts(accRes.items.filter((a) => a.is_active));
    setHealth(hRes);
    setCalStatus(calRes);
  }, [auditMod, auditAction, auditSource]);

  useEffect(() => {
    loadAll().catch(() => {});
  }, [loadAll]);

  const restoreItem = async (t: TrashItem) => {
    await api(`/api/system/trash/${t.entity}/${t.id}/restore`, { method: "POST" });
    await loadAll();
  };

  const purgeItem = async (t: TrashItem) => {
    await api(`/api/system/trash/${t.entity}/${t.id}`, { method: "DELETE" });
    await loadAll();
  };

  const saveSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!settings) return;
    const updated = await api<SettingsData>("/api/system/settings", {
      method: "PATCH",
      body: JSON.stringify(settings),
    });
    setSettings(updated);
    setSavedNotice("Pengaturan tersimpan.");
    setTimeout(() => setSavedNotice(null), 2500);
  };

  const addHoliday = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!holDate) return;
    await api("/api/finance/holidays", {
      method: "POST",
      body: JSON.stringify({ date: holDate, note: holNote || "Cuti bersama" }),
    });
    setHolDate("");
    setHolNote("Cuti bersama");
    await loadAll();
  };

  const removeHoliday = async (id: number) => {
    await api(`/api/finance/holidays/${id}`, { method: "DELETE" });
    await loadAll();
  };

  const connectCalendar = async () => {
    setCalNotice(null);
    try {
      const res = await api<{ auth_url: string }>("/api/calendar/oauth/start", { method: "POST" });
      window.location.href = res.auth_url;
    } catch (err: any) {
      setCalNotice(err.message || "Gagal memulai OAuth Google Calendar.");
    }
  };

  const disconnectCalendar = async () => {
    await api("/api/calendar/disconnect", { method: "POST" });
    setCalNotice("Koneksi Google Calendar diputus.");
    await loadAll();
  };

  const toggleSyncInstallments = async (next: boolean) => {
    await api("/api/calendar/settings", {
      method: "PATCH",
      body: JSON.stringify({ sync_installments: next }),
    });
    await loadAll();
  };

  const syncCalendarNow = async () => {
    try {
      const res = await api<{ created: number; deleted: number }>("/api/calendar/sync", {
        method: "POST",
      });
      setCalNotice(`Sinkronisasi selesai (${res.created} dibuat, ${res.deleted} dihapus).`);
    } catch (err: any) {
      setCalNotice(err.message);
    }
  };

  return (
    <AppShell>
      <div className="space-y-6">
        <h1 className="text-[32px] font-semibold title-tight">System</h1>

        <div className="flex flex-wrap gap-2">
          {(
            [
              ["cost", "Biaya Gemini"],
              ["trash", `Trash (${trash.length})`],
              ["audit", "Audit Log"],
              ["settings", "Settings"],
              ["health", "Health"],
            ] as const
          ).map(([id, label]) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              className={`rounded-full px-4 py-1.5 text-[14px] font-medium cursor-pointer ${
                tab === id
                  ? "bg-[var(--accent)] text-white"
                  : "bg-[var(--surface)] text-[var(--muted)]"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Biaya Gemini */}
        {tab === "cost" && cost && (
          <div className="space-y-6">
            <Card className="space-y-2">
              <p className="text-[13px] text-[var(--muted)]">Total estimasi biaya sejak M2</p>
              <p className="text-[32px] font-semibold title-tight tabular-nums">
                {formatRupiah(cost.totals.cost_idr)}
              </p>
              <p className="text-[14px] text-[var(--muted)] tabular-nums">
                ${cost.totals.cost_usd.toFixed(4)} · {cost.totals.requests} balasan ·{" "}
                {cost.totals.input_tokens.toLocaleString("id-ID")} input /{" "}
                {cost.totals.output_tokens.toLocaleString("id-ID")} output /{" "}
                {cost.totals.thinking_tokens.toLocaleString("id-ID")} thinking token
              </p>
            </Card>

            {cost.daily.length > 0 && (
              <Card className="space-y-4">
                <h2 className="text-[17px] font-semibold">Biaya harian (IDR)</h2>
                <BarChart
                  data={[...cost.daily].reverse().slice(-14).map((d) => ({
                    label: d.label.replace(" 2026", ""),
                    value: d.cost_idr,
                  }))}
                />
              </Card>
            )}

            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
              <Card className="space-y-3">
                <h2 className="text-[17px] font-semibold">Per siklus gajian</h2>
                {cost.cycles.length === 0 ? (
                  <EmptyState message="Belum ada data token." />
                ) : (
                  <div className="divide-y divide-[var(--border)]/40 text-[14px]">
                    {cost.cycles.map((c) => (
                      <div key={c.cycle_start} className="py-2.5 flex items-center justify-between gap-2">
                        <div>
                          <p className="font-medium">{c.label}</p>
                          <p className="text-[12px] text-[var(--muted)] tabular-nums">
                            {c.input_tokens + c.output_tokens + c.thinking_tokens} token ({c.requests}×)
                          </p>
                        </div>
                        <span className="font-medium tabular-nums">{formatRupiah(c.cost_idr)}</span>
                      </div>
                    ))}
                  </div>
                )}
              </Card>

              <Card className="space-y-3">
                <h2 className="text-[17px] font-semibold">Per hari</h2>
                {cost.daily.length === 0 ? (
                  <EmptyState message="Belum ada data token." />
                ) : (
                  <div className="divide-y divide-[var(--border)]/40 text-[14px]">
                    {cost.daily.slice(0, 15).map((d) => (
                      <div key={d.date} className="py-2.5 flex items-center justify-between gap-2">
                        <div>
                          <p className="font-medium">{d.label}</p>
                          <p className="text-[12px] text-[var(--muted)] tabular-nums">
                            in {d.input_tokens} / out {d.output_tokens}
                          </p>
                        </div>
                        <span className="font-medium tabular-nums">{formatRupiah(d.cost_idr)}</span>
                      </div>
                    ))}
                  </div>
                )}
              </Card>
            </div>
          </div>
        )}

        {/* Trash */}
        {tab === "trash" && (
          <Card className="divide-y divide-[var(--border)]/40">
            {trash.length === 0 ? (
              <EmptyState message="Trash kosong." />
            ) : (
              trash.map((t) => (
                <div key={`${t.entity}-${t.id}`} className="py-3.5 flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <p className="text-[15px] font-medium">
                      [{t.entity}] {t.title}
                    </p>
                    <p className="text-[13px] text-[var(--muted)]">
                      {t.detail} · Dihapus {formatDateTime(t.deleted_at)}
                    </p>
                  </div>
                  <div className="flex gap-2">
                    <Button size="sm" variant="secondary" onClick={() => restoreItem(t)}>
                      <RotateCcw size={15} strokeWidth={1.5} />
                      <span>Restore</span>
                    </Button>
                    <Button size="sm" variant="danger" onClick={() => purgeItem(t)}>
                      <Trash2 size={15} strokeWidth={1.5} />
                      <span>Hapus Permanen</span>
                    </Button>
                  </div>
                </div>
              ))
            )}
          </Card>
        )}

        {/* Audit Log */}
        {tab === "audit" && (
          <div className="space-y-4">
            <Card className="p-4 grid grid-cols-1 sm:grid-cols-3 gap-3">
              <Select value={auditMod} onChange={(e) => setAuditMod(e.target.value)}>
                <option value="">Semua modul</option>
                <option value="finance">finance</option>
                <option value="reminders">reminders</option>
                <option value="notes">notes</option>
                <option value="memory">memory</option>
                <option value="system">system</option>
              </Select>
              <Select value={auditAction} onChange={(e) => setAuditAction(e.target.value)}>
                <option value="">Semua aksi</option>
                <option value="create">create</option>
                <option value="update">update</option>
                <option value="delete">delete</option>
                <option value="restore">restore</option>
                <option value="undo">undo</option>
                <option value="purge">purge</option>
              </Select>
              <Select value={auditSource} onChange={(e) => setAuditSource(e.target.value)}>
                <option value="">Semua sumber</option>
                <option value="telegram">telegram</option>
                <option value="dashboard">dashboard</option>
                <option value="scheduler">scheduler</option>
              </Select>
            </Card>
            <Card className="p-0 overflow-x-auto">
              <table className="w-full text-[14px]">
                <thead>
                  <tr className="border-b border-[var(--border)] text-left text-[13px] text-[var(--muted)]">
                    <th className="py-3 pl-5 pr-4">Waktu</th>
                    <th className="py-3 pr-4">Modul</th>
                    <th className="py-3 pr-4">Aksi</th>
                    <th className="py-3 pr-4">Target</th>
                    <th className="py-3 pr-5">Sumber</th>
                  </tr>
                </thead>
                <tbody>
                  {audit.map((a) => (
                    <tr key={a.id} className="border-b border-[var(--border)]/40 last:border-b-0">
                      <td className="py-2.5 pl-5 pr-4 whitespace-nowrap">{formatDateTime(a.at)}</td>
                      <td className="py-2.5 pr-4">{a.module}</td>
                      <td className="py-2.5 pr-4"><Badge>{a.action}</Badge></td>
                      <td className="py-2.5 pr-4">{a.entity} #{a.entity_id ?? "-"}</td>
                      <td className="py-2.5 pr-5">{a.source}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </div>
        )}

        {/* Settings */}
        {tab === "settings" && settings && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            <Card>
              <form onSubmit={saveSettings} className="space-y-4">
                <Field label="Akun default">
                  <Select
                    value={settings.default_account_id ?? ""}
                    onChange={(e) => setSettings({ ...settings, default_account_id: Number(e.target.value) })}
                  >
                    {accounts.map((a) => (
                      <option key={a.id} value={a.id}>{a.name}</option>
                    ))}
                  </Select>
                </Field>
                <Field label="Jam recap malam (0–23 WIB)">
                  <Input
                    type="number"
                    min={0}
                    max={23}
                    value={settings.recap_hour}
                    onChange={(e) => setSettings({ ...settings, recap_hour: Number(e.target.value) })}
                  />
                </Field>
                <Field label="Batas nominal konfirmasi (rupiah)">
                  <Input
                    type="number"
                    min={0}
                    value={settings.confirm_threshold_idr}
                    onChange={(e) => setSettings({ ...settings, confirm_threshold_idr: Number(e.target.value) })}
                  />
                </Field>
                <Field label="Model LLM">
                  <Input
                    value={settings.gemini_model}
                    onChange={(e) => setSettings({ ...settings, gemini_model: e.target.value })}
                  />
                </Field>
                {settings.gemini_model_advisor && (
                  <p className="text-[12px] text-[var(--muted)]">
                    Model Advisor (.env): <code>{settings.gemini_model_advisor}</code>
                  </p>
                )}
                <div className="flex items-center gap-3 pt-2">
                  <Button type="submit">Simpan Pengaturan</Button>
                  {savedNotice && <span className="text-[14px] text-[var(--positive)]">{savedNotice}</span>}
                </div>
              </form>
            </Card>

            <Card className="space-y-4">
              <div>
                <h2 className="text-[17px] font-semibold">Override Libur / Cuti Bersama</h2>
                <p className="text-[13px] text-[var(--muted)]">
                  Tambahan tanggal libur selain kalender nasional untuk menggeser hari gajian efektif.
                </p>
              </div>
              <form onSubmit={addHoliday} className="flex flex-wrap gap-2">
                <Input
                  type="date"
                  className="w-40"
                  value={holDate}
                  onChange={(e) => setHolDate(e.target.value)}
                  required
                />
                <Input
                  placeholder="Catatan (mis. Cuti bersama)"
                  className="flex-1 min-w-[140px]"
                  value={holNote}
                  onChange={(e) => setHolNote(e.target.value)}
                />
                <Button type="submit" size="sm">Tambah</Button>
              </form>
              {!settings.holiday_overrides || settings.holiday_overrides.length === 0 ? (
                <p className="text-[13px] text-[var(--muted)]">Belum ada override manual.</p>
              ) : (
                <div className="divide-y divide-[var(--border)]/50 text-[14px]">
                  {settings.holiday_overrides.map((h) => (
                    <div key={h.id} className="py-2 flex items-center justify-between gap-2">
                      <div>
                        <span className="font-medium tabular-nums">{h.date}</span>{" "}
                        <span className="text-[var(--muted)]">· {h.note}</span>
                      </div>
                      <button
                        type="button"
                        onClick={() => removeHoliday(h.id)}
                        className="text-[var(--muted)] hover:text-[var(--negative)] cursor-pointer"
                        aria-label="Hapus override"
                      >
                        <Trash2 size={14} strokeWidth={1.6} />
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </Card>

            {/* Google Calendar (M7) */}
            <Card className="lg:col-span-2 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h2 className="text-[17px] font-semibold">Google Calendar</h2>
                  <p className="text-[13px] text-[var(--muted)]">
                    Hubungkan akun Google untuk membaca jadwal, slot kosong, dan sinkronisasi jatuh tempo cicilan.
                  </p>
                </div>
                {calStatus && (
                  <Badge
                    tone={
                      calStatus.connected
                        ? "positive"
                        : calStatus.status === "revoked"
                        ? "negative"
                        : "neutral"
                    }
                  >
                    {calStatus.connected
                      ? "Terhubung"
                      : calStatus.status === "revoked"
                      ? "Perlu hubungkan ulang"
                      : "Belum terhubung"}
                  </Badge>
                )}
              </div>

              {calNotice && (
                <p className="text-[13px] text-[var(--accent)]">{calNotice}</p>
              )}
              {calStatus?.last_error && !calStatus.connected && (
                <p className="text-[13px] text-[var(--negative)]">{calStatus.last_error}</p>
              )}

              {calStatus && !calStatus.configured ? (
                <p className="text-[13px] text-[var(--muted)]">
                  Isi <code>GOOGLE_CLIENT_ID</code>, <code>GOOGLE_CLIENT_SECRET</code>, dan{" "}
                  <code>CALENDAR_TOKEN_KEY</code> di <code>.env</code> server terlebih dahulu.
                </p>
              ) : calStatus?.connected ? (
                <div className="space-y-4">
                  <label className="flex items-center gap-2.5 text-[14px] cursor-pointer">
                    <input
                      type="checkbox"
                      checked={calStatus.sync_installments}
                      onChange={(e) => toggleSyncInstallments(e.target.checked)}
                    />
                    <span>Sinkronkan jadwal cicilan belum lunas ke Google Calendar (all-day)</span>
                  </label>
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" variant="secondary" onClick={syncCalendarNow}>
                      Sinkron Cicilan Sekarang
                    </Button>
                    <Button size="sm" variant="danger" onClick={disconnectCalendar}>
                      Putuskan
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="space-y-2">
                  <Button onClick={connectCalendar}>Hubungkan Google Calendar</Button>
                  {calStatus?.redirect_uri && (
                    <p className="text-[12px] text-[var(--muted)]">
                      Redirect URI: <code>{calStatus.redirect_uri}</code>
                    </p>
                  )}
                </div>
              )}
            </Card>
          </div>
        )}

        {/* Health */}
        {tab === "health" && health && (
          <div className="space-y-5">
            <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
              <Card className="space-y-1">
                <p className="text-[13px] text-[var(--muted)]">Scheduler</p>
                <p className="text-[20px] font-semibold">
                  {health.scheduler_stale === false ? "Berjalan normal" : "Perlu cek"}
                </p>
                <p className="text-[13px] text-[var(--muted)]">
                  Tick terakhir: {formatDateTime(health.scheduler_last_tick)}
                </p>
              </Card>
              <Card className="space-y-1">
                <p className="text-[13px] text-[var(--muted)]">Anggaran System Prompt</p>
                <p className="text-[20px] font-semibold tabular-nums">
                  ~{health.prompt_tokens_est ?? 0} token
                </p>
              </Card>
              <Card className="space-y-1">
                <p className="text-[13px] text-[var(--muted)]">Backup Terakhir</p>
                {health.latest_backup ? (
                  <>
                    <p className="text-[15px] font-semibold truncate">{health.latest_backup.filename}</p>
                    <p className="text-[13px] text-[var(--muted)]">
                      {formatDateTime(health.latest_backup.modified_at)} ·{" "}
                      {Math.max(1, Math.round(health.latest_backup.size_bytes / 1024))} KB
                    </p>
                  </>
                ) : (
                  <p className="text-[15px] text-[var(--muted)]">Belum ada file backup lokal</p>
                )}
              </Card>
            </div>

            <Card className="space-y-3">
              <h2 className="text-[17px] font-semibold">Scheduled Jobs</h2>
              <div className="divide-y divide-[var(--border)]/40 text-[14px]">
                {health.jobs.map((j) => (
                  <div key={j.name} className="py-2.5 flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <p className="font-medium">{j.name}</p>
                      <p className="text-[12px] text-[var(--muted)]">
                        cron: {j.cron_expr} · berikutnya: {formatDateTime(j.next_run_at)}
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="text-[12px] text-[var(--muted)]">
                        {formatDateTime(j.last_run_at)}
                      </span>
                      <Badge tone={j.last_status === "ok" ? "positive" : j.last_status === "failed" ? "negative" : "neutral"}>
                        {j.last_status || "belum"}
                      </Badge>
                    </div>
                  </div>
                ))}
              </div>
            </Card>
          </div>
        )}
      </div>
    </AppShell>
  );
}
