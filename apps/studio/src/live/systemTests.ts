import { useEffect, useState } from "react";
import type { SstCheck } from "../types/telemetry";
import { get, SIGNALS, type SstCase, type SstPanel } from "./sstTests";
import { useTelemetry } from "./telemetryStore";

/** A test of the whole data center, or of a battery with its converter and cells. Lasts minutes, not milliseconds. */
export interface SystemCase extends Omit<SstCase, "views" | "area"> {
  area: "plant" | "dcdc" | "jobs";
  panels: SstPanel[];
}
export interface SystemOverview {
  speeds: number[];
  signals: typeof SIGNALS;
  cases: SystemCase[];
}
export interface SystemResult {
  case: string;
  check: SstCheck[];
  alarms: [t: number, equipmentId: string, severity: string, message: string][];
  cols: Record<string, number[]>;
}

/** What a path gives now and whenever a system test changes. */
function useLoaded<T>(path: string | null): T | null {
  const revision = useTelemetry((f) => f?.system_tests?.revision);
  const [found, setFound] = useState<{ path: string; value: T | null } | null>(
    null,
  );
  useEffect(() => {
    if (!path) return;
    const abort = new AbortController();
    get<T>(path, abort.signal).then(
      (value) => setFound({ path, value }),
      () => abort.signal.aborted || setFound(null),
    );
    return () => abort.abort();
  }, [path, revision]);
  return found && found.path === path ? found.value : null;
}

export const useSystemOverview = () =>
  useLoaded<SystemOverview>("/api/system-tests");
export const useSystemResult = (id: string) =>
  useLoaded<SystemResult>(`/api/system-tests/${encodeURIComponent(id)}`);
