"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { AppShell } from "@/components/shell";
import { Badge, Button, Card, EmptyState, Field, Input, Modal } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/format";

interface FactItem {
  id: number;
  fact: string;
  updated_at: string;
}

interface SummaryItem {
  id: number;
  date: string;
  summary: string;
  input_tokens: number | null;
  output_tokens: number | null;
}

interface MessageItem {
  id: number;
  role: string;
  msg_type: string;
  content: string | null;
  tool_payload: any;
  is_error: boolean;
  model: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  thinking_tokens: number | null;
  latency_ms: number | null;
  router_modules?: string[] | null;
  router_confidence?: number | null;
  created_at: string;
}

export default function MemoryPage() {
  const [tab, setTab] = useState<"facts" | "summaries" | "messages">("facts");
  const [facts, setFacts] = useState<FactItem[]>([]);
  const [summaries, setSummaries] = useState<SummaryItem[]>([]);
  const [messages, setMessages] = useState<MessageItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  const [factModal, setFactModal] = useState(false);
  const [editFact, setEditFact] = useState<FactItem | null>(null);
  const [factText, setFactText] = useState("");

  const load = useCallback(async () => {
    const [fRes, sRes, mRes] = await Promise.all([
      api<{ items: FactItem[] }>("/api/memory/facts"),
      api<{ items: SummaryItem[] }>("/api/memory/summaries"),
      api<{ items: MessageItem[] }>("/api/memory/messages?page_size=40"),
    ]);
    setFacts(fRes.items);
    setSummaries(sRes.items);
    setMessages(mRes.items);
  }, []);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  const saveFact = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      if (editFact) {
        await api(`/api/memory/facts/${editFact.id}`, {
          method: "PATCH",
          body: JSON.stringify({ fact: factText }),
        });
      } else {
        await api("/api/memory/facts", {
          method: "POST",
          body: JSON.stringify({ fact: factText }),
        });
      }
      setFactModal(false);
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const deleteFact = async (id: number) => {
    await api(`/api/memory/facts/${id}`, { method: "DELETE" });
    await load();
  };

  return (
    <AppShell>
      <div className="space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <h1 className="text-[32px] font-semibold title-tight">Memory</h1>
          {tab === "facts" && (
            <Button
              onClick={() => {
                setEditFact(null);
                setFactText("");
                setFactModal(true);
              }}
            >
              <Plus size={18} strokeWidth={1.5} />
              <span>Tambah Fakta</span>
            </Button>
          )}
        </div>

        <div className="flex gap-2">
          {(
            [
              ["facts", `Fakta (${facts.length})`],
              ["summaries", `Ringkasan Harian (${summaries.length})`],
              ["messages", "Log Percakapan"],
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

        {error && (
          <Card className="py-3">
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        {tab === "facts" && (
          <Card className="divide-y divide-[var(--border)]/40">
            {facts.length === 0 ? (
              <EmptyState message="Belum ada fakta yang diingat." />
            ) : (
              facts.map((f) => (
                <div key={f.id} className="py-3.5 flex items-center justify-between gap-4">
                  <button
                    onClick={() => {
                      setEditFact(f);
                      setFactText(f.fact);
                      setFactModal(true);
                    }}
                    className="text-left hover:text-[var(--accent)] cursor-pointer"
                  >
                    <p className="text-[15px] font-medium">{f.fact}</p>
                    <p className="text-[12px] text-[var(--muted)]">
                      #f{f.id} · Diperbarui {formatDate(f.updated_at)}
                    </p>
                  </button>
                  <Button size="sm" variant="ghost" onClick={() => deleteFact(f.id)}>
                    <Trash2 size={16} strokeWidth={1.5} className="text-[var(--negative)]" />
                  </Button>
                </div>
              ))
            )}
          </Card>
        )}

        {tab === "summaries" && (
          <div className="space-y-4">
            {summaries.length === 0 ? (
              <Card>
                <EmptyState message="Belum ada ringkasan obrolan harian." />
              </Card>
            ) : (
              summaries.map((s) => (
                <Card key={s.id} className="space-y-2">
                  <div className="flex items-center justify-between">
                    <h2 className="text-[17px] font-semibold">{formatDate(s.date)}</h2>
                    {s.input_tokens !== null && (
                      <span className="text-[12px] text-[var(--muted)] tabular-nums">
                        {s.input_tokens} in / {s.output_tokens} out
                      </span>
                    )}
                  </div>
                  <p className="text-[15px] whitespace-pre-wrap text-[var(--muted)]">{s.summary}</p>
                </Card>
              ))
            )}
          </div>
        )}

        {tab === "messages" && (
          <div className="space-y-3">
            {messages.length === 0 ? (
              <Card>
                <EmptyState message="Belum ada pesan tercatat." />
              </Card>
            ) : (
              messages.map((m) => (
                <Card key={m.id} className="p-4 sm:p-5 space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[13px]">
                    <div className="flex items-center gap-2">
                      <Badge tone={m.is_error ? "negative" : m.role === "assistant" ? "accent" : "neutral"}>
                        {m.role} ({m.msg_type})
                      </Badge>
                      {m.router_modules && m.router_modules.length > 0 && (
                        <Badge tone="neutral">
                          router: {m.router_modules.join(", ")}
                          {m.router_confidence !== null && m.router_confidence !== undefined
                            ? ` · ${Math.round(m.router_confidence * 100)}%`
                            : ""}
                        </Badge>
                      )}
                      <span className="text-[var(--muted)]">{formatDateTime(m.created_at)}</span>
                    </div>
                    {(m.input_tokens !== null || m.latency_ms !== null) && (
                      <span className="text-[12px] text-[var(--muted)] tabular-nums">
                        {m.model || ""} · in {m.input_tokens ?? 0} / out {m.output_tokens ?? 0}
                        {m.thinking_tokens ? ` / think ${m.thinking_tokens}` : ""} · {m.latency_ms ?? 0}ms
                      </span>
                    )}
                  </div>
                  {m.content && <p className="text-[15px] whitespace-pre-wrap">{m.content}</p>}
                  {m.tool_payload && (
                    <pre className="rounded-xl bg-[var(--bg)] p-3 text-[12px] overflow-x-auto text-[var(--muted)]">
                      {JSON.stringify(m.tool_payload, null, 2)}
                    </pre>
                  )}
                </Card>
              ))
            )}
          </div>
        )}
      </div>

      <Modal
        open={factModal}
        title={editFact ? `Ubah Fakta #f${editFact.id}` : "Tambah Fakta"}
        onClose={() => setFactModal(false)}
      >
        <form onSubmit={saveFact} className="space-y-4">
          {error && <p className="text-[14px] text-[var(--negative)]">{error}</p>}
          <Field label="Fakta (jangan isi password/PIN/OTP)">
            <Input value={factText} onChange={(e) => setFactText(e.target.value)} required />
          </Field>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setFactModal(false)}>Batal</Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>
    </AppShell>
  );
}
