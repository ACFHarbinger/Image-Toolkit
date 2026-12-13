// GENERATED — contract hash a7b74bb105d3ab2f3e703dfc3f8b8b6d26e7272037ecca6c0f9fd9d46d01f352. Do not edit; edit the schema and regenerate.

export interface MediaFetchParams {
  readonly url: string;
  readonly destination: string;
}
export interface MediaFetchResult {
  readonly success: boolean;
  readonly url: string;
  readonly destination_path: string;
  readonly bytes_downloaded: number;
  readonly elapsed_seconds: number;
  readonly error?: string | null;
}
export interface MediaPlanParams {
  readonly url: string;
  readonly destination: string;
}
export interface MediaPlanResult {
  readonly accepted: boolean;
  readonly downloaded: false;
  readonly url: string;
  readonly destination: string;
  readonly reason: string;
}
