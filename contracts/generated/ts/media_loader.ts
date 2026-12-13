// GENERATED — contract hash a4ac95665cb8c90816d247ba0c0935cd691663c080f084d22114fde3f187b877. Do not edit; edit the schema and regenerate.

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
