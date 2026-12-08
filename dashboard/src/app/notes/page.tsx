"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Plus, Trash2 } from "lucide-react";
import { AppShell } from "@/components/shell";
import { Badge, Button, Card, EmptyState, Field, Input, Modal, Textarea } from "@/components/ui";
import { api } from "@/lib/api";
import { formatDate } from "@/lib/format";

interface NoteItem {
  id: number;
  title: string;
  content: string;
  tags: string[];
  url: string | null;
  updated_at: string;
}

export default function NotesPage() {
  const [items, setItems] = useState<NoteItem[]>([]);
  const [allTags, setAllTags] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const [activeTag, setActiveTag] = useState("");
  const [error, setError] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<NoteItem | null>(null);
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const [tagsText, setTagsText] = useState("");

  const load = useCallback(async () => {
    const params = new URLSearchParams({ page_size: "30" });
    if (q.trim()) params.set("q", q.trim());
    if (activeTag) params.set("tag", activeTag);
    const res = await api<{ items: NoteItem[]; tags: string[] }>(`/api/notes?${params.toString()}`);
    setItems(res.items);
    setAllTags(res.tags);
  }, [q, activeTag]);

  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  const openNew = () => {
    setEditing(null);
    setTitle("");
    setContent("");
    setTagsText("");
    setError(null);
    setModalOpen(true);
  };

  const openEdit = (n: NoteItem) => {
    setEditing(n);
    setTitle(n.title);
    setContent(n.content);
    setTagsText(n.tags.join(", "));
    setError(null);
    setModalOpen(true);
  };

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    const tags = tagsText.split(",").map((s) => s.trim()).filter(Boolean);
    try {
      if (editing) {
        await api(`/api/notes/${editing.id}`, {
          method: "PATCH",
          body: JSON.stringify({ title, content, tags }),
        });
      } else {
        await api("/api/notes", {
          method: "POST",
          body: JSON.stringify({ title, content, tags }),
        });
      }
      setModalOpen(false);
      await load();
    } catch (err: any) {
      setError(err.message);
    }
  };

  const remove = async (id: number) => {
    await api(`/api/notes/${id}`, { method: "DELETE" });
    await load();
  };

  return (
    <AppShell>
      <div className="space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <h1 className="text-[32px] font-semibold title-tight">Notes</h1>
          <Button onClick={openNew}>
            <Plus size={18} strokeWidth={1.5} />
            <span>Catatan Baru</span>
          </Button>
        </div>

        <Card className="p-4 space-y-3">
          <Input
            placeholder="Cari catatan (full-text search)..."
            value={q}
            onChange={(e) => setQ(e.target.value)}
          />
          {allTags.length > 0 && (
            <div className="flex flex-wrap gap-2">
              <button
                onClick={() => setActiveTag("")}
                className={`rounded-full px-3 py-1 text-[13px] font-medium cursor-pointer ${
                  activeTag === "" ? "bg-[var(--accent)] text-white" : "bg-[var(--bg)] text-[var(--muted)]"
                }`}
              >
                Semua
              </button>
              {allTags.map((t) => (
                <button
                  key={t}
                  onClick={() => setActiveTag(t === activeTag ? "" : t)}
                  className={`rounded-full px-3 py-1 text-[13px] font-medium cursor-pointer ${
                    activeTag === t ? "bg-[var(--accent)] text-white" : "bg-[var(--bg)] text-[var(--muted)]"
                  }`}
                >
                  #{t}
                </button>
              ))}
            </div>
          )}
        </Card>

        {error && (
          <Card className="py-3">
            <p className="text-[14px] text-[var(--negative)]">{error}</p>
          </Card>
        )}

        {items.length === 0 ? (
          <Card>
            <EmptyState
              message="Belum ada catatan yang cocok."
              action={<Button onClick={openNew}>Buat catatan</Button>}
            />
          </Card>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 gap-5">
            {items.map((n) => (
              <Card key={n.id} className="space-y-3 flex flex-col justify-between">
                <div className="space-y-2">
                  <div className="flex items-start justify-between gap-2">
                    <button
                      onClick={() => openEdit(n)}
                      className="text-left text-[17px] font-semibold hover:text-[var(--accent)] cursor-pointer"
                    >
                      {n.title}
                    </button>
                    <span className="text-[13px] text-[var(--muted)]">#n{n.id}</span>
                  </div>
                  <p className="text-[15px] text-[var(--muted)] whitespace-pre-wrap line-clamp-4">
                    {n.content}
                  </p>
                </div>
                <div className="flex items-center justify-between pt-2 border-t border-[var(--border)]/40">
                  <div className="flex flex-wrap gap-1.5">
                    {n.tags.map((t) => (
                      <Badge key={t}>#{t}</Badge>
                    ))}
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="text-[12px] text-[var(--muted)]">{formatDate(n.updated_at)}</span>
                    <Button size="sm" variant="ghost" onClick={() => remove(n.id)}>
                      <Trash2 size={15} strokeWidth={1.5} className="text-[var(--negative)]" />
                    </Button>
                  </div>
                </div>
              </Card>
            ))}
          </div>
        )}
      </div>

      <Modal
        open={modalOpen}
        title={editing ? `Edit #n${editing.id}` : "Catatan Baru"}
        onClose={() => setModalOpen(false)}
      >
        <form onSubmit={save} className="space-y-4">
          {error && <p className="text-[14px] text-[var(--negative)]">{error}</p>}
          <Field label="Judul">
            <Input value={title} onChange={(e) => setTitle(e.target.value)} required />
          </Field>
          <Field label="Isi (Markdown)">
            <Textarea value={content} onChange={(e) => setContent(e.target.value)} required />
          </Field>
          <Field label="Tag (pisahkan koma)">
            <Input value={tagsText} onChange={(e) => setTagsText(e.target.value)} placeholder="rag, tesis" />
          </Field>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="secondary" onClick={() => setModalOpen(false)}>Batal</Button>
            <Button type="submit">Simpan</Button>
          </div>
        </form>
      </Modal>
    </AppShell>
  );
}
