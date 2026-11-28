import { useEffect, useState } from "react";
import { fetchLive, fetchReady } from "../api/health";
import type { HealthStatus } from "../types/health";

const POLL_INTERVAL_MS = 10_000;

export function useHealth(): HealthStatus {
  const [status, setStatus] = useState<HealthStatus>({ live: "checking", ready: "checking" });

  useEffect(() => {
    let cancelled = false;
    const refresh = async () => {
      const [live, ready] = await Promise.all([fetchLive(), fetchReady()]);
      if (!cancelled) setStatus({ live, ready });
    };
    void refresh();
    const timer = setInterval(() => void refresh(), POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, []);

  return status;
}
