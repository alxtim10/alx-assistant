"use client";

import React, { useEffect, useState } from "react";
import { ArrowDownRight, ArrowUpRight, Bell, CalendarClock, Sparkles } from "lucide-react";
import { CountUp } from "@/components/count-up";
import { MeshGradient } from "@/components/mesh-gradient";
import { ProgressRing } from "@/components/progress-ring";
import { AppShell } from "@/components/shell";
import { OverviewSkeleton } from "@/components/skeleton";
import { Sparkline, type SparklinePoint } from "@/components/sparkline";
import { TiltCard } from "@/components/tilt-card";
import { Badge, Card, EmptyState, TextLink } from "@/components/ui";
import { api } from "@/lib/api";
import { getCategoryVisual } from "@/lib/categories";
import { formatDate, formatDateTime, formatRupiah, wibGreeting } from "@/lib/format";

interface OverviewData {
  net_worth: number;
  net_worth_delta: number;
  net_worth_series: SparklinePoint[];
  assets: number;
  debt: number;
  payday: {
    day: number;
    days_remaining: number;
    cycle_days: number;
    elapsed_days: number;
    next_payday_label: string;
  };
  installment_summary: {
    initial_total: number;
    paid_total: number;
    remaining_total: number;
    months_left: number;
    payoff_label: string | null;
    active_count: number;
  };
  budgets?: {
    id: number;
    category_id: number;
    category_name: string;
    limit: number;
    spent: number;
    remaining: number;
    pct: number;
  }[];
  savings_goals?: {
    id: number;
    name: string;
    account_id: number;
    account_name: string;
    target_amount: number;
    target_date: string;
    allocated: number;
    remaining: number;
    pct: number;
    cycles_remaining: number;
    suggested_per_cycle: number;
    estimated_label: string;
    status: string;
  }[];
  accounts: {
    id: number;
    name: string;
    type: string;
    balance: number;
    allocated?: number;
    free_balance?: number;
  }[];
  this_cycle: {
    label: string;
    total: number;
    count: number;
    groups: { name: string; total: number; count: number }[];
  };
  last_cycle: { label: string; total: number; count: number };
  upcoming_bills: {
    schedule_id: number;
    plan_description: string;
    account_name: string;
    due_date: string;
    due_label: string;
    days_until: number;
    amount: number;
  }[];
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
  const [greeting, setGreeting] = useState("Selamat datang");

  useEffect(() => {
    setGreeting(wibGreeting());
    api<OverviewData>("/api/overview")
      .then(setData)
      .catch((e) => setError(e.message));
  }, []);

  const cycleSpendDiff = data ? data.this_cycle.total - data.last_cycle.total : 0;
  const spendUp = cycleSpendDiff > 0;
  const nwUp = (data?.net_worth_delta ?? 0) >= 0;

  const paydayProgress = data
    ? data.payday.elapsed_days / Math.max(1, data.payday.cycle_days)
    : 0;

  const instPaidRatio =
    data && data.installment_summary.initial_total > 0
      ? Math.min(1, data.installment_summary.paid_total / data.installment_summary.initial_total)
      : 1;

  const sortedGroups = data
    ? [...data.this_cycle.groups].sort((a, b) => b.total - a.total)
    : [];
  const totalGroups = sortedGroups.reduce((acc, g) => acc + g.total, 0) || 1;

  return (
    <AppShell>
      {error ? (
        <Card>
          <p className="text-[15px] text-[var(--negative)]">{error}</p>
        </Card>
      ) : !data ? (
        <OverviewSkeleton />
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-4 gap-5">
          {/* 1. Hero Net Worth (3 kolom desktop, paling atas di HP) */}
          <div className="lg:col-span-3 bento-enter" style={{ "--stagger": 0 } as React.CSSProperties}>
            <TiltCard className="h-full rounded-[20px]">
              <MeshGradient className="h-full rounded-[20px] p-6 sm:p-8 text-white border border-white/15">
                <div className="flex flex-col justify-between gap-6 h-full">
                  <div className="flex flex-wrap items-start justify-between gap-4">
                    <div className="space-y-2">
                      <p className="text-[14px] font-medium text-white/80">{greeting}</p>
                      <p className="text-[13px] uppercase tracking-wider text-white/65">
                        Net worth saat ini
                      </p>
                      <h1 className="text-[38px] sm:text-[48px] font-semibold title-tight leading-none tabular-nums text-white">
                        <CountUp value={data.net_worth} formatter={(n) => formatRupiah(n)} />
                      </h1>
                    </div>

                    <div className="flex items-center gap-1.5 rounded-full bg-white/14 backdrop-blur-sm px-3 py-1.5 text-[13px] font-medium tabular-nums">
                      {nwUp ? (
                        <ArrowUpRight size={16} strokeWidth={2} className="text-[#4ade80]" />
                      ) : (
                        <ArrowDownRight size={16} strokeWidth={2} className="text-[#fca5a5]" />
                      )}
                      <span className={nwUp ? "text-[#bbf7d0]" : "text-[#fecaca]"}>
                        {formatRupiah(data.net_worth_delta, { signed: true })}
                      </span>
                      <span className="text-white/70">siklus ini</span>
                    </div>
                  </div>

                  {/* Sparkline 30 hari */}
                  {data.net_worth_series.length >= 2 && (
                    <div className="space-y-1.5">
                      <div className="flex items-center justify-between text-[12px] text-white/65">
                        <span>Tren 30 hari terakhir</span>
                        <span>
                          {data.net_worth_series[0].label} –{" "}
                          {data.net_worth_series[data.net_worth_series.length - 1].label}
                        </span>
                      </div>
                      <Sparkline
                        data={data.net_worth_series}
                        height={58}
                        stroke="#00d4ff"
                        fill="rgba(0, 212, 255, 0.22)"
                        className="w-full h-[58px]"
                      />
                    </div>
                  )}

                  <div className="flex flex-wrap items-center justify-between gap-3 pt-1 border-t border-white/15 text-[14px] text-white/85 tabular-nums">
                    <span>
                      Aset {formatRupiah(data.assets)} · Utang {formatRupiah(data.debt)}
                    </span>
                    <a
                      href="/finance/accounts"
                      className="group inline-flex items-center gap-1 font-medium text-white hover:text-[#00d4ff]"
                    >
                      <span>Lihat akun</span>
                      <ArrowUpRight
                        size={15}
                        strokeWidth={1.75}
                        className="transition-transform duration-200 group-hover:translate-x-0.5 group-hover:-translate-y-0.5"
                      />
                    </a>
                  </div>
                </div>
              </MeshGradient>
            </TiltCard>
          </div>

          {/* 2. Cincin "X hari lagi gajian" (1 kolom) */}
          <Card
            className="lg:col-span-1 bento-enter flex flex-col items-center justify-between text-center gap-4"
            style={{ "--stagger": 1 } as React.CSSProperties}
          >
            <div className="w-full flex items-center justify-between">
              <span className="text-[13px] font-medium text-[var(--muted)]">Siklus gajian</span>
              <Badge tone="accent">Tgl {data.payday.day}</Badge>
            </div>

            <ProgressRing progress={paydayProgress} size={120} strokeWidth={9}>
              <span className="text-[28px] font-semibold title-tight leading-none tabular-nums">
                <CountUp value={data.payday.days_remaining} />
              </span>
              <span className="text-[12px] text-[var(--muted)] mt-1">hari lagi</span>
            </ProgressRing>

            <div className="space-y-0.5">
              <p className="text-[14px] font-medium">Menuju gajian</p>
              <p className="text-[13px] text-[var(--muted)]">
                Berikutnya {data.payday.next_payday_label}
              </p>
            </div>
          </Card>

          {/* 3. Pengeluaran siklus ini (stacked bar + 3 kategori teratas) */}
          <Card
            className="lg:col-span-2 bento-enter space-y-5"
            style={{ "--stagger": 2 } as React.CSSProperties}
          >
            <div className="flex items-center justify-between">
              <h2 className="text-[17px] font-semibold">Pengeluaran siklus ini</h2>
              <TextLink href="/finance/transactions">Transaksi</TextLink>
            </div>

            <div className="flex flex-wrap items-end justify-between gap-3">
              <div>
                <p className="text-[32px] font-semibold title-tight leading-tight tabular-nums">
                  <CountUp value={data.this_cycle.total} formatter={(n) => formatRupiah(n)} />
                </p>
                <p className="text-[13px] text-[var(--muted)]">
                  {data.this_cycle.label} · {data.this_cycle.count} transaksi
                </p>
              </div>
              <div className="inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[13px] font-medium tabular-nums bg-[var(--bg)] border border-[var(--border)]">
                {spendUp ? (
                  <ArrowUpRight size={15} strokeWidth={2} className="text-[var(--negative)]" />
                ) : (
                  <ArrowDownRight size={15} strokeWidth={2} className="text-[var(--positive)]" />
                )}
                <span className={spendUp ? "text-[var(--negative)]" : "text-[var(--positive)]"}>
                  {formatRupiah(cycleSpendDiff, { signed: true })}
                </span>
                <span className="text-[var(--muted)]">vs lalu</span>
              </div>
            </div>

            {/* Stacked bar per kategori */}
            {sortedGroups.length > 0 && (
              <div className="space-y-3">
                <div className="h-3 w-full rounded-full bg-[var(--bg)] overflow-hidden flex gap-0.5 p-0.5 border border-[var(--border)]/60">
                  {sortedGroups.map((g) => {
                    const vis = getCategoryVisual(g.name, "expense");
                    const pct = Math.max(3, (g.total / totalGroups) * 100);
                    return (
                      <div
                        key={g.name}
                        className="bar-grow-x h-full first:rounded-l-full last:rounded-r-full"
                        style={{ width: `${pct}%`, backgroundColor: vis.color }}
                        title={`${g.name}: ${formatRupiah(g.total)}`}
                      />
                    );
                  })}
                </div>

                {/* 3 kategori teratas */}
                <div className="space-y-2.5 pt-1">
                  {sortedGroups.slice(0, 3).map((g) => {
                    const vis = getCategoryVisual(g.name, "expense");
                    const Icon = vis.icon;
                    const pct = Math.round((g.total / totalGroups) * 100);
                    return (
                      <div key={g.name} className="flex items-center justify-between gap-3 text-[14px]">
                        <div className="flex items-center gap-2.5 min-w-0">
                          <span
                            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full"
                            style={{ backgroundColor: vis.bg, color: vis.color }}
                          >
                            <Icon size={14} strokeWidth={1.75} />
                          </span>
                          <span className="truncate font-medium">{g.name}</span>
                          <span className="text-[12px] text-[var(--muted)] tabular-nums">{pct}%</span>
                        </div>
                        <span className="tabular-nums font-medium">{formatRupiah(g.total)}</span>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </Card>

          {/* 4. "Bebas cicilan" */}
          <Card
            className="lg:col-span-2 bento-enter flex flex-col justify-between space-y-5"
            style={{ "--stagger": 3 } as React.CSSProperties}
          >
            <div className="flex items-center justify-between">
              <h2 className="text-[17px] font-semibold">Bebas cicilan</h2>
              <TextLink href="/finance/installments">Cicilan</TextLink>
            </div>

            {data.installment_summary.active_count === 0 ? (
              <div className="flex items-center gap-3 py-4">
                <span className="inline-flex h-11 w-11 items-center justify-center rounded-full bg-[var(--positive)]/14 text-[var(--positive)]">
                  <Sparkles size={20} strokeWidth={1.75} />
                </span>
                <div>
                  <p className="text-[17px] font-semibold text-[var(--positive)]">Bebas cicilan!</p>
                  <p className="text-[13px] text-[var(--muted)]">
                    Tidak ada cicilan aktif yang tersisa.
                  </p>
                </div>
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-baseline justify-between gap-3">
                  <div>
                    <p className="text-[32px] font-semibold title-tight leading-tight tabular-nums">
                      <CountUp value={data.installment_summary.months_left} /> bulan lagi
                    </p>
                    <p className="text-[13px] text-[var(--muted)]">
                      Lunas sepenuhnya{" "}
                      <span className="font-medium text-[var(--text)]">
                        {data.installment_summary.payoff_label}
                      </span>
                    </p>
                  </div>
                  <Badge tone="accent">{data.installment_summary.active_count} plan aktif</Badge>
                </div>

                <div className="space-y-2">
                  <div className="h-3 w-full rounded-full bg-[var(--bg)] overflow-hidden border border-[var(--border)]/70">
                    <div
                      className="bar-grow-x h-full rounded-full bg-[var(--accent)]"
                      style={{ width: `${Math.max(4, Math.round(instPaidRatio * 100))}%` }}
                    />
                  </div>
                  <div className="flex items-center justify-between text-[13px] text-[var(--muted)] tabular-nums">
                    <span>
                      Terbayar {formatRupiah(data.installment_summary.paid_total)} (
                      {Math.round(instPaidRatio * 100)}%)
                    </span>
                    <span className="font-medium text-[var(--text)]">
                      Sisa {formatRupiah(data.installment_summary.remaining_total)}
                    </span>
                  </div>
                </div>
              </>
            )}
          </Card>

          {/* 5. Tagihan terdekat & Reminder 7 hari */}
          <Card
            className="lg:col-span-2 bento-enter space-y-4"
            style={{ "--stagger": 4 } as React.CSSProperties}
          >
            <div className="flex items-center justify-between">
              <h2 className="text-[17px] font-semibold">Tagihan terdekat</h2>
              <TextLink href="/reminders">Reminders</TextLink>
            </div>
            {data.upcoming_bills.length === 0 && data.upcoming_reminders.length === 0 ? (
              <EmptyState message="Tidak ada tagihan atau reminder dalam 7 hari ke depan." />
            ) : (
              <div className="space-y-3">
                {data.upcoming_bills.map((b) => {
                  const urgent = b.days_until <= 3;
                  return (
                    <div
                      key={b.schedule_id}
                      className="flex items-center justify-between gap-3 rounded-2xl bg-[var(--bg)]/80 px-3.5 py-2.5 border border-[var(--border)]/60"
                    >
                      <div className="flex items-center gap-3 min-w-0">
                        <Badge tone={urgent ? "warning" : "neutral"} className="shrink-0">
                          {b.days_until === 0
                            ? "Hari ini"
                            : b.days_until === 1
                            ? "Besok"
                            : b.due_label}
                        </Badge>
                        <div className="min-w-0">
                          <p className="text-[14px] font-medium truncate">{b.plan_description}</p>
                          <p className="text-[12px] text-[var(--muted)] truncate">{b.account_name}</p>
                        </div>
                      </div>
                      <span className="tabular-nums text-[14px] font-semibold whitespace-nowrap">
                        {formatRupiah(b.amount)}
                      </span>
                    </div>
                  );
                })}
                {data.upcoming_reminders.map((r) => (
                  <div
                    key={r.id}
                    className="flex items-center justify-between gap-3 rounded-2xl bg-[var(--bg)]/80 px-3.5 py-2.5 border border-[var(--border)]/60 text-[14px]"
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      <Bell size={15} strokeWidth={1.6} className="text-[var(--accent)] shrink-0" />
                      <p className="font-medium truncate">{r.title}</p>
                    </div>
                    <span className="text-[12px] text-[var(--muted)] whitespace-nowrap">
                      {formatDateTime(r.next_run_at)}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </Card>

          {/* 6. Saldo akun */}
          <Card
            className="lg:col-span-2 bento-enter space-y-4"
            style={{ "--stagger": 4 } as React.CSSProperties}
          >
            <div className="flex items-center justify-between">
              <h2 className="text-[17px] font-semibold">Saldo akun</h2>
              <TextLink href="/finance/accounts">Kelola akun</TextLink>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-2.5">
              {data.accounts.map((a) => (
                <div
                  key={a.id}
                  className="flex items-center justify-between py-1.5 border-b border-[var(--border)]/50"
                >
                  <div className="min-w-0 pr-2">
                    <span className="text-[14px] truncate block">{a.name}</span>
                    {a.allocated && a.allocated > 0 ? (
                      <span className="text-[11px] text-[var(--muted)] tabular-nums">
                        Bebas {formatRupiah(a.free_balance ?? a.balance - a.allocated)} · sisih{" "}
                        {formatRupiah(a.allocated)}
                      </span>
                    ) : null}
                  </div>
                  <span
                    className={`text-[14px] font-semibold tabular-nums whitespace-nowrap ${
                      a.balance < 0 ? "text-[var(--negative)]" : ""
                    }`}
                  >
                    {formatRupiah(a.balance)}
                  </span>
                </div>
              ))}
            </div>
          </Card>

          {/* 6b. Budget siklus ini (tampil jika ada budget aktif) */}
          {data.budgets && data.budgets.length > 0 && (
            <Card
              className="lg:col-span-4 bento-enter space-y-4"
              style={{ "--stagger": 5 } as React.CSSProperties}
            >
              <div className="flex items-center justify-between">
                <h2 className="text-[17px] font-semibold">Budget siklus ini</h2>
                <TextLink href="/finance/reports">Laporan & Budget</TextLink>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {data.budgets.map((b) => {
                  const vis = getCategoryVisual(b.category_name, "expense");
                  const Icon = vis.icon;
                  const barColor =
                    b.pct >= 100
                      ? "var(--negative)"
                      : b.pct >= 80
                      ? "var(--warning)"
                      : vis.color;
                  return (
                    <div
                      key={b.id}
                      className="rounded-2xl bg-[var(--bg)]/80 p-4 border border-[var(--border)]/60 space-y-2.5"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <span
                            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full"
                            style={{ backgroundColor: vis.bg, color: vis.color }}
                          >
                            <Icon size={14} strokeWidth={1.75} />
                          </span>
                          <span className="text-[14px] font-medium truncate">{b.category_name}</span>
                        </div>
                        <span className="text-[13px] font-semibold tabular-nums">
                          {b.pct}%
                        </span>
                      </div>
                      <div className="h-2.5 w-full rounded-full bg-[var(--surface)] overflow-hidden">
                        <div
                          className="bar-grow-x h-full rounded-full"
                          style={{
                            width: `${Math.min(100, Math.max(3, b.pct))}%`,
                            backgroundColor: barColor,
                          }}
                        />
                      </div>
                      <div className="flex items-center justify-between text-[12px] text-[var(--muted)] tabular-nums">
                        <span>
                          {formatRupiah(b.spent)} / {formatRupiah(b.limit)}
                        </span>
                        <span
                          className={
                            b.remaining < 0
                              ? "text-[var(--negative)] font-medium"
                              : "text-[var(--muted)]"
                          }
                        >
                          {b.remaining >= 0
                            ? `Sisa ${formatRupiah(b.remaining)}`
                            : `Lewat ${formatRupiah(-b.remaining)}`}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            </Card>
          )}

          {/* 6c. Target tabungan (tampil jika ada target aktif/tercapai) */}
          {data.savings_goals && data.savings_goals.length > 0 && (
            <Card
              className="lg:col-span-4 bento-enter space-y-4"
              style={{ "--stagger": 5 } as React.CSSProperties}
            >
              <div className="flex items-center justify-between">
                <h2 className="text-[17px] font-semibold">Target tabungan</h2>
                <TextLink href="/finance/savings">Kelola tabungan</TextLink>
              </div>
              <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {data.savings_goals.map((g) => (
                  <div
                    key={g.id}
                    className="rounded-2xl bg-[var(--bg)]/80 p-4 border border-[var(--border)]/60 space-y-2.5"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="min-w-0">
                        <span className="text-[14px] font-medium truncate block">{g.name}</span>
                        <span className="text-[12px] text-[var(--muted)]">{g.account_name}</span>
                      </div>
                      <Badge tone={g.status === "achieved" ? "positive" : "accent"}>
                        {g.status === "achieved" ? "Tercapai" : `${g.pct}%`}
                      </Badge>
                    </div>
                    <div className="h-2.5 w-full rounded-full bg-[var(--surface)] overflow-hidden">
                      <div
                        className="bar-grow-x h-full rounded-full"
                        style={{
                          width: `${Math.min(100, Math.max(3, g.pct))}%`,
                          backgroundColor:
                            g.status === "achieved" ? "var(--positive)" : "var(--accent)",
                        }}
                      />
                    </div>
                    <div className="flex items-center justify-between text-[12px] text-[var(--muted)] tabular-nums">
                      <span>
                        {formatRupiah(g.allocated)} / {formatRupiah(g.target_amount)}
                      </span>
                      <span>
                        {g.suggested_per_cycle > 0
                          ? `Saran ${formatRupiah(g.suggested_per_cycle)}/siklus`
                          : g.estimated_label}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            </Card>
          )}

          {/* 7. Aktivitas terakhir */}
          <Card
            className="lg:col-span-4 bento-enter space-y-4"
            style={{ "--stagger": 5 } as React.CSSProperties}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2">
                <CalendarClock size={17} strokeWidth={1.7} className="text-[var(--accent)]" />
                <h2 className="text-[17px] font-semibold">Aktivitas terakhir</h2>
              </div>
              <TextLink href="/finance/transactions">Lihat semua</TextLink>
            </div>
            {data.recent_activity.length === 0 ? (
              <EmptyState message="Belum ada transaksi yang tercatat." />
            ) : (
              <div className="divide-y divide-[var(--border)]/50">
                {data.recent_activity.map((t) => {
                  const isIncome = t.type === "income";
                  const isExpense = t.type === "expense";
                  const vis = getCategoryVisual(t.category_name, t.type);
                  const Icon = vis.icon;
                  return (
                    <div
                      key={t.id}
                      className="flex items-center justify-between gap-3 py-3 first:pt-1 last:pb-1"
                    >
                      <div className="flex items-center gap-3 min-w-0">
                        <span
                          className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full"
                          style={{ backgroundColor: vis.bg, color: vis.color }}
                        >
                          <Icon size={17} strokeWidth={1.75} />
                        </span>
                        <div className="min-w-0">
                          <p className="text-[15px] font-medium truncate">
                            {t.description ||
                              (t.type === "transfer"
                                ? `${t.account_name} → ${t.to_account_name}`
                                : t.category_name || t.type)}
                          </p>
                          <p className="text-[13px] text-[var(--muted)] truncate">
                            {t.type === "transfer"
                              ? `${t.account_name} → ${t.to_account_name}`
                              : `${t.category_name || t.type} · ${t.account_name}`}{" "}
                            · {formatDate(t.occurred_at)}
                          </p>
                        </div>
                      </div>
                      <span
                        className={`text-[15px] font-semibold tabular-nums whitespace-nowrap ${
                          isIncome
                            ? "text-[var(--positive)]"
                            : isExpense
                            ? "text-[var(--negative)]"
                            : ""
                        }`}
                      >
                        {isIncome ? "+" : isExpense ? "-" : ""}
                        {formatRupiah(t.amount)}
                      </span>
                    </div>
                  );
                })}
              </div>
            )}
          </Card>
        </div>
      )}
    </AppShell>
  );
}
