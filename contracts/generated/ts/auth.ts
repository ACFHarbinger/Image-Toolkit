// GENERATED — contract hash 8ea627e619bbf155be50c67f74ebee4ec3925303992afd807b6b44182cccfa91. Do not edit; edit the schema and regenerate.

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
