"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Plus } from "lucide-react";
import { AppShell } from "@/components/shell";
import { Badge, Button, Card, Field, Input, Modal, Select } from "@/components/ui";
import { api } from "@/lib/api";
import { formatRupiah } from "@/lib/format";

interface HoldingItem {
  id: number;
  asset: string;
  quantity: string;
}

interface AccountItem {
  id: number;
  name: string;
  type: string;
  opening_balance: number;
  opening_balance_at: string | null;
  aliases: string[];
  is_default: boolean;
  is_active: boolean;
  track_balance: boolean;
  balance: number | null;
  holdings: HoldingItem[];
}

export default function AccountsPage() {
  const [items, setItems] = useState<AccountItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [setBalTarget, setSetBalTarget] = useState<AccountItem | null>(null);
  const [actualBal, setActualBal] = useState("");

  const [holdTarget, setHoldTarget] = useState<AccountItem | null>(null);
  const [holdAsset, setHoldAsset] = useState("BTC");
  const [holdQty, setHoldQty] = useState("");

  const [editTarget, setEditTarget] = useState<AccountItem | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [formName, setFormName] = useState("");
  const [formType, setFormType] = useState("bank");
  const [formAliases, setFormAliases] = useState("");
  const [formOpening, setFormOpening] = useState("0");
  const [formTrack, setFormTrack] = useState(true);
  const [formDefault, setFormDefault] = useState(false);

  const load = useCallback(async () => {
    const res = await api<{ items: AccountItem[] }>("/api/finance/accounts");
    setItems(res.items);
  }, []);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  const openEdit = (a: AccountItem) => {
    setEditTarget(a);
    setFormName(a.name);
    setFormType(a.type);
    setFormAliases(a.aliases.join(", "));
    setFormOpening(String(a.opening_balance));
    setFormTrack(a.track_balance);
    setFormDefault(a.is_default);
  };

  const openCreate = () => {
    setCreateOpen(true);
    setFormName("");
    setFormType("bank");
    setFormAliases("");
    setFormOpening("0");
    setFormTrack(true);
    setFormDefault(false);
  };

  const submitAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const body = {
      name: formName,
      type: formType,
      aliases: formAliases.split(",").map((s) => s.trim()).filter(Boolean),
      opening_balance: Number(formOpening),
      track_balance: formTrack,
      is_default: formDefault,
    };
    try {
      if (editTarget) {
        await api(`/api/finance/accounts/${editTarget.id}`, {
          method: "PATCH",
          body: JSON.stringify(body),
        });
        setEditTarget(null);
      } else {
        await api("/api/finance/accounts", {
          method: "POST",
          body: JSON.stringify(body),
        });
        setCreateOpen(false);
      }
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const toggleArchive = async (a: AccountItem) => {
    await api(`/api/finance/accounts/${a.id}`, {
      method: "PATCH",
      body: JSON.stringify({ is_active: !a.is_active }),
    });
    await load();
  };

  const submitSetBalance = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!setBalTarget) return;
    await api(`/api/finance/accounts/${setBalTarget.id}/set-balance`, {
      method: "POST",
      body: JSON.stringify({ actual_balance: Number(actualBal) }),
    });
    setSetBalTarget(null);
    await load();
  };

  const submitHolding = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!holdTarget) return;
    await api(`/api/finance/accounts/${holdTarget.id}/holdings`, {
      method: "PUT",
      body: JSON.stringify({ asset: holdAsset, quantity: holdQty }),
    });
    setHoldTarget(null);
    await load();
  };

  return (
    <AppShell>
      <div className="space-y-6">
        <div className="flex items-center justify-between gap-4">
          <h1 className="text-[32px] font-semibold title-tight">Akun</h1>
          <Button onClick={openCreate}>
            <Plus size={18} strokeWidth={1.5} />
            <span>Tambah Akun</span>
          </Button>
        </div>

        {error && (
          <Card className="py-3">
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
          {items.map((a) => (
            <Card key={a.id} className="space-y-4">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <div className="flex items-center gap-2">
                    <h2 className="text-[17px] font-semibold">{a.name}</h2>
                    {a.is_default && <Badge tone="accent">Default</Badge>}
                    {!a.is_active && <Badge>Diarsipkan</Badge>}
                    {!a.track_balance && <Badge>Tidak dilacak</Badge>}
                  </div>
                  <p className="text-[13px] text-[var(--muted)]">
                    {a.type}
                    {a.aliases.length > 0 ? ` · alias: ${a.aliases.join(", ")}` : ""}
                  </p>
                </div>
                <div className="text-right">
                  <p className="text-[20px] font-semibold tabular-nums">
                    {a.balance !== null ? formatRupiah(a.balance) : "-"}
                  </p>
                  <p className="text-[12px] text-[var(--muted)] tabular-nums">
                    Awal: {formatRupiah(a.opening_balance)}
                  </p>
                </div>
              </div>

              {a.holdings.length > 0 && (
                <div className="rounded-xl bg-[var(--bg)] px-3.5 py-2.5 text-[13px] flex flex-wrap gap-3">
                  {a.holdings.map((h) => (
                    <span key={h.id} className="tabular-nums font-medium">
                      {h.asset}: {h.quantity}
                    </span>
                  ))}
                </div>
              )}

              <div className="flex flex-wrap gap-2 pt-1">
                <Button size="sm" variant="secondary" onClick={() => openEdit(a)}>
                  Ubah
                </Button>
                {a.track_balance && a.is_active && (
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setSetBalTarget(a);
                      setActualBal(String(a.balance ?? 0));
                    }}
                  >
                    Set Saldo
                  </Button>
                )}
                {a.type === "investment" && (
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setHoldTarget(a);
                      setHoldAsset(a.holdings[0]?.asset || "BTC");
                      setHoldQty(a.holdings[0]?.quantity || "0");
                    }}
                  >
                    Holdings
                  </Button>
                )}
                <Button size="sm" variant="ghost" onClick={() => toggleArchive(a)}>
                  {a.is_active ? "Arsipkan" : "Aktifkan"}
                </Button>
              </div>
            </Card>
          ))}
        </div>
      </div>

      {/* Modal Add / Edit Account */}
      <Modal
        open={createOpen || !!editTarget}
        title={editTarget ? `Ubah ${editTarget.name}` : "Tambah Akun"}
        onClose={() => { setCreateOpen(false); setEditTarget(null); }}
      >
        <form onSubmit={submitAccount} className="space-y-4">
          <Field label="Nama akun">
            <Input value={formName} onChange={(e) => setFormName(e.target.value)} required />
          </Field>
          <Field label="Tipe">
            <Select value={formType} onChange={(e) => setFormType(e.target.value)}>
              <option value="bank">bank</option>
              <option value="cash">cash</option>
              <option value="ewallet">ewallet</option>
              <option value="investment">investment</option>
              <option value="credit_card">credit_card</option>
              <option value="paylater">paylater</option>
              <option value="loan">loan</option>
            </Select>
          </Field>
          <Field label="Alias (pisahkan koma)">
            <Input value={formAliases} onChange={(e) => setFormAliases(e.target.value)} />
          </Field>
          <Field label="Saldo awal (rupiah)">
            <Input type="number" value={formOpening} onChange={(e) => setFormOpening(e.target.value)} />
          </Field>
          <div className="flex items-center gap-6 text-[14px]">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={formTrack} onChange={(e) => setFormTrack(e.target.checked)} />
              <span>Lacak saldo (track_balance)</span>
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={formDefault} onChange={(e) => setFormDefault(e.target.checked)} />
              <span>Akun default</span>
            </label>
          </div>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => { setCreateOpen(false); setEditTarget(null); }}>
              Batal
            </Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>

      {/* Modal Set Balance */}
      <Modal open={!!setBalTarget} title={`Set Saldo ${setBalTarget?.name}`} onClose={() => setSetBalTarget(null)}>
        <form onSubmit={submitSetBalance} className="space-y-4">
          <Field label="Saldo nyata sekarang (rupiah)">
            <Input type="number" value={actualBal} onChange={(e) => setActualBal(e.target.value)} required />
          </Field>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setSetBalTarget(null)}>Batal</Button>
            <Button type="submit">Buat Adjustment</Button>
          </div>
        </form>
      </Modal>

      {/* Modal Holdings */}
      <Modal open={!!holdTarget} title={`Holdings ${holdTarget?.name}`} onClose={() => setHoldTarget(null)}>
        <form onSubmit={submitHolding} className="space-y-4">
          <Field label="Aset (mis. BTC atau IDR)">
            <Input value={holdAsset} onChange={(e) => setHoldAsset(e.target.value.toUpperCase())} required />
          </Field>
          <Field label="Jumlah (quantity)">
            <Input value={holdQty} onChange={(e) => setHoldQty(e.target.value)} required />
          </Field>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setHoldTarget(null)}>Batal</Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>
    </AppShell>
  );
}
