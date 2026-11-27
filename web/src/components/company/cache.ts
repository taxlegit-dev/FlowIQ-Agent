/** Data read from a company's PC, kept while the browser tab is open and read again only when that company changed
 *  (its change counter moved: a run step, a send, a reply, a delivery status, a decision or a rules save). */
type Entry<T> = { version: number | null; data: T };
const STORE = new Map<string, Entry<unknown>>();

/** The kept copy, or undefined when it must be read again. A copy made before the page knew the counter is adopted. */
export function cached<T>(key: string, version: number | null): T | undefined {
  const e = STORE.get(key) as Entry<T> | undefined;
  if (!e) return undefined;
  if (version === null || e.version === null) { if (version !== null) e.version = version; return e.data; }
  return e.version === version ? e.data : undefined;
}

export function keep<T>(key: string, version: number | null, data: T): void {
  STORE.set(key, { version, data });
}
