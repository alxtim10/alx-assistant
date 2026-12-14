"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  ArrowDownRight,
  ArrowUpRight,
  Plus,
  Repeat,
  Sparkles,
  Trash2,
} from "lucide-react";
import { BarChart } from "@/components/bar-chart";
import { CountUp } from "@/components/count-up";
import { PageHeader } from "@/components/page-header";
import { AppShell } from "@/components/shell";
import { InstallmentsSkeleton } from "@/components/skeleton";
import { Badge, Button, Card, EmptyState, Field, Input, Modal, Select } from "@/components/ui";
import { api } from "@/lib/api";
import { getCategoryVisual } from "@/lib/categories";
import { formatRupiah } from "@/lib/format";

interface BudgetRow {
  id: number;
  category_id: number;
  category_name: string;
  limit: number;
  spent: number;
  remaining: number;
  pct: number;
}

interface ReportData {
  cycle_offset: number;
  period_label: string;
  total_income: number;
  total_expense: number;
  last_cycle_expense: number;
  expense_delta: number;
  installments_paid: number;
  expense_vs_cashflow: {
    expense_basis: number;
    cashflow_out: number;
  };
  categories: { name: string; total: number; count: number }[];
  trend_6_cycles: {
    cycle_start: string;
    label: string;
    full_label: string;
    total: number;
    by_category: Record<string, number>;
  }[];
  budgets: BudgetRow[];
  insights: {
    category: string;
    current: number;
    avg_prev_3: number;
    pct_change: number;
    direction: "up" | "down";
  }[];
  cycle_plan: {
    period_label: string;
    income_total: number;
    installments_due: number;
    recurring_total: number;
    budget_total: number;
    savings_total?: number;
    free_amount: number;
    spent_so_far: number;
    installments_paid_so_far: number;
    has_snapshot: boolean;
  };
}

interface AdvisorNoteItem {
  id: number;
  cycle_start: string;
  content: string;
  proposal: {
    goal_allocations?: { goal_id: number; goal_name: string; amount: number }[];
    budget_adjustments?: { category: string; amount: number }[];
  };
  model: string | null;
  tokens: number | null;
  created_at: string | null;
}

interface AccountItem {
  id: number;
  name: string;
  is_active: boolean;
}

interface CategoryItem {
  id: number;
  name: string;
  kind: "expense" | "income";
  path: string;
}

interface RecurringItem {
  id: number;
  description: string;
  amount: number | null;
  account_name: string;
  category_name: string;
  day_of_month: number;
  ask_amount: boolean;
}

export default function ReportsPage() {
  const [cycleOffset, setCycleOffset] = useState(0);
  const [accountFilter, setAccountFilter] = useState("");
  const [trendCategory, setTrendCategory] = useState("");

  const [report, setReport] = useState<ReportData | null>(null);
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [categories, setCategories] = useState<CategoryItem[]>([]);
  const [recurring, setRecurring] = useState<RecurringItem[]>([]);
  const [advisorNotes, setAdvisorNotes] = useState<AdvisorNoteItem[]>([]);
  const [advisorNotice, setAdvisorNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Modal Budget
  const [budgetOpen, setBudgetOpen] = useState(false);
  const [budgetCatId, setBudgetCatId] = useState("");
  const [budgetAmount, setBudgetAmount] = useState("");

  // Modal Recurring
  const [recOpen, setRecOpen] = useState(false);
  const [recDesc, setRecDesc] = useState("");
  const [recAmount, setRecAmount] = useState("");
  const [recAsk, setRecAsk] = useState(false);
  const [recDay, setRecDay] = useState("5");
  const [recAccId, setRecAccId] = useState("");
  const [recCatId, setRecCatId] = useState("");

  const loadMeta = useCallback(async () => {
    const [accRes, catRes, recRes, advRes] = await Promise.all([
      api<{ items: AccountItem[] }>("/api/finance/accounts"),
      api<{ items: CategoryItem[] }>("/api/finance/categories"),
      api<{ items: RecurringItem[] }>("/api/finance/recurring"),
      api<{ items: AdvisorNoteItem[] }>("/api/finance/advisor"),
    ]);
    const activeAcc = accRes.items.filter((a) => a.is_active);
    setAccounts(activeAcc);
    setCategories(catRes.items);
    setRecurring(recRes.items);
    setAdvisorNotes(advRes.items);
    if (activeAcc.length && !recAccId) setRecAccId(String(activeAcc[0].id));
  }, [recAccId]);

  const loadReport = useCallback(async () => {
    const params = new URLSearchParams({ cycle_offset: String(cycleOffset) });
    if (accountFilter) params.set("account_id", accountFilter);
    const res = await api<ReportData>(`/api/finance/reports?${params.toString()}`);
    setReport(res);
  }, [cycleOffset, accountFilter]);

  useEffect(() => {
    loadMeta().catch((e) => setError(e.message));
  }, [loadMeta]);

  useEffect(() => {
    loadReport().catch((e) => setError(e.message));
  }, [loadReport]);

  const saveBudget = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await api("/api/finance/budgets", {
        method: "POST",
        body: JSON.stringify({
          category_id: Number(budgetCatId),
          amount: Number(budgetAmount),
        }),
      });
      setBudgetOpen(false);
      setBudgetCatId("");
      setBudgetAmount("");
      await loadReport();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const removeBudget = async (id: number) => {
    await api(`/api/finance/budgets/${id}`, { method: "DELETE" });
    await loadReport();
  };

  const saveRecurring = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await api("/api/finance/recurring", {
        method: "POST",
        body: JSON.stringify({
          description: recDesc,
          amount: recAsk || !recAmount ? null : Number(recAmount),
          ask_amount: recAsk || !recAmount,
          day_of_month: Number(recDay),
          account_id: Number(recAccId),
          category_id: Number(recCatId),
        }),
      });
      setRecOpen(false);
      setRecDesc("");
      setRecAmount("");
      setRecAsk(false);
      await Promise.all([loadMeta(), loadReport()]);
    } catch (err: any) {
      setError(err.message);
    }
  };

  const removeRecurring = async (id: number) => {
    await api(`/api/finance/recurring/${id}`, { method: "DELETE" });
    await Promise.all([loadMeta(), loadReport()]);
  };

  const applyAdvisor = async (noteId: number) => {
    setError(null);
    setAdvisorNotice(null);
    try {
      const res = await api<{ message: string }>(`/api/finance/advisor/apply/${noteId}`, {
        method: "POST",
      });
      setAdvisorNotice(res.message);
      await Promise.all([loadMeta(), loadReport()]);
    } catch (err: any) {
      setError(err.message);
    }
  };

  const totalCatExpense =
    report?.categories.reduce((acc, c) => acc + c.total, 0) || 1;
  const maxCf = report
    ? Math.max(
        report.expense_vs_cashflow.expense_basis,
        report.expense_vs_cashflow.cashflow_out,
        1
      )
    : 1;

  const trendCatOptions = Array.from(
    new Set(
      (report?.trend_6_cycles || []).flatMap((c) => Object.keys(c.by_category))
    )
  ).sort();

  const trendSeries = (report?.trend_6_cycles || []).map((c) => ({
    label: c.label,
    value: trendCategory ? c.by_category[trendCategory] || 0 : c.total,
  }));

  return (
    <AppShell>
      <div className="space-y-7">
        <PageHeader
          title="Laporan"
          subtitle={report ? report.period_label : "Memuat laporan siklus..."}
          action={
            <div className="flex flex-wrap items-center gap-2">
              <Select
                className="w-44 h-9 text-[13px] py-1"
                value={String(cycleOffset)}
                onChange={(e) => setCycleOffset(Number(e.target.value))}
              >
                <option value="0">Siklus ini</option>
                <option value="-1">1 siklus lalu</option>
                <option value="-2">2 siklus lalu</option>
                <option value="-3">3 siklus lalu</option>
                <option value="-4">4 siklus lalu</option>
                <option value="-5">5 siklus lalu</option>
              </Select>
              <Select
                className="w-44 h-9 text-[13px] py-1"
                value={accountFilter}
                onChange={(e) => setAccountFilter(e.target.value)}
              >
                <option value="">Semua akun</option>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
              </Select>
            </div>
          }
        />

        {error && (
          <Card className="py-3" interactive={false}>
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        {!report ? (
          <InstallmentsSkeleton />
        ) : (
          <div className="grid grid-cols-1 lg:grid-cols-4 gap-5">
            {/* Ringkasan 4 KPI */}
            <Card className="bento-enter space-y-1.5" style={{ "--stagger": 0 } as React.CSSProperties}>
              <p className="text-[13px] font-medium text-[var(--muted)]">Pemasukan</p>
              <p className="text-[26px] font-semibold title-tight tabular-nums text-[var(--positive)]">
                <CountUp value={report.total_income} formatter={(n) => formatRupiah(n)} />
              </p>
            </Card>

            <Card className="bento-enter space-y-1.5" style={{ "--stagger": 1 } as React.CSSProperties}>
              <p className="text-[13px] font-medium text-[var(--muted)]">Pengeluaran</p>
              <p className="text-[26px] font-semibold title-tight tabular-nums text-[var(--negative)]">
                <CountUp value={report.total_expense} formatter={(n) => formatRupiah(n)} />
              </p>
              <div className="inline-flex items-center gap-1 text-[12px] tabular-nums">
                {report.expense_delta > 0 ? (
                  <ArrowUpRight size={14} className="text-[var(--negative)]" />
                ) : (
                  <ArrowDownRight size={14} className="text-[var(--positive)]" />
                )}
                <span
                  className={
                    report.expense_delta > 0
                      ? "text-[var(--negative)]"
                      : "text-[var(--positive)]"
                  }
                >
                  {formatRupiah(report.expense_delta, { signed: true })}
                </span>
                <span className="text-[var(--muted)]">vs lalu</span>
              </div>
            </Card>

            <Card className="bento-enter space-y-1.5" style={{ "--stagger": 2 } as React.CSSProperties}>
              <p className="text-[13px] font-medium text-[var(--muted)]">Cicilan terbayar</p>
              <p className="text-[26px] font-semibold title-tight tabular-nums">
                <CountUp value={report.installments_paid} formatter={(n) => formatRupiah(n)} />
              </p>
            </Card>

            <Card className="bento-enter space-y-1.5" style={{ "--stagger": 3 } as React.CSSProperties}>
              <p className="text-[13px] font-medium text-[var(--muted)]">Sisa bebas (Rencana)</p>
              <p
                className={`text-[26px] font-semibold title-tight tabular-nums ${
                  report.cycle_plan.free_amount < 0 ? "text-[var(--negative)]" : ""
                }`}
              >
                <CountUp value={report.cycle_plan.free_amount} formatter={(n) => formatRupiah(n)} />
              </p>
              <p className="text-[12px] text-[var(--muted)] tabular-nums">
                Gaji {formatRupiah(report.cycle_plan.income_total)}
              </p>
            </Card>

            {/* Pengeluaran per kategori */}
            <Card
              className="lg:col-span-2 bento-enter space-y-5"
              style={{ "--stagger": 3 } as React.CSSProperties}
            >
              <h2 className="text-[17px] font-semibold">Pengeluaran per kategori</h2>
              {report.categories.length === 0 ? (
                <EmptyState message="Belum ada pengeluaran di siklus ini." />
              ) : (
                <>
                  <div className="h-3.5 w-full rounded-full bg-[var(--bg)] overflow-hidden flex gap-0.5 p-0.5 border border-[var(--border)]/60">
                    {report.categories.map((c) => {
                      const vis = getCategoryVisual(c.name, "expense");
                      const pct = Math.max(3, (c.total / totalCatExpense) * 100);
                      return (
                        <div
                          key={c.name}
                          className="bar-grow-x h-full first:rounded-l-full last:rounded-r-full"
                          style={{ width: `${pct}%`, backgroundColor: vis.color }}
                          title={`${c.name}: ${formatRupiah(c.total)}`}
                        />
                      );
                    })}
                  </div>
                  <div className="space-y-2.5">
                    {report.categories.map((c) => {
                      const vis = getCategoryVisual(c.name, "expense");
                      const Icon = vis.icon;
                      const pct = Math.round((c.total / totalCatExpense) * 100);
                      return (
                        <div key={c.name} className="flex items-center justify-between gap-3 text-[14px]">
                          <div className="flex items-center gap-2.5 min-w-0">
                            <span
                              className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full"
                              style={{ backgroundColor: vis.bg, color: vis.color }}
                            >
                              <Icon size={14} strokeWidth={1.75} />
                            </span>
                            <span className="font-medium truncate">{c.name}</span>
                            <span className="text-[12px] text-[var(--muted)] tabular-nums">
                              {pct}% · {c.count}×
                            </span>
                          </div>
                          <span className="tabular-nums font-medium">{formatRupiah(c.total)}</span>
                        </div>
                      );
                    })}
                  </div>
                </>
              )}
            </Card>

            {/* Beban vs Cash Flow + Insight */}
            <div className="lg:col-span-2 space-y-5">
              <Card className="bento-enter space-y-4" style={{ "--stagger": 4 } as React.CSSProperties}>
                <h2 className="text-[17px] font-semibold">Beban vs Cash Flow</h2>
                <p className="text-[13px] text-[var(--muted)]">
                  Beban menghitung pengeluaran saat transaksi terjadi (termasuk CC & PayLater); cash
                  flow menghitung uang yang benar-benar keluar dari bank/e-wallet/tunai.
                </p>
                <div className="space-y-3">
                  <div className="space-y-1">
                    <div className="flex justify-between text-[14px] tabular-nums">
                      <span className="font-medium">Beban (Expense)</span>
                      <span className="font-semibold">
                        {formatRupiah(report.expense_vs_cashflow.expense_basis)}
                      </span>
                    </div>
                    <div className="h-3 rounded-full bg-[var(--bg)] overflow-hidden">
                      <div
                        className="bar-grow-x h-full rounded-full bg-[var(--accent)]"
                        style={{
                          width: `${Math.max(
                            3,
                            Math.round((report.expense_vs_cashflow.expense_basis / maxCf) * 100)
                          )}%`,
                        }}
                      />
                    </div>
                  </div>
                  <div className="space-y-1">
                    <div className="flex justify-between text-[14px] tabular-nums">
                      <span className="font-medium">Cash Flow Keluar</span>
                      <span className="font-semibold">
                        {formatRupiah(report.expense_vs_cashflow.cashflow_out)}
                      </span>
                    </div>
                    <div className="h-3 rounded-full bg-[var(--bg)] overflow-hidden">
                      <div
                        className="bar-grow-x h-full rounded-full bg-[#0099cc]"
                        style={{
                          width: `${Math.max(
                            3,
                            Math.round((report.expense_vs_cashflow.cashflow_out / maxCf) * 100)
                          )}%`,
                        }}
                      />
                    </div>
                  </div>
                </div>
              </Card>

              {report.insights.length > 0 && (
                <Card className="bento-enter space-y-3" style={{ "--stagger": 4 } as React.CSSProperties}>
                  <div className="flex items-center gap-2">
                    <Sparkles size={16} strokeWidth={1.7} className="text-[var(--accent)]" />
                    <h2 className="text-[17px] font-semibold">Insight otomatis</h2>
                  </div>
                  <div className="space-y-2.5">
                    {report.insights.map((ins) => (
                      <div
                        key={ins.category}
                        className="flex items-center justify-between gap-3 rounded-2xl bg-[var(--bg)]/80 px-3.5 py-2.5 border border-[var(--border)]/60 text-[14px]"
                      >
                        <div>
                          <p className="font-medium">{ins.category}</p>
                          <p className="text-[12px] text-[var(--muted)] tabular-nums">
                            {formatRupiah(ins.current)} vs rata-rata {formatRupiah(ins.avg_prev_3)}
                          </p>
                        </div>
                        <Badge tone={ins.direction === "up" ? "negative" : "positive"}>
                          {ins.pct_change > 0 ? `+${ins.pct_change}%` : `${ins.pct_change}%`}
                        </Badge>
                      </div>
                    ))}
                  </div>
                </Card>
              )}
            </div>

            {/* Tren 6 siklus terakhir */}
            <Card
              className="lg:col-span-4 bento-enter space-y-4"
              style={{ "--stagger": 5 } as React.CSSProperties}
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="text-[17px] font-semibold">Tren 6 siklus terakhir</h2>
                <Select
                  className="w-48 h-8 text-[13px] py-1"
                  value={trendCategory}
                  onChange={(e) => setTrendCategory(e.target.value)}
                >
                  <option value="">Semua kategori</option>
                  {trendCatOptions.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </Select>
              </div>
              <BarChart data={trendSeries} />
            </Card>

            {/* Budget vs Realisasi */}
            <Card
              className="lg:col-span-2 bento-enter space-y-4"
              style={{ "--stagger": 5 } as React.CSSProperties}
            >
              <div className="flex items-center justify-between">
                <h2 className="text-[17px] font-semibold">Budget vs Realisasi</h2>
                <Button size="sm" onClick={() => setBudgetOpen(true)}>
                  <Plus size={15} strokeWidth={1.6} />
                  <span>Atur budget</span>
                </Button>
              </div>
              {report.budgets.length === 0 ? (
                <EmptyState message="Belum ada budget per siklus yang diatur." />
              ) : (
                <div className="space-y-3.5">
                  {report.budgets.map((b) => {
                    const vis = getCategoryVisual(b.category_name, "expense");
                    const barColor =
                      b.pct >= 100
                        ? "var(--negative)"
                        : b.pct >= 80
                        ? "var(--warning)"
                        : vis.color;
                    return (
                      <div key={b.id} className="space-y-1.5">
                        <div className="flex items-center justify-between gap-2 text-[14px]">
                          <span className="font-medium">{b.category_name}</span>
                          <div className="flex items-center gap-2">
                            <span className="tabular-nums text-[13px] text-[var(--muted)]">
                              {formatRupiah(b.spent)} / {formatRupiah(b.limit)} ({b.pct}%)
                            </span>
                            <button
                              type="button"
                              onClick={() => removeBudget(b.id)}
                              className="text-[var(--muted)] hover:text-[var(--negative)] cursor-pointer"
                              aria-label="Hapus budget"
                            >
                              <Trash2 size={14} strokeWidth={1.6} />
                            </button>
                          </div>
                        </div>
                        <div className="h-2.5 rounded-full bg-[var(--bg)] overflow-hidden">
                          <div
                            className="bar-grow-x h-full rounded-full"
                            style={{
                              width: `${Math.min(100, Math.max(3, b.pct))}%`,
                              backgroundColor: barColor,
                            }}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </Card>

            {/* Transaksi Berulang */}
            <Card
              className="lg:col-span-2 bento-enter space-y-4"
              style={{ "--stagger": 5 } as React.CSSProperties}
            >
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Repeat size={16} strokeWidth={1.7} className="text-[var(--accent)]" />
                  <h2 className="text-[17px] font-semibold">Transaksi berulang</h2>
                </div>
                <Button size="sm" variant="secondary" onClick={() => setRecOpen(true)}>
                  <Plus size={15} strokeWidth={1.6} />
                  <span>Tambah</span>
                </Button>
              </div>
              {recurring.length === 0 ? (
                <EmptyState message="Belum ada aturan transaksi berulang." />
              ) : (
                <div className="divide-y divide-[var(--border)]/50">
                  {recurring.map((r) => (
                    <div key={r.id} className="flex items-center justify-between gap-3 py-2.5 text-[14px]">
                      <div className="min-w-0">
                        <p className="font-medium truncate">{r.description}</p>
                        <p className="text-[12px] text-[var(--muted)]">
                          Tiap tgl {r.day_of_month} · {r.category_name} · {r.account_name}
                        </p>
                      </div>
                      <div className="flex items-center gap-2.5">
                        <span className="tabular-nums font-medium whitespace-nowrap">
                          {r.ask_amount || r.amount === null ? "Tanya" : formatRupiah(r.amount)}
                        </span>
                        <button
                          type="button"
                          onClick={() => removeRecurring(r.id)}
                          className="text-[var(--muted)] hover:text-[var(--negative)] cursor-pointer"
                          aria-label="Hapus aturan"
                        >
                          <Trash2 size={14} strokeWidth={1.6} />
                        </button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </Card>

            {/* Riwayat Saran Keuangan Hari Gajian (M6.5) */}
            <Card
              className="lg:col-span-4 bento-enter space-y-4"
              style={{ "--stagger": 5 } as React.CSSProperties}
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Sparkles size={16} strokeWidth={1.7} className="text-[var(--accent)]" />
                  <h2 className="text-[17px] font-semibold">Saran keuangan hari gajian</h2>
                </div>
                {advisorNotice && (
                  <span className="text-[13px] text-[var(--positive)]">{advisorNotice}</span>
                )}
              </div>
              {advisorNotes.length === 0 ? (
                <EmptyState message="Belum ada catatan saran hari gajian. Otomatis dibuat saat hari gajian efektif." />
              ) : (
                <div className="space-y-4">
                  {advisorNotes.map((n) => {
                    const hasProposal = Boolean(
                      (n.proposal?.goal_allocations && n.proposal.goal_allocations.length > 0) ||
                        (n.proposal?.budget_adjustments && n.proposal.budget_adjustments.length > 0)
                    );
                    return (
                      <div
                        key={n.id}
                        className="rounded-2xl bg-[var(--bg)]/80 p-4 border border-[var(--border)]/60 space-y-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <Badge tone="accent">Siklus {n.cycle_start}</Badge>
                            {n.model && (
                              <span className="text-[12px] text-[var(--muted)]">
                                {n.model}
                                {n.tokens ? ` · ${n.tokens} token` : ""}
                              </span>
                            )}
                          </div>
                          {hasProposal && (
                            <Button size="sm" onClick={() => applyAdvisor(n.id)}>
                              Terapkan alokasi
                            </Button>
                          )}
                        </div>
                        <pre className="whitespace-pre-wrap font-sans text-[14px] leading-relaxed text-[var(--text)]">
                          {n.content}
                        </pre>
                      </div>
                    );
                  })}
                </div>
              )}
            </Card>
          </div>
        )}
      </div>

      {/* Modal Budget */}
      <Modal open={budgetOpen} title="Atur Budget Siklus" onClose={() => setBudgetOpen(false)}>
        <form onSubmit={saveBudget} className="space-y-4">
          <Field label="Kategori pengeluaran">
            <Select value={budgetCatId} onChange={(e) => setBudgetCatId(e.target.value)} required>
              <option value="">Pilih kategori...</option>
              {categories
                .filter((c) => c.kind === "expense")
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.path}
                  </option>
                ))}
            </Select>
          </Field>
          <Field label="Batas per siklus (rupiah)">
            <Input
              type="number"
              min={1}
              value={budgetAmount}
              onChange={(e) => setBudgetAmount(e.target.value)}
              required
            />
          </Field>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setBudgetOpen(false)}>
              Batal
            </Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>

      {/* Modal Recurring */}
      <Modal open={recOpen} title="Tambah Transaksi Berulang" onClose={() => setRecOpen(false)}>
        <form onSubmit={saveRecurring} className="space-y-4">
          <Field label="Deskripsi">
            <Input
              placeholder="Mis. Netflix atau Listrik mobil"
              value={recDesc}
              onChange={(e) => setRecDesc(e.target.value)}
              required
            />
          </Field>
          <div className="flex items-center gap-2 text-[14px]">
            <input
              id="ask_amt"
              type="checkbox"
              checked={recAsk}
              onChange={(e) => setRecAsk(e.target.checked)}
            />
            <label htmlFor="ask_amt">Nominal berubah-ubah (tanya saya tiap bulan)</label>
          </div>
          {!recAsk && (
            <Field label="Nominal tetap (rupiah)">
              <Input
                type="number"
                min={1}
                value={recAmount}
                onChange={(e) => setRecAmount(e.target.value)}
                required={!recAsk}
              />
            </Field>
          )}
          <Field label="Tanggal tiap bulan (1–31)">
            <Input
              type="number"
              min={1}
              max={31}
              value={recDay}
              onChange={(e) => setRecDay(e.target.value)}
              required
            />
          </Field>
          <Field label="Akun">
            <Select value={recAccId} onChange={(e) => setRecAccId(e.target.value)} required>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Kategori">
            <Select value={recCatId} onChange={(e) => setRecCatId(e.target.value)} required>
              <option value="">Pilih kategori...</option>
              {categories
                .filter((c) => c.kind === "expense")
                .map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.path}
                  </option>
                ))}
            </Select>
          </Field>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setRecOpen(false)}>
              Batal
            </Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>
    </AppShell>
  );
}
