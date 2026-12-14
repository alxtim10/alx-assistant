"use client";

import React, { useCallback, useEffect, useState } from "react";
import { ArrowDownLeft, ArrowUpRight, Plus, Trash2 } from "lucide-react";
import { ConfettiBurst, Toast } from "@/components/confetti";
import { CountUp } from "@/components/count-up";
import { PageHeader } from "@/components/page-header";
import { ProgressRing } from "@/components/progress-ring";
import { AppShell } from "@/components/shell";
import { InstallmentsSkeleton } from "@/components/skeleton";
import { TiltCard } from "@/components/tilt-card";
import { Badge, Button, Card, EmptyState, Field, Input, Modal, Select } from "@/components/ui";
import { api } from "@/lib/api";
import { formatRupiah } from "@/lib/format";

interface GoalItem {
  id: number;
  name: string;
  target_amount: number;
  target_date: string;
  target_date_label: string;
  account_id: number;
  account_name: string;
  status: "active" | "achieved" | "cancelled";
  allocated: number;
  remaining: number;
  pct: number;
  cycles_remaining: number;
  suggested_per_cycle: number;
  avg_per_cycle: number;
  estimated_label: string;
}

interface AccountBreakdown {
  id: number;
  name: string;
  type: string;
  balance: number;
  allocated: number;
  free_balance: number;
}

interface GoalsResponse {
  items: GoalItem[];
  accounts_breakdown: AccountBreakdown[];
}

export default function SavingsPage() {
  const [data, setData] = useState<GoalsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confetti, setConfetti] = useState(false);
  const [toastMsg, setToastMsg] = useState<string | null>(null);

  // Modal Tambah Target
  const [createOpen, setCreateOpen] = useState(false);
  const [name, setName] = useState("");
  const [targetAmount, setTargetAmount] = useState("");
  const [targetDate, setTargetDate] = useState("");
  const [accountId, setAccountId] = useState("");

  // Modal Sisihkan / Pakai
  const [allocGoal, setAllocGoal] = useState<GoalItem | null>(null);
  const [allocKind, setAllocKind] = useState<"allocate" | "withdraw">("allocate");
  const [allocAmount, setAllocAmount] = useState("");
  const [allocNote, setAllocNote] = useState("");

  const load = useCallback(async () => {
    const res = await api<GoalsResponse>("/api/finance/goals");
    setData(res);
    if (res.accounts_breakdown.length && !accountId) {
      setAccountId(String(res.accounts_breakdown[0].id));
    }
  }, [accountId]);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await api("/api/finance/goals", {
        method: "POST",
        body: JSON.stringify({
          name,
          target_amount: Number(targetAmount),
          target_date: targetDate,
          account_id: Number(accountId),
        }),
      });
      setCreateOpen(false);
      setName("");
      setTargetAmount("");
      setTargetDate("");
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const openAlloc = (goal: GoalItem, kind: "allocate" | "withdraw") => {
    setAllocGoal(goal);
    setAllocKind(kind);
    setAllocAmount(kind === "allocate" && goal.suggested_per_cycle > 0 ? String(goal.suggested_per_cycle) : "");
    setAllocNote("");
  };

  const submitAlloc = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!allocGoal) return;
    setError(null);
    try {
      const res = await api<{ achieved_now?: boolean }>(`/api/finance/goals/${allocGoal.id}/allocate`, {
        method: "POST",
        body: JSON.stringify({
          kind: allocKind,
          amount: Number(allocAmount),
          note: allocNote || null,
        }),
      });
      if (res.achieved_now) {
        setConfetti(true);
        setToastMsg(`Target ${allocGoal.name} tercapai!`);
      } else {
        setToastMsg(
          allocKind === "allocate"
            ? `Disisihkan ke ${allocGoal.name}`
            : `Dipakai dari ${allocGoal.name}`
        );
      }
      setAllocGoal(null);
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const removeGoal = async (goal: GoalItem) => {
    setError(null);
    try {
      await api(`/api/finance/goals/${goal.id}`, { method: "DELETE" });
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const totalAllocated = data?.items.reduce((acc, g) => acc + g.allocated, 0) || 0;
  const totalTarget = data?.items.reduce((acc, g) => acc + g.target_amount, 0) || 0;

  return (
    <AppShell>
      <ConfettiBurst active={confetti} onDone={() => setConfetti(false)} />
      <Toast message={toastMsg} onClose={() => setToastMsg(null)} />

      <div className="space-y-8">
        <PageHeader
          title="Tabungan"
          subtitle={
            data
              ? `Tersisihkan ${formatRupiah(totalAllocated)} dari total target ${formatRupiah(totalTarget)}`
              : "Memuat target tabungan..."
          }
          action={
            <Button onClick={() => setCreateOpen(true)}>
              <Plus size={18} strokeWidth={1.6} />
              <span>Target Baru</span>
            </Button>
          }
        />

        {error && (
          <Card className="py-3" interactive={false}>
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        {!data ? (
          <InstallmentsSkeleton />
        ) : (
          <>
            {/* Ringkasan Saldo Tersisihkan vs Bebas per Akun */}
            {data.accounts_breakdown.some((a) => a.allocated > 0) && (
              <Card className="bento-enter space-y-3" style={{ "--stagger": 0 } as React.CSSProperties}>
                <h2 className="text-[17px] font-semibold">Saldo tersisihkan vs bebas</h2>
                <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
                  {data.accounts_breakdown
                    .filter((a) => a.allocated > 0)
                    .map((a) => (
                      <div
                        key={a.id}
                        className="rounded-2xl bg-[var(--bg)]/80 p-4 border border-[var(--border)]/60 space-y-1.5"
                      >
                        <div className="flex items-center justify-between">
                          <span className="font-medium text-[15px]">{a.name}</span>
                          <span className="text-[14px] font-semibold tabular-nums">
                            {formatRupiah(a.balance)}
                          </span>
                        </div>
                        <div className="flex items-center justify-between text-[12px] text-[var(--muted)] tabular-nums">
                          <span>Tersisihkan {formatRupiah(a.allocated)}</span>
                          <span className="text-[var(--positive)] font-medium">
                            Bebas {formatRupiah(a.free_balance)}
                          </span>
                        </div>
                      </div>
                    ))}
                </div>
              </Card>
            )}

            {data.items.length === 0 ? (
              <Card>
                <EmptyState
                  message="Belum ada target tabungan. Sisihkan dana virtual di akunmu tanpa membuat transaksi."
                  action={<Button onClick={() => setCreateOpen(true)}>Buat Target Pertama</Button>}
                />
              </Card>
            ) : (
              <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
                {data.items.map((g, idx) => {
                  const isDone = g.status === "achieved";
                  return (
                    <div
                      key={g.id}
                      className="bento-enter"
                      style={{ "--stagger": Math.min(idx + 1, 5) } as React.CSSProperties}
                    >
                      <TiltCard className="h-full rounded-[20px]">
                        <Card className="h-full space-y-5" interactive={false}>
                          <div className="flex items-start gap-4">
                            <ProgressRing
                              progress={g.target_amount > 0 ? g.allocated / g.target_amount : 1}
                              size={88}
                              strokeWidth={8}
                              color={isDone ? "var(--positive)" : "var(--accent)"}
                              className="shrink-0"
                            >
                              <span className="text-[16px] font-semibold tabular-nums leading-none">
                                {g.pct}%
                              </span>
                            </ProgressRing>

                            <div className="flex-1 min-w-0">
                              <div className="flex items-start justify-between gap-2">
                                <div className="min-w-0">
                                  <h2 className="text-[17px] font-semibold truncate">{g.name}</h2>
                                  <p className="text-[13px] text-[var(--muted)]">
                                    {g.account_name} · Tenggat {g.target_date_label}
                                  </p>
                                </div>
                                <div className="flex items-center gap-2">
                                  <Badge tone={isDone ? "positive" : "accent"}>
                                    {isDone ? "Tercapai" : `${g.cycles_remaining} siklus`}
                                  </Badge>
                                  <button
                                    type="button"
                                    onClick={() => removeGoal(g)}
                                    className="text-[var(--muted)] hover:text-[var(--negative)] cursor-pointer"
                                    aria-label="Hapus target"
                                  >
                                    <Trash2 size={15} strokeWidth={1.6} />
                                  </button>
                                </div>
                              </div>

                              <p className="text-[22px] font-semibold title-tight tabular-nums mt-2">
                                <CountUp value={g.allocated} formatter={(n) => formatRupiah(n)} />{" "}
                                <span className="text-[14px] font-normal text-[var(--muted)]">
                                  / {formatRupiah(g.target_amount)}
                                </span>
                              </p>
                            </div>
                          </div>

                          <div className="rounded-2xl bg-[var(--bg)]/70 p-3.5 border border-[var(--border)]/60 flex flex-wrap items-center justify-between gap-2 text-[13px]">
                            <span className="text-[var(--muted)]">
                              Saran per siklus:{" "}
                              <strong className="text-[var(--text)] tabular-nums">
                                {formatRupiah(g.suggested_per_cycle)}
                              </strong>
                            </span>
                            <span className="text-[var(--muted)]">
                              Perkiraan: <strong className="text-[var(--text)]">{g.estimated_label}</strong>
                            </span>
                          </div>

                          <div className="flex flex-wrap gap-2">
                            <Button size="sm" onClick={() => openAlloc(g, "allocate")}>
                              <ArrowUpRight size={15} strokeWidth={1.6} />
                              <span>Sisihkan</span>
                            </Button>
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={g.allocated <= 0}
                              onClick={() => openAlloc(g, "withdraw")}
                            >
                              <ArrowDownLeft size={15} strokeWidth={1.6} />
                              <span>Pakai</span>
                            </Button>
                          </div>
                        </Card>
                      </TiltCard>
                    </div>
                  );
                })}
              </div>
            )}
          </>
        )}
      </div>

      {/* Modal Target Baru */}
      <Modal open={createOpen} title="Target Tabungan Baru" onClose={() => setCreateOpen(false)}>
        <form onSubmit={handleCreate} className="space-y-4">
          <Field label="Nama target">
            <Input
              placeholder="Mis. Laptop baru"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
            />
          </Field>
          <Field label="Target nominal (rupiah)">
            <Input
              type="number"
              min={1}
              value={targetAmount}
              onChange={(e) => setTargetAmount(e.target.value)}
              required
            />
          </Field>
          <Field label="Tenggat">
            <Input
              type="date"
              value={targetDate}
              onChange={(e) => setTargetDate(e.target.value)}
              required
            />
          </Field>
          <Field label="Akun penyimpanan">
            <Select value={accountId} onChange={(e) => setAccountId(e.target.value)} required>
              {data?.accounts_breakdown.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name} (bebas {formatRupiah(a.free_balance)})
                </option>
              ))}
            </Select>
          </Field>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
              Batal
            </Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>

      {/* Modal Sisihkan / Pakai */}
      <Modal
        open={!!allocGoal}
        title={
          allocGoal
            ? `${allocKind === "allocate" ? "Sisihkan ke" : "Pakai dari"} ${allocGoal.name}`
            : ""
        }
        onClose={() => setAllocGoal(null)}
      >
        {allocGoal && (
          <form onSubmit={submitAlloc} className="space-y-4">
            <p className="text-[13px] text-[var(--muted)]">
              Alokasi virtual di <strong>{allocGoal.account_name}</strong> (bukan transaksi; tidak
              mengubah saldo akun).
            </p>
            <Field label="Nominal (rupiah)">
              <Input
                type="number"
                min={1}
                value={allocAmount}
                onChange={(e) => setAllocAmount(e.target.value)}
                required
              />
            </Field>
            <Field label="Catatan (opsional)">
              <Input value={allocNote} onChange={(e) => setAllocNote(e.target.value)} />
            </Field>
            <div className="flex justify-end gap-2 pt-2">
              <Button type="button" variant="secondary" onClick={() => setAllocGoal(null)}>
                Batal
              </Button>
              <Button type="submit">
                {allocKind === "allocate" ? "Sisihkan" : "Pakai Dana"}
              </Button>
            </div>
          </form>
        )}
      </Modal>
    </AppShell>
  );
}
