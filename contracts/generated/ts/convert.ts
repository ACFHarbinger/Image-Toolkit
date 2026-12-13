// GENERATED — contract hash baec34e2419728e2806db1917d6efc86e3718862e2b438a7f03ac109ac971aa8. Do not edit; edit the schema and regenerate.

export interface ConvertBatchParams {
  readonly input_dir: string;
  readonly output_dir: string;
  readonly output_format?: string;
  readonly input_formats?: Array<string>;
  readonly quality?: 95;
  readonly recursive?: boolean;
  readonly overwrite?: boolean;
  readonly paths?: Array<string>;
  readonly action?: "convert" | "resample" | "reencode";
  readonly width?: number;
  readonly height?: number;
  readonly algorithm?: "nearest" | "bilinear" | "bicubic" | "lanczos";
  readonly video_codec?: "h264" | "hevc" | "av1" | "vp9" | "copy";
  readonly audio_codec?: "aac" | "opus" | "mp3" | "flac" | "copy";
  readonly crf?: number;
}
export interface ConvertBatchResult {
  readonly job_id: string;
}
export interface ConvertListDirParams {
  readonly directory: string;
}
export interface ConvertListDirResult {
  readonly files: Array<string>;
  readonly error: string;
}
export interface ConvertParams {
  readonly input_path: string;
  readonly output_path: string;
  readonly output_format?: string;
  readonly quality?: 95;
  readonly overwrite?: boolean;
}
export interface ConvertResult {
  readonly input_path: string;
  readonly output_path: string;
  readonly success: boolean;
  readonly size_bytes?: number;
  readonly elapsed_seconds?: number;
  readonly error?: string | null;
}
export type ListResampleAlgorithmsParams = Record<string, unknown>;
export interface ListResampleAlgorithmsResult {
  readonly algorithms: Array<ResampleAlgorithm>;
  readonly weights_policy: WeightsPolicy;
}
export interface ResampleAlgorithm {
  readonly id: string;
  readonly content: string;
  readonly kind: string;
  readonly available: boolean;
  readonly reason: string;
  readonly containers?: Array<string>;
  readonly family?: string;
  readonly note?: string;
}
export type WeightsPolicy = "on_demand" | "prefetch_all" | "offline";
