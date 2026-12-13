// GENERATED — contract hash baec34e2419728e2806db1917d6efc86e3718862e2b438a7f03ac109ac971aa8. Do not edit; edit the schema and regenerate.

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
