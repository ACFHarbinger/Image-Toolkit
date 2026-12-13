// GENERATED — contract hash ba4a1b73ac92e72a50e06075637051607d9a1579549d5e72cfb2f294976507e5. Do not edit; edit the schema and regenerate.

export interface StitchCanvasParams {
  readonly input_dir: string;
  readonly preset?: string | null;
}
export interface StitchCanvasResult {
  readonly success: boolean;
  readonly width?: number;
  readonly height?: number;
  readonly num_frames: number;
  readonly frames?: Array<string>;
  readonly elapsed_seconds: number;
  readonly error?: string | null;
}
export interface StitchRunParams {
  readonly input_dir: string;
  readonly output_path?: string | null;
  readonly preset?: string | null;
  readonly blend_mode?: string | null;
}
export interface StitchRunResult {
  readonly success: boolean;
  readonly output_path?: string | null;
  readonly canvas_width?: number | null;
  readonly canvas_height?: number | null;
  readonly frames_processed: number;
  readonly elapsed_seconds: number;
  readonly error?: string | null;
}
export interface StitchStatusParams {
  readonly route: string;
}
export interface StitchStatusResult {
  readonly route: string;
  readonly started: boolean;
  readonly reason: string;
  readonly panel?: string | null;
  readonly stage?: string | null;
  readonly canvas_width?: number | null;
  readonly canvas_height?: number | null;
  readonly frames_count?: number | null;
}
