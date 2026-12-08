"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Check } from "lucide-react";
import { BarChart } from "@/components/bar-chart";
import { ConfettiBurst, Toast } from "@/components/confetti";
import { CountUp } from "@/components/count-up";
import { PageHeader } from "@/components/page-header";
import { ProgressRing } from "@/components/progress-ring";
import { AppShell } from "@/components/shell";
import { InstallmentsSkeleton } from "@/components/skeleton";
import { TiltCard } from "@/components/tilt-card";
import { Badge, Button, Card, EmptyState } from "@/components/ui";
import { api } from "@/lib/api";
import { formatRupiah } from "@/lib/format";

interface ScheduleRow {
  id: number;
  due_date: string;
  due_label: string;
  amount: number;
  paid_txn_id: number | null;
  paid: boolean;
}

interface PlanItem {
  id: number;
  account_id: number;
  account_name: string;
  description: string;
  monthly_amount: number | null;
  remaining_count: number;
  remaining_total: number;
  last_due_label: string;
  status: string;
  schedules: ScheduleRow[];
}

interface InstallmentsResponse {
  plans: PlanItem[];
  total_remaining: number;
  projection: { month: string; label: string; total: number }[];
}

export default function InstallmentsPage() {
  const [data, setData] = useState<InstallmentsResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confetti, setConfetti] = useState(false);
  const [toastMsg, setToastMsg] = useState<string | null>(null);

  const load = useCallback(async () => {
    const res = await api<InstallmentsResponse>("/api/finance/installments");
    setData(res);
  }, []);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  const togglePaid = async (plan: PlanItem, sched: ScheduleRow) => {
    setError(null);
    try {
      const res = await api<{
        id: number;
        paid: boolean;
        plan_paid_off?: boolean;
        plan_description?: string;
      }>(`/api/finance/installments/schedule/${sched.id}/mark-paid`, {
        method: "POST",
        body: JSON.stringify({ paid: !sched.paid }),
      });

      const willCompletePlan =
        !sched.paid && plan.schedules.filter((s) => !s.paid && s.id !== sched.id).length === 0;
      if (res.plan_paid_off || willCompletePlan) {
        setConfetti(true);
        setToastMsg(`${res.plan_description || plan.description} lunas`);
      }
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  return (
    <AppShell>
      <ConfettiBurst active={confetti} onDone={() => setConfetti(false)} />
      <Toast message={toastMsg} onClose={() => setToastMsg(null)} />

      <div className="space-y-8">
        <PageHeader
          title="Cicilan"
          subtitle={
            data
              ? `Total sisa semua cicilan: ${formatRupiah(data.total_remaining)}`
              : "Memuat ringkasan cicilan..."
          }
        />

        {error && (
          <Card className="py-3" interactive={false}>
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        {!data ? (
          <InstallmentsSkeleton />
        ) : data.plans.length === 0 ? (
          <Card>
            <EmptyState message="Tidak ada cicilan aktif." />
          </Card>
        ) : (
          <>
            {/* Horizontal monthly timeline with payoff marker */}
            {data.projection.length > 0 && (
              <Card className="bento-enter space-y-4" style={{ "--stagger": 0 } as React.CSSProperties}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-[17px] font-semibold">Timeline cicilan per bulan</h2>
                  <span className="text-[13px] text-[var(--muted)] tabular-nums">
                    Lunas {data.projection[data.projection.length - 1].label}
                  </span>
                </div>
                <BarChart
                  data={data.projection.map((p) => ({ label: p.label, value: p.total }))}
                  highlightLast
                />
              </Card>
            )}

            {/* Satu kartu per cicilan dengan cincin progres */}
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
              {data.plans.map((p, idx) => {
                const totalCount = p.schedules.length;
                const paidCount = p.schedules.filter((s) => s.paid).length;
                const progress = totalCount > 0 ? paidCount / totalCount : 1;
                const isDone = p.remaining_count === 0 || p.status === "paid";

                return (
                  <div
                    key={p.id}
                    className="bento-enter"
                    style={{ "--stagger": Math.min(idx + 1, 5) } as React.CSSProperties}
                  >
                    <TiltCard className="h-full rounded-[20px]">
                      <Card className="h-full space-y-5" interactive={false}>
                        <div className="flex items-start gap-4">
                          <ProgressRing
                            progress={progress}
                            size={82}
                            strokeWidth={7}
                            color={isDone ? "var(--positive)" : "var(--accent)"}
                            className="shrink-0"
                          >
                            <span className="text-[15px] font-semibold tabular-nums leading-none">
                              {paidCount}/{totalCount}
                            </span>
                            <span className="text-[11px] text-[var(--muted)] mt-0.5">kali</span>
                          </ProgressRing>

                          <div className="flex-1 min-w-0">
                            <div className="flex flex-wrap items-start justify-between gap-2">
                              <h2 className="text-[17px] font-semibold truncate">
                                {p.description}{" "}
                                <span className="font-normal text-[var(--muted)]">
                                  ({p.account_name})
                                </span>
                              </h2>
                              {isDone && <Badge tone="positive">Lunas</Badge>}
                            </div>
                            <p className="text-[13px] text-[var(--muted)] tabular-nums mt-0.5">
                              {p.monthly_amount
                                ? `${formatRupiah(p.monthly_amount)}/bln · `
                                : "Bervariasi · "}
                              {isDone
                                ? "Semua jadwal lunas"
                                : `sisa ${p.remaining_count}× · lunas ${p.last_due_label}`}
                            </p>
                            <p className="text-[22px] font-semibold title-tight tabular-nums mt-2">
                              <CountUp
                                value={p.remaining_total}
                                formatter={(n) => formatRupiah(n)}
                              />
                            </p>
                          </div>
                        </div>

                        <div className="divide-y divide-[var(--border)]/50 border-t border-[var(--border)]/50 pt-2">
                          {p.schedules.map((s) => (
                            <div
                              key={s.id}
                              className="flex items-center justify-between py-2.5 gap-3 text-[14px]"
                            >
                              <div className="flex items-center gap-2.5">
                                <span className="w-24 text-[var(--muted)]">{s.due_label}</span>
                                {s.paid ? (
                                  <Badge tone="positive">Lunas</Badge>
                                ) : (
                                  <Badge>Belum lunas</Badge>
                                )}
                              </div>
                              <div className="flex items-center gap-3">
                                <span className="tabular-nums font-medium">
                                  {formatRupiah(s.amount)}
                                </span>
                                <Button
                                  size="sm"
                                  variant={s.paid ? "ghost" : "secondary"}
                                  onClick={() => togglePaid(p, s)}
                                >
                                  <Check size={14} strokeWidth={1.6} />
                                  <span>{s.paid ? "Batalkan" : "Lunas"}</span>
                                </Button>
                              </div>
                            </div>
                          ))}
                        </div>
                      </Card>
                    </TiltCard>
                  </div>
                );
              })}
            </div>
          </>
        )}
      </div>
    </AppShell>
  );
}
