import { useCallback, useEffect, useRef, useState } from "react";
import { accessToken, login } from "./auth";

export const API = {
  auth: "/api/auth",
  sdf: "/api/sdf",
  di: "/api/di",
  adj: "/api/adj",
  llm: "/api/llm",
  int: "/api/int",
};

export class ApiError extends Error {
  constructor(public status: number, public detail: any) {
    super(typeof detail === "string" ? detail : detail?.detail ? JSON.stringify(detail.detail) : `HTTP ${status}`);
  }
}

export async function api<T = any>(url: string, init: RequestInit & { json?: any } = {}): Promise<T> {
  const tok = await accessToken();
  if (!tok) {
    await login(window.location.pathname + window.location.search);
    throw new ApiError(401, "redirecting to sign-in");
  }
  const headers: Record<string, string> = { Authorization: `Bearer ${tok}`, ...(init.headers as any) };
  let body = init.body;
  if (init.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(init.json);
  }
  const r = await fetch(url, { ...init, headers, body });
  const ct = r.headers.get("content-type") ?? "";
  const data = ct.includes("application/json") ? await r.json() : await r.text();
  if (r.status === 401) {
    await login(window.location.pathname);
  }
  if (!r.ok) throw new ApiError(r.status, data);
  return data as T;
}

/** Authenticated blob URL (page images are protected by OAuth2 like every other resource). */
export async function blobUrl(url: string): Promise<string> {
  const tok = await accessToken();
  const r = await fetch(url, { headers: { Authorization: `Bearer ${tok}` } });
  if (!r.ok) throw new ApiError(r.status, await r.text());
  return URL.createObjectURL(await r.blob());
}

export function useApi<T = any>(url: string | null, deps: any[] = [], pollMs?: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState<boolean>(!!url);
  const alive = useRef(true);
  const load = useCallback(async () => {
    if (!url) return;
    setLoading(true);
    try {
      const d = await api<T>(url);
      if (alive.current) {
        setData(d);
        setError(null);
      }
    } catch (e: any) {
      if (alive.current) setError(e.message ?? String(e));
    } finally {
      if (alive.current) setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [url, ...deps]);
  useEffect(() => {
    alive.current = true;
    load();
    let t: any;
    if (pollMs) t = setInterval(load, pollMs);
    return () => {
      alive.current = false;
      if (t) clearInterval(t);
    };
  }, [load, pollMs]);
  return { data, error, loading, reload: load, setData };
}

export function qs(params: Record<string, any>): string {
  const p = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  });
  const s = p.toString();
  return s ? `?${s}` : "";
}
