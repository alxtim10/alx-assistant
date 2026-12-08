"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Check } from "lucide-react";
import { BarChart } from "@/components/bar-chart";
import { AppShell } from "@/components/shell";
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

  const load = useCallback(async () => {
    const res = await api<InstallmentsResponse>("/api/finance/installments");
    setData(res);
  }, []);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  const togglePaid = async (sched: ScheduleRow) => {
    setError(null);
    try {
      await api(`/api/finance/installments/schedule/${sched.id}/mark-paid`, {
        method: "POST",
        body: JSON.stringify({ paid: !sched.paid }),
      });
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  return (
    <AppShell>
      <div className="space-y-8">
        <div>
          <h1 className="text-[32px] font-semibold title-tight">Cicilan</h1>
          {data && (
            <p className="text-[15px] text-[var(--muted)] tabular-nums">
              Total sisa semua cicilan: {formatRupiah(data.total_remaining)}
            </p>
          )}
        </div>

        {error && (
          <Card className="py-3">
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        {!data ? (
          <p className="text-[15px] text-[var(--muted)]">Memuat cicilan...</p>
        ) : data.plans.length === 0 ? (
          <Card>
            <EmptyState message="Tidak ada cicilan aktif." />
          </Card>
        ) : (
          <>
            {data.projection.length > 0 && (
              <Card className="space-y-4">
                <h2 className="text-[17px] font-semibold">Proyeksi cicilan per bulan</h2>
                <BarChart
                  data={data.projection.map((p) => ({ label: p.label, value: p.total }))}
                />
              </Card>
            )}

            <div className="space-y-5">
              {data.plans.map((p) => (
                <Card key={p.id} className="space-y-4">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <h2 className="text-[17px] font-semibold">
                        {p.description}{" "}
                        <span className="font-normal text-[var(--muted)]">({p.account_name})</span>
                      </h2>
                      <p className="text-[13px] text-[var(--muted)] tabular-nums">
                        {p.monthly_amount ? `${formatRupiah(p.monthly_amount)}/bln · ` : "Bervariasi · "}
                        sisa {p.remaining_count}× · lunas {p.last_due_label}
                      </p>
                    </div>
                    <p className="text-[20px] font-semibold tabular-nums">
                      {formatRupiah(p.remaining_total)}
                    </p>
                  </div>

                  <div className="divide-y divide-[var(--border)]/40">
                    {p.schedules.map((s) => (
                      <div key={s.id} className="flex items-center justify-between py-2.5 gap-3 text-[14px]">
                        <div className="flex items-center gap-3">
                          <span className="w-28">{s.due_label}</span>
                          {s.paid ? (
                            <Badge tone="positive">Lunas</Badge>
                          ) : (
                            <Badge>Belum lunas</Badge>
                          )}
                        </div>
                        <div className="flex items-center gap-4">
                          <span className="tabular-nums font-medium">{formatRupiah(s.amount)}</span>
                          <Button
                            size="sm"
                            variant={s.paid ? "ghost" : "secondary"}
                            onClick={() => togglePaid(s)}
                          >
                            <Check size={15} strokeWidth={1.5} />
                            <span>{s.paid ? "Batalkan" : "Tandai Lunas"}</span>
                          </Button>
                        </div>
                      </div>
                    ))}
                  </div>
                </Card>
              ))}
            </div>
          </>
        )}
      </div>
    </AppShell>
  );
}
