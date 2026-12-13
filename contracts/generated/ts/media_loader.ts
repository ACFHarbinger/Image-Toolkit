// GENERATED — contract hash ba4a1b73ac92e72a50e06075637051607d9a1579549d5e72cfb2f294976507e5. Do not edit; edit the schema and regenerate.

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
