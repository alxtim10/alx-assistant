"use client";

import React, { useEffect, useState } from "react";
import { AppShell } from "@/components/shell";
import { Card, EmptyState, TextLink } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDate, formatDateTime, formatRupiah } from "@/lib/format";

interface OverviewData {
  net_worth: number;
  assets: number;
  debt: number;
  accounts: { id: number; name: string; type: string; balance: number }[];
  this_cycle: { label: string; total: number; count: number; groups: { name: string; total: number; count: number }[] };
  last_cycle: { label: string; total: number; count: number };
  upcoming_bills: { schedule_id: number; plan_description: string; account_name: string; due_date: string; due_label: string; amount: number }[];
  upcoming_reminders: { id: number; title: string; next_run_at: string | null }[];
  recent_activity: {
    id: number;
    type: string;
    amount: number;
    adjust_sign: number | null;
    account_name: string;
    to_account_name: string | null;
    category_name: string | null;
    description: string | null;
    occurred_at: string;
  }[];
}

export default function OverviewPage() {
  const [data, setData] = useState<OverviewData | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<OverviewData>("/api/overview")
      .then(setData)
      .catch((e) => setError(e.message));
  }, []);

  return (
    <AppShell>
      {error ? (
        <Card>
          <p className="text-[15px] text-[var(--negative)]">{error}</p>
        </Card>
      ) : !data ? (
        <p className="text-[15px] text-[var(--muted)] py-12">Memuat ringkasan...</p>
      ) : (
        <div className="space-y-8">
          {/* Hero Net Worth */}
          <section className="space-y-2 py-2">
            <p className="text-[13px] font-medium text-[var(--muted)]">Net worth</p>
            <h1 className="text-[40px] sm:text-[48px] font-semibold title-tight leading-none tabular-nums">
              {formatRupiah(data.net_worth)}
            </h1>
            <p className="text-[15px] text-[var(--muted)] tabular-nums">
              Aset {formatRupiah(data.assets)} · Total utang {formatRupiah(data.debt)}
            </p>
          </section>

          {/* Siklus Gajian & Tagihan */}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
            <Card className="space-y-4">
              <div className="flex items-center justify-between">
                <h2 className="text-[17px] font-semibold">Pengeluaran siklus ini</h2>
                <TextLink href="/finance/transactions">Transaksi</TextLink>
              </div>
              <div className="space-y-1">
                <p className="text-[32px] font-semibold title-tight tabular-nums">
                  {formatRupiah(data.this_cycle.total)}
                </p>
                <p className="text-[13px] text-[var(--muted)] tabular-nums">
                  {data.this_cycle.label} · {data.this_cycle.count} transaksi (siklus lalu:{" "}
                  {formatRupiah(data.last_cycle.total)})
                </p>
              </div>
              {data.this_cycle.groups.length > 0 && (
                <div className="pt-2 space-y-2 border-t border-[var(--border)]/50">
                  {data.this_cycle.groups.slice(0, 4).map((g) => (
                    <div key={g.name} className="flex items-center justify-between text-[14px]">
                      <span>{g.name}</span>
                      <span className="tabular-nums text-[var(--muted)]">{formatRupiah(g.total)}</span>
                    </div>
                  ))}
                </div>
              )}
            </Card>

            <Card className="space-y-4">
              <div className="flex items-center justify-between">
                <h2 className="text-[17px] font-semibold">7 hari ke depan</h2>
                <TextLink href="/finance/installments">Cicilan</TextLink>
              </div>
              {data.upcoming_bills.length === 0 && data.upcoming_reminders.length === 0 ? (
                <EmptyState message="Tidak ada tagihan atau reminder dalam 7 hari ke depan." />
              ) : (
                <div className="space-y-3">
                  {data.upcoming_bills.map((b) => (
                    <div key={b.schedule_id} className="flex items-center justify-between gap-3 text-[14px]">
                      <div>
                        <p className="font-medium">{b.plan_description}</p>
                        <p className="text-[13px] text-[var(--muted)]">{b.due_label}</p>
                      </div>
                      <span className="tabular-nums font-medium">{formatRupiah(b.amount)}</span>
                    </div>
                  ))}
                  {data.upcoming_reminders.map((r) => (
                    <div key={r.id} className="flex items-center justify-between gap-3 text-[14px]">
                      <p className="font-medium">{r.title}</p>
                      <span className="text-[13px] text-[var(--muted)] whitespace-nowrap">
                        {formatDateTime(r.next_run_at)}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </Card>
          </div>

          {/* Saldo per akun */}
          <Card className="space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-[17px] font-semibold">Saldo akun</h2>
              <TextLink href="/finance/accounts">Kelola akun</TextLink>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-x-8 gap-y-3">
              {data.accounts.map((a) => (
                <div
                  key={a.id}
                  className="flex items-center justify-between py-1.5 border-b border-[var(--border)]/40"
                >
                  <span className="text-[15px]">{a.name}</span>
                  <span
                    className={`text-[15px] font-medium tabular-nums ${
                      a.balance < 0 ? "text-[var(--negative)]" : ""
                    }`}
                  >
                    {formatRupiah(a.balance)}
                  </span>
                </div>
              ))}
            </div>
          </Card>

          {/* 10 aktivitas terakhir */}
          <Card className="space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-[17px] font-semibold">Aktivitas terakhir</h2>
              <TextLink href="/finance/transactions">Lihat semua</TextLink>
            </div>
            {data.recent_activity.length === 0 ? (
              <EmptyState message="Belum ada transaksi yang tercatat." />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-[15px]">
                  <tbody>
                    {data.recent_activity.map((t) => {
                      const isIncome = t.type === "income";
                      const isExpense = t.type === "expense";
                      return (
                        <tr
                          key={t.id}
                          className="border-b border-[var(--border)]/40 last:border-b-0 hover:bg-[var(--bg)]/50"
                        >
                          <td className="py-3 pr-4">
                            <p className="font-medium">
                              {t.description ||
                                (t.type === "transfer"
                                  ? `${t.account_name} → ${t.to_account_name}`
                                  : t.category_name || t.type)}
                            </p>
                            <p className="text-[13px] text-[var(--muted)]">
                              {t.type === "transfer"
                                ? `${t.account_name} → ${t.to_account_name}`
                                : `${t.category_name || t.type} · ${t.account_name}`}{" "}
                              · {formatDate(t.occurred_at)}
                            </p>
                          </td>
                          <td
                            className={`py-3 text-right font-medium tabular-nums whitespace-nowrap ${
                              isIncome
                                ? "text-[var(--positive)]"
                                : isExpense
                                ? "text-[var(--negative)]"
                                : ""
                            }`}
                          >
                            {isIncome ? "+" : isExpense ? "-" : ""}
                            {formatRupiah(t.amount)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </div>
      )}
    </AppShell>
  );
}
