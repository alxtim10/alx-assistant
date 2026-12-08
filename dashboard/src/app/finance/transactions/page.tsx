"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import { LayoutList, Plus, Table as TableIcon, Trash2 } from "lucide-react";
import { PageHeader } from "@/components/page-header";
import { AppShell } from "@/components/shell";
import { TransactionsSkeleton } from "@/components/skeleton";
import { SwipeRow } from "@/components/swipe-row";
import { Badge, Button, Card, EmptyState, Field, Input, Modal, Select } from "@/components/ui";
import { api } from "@/lib/api";
import { getCategoryVisual } from "@/lib/categories";
import { formatDate, formatDayHeading, formatRupiah, wibDateKey } from "@/lib/format";

interface TxnItem {
  id: number;
  type: "expense" | "income" | "transfer" | "adjustment";
  amount: number;
  adjust_sign: number | null;
  account_id: number;
  account_name: string;
  to_account_id: number | null;
  to_account_name: string | null;
  category_id: number | null;
  category_name: string | null;
  description: string | null;
  merchant: string | null;
  occurred_at: string;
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

export default function TransactionsPage() {
  const [items, setItems] = useState<TxnItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [total, setTotal] = useState(0);
  const [periodLabel, setPeriodLabel] = useState("");
  const [accounts, setAccounts] = useState<AccountItem[]>([]);
  const [categories, setCategories] = useState<CategoryItem[]>([]);
  const [viewMode, setViewMode] = useState<"grouped" | "table">("grouped");

  const [period, setPeriod] = useState("this_cycle");
  const [typeFilter, setTypeFilter] = useState("");
  const [accountFilter, setAccountFilter] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);

  const [selected, setSelected] = useState<number[]>([]);
  const [bulkCatId, setBulkCatId] = useState("");
  const [editing, setEditing] = useState<TxnItem | null>(null);
  const [editAmount, setEditAmount] = useState("");
  const [editCatId, setEditCatId] = useState("");
  const [editDesc, setEditDesc] = useState("");

  const [createOpen, setCreateOpen] = useState(false);
  const [newType, setNewType] = useState<"expense" | "income" | "transfer">("expense");
  const [newAmount, setNewAmount] = useState("");
  const [newAccId, setNewAccId] = useState("");
  const [newToAccId, setNewToAccId] = useState("");
  const [newCatId, setNewCatId] = useState("");
  const [newDesc, setNewDesc] = useState("");
  const [error, setError] = useState<string | null>(null);

  const loadMeta = useCallback(async () => {
    const [accRes, catRes] = await Promise.all([
      api<{ items: AccountItem[] }>("/api/finance/accounts"),
      api<{ items: CategoryItem[] }>("/api/finance/categories"),
    ]);
    const activeAcc = accRes.items.filter((a) => a.is_active);
    setAccounts(activeAcc);
    setCategories(catRes.items);
    if (activeAcc.length && !newAccId) setNewAccId(String(activeAcc[0].id));
  }, [newAccId]);

  const loadTxns = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams({ period, page: String(page), page_size: "25" });
      if (typeFilter) params.set("type", typeFilter);
      if (accountFilter) params.set("account_id", accountFilter);
      if (categoryFilter) params.set("category_id", categoryFilter);
      if (query.trim()) params.set("q", query.trim());

      const res = await api<{
        items: TxnItem[];
        total: number;
        period_label: string;
      }>(`/api/finance/transactions?${params.toString()}`);
      setItems(res.items);
      setTotal(res.total);
      setPeriodLabel(res.period_label);
      setSelected([]);
    } finally {
      setLoading(false);
    }
  }, [period, typeFilter, accountFilter, categoryFilter, query, page]);

  useEffect(() => {
    loadMeta().catch((e) => setError(e.message));
  }, [loadMeta]);

  useEffect(() => {
    loadTxns().catch((e) => setError(e.message));
  }, [loadTxns]);

  const groupedDays = useMemo(() => {
    const map = new Map<
      string,
      { key: string; heading: string; netTotal: number; rows: TxnItem[] }
    >();
    for (const t of items) {
      const k = wibDateKey(t.occurred_at);
      let g = map.get(k);
      if (!g) {
        g = { key: k, heading: formatDayHeading(t.occurred_at), netTotal: 0, rows: [] };
        map.set(k, g);
      }
      if (t.type === "income") g.netTotal += t.amount;
      else if (t.type === "expense") g.netTotal -= t.amount;
      g.rows.push(t);
    }
    return Array.from(map.values());
  }, [items]);

  const toggleSelect = (id: number) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  };

  const handleBulkDelete = async () => {
    if (!selected.length) return;
    await api("/api/finance/transactions/bulk-delete", {
      method: "POST",
      body: JSON.stringify({ txn_ids: selected }),
    });
    await loadTxns();
  };

  const handleSingleDelete = async (id: number) => {
    await api("/api/finance/transactions/bulk-delete", {
      method: "POST",
      body: JSON.stringify({ txn_ids: [id] }),
    });
    await loadTxns();
  };

  const handleBulkCategory = async () => {
    if (!selected.length || !bulkCatId) return;
    await api("/api/finance/transactions/bulk-category", {
      method: "POST",
      body: JSON.stringify({ txn_ids: selected, category_id: Number(bulkCatId) }),
    });
    setBulkCatId("");
    await loadTxns();
  };

  const openEdit = (t: TxnItem) => {
    setEditing(t);
    setEditAmount(String(t.amount));
    setEditCatId(t.category_id ? String(t.category_id) : "");
    setEditDesc(t.description || "");
  };

  const saveEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editing) return;
    setError(null);
    try {
      await api(`/api/finance/transactions/${editing.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          amount: Number(editAmount),
          category_id: editCatId ? Number(editCatId) : undefined,
          description: editDesc,
        }),
      });
      setEditing(null);
      await loadTxns();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await api("/api/finance/transactions", {
        method: "POST",
        body: JSON.stringify({
          type: newType,
          amount: Number(newAmount),
          account_id: Number(newAccId),
          to_account_id: newType === "transfer" ? Number(newToAccId) : null,
          category_id: newType !== "transfer" ? Number(newCatId) : null,
          description: newDesc || null,
        }),
      });
      setCreateOpen(false);
      setNewAmount("");
      setNewDesc("");
      await loadTxns();
    } catch (err: any) {
      setError(err.message);
    }
  };

  return (
    <AppShell>
      <div className="space-y-6">
        <PageHeader
          title="Transaksi"
          subtitle={`${periodLabel || "Memuat"} · ${total} transaksi`}
          action={
            <div className="flex items-center gap-2">
              <div className="inline-flex rounded-full bg-[var(--surface)] border border-[var(--border)] p-0.5">
                <button
                  type="button"
                  onClick={() => setViewMode("grouped")}
                  className={`inline-flex items-center gap-1 rounded-full px-3 py-1 text-[13px] font-medium cursor-pointer fade-slide ${
                    viewMode === "grouped"
                      ? "bg-[var(--bg)] text-[var(--text)]"
                      : "text-[var(--muted)]"
                  }`}
                >
                  <LayoutList size={14} strokeWidth={1.6} />
                  <span>Harian</span>
                </button>
                <button
                  type="button"
                  onClick={() => setViewMode("table")}
                  className={`inline-flex items-center gap-1 rounded-full px-3 py-1 text-[13px] font-medium cursor-pointer fade-slide ${
                    viewMode === "table"
                      ? "bg-[var(--bg)] text-[var(--text)]"
                      : "text-[var(--muted)]"
                  }`}
                >
                  <TableIcon size={14} strokeWidth={1.6} />
                  <span>Tabel</span>
                </button>
              </div>
              <Button onClick={() => setCreateOpen(true)}>
                <Plus size={18} strokeWidth={1.6} />
                <span>Tambah</span>
              </Button>
            </div>
          }
        />

        {error && (
          <Card className="py-3" interactive={false}>
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        {/* Filter bar */}
        <Card className="p-4 sm:p-5" interactive={false}>
          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
            <Select value={period} onChange={(e) => { setPeriod(e.target.value); setPage(1); }}>
              <option value="this_cycle">Siklus gajian ini</option>
              <option value="last_cycle">Siklus gajian lalu</option>
              <option value="today">Hari ini</option>
              <option value="this_week">Minggu ini</option>
            </Select>
            <Select value={typeFilter} onChange={(e) => { setTypeFilter(e.target.value); setPage(1); }}>
              <option value="">Semua tipe</option>
              <option value="expense">Pengeluaran</option>
              <option value="income">Pemasukan</option>
              <option value="transfer">Transfer</option>
              <option value="adjustment">Adjustment</option>
            </Select>
            <Select value={accountFilter} onChange={(e) => { setAccountFilter(e.target.value); setPage(1); }}>
              <option value="">Semua akun</option>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>{a.name}</option>
              ))}
            </Select>
            <Select value={categoryFilter} onChange={(e) => { setCategoryFilter(e.target.value); setPage(1); }}>
              <option value="">Semua kategori</option>
              {categories.map((c) => (
                <option key={c.id} value={c.id}>{c.path}</option>
              ))}
            </Select>
            <Input
              placeholder="Cari deskripsi/merchant..."
              value={query}
              onChange={(e) => { setQuery(e.target.value); setPage(1); }}
            />
          </div>
        </Card>

        {/* Bulk action bar */}
        {selected.length > 0 && (
          <Card className="p-4 flex flex-wrap items-center justify-between gap-3 border-[var(--accent)]/40" interactive={false}>
            <span className="text-[14px] font-medium">{selected.length} dipilih</span>
            <div className="flex flex-wrap items-center gap-2">
              <Select
                className="w-48 h-8 text-[13px] py-1"
                value={bulkCatId}
                onChange={(e) => setBulkCatId(e.target.value)}
              >
                <option value="">Ganti kategori massal...</option>
                {categories.map((c) => (
                  <option key={c.id} value={c.id}>{c.path}</option>
                ))}
              </Select>
              <Button size="sm" variant="secondary" onClick={handleBulkCategory} disabled={!bulkCatId}>
                Terapkan
              </Button>
              <Button size="sm" variant="danger" onClick={handleBulkDelete}>
                <Trash2 size={15} strokeWidth={1.5} />
                <span>Hapus ke Trash</span>
              </Button>
            </div>
          </Card>
        )}

        {loading ? (
          <TransactionsSkeleton />
        ) : items.length === 0 ? (
          <Card interactive={false}>
            <EmptyState
              message="Belum ada transaksi di periode ini."
              action={<Button onClick={() => setCreateOpen(true)}>Catat transaksi</Button>}
            />
          </Card>
        ) : viewMode === "grouped" ? (
          /* Default: Wallet-style day-grouped history */
          <div className="space-y-4">
            {groupedDays.map((group) => (
              <Card key={group.key} className="p-0 overflow-hidden" interactive={false}>
                <div className="flex items-center justify-between px-5 py-3 border-b border-[var(--border)]/70 bg-[var(--bg)]/50">
                  <span className="text-[13px] font-semibold text-[var(--muted)]">{group.heading}</span>
                  <span
                    className={`text-[13px] font-semibold tabular-nums ${
                      group.netTotal > 0
                        ? "text-[var(--positive)]"
                        : group.netTotal < 0
                        ? "text-[var(--negative)]"
                        : "text-[var(--muted)]"
                    }`}
                  >
                    {formatRupiah(group.netTotal, { signed: true })}
                  </span>
                </div>
                <div className="divide-y divide-[var(--border)]/50">
                  {group.rows.map((t) => {
                    const isInc = t.type === "income";
                    const isExp = t.type === "expense";
                    const vis = getCategoryVisual(t.category_name, t.type);
                    const Icon = vis.icon;
                    return (
                      <SwipeRow
                        key={t.id}
                        onEdit={() => openEdit(t)}
                        onDelete={() => handleSingleDelete(t.id)}
                      >
                        <div className="flex items-center justify-between gap-3 px-4 sm:px-5 py-3.5 hover:bg-[var(--bg)]/50">
                          <div className="flex items-center gap-3 min-w-0">
                            <input
                              type="checkbox"
                              checked={selected.includes(t.id)}
                              onChange={() => toggleSelect(t.id)}
                              className="shrink-0"
                            />
                            <span
                              className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-full"
                              style={{ backgroundColor: vis.bg, color: vis.color }}
                            >
                              <Icon size={17} strokeWidth={1.75} />
                            </span>
                            <button
                              type="button"
                              onClick={() => openEdit(t)}
                              className="text-left min-w-0 cursor-pointer group"
                            >
                              <p className="text-[15px] font-medium truncate group-hover:text-[var(--accent)]">
                                {t.description || t.category_name || t.type}
                              </p>
                              <div className="flex flex-wrap items-center gap-1.5 text-[12px] text-[var(--muted)]">
                                <span
                                  className="inline-flex items-center rounded-full px-2 py-0.2 font-medium"
                                  style={{ backgroundColor: vis.bg, color: vis.color }}
                                >
                                  {t.category_name || (t.type === "transfer" ? "Transfer" : t.type)}
                                </span>
                                <span>
                                  {t.type === "transfer"
                                    ? `${t.account_name} → ${t.to_account_name}`
                                    : t.account_name}
                                </span>
                              </div>
                            </button>
                          </div>
                          <span
                            className={`text-[15px] font-semibold tabular-nums whitespace-nowrap ${
                              isInc
                                ? "text-[var(--positive)]"
                                : isExp
                                ? "text-[var(--negative)]"
                                : ""
                            }`}
                          >
                            {isInc ? "+" : isExp ? "-" : ""}
                            {formatRupiah(t.amount)}
                          </span>
                        </div>
                      </SwipeRow>
                    );
                  })}
                </div>
              </Card>
            ))}
          </div>
        ) : (
          /* Table View */
          <Card className="p-0 overflow-hidden" interactive={false}>
            <div className="overflow-x-auto">
              <table className="w-full text-[15px]">
                <thead>
                  <tr className="border-b border-[var(--border)] text-left text-[13px] text-[var(--muted)]">
                    <th className="py-3 pl-5 pr-2 w-10">
                      <input
                        type="checkbox"
                        checked={selected.length === items.length && items.length > 0}
                        onChange={(e) =>
                          setSelected(e.target.checked ? items.map((i) => i.id) : [])
                        }
                      />
                    </th>
                    <th className="py-3 pr-4">Transaksi</th>
                    <th className="py-3 pr-4">Kategori</th>
                    <th className="py-3 pr-4">Akun</th>
                    <th className="py-3 pr-5 text-right">Nominal</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((t) => {
                    const isInc = t.type === "income";
                    const isExp = t.type === "expense";
                    const vis = getCategoryVisual(t.category_name, t.type);
                    const Icon = vis.icon;
                    return (
                      <tr
                        key={t.id}
                        className="border-b border-[var(--border)]/40 last:border-b-0 hover:bg-[var(--bg)]/60"
                      >
                        <td className="py-3.5 pl-5 pr-2">
                          <input
                            type="checkbox"
                            checked={selected.includes(t.id)}
                            onChange={() => toggleSelect(t.id)}
                          />
                        </td>
                        <td className="py-3.5 pr-4">
                          <button
                            onClick={() => openEdit(t)}
                            className="text-left hover:text-[var(--accent)] cursor-pointer"
                          >
                            <p className="font-medium">
                              {t.description || t.category_name || t.type}
                            </p>
                            <p className="text-[13px] text-[var(--muted)]">
                              {formatDate(t.occurred_at)} · #{t.id}
                            </p>
                          </button>
                        </td>
                        <td className="py-3.5 pr-4 text-[13px]">
                          <span
                            className="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 font-medium"
                            style={{ backgroundColor: vis.bg, color: vis.color }}
                          >
                            <Icon size={13} strokeWidth={1.75} />
                            <span>{t.category_name || (t.type === "transfer" ? "Transfer" : t.type)}</span>
                          </span>
                        </td>
                        <td className="py-3.5 pr-4 text-[14px]">
                          {t.type === "transfer"
                            ? `${t.account_name} → ${t.to_account_name}`
                            : t.account_name}
                        </td>
                        <td
                          className={`py-3.5 pr-5 text-right font-medium tabular-nums whitespace-nowrap ${
                            isInc ? "text-[var(--positive)]" : isExp ? "text-[var(--negative)]" : ""
                          }`}
                        >
                          {isInc ? "+" : isExp ? "-" : ""}
                          {formatRupiah(t.amount)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </Card>
        )}

        {total > 25 && (
          <div className="flex items-center justify-between text-[14px]">
            <Button
              variant="secondary"
              size="sm"
              disabled={page <= 1}
              onClick={() => setPage((p) => p - 1)}
            >
              Sebelumnya
            </Button>
            <span className="text-[var(--muted)]">
              Halaman {page} dari {Math.ceil(total / 25)}
            </span>
            <Button
              variant="secondary"
              size="sm"
              disabled={page * 25 >= total}
              onClick={() => setPage((p) => p + 1)}
            >
              Berikutnya
            </Button>
          </div>
        )}
      </div>

      {/* Modal Edit Inline */}
      <Modal open={!!editing} title={`Edit #${editing?.id}`} onClose={() => setEditing(null)}>
        {editing && (
          <form onSubmit={saveEdit} className="space-y-4">
            <Field label="Nominal (rupiah)">
              <Input
                type="number"
                value={editAmount}
                onChange={(e) => setEditAmount(e.target.value)}
                required
              />
            </Field>
            {(editing.type === "expense" || editing.type === "income") && (
              <Field label="Kategori (otomatis simpan aturan merchant)">
                <Select value={editCatId} onChange={(e) => setEditCatId(e.target.value)}>
                  {categories
                    .filter((c) => c.kind === editing.type)
                    .map((c) => (
                      <option key={c.id} value={c.id}>{c.path}</option>
                    ))}
                </Select>
              </Field>
            )}
            <Field label="Deskripsi">
              <Input value={editDesc} onChange={(e) => setEditDesc(e.target.value)} />
            </Field>
            <div className="flex justify-end gap-2 pt-2">
              <Button type="button" variant="secondary" onClick={() => setEditing(null)}>
                Batal
              </Button>
              <Button type="submit">Simpan</Button>
            </div>
          </form>
        )}
      </Modal>

      {/* Modal Create */}
      <Modal open={createOpen} title="Catat Transaksi" onClose={() => setCreateOpen(false)}>
        <form onSubmit={handleCreate} className="space-y-4">
          <Field label="Tipe">
            <Select value={newType} onChange={(e) => setNewType(e.target.value as any)}>
              <option value="expense">Pengeluaran</option>
              <option value="income">Pemasukan</option>
              <option value="transfer">Transfer</option>
            </Select>
          </Field>
          <Field label="Nominal (rupiah)">
            <Input
              type="number"
              min={1}
              value={newAmount}
              onChange={(e) => setNewAmount(e.target.value)}
              required
            />
          </Field>
          <Field label={newType === "transfer" ? "Dari akun" : "Akun"}>
            <Select value={newAccId} onChange={(e) => setNewAccId(e.target.value)}>
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>{a.name}</option>
              ))}
            </Select>
          </Field>
          {newType === "transfer" ? (
            <Field label="Ke akun">
              <Select value={newToAccId} onChange={(e) => setNewToAccId(e.target.value)} required>
                <option value="">Pilih tujuan...</option>
                {accounts.map((a) => (
                  <option key={a.id} value={a.id}>{a.name}</option>
                ))}
              </Select>
            </Field>
          ) : (
            <Field label="Kategori">
              <Select value={newCatId} onChange={(e) => setNewCatId(e.target.value)} required>
                <option value="">Pilih kategori...</option>
                {categories
                  .filter((c) => c.kind === newType)
                  .map((c) => (
                    <option key={c.id} value={c.id}>{c.path}</option>
                  ))}
              </Select>
            </Field>
          )}
          <Field label="Deskripsi">
            <Input value={newDesc} onChange={(e) => setNewDesc(e.target.value)} />
          </Field>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setCreateOpen(false)}>
              Batal
            </Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>
    </AppShell>
  );
}
