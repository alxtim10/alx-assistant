"use client";

import React, { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Lock } from "lucide-react";
import { api } from "@/lib/api";
import { Card } from "@/components/ui";

declare global {
  interface Window {
    onTelegramAuth?: (user: Record<string, unknown>) => void;
  }
}

export default function LoginPage() {
  const router = useRouter();
  const widgetRef = useRef<HTMLDivElement>(null);
  const [botUsername, setBotUsername] = useState<string | null>(null);
  const [botName, setBotName] = useState("Assistant");
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let mounted = true;
    (async () => {
      try {
        const me = await api<{ authenticated: boolean }>("/api/auth/me");
        if (me.authenticated && mounted) {
          router.replace("/");
          return;
        }
      } catch {
        // Belum login
      }

      try {
        const cfg = await api<{ bot_username: string | null; bot_name: string }>("/api/auth/config");
        if (!mounted) return;
        setBotUsername(cfg.bot_username);
        setBotName(cfg.bot_name || "Assistant");
      } catch (e: any) {
        if (mounted) setError(e.message || "Gagal memuat konfigurasi login.");
      } finally {
        if (mounted) setLoading(false);
      }
    })();

    return () => {
      mounted = false;
    };
  }, [router]);

  useEffect(() => {
    if (!botUsername || !widgetRef.current) return;

    window.onTelegramAuth = async (user: Record<string, unknown>) => {
      setError(null);
      try {
        await api("/api/auth/telegram", {
          method: "POST",
          body: JSON.stringify(user),
        });
        router.replace("/");
      } catch (e: any) {
        setError(e.message || "Login ditolak.");
      }
    };

    const el = widgetRef.current;
    el.innerHTML = "";
    const script = document.createElement("script");
    script.src = "https://telegram.org/js/telegram-widget.js?22";
    script.async = true;
    script.setAttribute("data-telegram-login", botUsername);
    script.setAttribute("data-size", "large");
    script.setAttribute("data-radius", "20");
    script.setAttribute("data-onauth", "onTelegramAuth(user)");
    script.setAttribute("data-request-access", "write");
    el.appendChild(script);

    return () => {
      delete window.onTelegramAuth;
    };
  }, [botUsername, router]);

  return (
    <div className="min-h-screen flex items-center justify-center px-4">
      <Card className="w-full max-w-md text-center space-y-6 py-10">
        <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-full bg-[var(--bg)] border border-[var(--border)]">
          <Lock size={20} strokeWidth={1.5} className="text-[var(--accent)]" />
        </div>
        <div className="space-y-1.5">
          <h1 className="text-[24px] font-semibold title-tight">{botName}</h1>
          <p className="text-[15px] text-[var(--muted)]">
            Masuk dengan akun Telegram pemilik untuk membuka dashboard.
          </p>
        </div>

        {loading ? (
          <p className="text-[15px] text-[var(--muted)]">Memuat...</p>
        ) : botUsername ? (
          <div ref={widgetRef} className="flex justify-center min-h-[44px]" />
        ) : (
          <p className="text-[14px] text-[var(--negative)]">
            TELEGRAM_BOT_USERNAME belum tersedia di server.
          </p>
        )}

        {error && <p className="text-[14px] text-[var(--negative)]">{error}</p>}
      </Card>
    </div>
  );
}
