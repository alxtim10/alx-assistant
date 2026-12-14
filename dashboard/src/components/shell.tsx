"use client";

import React, { useEffect, useState } from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  ArrowLeftRight,
  BarChart3,
  Bell,
  Brain,
  CalendarClock,
  FileText,
  LayoutGrid,
  LogOut,
  Menu,
  Moon,
  PiggyBank,
  Settings,
  Sun,
  X,
} from "lucide-react";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

const TOP_NAV = [
  { href: "/", label: "Overview" },
  { href: "/finance/transactions", label: "Finance", match: "/finance" },
  { href: "/reminders", label: "Reminders" },
  { href: "/notes", label: "Notes" },
  { href: "/memory", label: "Memory" },
  { href: "/system", label: "System" },
];

const FINANCE_TABS = [
  { href: "/finance/transactions", label: "Transaksi" },
  { href: "/finance/accounts", label: "Akun" },
  { href: "/finance/categories", label: "Kategori" },
  { href: "/finance/installments", label: "Cicilan" },
  { href: "/finance/savings", label: "Tabungan" },
  { href: "/finance/reports", label: "Laporan" },
];

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [dark, setDark] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);

  useEffect(() => {
    const saved = localStorage.getItem("theme");
    const prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
    const isDark = saved ? saved === "dark" : prefersDark;
    document.documentElement.classList.toggle("dark", isDark);
    setDark(isDark);
  }, []);

  const toggleTheme = () => {
    const next = !dark;
    setDark(next);
    document.documentElement.classList.toggle("dark", next);
    localStorage.setItem("theme", next ? "dark" : "light");
  };

  const handleLogout = async () => {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } finally {
      router.push("/login");
    }
  };

  const isFinance = pathname.startsWith("/finance");

  return (
    <div className="min-h-screen flex flex-col pb-20 md:pb-12">
      {/* Desktop Top Bar (~48px) */}
      <header className="sticky top-0 z-40 h-12 border-b border-[var(--border)]/60 bg-[var(--nav-bg)] backdrop-blur-md">
        <div className="mx-auto flex h-full max-w-[1120px] items-center justify-between px-4 sm:px-8">
          <Link href="/" className="text-[15px] font-semibold tracking-tight text-[var(--text)]">
            Assistant
          </Link>

          <nav className="hidden md:flex items-center gap-6">
            {TOP_NAV.map((item) => {
              const active = item.match
                ? pathname.startsWith(item.match)
                : pathname === item.href;
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={cn(
                    "fade-slide text-[13px] font-medium",
                    active ? "text-[var(--text)]" : "text-[var(--muted)] hover:text-[var(--text)]"
                  )}
                >
                  {item.label}
                </Link>
              );
            })}
          </nav>

          <div className="flex items-center gap-1">
            <button
              onClick={toggleTheme}
              className="rounded-full p-2 text-[var(--muted)] hover:bg-[var(--surface)] hover:text-[var(--text)] cursor-pointer"
              aria-label="Ubah tema"
            >
              {dark ? <Sun size={18} strokeWidth={1.5} /> : <Moon size={18} strokeWidth={1.5} />}
            </button>
            <button
              onClick={handleLogout}
              className="hidden md:inline-flex rounded-full p-2 text-[var(--muted)] hover:bg-[var(--surface)] hover:text-[var(--text)] cursor-pointer"
              aria-label="Keluar"
              title="Keluar"
            >
              <LogOut size={18} strokeWidth={1.5} />
            </button>
          </div>
        </div>
      </header>

      {/* Finance sub-navigation */}
      {isFinance && (
        <div className="border-b border-[var(--border)]/50 bg-[var(--bg)]">
          <div className="mx-auto flex max-w-[1120px] gap-5 overflow-x-auto px-4 sm:px-8 py-2.5">
            {FINANCE_TABS.map((t) => {
              const active = pathname === t.href;
              return (
                <Link
                  key={t.href}
                  href={t.href}
                  className={cn(
                    "fade-slide whitespace-nowrap text-[13px] font-medium pb-1 border-b-2",
                    active
                      ? "border-[var(--accent)] text-[var(--text)]"
                      : "border-transparent text-[var(--muted)] hover:text-[var(--text)]"
                  )}
                >
                  {t.label}
                </Link>
              );
            })}
          </div>
        </div>
      )}

      {/* Main Content */}
      <main className="mx-auto w-full max-w-[1120px] flex-1 px-4 sm:px-8 pt-7 sm:pt-10">
        {children}
      </main>

      {/* Mobile Bottom Tab Bar (5 items: Overview, Transaksi, Cicilan, Notes, Lainnya) */}
      <nav className="md:hidden fixed bottom-0 inset-x-0 z-40 border-t border-[var(--border)] bg-[var(--nav-bg)] backdrop-blur-md">
        <div className="grid grid-cols-5 h-16">
          {[
            { href: "/", label: "Overview", icon: LayoutGrid },
            { href: "/finance/transactions", label: "Transaksi", icon: ArrowLeftRight },
            { href: "/finance/installments", label: "Cicilan", icon: CalendarClock },
            { href: "/notes", label: "Notes", icon: FileText },
          ].map((item) => {
            const Icon = item.icon;
            const active = pathname === item.href;
            return (
              <Link
                key={item.href}
                href={item.href}
                onClick={() => setMoreOpen(false)}
                className={cn(
                  "flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium",
                  active ? "text-[var(--accent)]" : "text-[var(--muted)]"
                )}
              >
                <Icon size={20} strokeWidth={1.5} />
                <span>{item.label}</span>
              </Link>
            );
          })}
          <button
            onClick={() => setMoreOpen(true)}
            className={cn(
              "flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium cursor-pointer",
              moreOpen ? "text-[var(--accent)]" : "text-[var(--muted)]"
            )}
          >
            <Menu size={20} strokeWidth={1.5} />
            <span>Lainnya</span>
          </button>
        </div>
      </nav>

      {/* Mobile "Lainnya" Sheet */}
      {moreOpen && (
        <div className="md:hidden fixed inset-0 z-50 bg-black/40 flex items-end">
          <div className="w-full rounded-t-[20px] bg-[var(--bg)] border-t border-[var(--border)] p-6 space-y-4">
            <div className="flex items-center justify-between">
              <span className="text-[17px] font-semibold">Menu Lainnya</span>
              <button
                onClick={() => setMoreOpen(false)}
                className="rounded-full p-1.5 text-[var(--muted)] hover:bg-[var(--surface)]"
              >
                <X size={18} strokeWidth={1.5} />
              </button>
            </div>
            <div className="grid grid-cols-2 gap-2.5">
              {[
                { href: "/finance/savings", label: "Tabungan", icon: PiggyBank },
                { href: "/finance/reports", label: "Laporan", icon: BarChart3 },
                { href: "/finance/accounts", label: "Akun", icon: LayoutGrid },
                { href: "/finance/categories", label: "Kategori", icon: ArrowLeftRight },
                { href: "/reminders", label: "Reminders", icon: Bell },
                { href: "/memory", label: "Memory", icon: Brain },
                { href: "/system", label: "System", icon: Settings },
              ].map((item) => {
                const Icon = item.icon;
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    onClick={() => setMoreOpen(false)}
                    className="flex items-center gap-2.5 rounded-xl bg-[var(--surface)] px-4 py-3 text-[15px] font-medium"
                  >
                    <Icon size={18} strokeWidth={1.5} className="text-[var(--accent)]" />
                    <span>{item.label}</span>
                  </Link>
                );
              })}
              <button
                onClick={handleLogout}
                className="flex items-center gap-2.5 rounded-xl bg-[var(--surface)] px-4 py-3 text-[15px] font-medium text-[var(--negative)] cursor-pointer"
              >
                <LogOut size={18} strokeWidth={1.5} />
                <span>Keluar</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
