// GENERATED — contract hash a7b74bb105d3ab2f3e703dfc3f8b8b6d26e7272037ecca6c0f9fd9d46d01f352. Do not edit; edit the schema and regenerate.

export interface AuthApplyProfileParams {
  readonly account: string;
  readonly profile: string;
}
export interface AuthApplyProfileResult {
  readonly success: boolean;
  readonly account: string;
  readonly profile: string;
  readonly message: string;
  readonly theme: "dark" | "light";
  readonly tab_configurations: Record<string, unknown>;
}
export interface AuthGuestParams {
  readonly username?: string | null;
}
export interface AuthGuestResult {
  readonly success: boolean;
  readonly account: string;
  readonly anonymous: boolean;
  readonly message: string;
}
export interface AuthLockParams {
  readonly account: string;
}
export interface AuthLockResult {
  readonly success: boolean;
  readonly account: string;
}
export interface AuthStatusParams {
  readonly account: string;
}
export interface AuthStatusResult {
  readonly unlocked: boolean;
  readonly account: string;
  readonly reason: string;
}
export interface AuthUnlockParams {
  readonly account: string;
  readonly password: string;
}
export interface AuthUnlockResult {
  readonly success: boolean;
  readonly account: string;
  readonly message: string;
  readonly profiles?: Array<string>;
  readonly credentials?: Array<string>;
}
