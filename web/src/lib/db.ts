import "server-only";
import postgres from "postgres";
import { env } from "./env";

const g = globalThis as unknown as { __sql?: postgres.Sql };

/** One pooled client per server instance. Every query that touches tenant data filters by tenant_id. */
export function db(): postgres.Sql {
  if (!g.__sql) {
    const url = env().DATABASE_URL;
    g.__sql = postgres(url, {
      max: 5,
      idle_timeout: 20,
      connect_timeout: 30,
      onnotice: () => {},
      ssl: /localhost|127\.0\.0\.1/.test(url) ? false : "require",
      transform: { undefined: null },
    });
  }
  return g.__sql;
}
