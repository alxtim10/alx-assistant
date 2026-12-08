"use client";

import React, { useCallback, useEffect, useState } from "react";
import { GitMerge, Plus, Trash2 } from "lucide-react";
import { AppShell } from "@/components/shell";
import { Button, Card, EmptyState, Field, Input, Modal, Select } from "@/components/ui";
import { api } from "@/lib/api";

interface CategoryItem {
  id: number;
  name: string;
  kind: "expense" | "income";
  parent_id: number | null;
  path: string;
  txn_count: number;
}

interface RuleItem {
  id: number;
  pattern: string;
  category_id: number;
  category_name: string;
}

export default function CategoriesPage() {
  const [cats, setCats] = useState<CategoryItem[]>([]);
  const [rules, setRules] = useState<RuleItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [catModalOpen, setCatModalOpen] = useState(false);
  const [editCat, setEditCat] = useState<CategoryItem | null>(null);
  const [catName, setCatName] = useState("");
  const [catKind, setCatKind] = useState<"expense" | "income">("expense");
  const [catParent, setCatParent] = useState("");

  const [mergeOpen, setMergeOpen] = useState(false);
  const [mergeSrc, setMergeSrc] = useState("");
  const [mergeDst, setMergeDst] = useState("");

  const load = useCallback(async () => {
    const [cRes, rRes] = await Promise.all([
      api<{ items: CategoryItem[] }>("/api/finance/categories"),
      api<{ items: RuleItem[] }>("/api/finance/merchant-rules"),
    ]);
    setCats(cRes.items);
    setRules(rRes.items);
  }, []);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  const saveCategory = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      if (editCat) {
        await api(`/api/finance/categories/${editCat.id}`, {
          method: "PATCH",
          body: JSON.stringify({
            name: catName,
            parent_id: catParent ? Number(catParent) : null,
          }),
        });
      } else {
        await api("/api/finance/categories", {
          method: "POST",
          body: JSON.stringify({
            name: catName,
            kind: catKind,
            parent_id: catParent ? Number(catParent) : null,
          }),
        });
      }
      setCatModalOpen(false);
      setEditCat(null);
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const handleMerge = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await api("/api/finance/categories/merge", {
        method: "POST",
        body: JSON.stringify({ source_id: Number(mergeSrc), target_id: Number(mergeDst) }),
      });
      setMergeOpen(false);
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const updateRuleCat = async (ruleId: number, categoryId: number) => {
    await api(`/api/finance/merchant-rules/${ruleId}`, {
      method: "PATCH",
      body: JSON.stringify({ category_id: categoryId }),
    });
    await load();
  };

  const deleteRule = async (ruleId: number) => {
    await api(`/api/finance/merchant-rules/${ruleId}`, { method: "DELETE" });
    await load();
  };

  const roots = (kind: "expense" | "income") =>
    cats.filter((c) => c.kind === kind && c.parent_id === null);

  return (
    <AppShell>
      <div className="space-y-8">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <h1 className="text-[32px] font-semibold title-tight">Kategori & Aturan Merchant</h1>
          <div className="flex gap-2">
            <Button variant="secondary" onClick={() => setMergeOpen(true)}>
              <GitMerge size={17} strokeWidth={1.5} />
              <span>Gabung</span>
            </Button>
            <Button
              onClick={() => {
                setEditCat(null);
                setCatName("");
                setCatKind("expense");
                setCatParent("");
                setCatModalOpen(true);
              }}
            >
              <Plus size={18} strokeWidth={1.5} />
              <span>Tambah</span>
            </Button>
          </div>
        </div>

        {error && (
          <Card className="py-3">
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
          {(["expense", "income"] as const).map((kind) => (
            <Card key={kind} className="space-y-4">
              <h2 className="text-[17px] font-semibold">
                {kind === "expense" ? "Pengeluaran" : "Pemasukan"}
              </h2>
              <div className="space-y-2">
                {roots(kind).map((r) => {
                  const kids = cats.filter((c) => c.parent_id === r.id);
                  return (
                    <div key={r.id} className="border-b border-[var(--border)]/40 pb-2 last:border-b-0">
                      <div className="flex items-center justify-between py-1">
                        <button
                          className="font-medium hover:text-[var(--accent)] cursor-pointer"
                          onClick={() => {
                            setEditCat(r);
                            setCatName(r.name);
                            setCatKind(r.kind);
                            setCatParent("");
                            setCatModalOpen(true);
                          }}
                        >
                          {r.name}
                        </button>
                        <span className="text-[13px] text-[var(--muted)] tabular-nums">
                          {r.txn_count} trx
                        </span>
                      </div>
                      {kids.map((k) => (
                        <div key={k.id} className="flex items-center justify-between pl-5 py-0.5 text-[14px]">
                          <button
                            className="text-[var(--muted)] hover:text-[var(--accent)] cursor-pointer"
                            onClick={() => {
                              setEditCat(k);
                              setCatName(k.name);
                              setCatKind(k.kind);
                              setCatParent(String(k.parent_id || ""));
                              setCatModalOpen(true);
                            }}
                          >
                            › {k.name}
                          </button>
                          <span className="text-[13px] text-[var(--muted)] tabular-nums">
                            {k.txn_count} trx
                          </span>
                        </div>
                      ))}
                    </div>
                  );
                })}
              </div>
            </Card>
          ))}
        </div>

        {/* Merchant Rules */}
        <Card className="space-y-4">
          <h2 className="text-[17px] font-semibold">Aturan Merchant ({rules.length})</h2>
          {rules.length === 0 ? (
            <EmptyState message="Belum ada aturan merchant. Koreksi kategori di bot atau Transaksi untuk membuatnya." />
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-[15px]">
                <thead>
                  <tr className="border-b border-[var(--border)] text-left text-[13px] text-[var(--muted)]">
                    <th className="py-2.5 pr-4">Pola</th>
                    <th className="py-2.5 pr-4">Kategori</th>
                    <th className="py-2.5 text-right">Aksi</th>
                  </tr>
                </thead>
                <tbody>
                  {rules.map((r) => (
                    <tr key={r.id} className="border-b border-[var(--border)]/40 last:border-b-0">
                      <td className="py-3 pr-4 font-medium">{r.pattern}</td>
                      <td className="py-3 pr-4">
                        <Select
                          className="max-w-xs h-8 py-1 text-[14px]"
                          value={r.category_id}
                          onChange={(e) => updateRuleCat(r.id, Number(e.target.value))}
                        >
                          {cats.map((c) => (
                            <option key={c.id} value={c.id}>{c.path}</option>
                          ))}
                        </Select>
                      </td>
                      <td className="py-3 text-right">
                        <Button size="sm" variant="ghost" onClick={() => deleteRule(r.id)}>
                          <Trash2 size={16} strokeWidth={1.5} className="text-[var(--negative)]" />
                        </Button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Card>
      </div>

      {/* Modal Add/Edit Category */}
      <Modal
        open={catModalOpen}
        title={editCat ? `Ubah ${editCat.name}` : "Tambah Kategori"}
        onClose={() => setCatModalOpen(false)}
      >
        <form onSubmit={saveCategory} className="space-y-4">
          <Field label="Nama kategori">
            <Input value={catName} onChange={(e) => setCatName(e.target.value)} required />
          </Field>
          {!editCat && (
            <Field label="Jenis">
              <Select value={catKind} onChange={(e) => setCatKind(e.target.value as any)}>
                <option value="expense">Pengeluaran</option>
                <option value="income">Pemasukan</option>
              </Select>
            </Field>
          )}
          <Field label="Kategori induk (opsional)">
            <Select value={catParent} onChange={(e) => setCatParent(e.target.value)}>
              <option value="">(Kategori induk)</option>
              {roots(catKind)
                .filter((r) => r.id !== editCat?.id)
                .map((r) => (
                  <option key={r.id} value={r.id}>{r.name}</option>
                ))}
            </Select>
          </Field>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setCatModalOpen(false)}>Batal</Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>

      {/* Modal Merge */}
      <Modal open={mergeOpen} title="Gabung Kategori" onClose={() => setMergeOpen(false)}>
        <form onSubmit={handleMerge} className="space-y-4">
          <Field label="Kategori sumber (akan dihapus)">
            <Select value={mergeSrc} onChange={(e) => setMergeSrc(e.target.value)} required>
              <option value="">Pilih sumber...</option>
              {cats.map((c) => (
                <option key={c.id} value={c.id}>{c.kind} · {c.path}</option>
              ))}
            </Select>
          </Field>
          <Field label="Gabung ke target">
            <Select value={mergeDst} onChange={(e) => setMergeDst(e.target.value)} required>
              <option value="">Pilih target...</option>
              {cats.map((c) => (
                <option key={c.id} value={c.id}>{c.kind} · {c.path}</option>
              ))}
            </Select>
          </Field>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setMergeOpen(false)}>Batal</Button>
            <Button type="submit">Gabungkan</Button>
          </div>
        </form>
      </Modal>
    </AppShell>
  );
}
