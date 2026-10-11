import { create } from "zustand";

import type { Role, User } from "../api/types";

const KEY = "sdt.auth";

interface AuthState {
  token: string | null;
  user: User | null;
  expiresAt: string | null;
  share: string | null;
  notice: string | null;
  setSession: (token: string, user: User, expiresAt: string) => void;
  setShare: (token: string | null) => void;
  logout: (notice?: string) => void;
  can: (perm: string) => boolean;
}

const ROLE_PERMS: Record<Role, string[]> = {
  admin: ["*"],
  manager: ["space:create", "space:edit", "space:delete", "scan:upload", "scan:review", "scan:delete", "option:edit", "option:approve",
    "option:comment", "option:vote", "sim:run", "export", "share:create", "live:view", "camera:manage", "data:delete", "audit:view", "apikey:manage"],
  planner: ["space:edit", "scan:upload", "scan:review", "option:edit", "option:comment", "option:vote", "sim:run", "export", "share:create", "live:view"],
  designer: ["scan:review", "option:edit", "option:comment", "option:vote", "export", "share:create"],
  technician: ["scan:upload", "scan:review", "live:view", "camera:manage"],
  approver: ["option:comment", "option:vote", "option:approve", "export", "live:view"],
  viewer: [],
};

function load(): Pick<AuthState, "token" | "user" | "expiresAt"> {
  try {
    const raw = localStorage.getItem(KEY);
    if (raw) {
      const s = JSON.parse(raw);
      if (s.expiresAt && new Date(s.expiresAt).getTime() > Date.now()) return s;
    }
  } catch { /* storage unavailable */ }
  return { token: null, user: null, expiresAt: null };
}

export const useAuth = create<AuthState>((set, get) => ({
  ...load(),
  share: null,
  notice: null,
  setSession: (token, user, expiresAt) => {
    try { localStorage.setItem(KEY, JSON.stringify({ token, user, expiresAt })); } catch { /* ignore */ }
    set({ token, user, expiresAt, notice: null });
  },
  setShare: (share) => set({ share }),
  logout: (notice) => {
    try { localStorage.removeItem(KEY); } catch { /* ignore */ }
    set({ token: null, user: null, expiresAt: null, notice: notice ?? null });
  },
  can: (perm) => {
    const u = get().user;
    if (!u) return false;
    const perms = ROLE_PERMS[u.role] || [];
    return perms.includes("*") || perms.includes(perm);
  },
}));
