// GENERATED — contract hash ba4a1b73ac92e72a50e06075637051607d9a1579549d5e72cfb2f294976507e5. Do not edit; edit the schema and regenerate.

export interface BridgeEvent {
  readonly channel: string;
  readonly seq: number;
  readonly kind: "intent" | "fact";
  readonly durable: boolean;
  readonly ts: string;
  readonly payload: Record<string, unknown>;
}
