import type { LucideIcon } from "lucide-react";
import {
  ArrowLeftRight,
  BookOpen,
  Car,
  Coffee,
  CreditCard,
  Gamepad2,
  HeartPulse,
  Home,
  ShoppingBag,
  SlidersHorizontal,
  Tag,
  TrendingUp,
  Utensils,
  Wallet,
  Zap,
} from "lucide-react";

export interface CategoryVisual {
  color: string;
  bg: string;
  icon: LucideIcon;
}

const PALETTE: { color: string; bg: string }[] = [
  { color: "#635bff", bg: "rgba(99, 91, 255, 0.14)" },
  { color: "#a960ee", bg: "rgba(169, 96, 238, 0.14)" },
  { color: "#0099cc", bg: "rgba(0, 212, 255, 0.16)" },
  { color: "#d97706", bg: "rgba(255, 203, 87, 0.22)" },
  { color: "#e11d74", bg: "rgba(255, 107, 157, 0.16)" },
  { color: "#059669", bg: "rgba(16, 185, 129, 0.14)" },
  { color: "#2563eb", bg: "rgba(59, 130, 246, 0.14)" },
  { color: "#7c3aed", bg: "rgba(124, 58, 237, 0.14)" },
];

const KEYWORD_RULES: { keywords: string[]; icon: LucideIcon; paletteIdx: number }[] = [
  { keywords: ["makan", "food", "kuliner", "resto", "sarapan", "lunch", "dinner"], icon: Utensils, paletteIdx: 4 },
  { keywords: ["kopi", "coffee", "jajan", "snack", "minum", "boba", "cafe"], icon: Coffee, paletteIdx: 3 },
  { keywords: ["transport", "ojek", "gojek", "grab", "bensin", "parkir", "tol", "kereta", "mrt"], icon: Car, paletteIdx: 2 },
  { keywords: ["belanja", "shop", "baju", "fashion", "toko", "mart"], icon: ShoppingBag, paletteIdx: 1 },
  { keywords: ["tagihan", "listrik", "internet", "wifi", "pulsa", "air", "pln", "telkom", "util"], icon: Zap, paletteIdx: 3 },
  { keywords: ["kos", "rumah", "sewa", "kontrakan", "rent", "apartemen"], icon: Home, paletteIdx: 0 },
  { keywords: ["sehat", "kesehatan", "obat", "dokter", "rs", "klinik", "gym"], icon: HeartPulse, paletteIdx: 4 },
  { keywords: ["hiburan", "game", "nonton", "film", "musik", "langganan", "spotify", "netflix"], icon: Gamepad2, paletteIdx: 1 },
  { keywords: ["buku", "pendidikan", "kursus", "kuliah", "edukasi", "tesis"], icon: BookOpen, paletteIdx: 6 },
  { keywords: ["gaji", "income", "bonus", "pemasukan", "thr", "salary"], icon: Wallet, paletteIdx: 5 },
  { keywords: ["invest", "saham", "btc", "crypto", "tabung", "reksadana"], icon: TrendingUp, paletteIdx: 2 },
  { keywords: ["cicil", "utang", "paylater", "kredit", "kartu"], icon: CreditCard, paletteIdx: 0 },
];

function hashString(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return Math.abs(h);
}

export function getCategoryVisual(
  name: string | null | undefined,
  txnType?: string | null
): CategoryVisual {
  if (txnType === "transfer") {
    return {
      color: PALETTE[2].color,
      bg: PALETTE[2].bg,
      icon: ArrowLeftRight,
    };
  }
  if (txnType === "adjustment") {
    return {
      color: PALETTE[7].color,
      bg: PALETTE[7].bg,
      icon: SlidersHorizontal,
    };
  }

  const normalized = (name || "").toLowerCase().trim();
  if (!normalized) {
    if (txnType === "income") {
      return { ...PALETTE[5], icon: Wallet };
    }
    return { ...PALETTE[0], icon: Tag };
  }

  for (const rule of KEYWORD_RULES) {
    if (rule.keywords.some((kw) => normalized.includes(kw))) {
      return {
        ...PALETTE[rule.paletteIdx % PALETTE.length],
        icon: rule.icon,
      };
    }
  }

  const p = PALETTE[hashString(normalized) % PALETTE.length];
  return {
    ...p,
    icon: txnType === "income" ? Wallet : Tag,
  };
}
