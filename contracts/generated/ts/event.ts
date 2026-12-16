// GENERATED — contract hash a4ac95665cb8c90816d247ba0c0935cd691663c080f084d22114fde3f187b877. Do not edit; edit the schema and regenerate.

export interface BridgeEvent {
  readonly channel: string;
  readonly seq: number;
  readonly kind: "intent" | "fact";
  readonly durable: boolean;
  readonly ts: string;
  readonly payload: Record<string, unknown>;
}
