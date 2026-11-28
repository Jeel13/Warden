export type HealthState = "checking" | "ok" | "unavailable";

export interface HealthStatus {
  live: HealthState;
  ready: HealthState;
}
