// GENERATED — contract hash ba4a1b73ac92e72a50e06075637051607d9a1579549d5e72cfb2f294976507e5. Do not edit; edit the schema and regenerate.

export interface DriveSyncExecuteParams {
  readonly provider: "google_drive" | "dropbox" | "onedrive";
  readonly paths: Array<string>;
  readonly remote_folder?: string;
  readonly dry_run?: boolean;
}
export interface DriveSyncExecuteResult {
  readonly success: boolean;
  readonly provider: "google_drive" | "dropbox" | "onedrive";
  readonly synced_count: number;
  readonly elapsed_seconds: number;
  readonly errors: Array<string>;
}
export interface DriveSyncPlanParams {
  readonly provider: "google_drive" | "dropbox" | "onedrive";
  readonly paths: Array<string>;
}
export interface DriveSyncPlanResult {
  readonly submitted: false;
  readonly provider: "google_drive" | "dropbox" | "onedrive";
  readonly count: number;
  readonly reason: string;
}
