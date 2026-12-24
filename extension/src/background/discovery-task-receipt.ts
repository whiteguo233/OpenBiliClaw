/** One leased, read-only terminal result per source. Never queues native saves. */
import { apiUrl } from "../shared/backend-endpoint.ts";
import { authenticatedFetch } from "../shared/auth.ts";

interface PendingReceipt {
  endpoint: string;
  expiresAt: number;
  result: Record<string, unknown>;
}

export function createDiscoveryReceipt(source: "zhihu" | "reddit") {
  const key = `obc-discovery-receipt:${source}`;
  let pending: PendingReceipt | undefined;
  const storage = () => typeof chrome === "undefined" ? undefined : chrome.storage?.session;
  const endpoint = () => apiUrl(`/sources/${source}/task-result`);

  async function drop() {
    await storage()?.remove(key);
    pending = undefined;
  }

  async function flush(): Promise<boolean> {
    try {
      pending ??= (await storage()?.get(key))?.[key] as PendingReceipt | undefined;
      if (!pending) return true;
      if (pending.endpoint !== await endpoint() || pending.expiresAt <= Date.now()) {
        await drop();
        return true;
      }
      const response = await authenticatedFetch(pending.endpoint, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(pending.result),
        signal: AbortSignal.timeout(10_000),
      });
      // An expired/superseded claim is an explicit terminal rejection. 5xx,
      // disconnects and authentication failures retain the payload for retry.
      if (response.ok || response.status === 409 || response.status === 422) {
        await drop();
        return true;
      }
    } catch {
      // A storage/transport error is not evidence of acknowledgement.
    }
    return false;
  }

  async function deliver(
    result: Record<string, unknown>, claimToken?: string, receiptUrl?: string,
  ): Promise<boolean> {
    if (!claimToken) {
      try {
        await authenticatedFetch(await endpoint(), {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify(result),
        });
      } catch {
        // Unfenced/legacy callbacks remain one-shot. Do not replay against
        // backends that cannot distinguish two owners of the same task.
      }
      return true;
    }
    const target = receiptUrl ?? await endpoint();
    pending = { endpoint: target, expiresAt: Date.now() + 15 * 60_000,
      result: { ...result, claim_token: claimToken } };
    try {
      await storage()?.set({ [key]: pending });
    } catch {
      // While this worker survives, keep our in-memory copy and try delivery.
    }
    return flush();
  }

  return { flush, deliver };
}
