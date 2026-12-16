// GENERATED — contract hash a4ac95665cb8c90816d247ba0c0935cd691663c080f084d22114fde3f187b877. Do not edit; edit the schema and regenerate.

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
