// GENERATED — contract hash baec34e2419728e2806db1917d6efc86e3718862e2b438a7f03ac109ac971aa8. Do not edit; edit the schema and regenerate.

export interface BridgeEvent {
  readonly channel: string;
  readonly seq: number;
  readonly kind: "intent" | "fact";
  readonly durable: boolean;
  readonly ts: string;
  readonly payload: Record<string, unknown>;
}
