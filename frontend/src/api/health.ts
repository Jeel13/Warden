import type { HealthState } from "../types/health";

const TIMEOUT_MS = 4000;

async function probe(path: string): Promise<HealthState> {
  try {
    const response = await fetch(path, { signal: AbortSignal.timeout(TIMEOUT_MS) });
    return response.ok ? "ok" : "unavailable";
  } catch {
    return "unavailable";
  }
}

export const fetchLive = (): Promise<HealthState> => probe("/health/live");
export const fetchReady = (): Promise<HealthState> => probe("/health/ready");
