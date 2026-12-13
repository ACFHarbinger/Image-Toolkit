// GENERATED — contract hash a7b74bb105d3ab2f3e703dfc3f8b8b6d26e7272037ecca6c0f9fd9d46d01f352. Do not edit; edit the schema and regenerate.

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
