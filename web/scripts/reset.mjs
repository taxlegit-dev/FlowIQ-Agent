// Resets database by wiping schema and re-applying db/schema.sql
import { readFileSync, existsSync } from "node:fs";
import { readFile } from "node:fs/promises";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import postgres from "postgres";

const __dirname = dirname(fileURLToPath(import.meta.url));

// Auto-load .env.local or .env
for (const filename of [".env.local", ".env"]) {
  const fullPath = resolve(__dirname, "..", filename);
  if (existsSync(fullPath)) {
    try {
      const text = readFileSync(fullPath, "utf8");
      for (const line of text.split("\n")) {
        const withoutComment = line.split(" #")[0].split(" //")[0].trim();
        if (!withoutComment || withoutComment.startsWith("#") || !withoutComment.includes("=")) continue;
        const [key, ...vals] = withoutComment.split("=");
        const k = key.trim();
        const v = vals.join("=").trim().replace(/^["']|["']$/g, "");
        if (k && !process.env[k]) {
          process.env[k] = v;
        }
      }
    } catch {}
  }
}

const url = process.env.DATABASE_URL;
if (!url) {
  console.error("DATABASE_URL is not set. Please set it in web/.env.local");
  process.exit(1);
}

const sql = postgres(url, { max: 1, onnotice: () => {}, ssl: url.includes("localhost") || url.includes("127.0.0.1") ? false : "require" });

try {
  console.log("Wiping database (dropping public schema)...");
  await sql.unsafe(`DROP SCHEMA public CASCADE; CREATE SCHEMA public;`);
  console.log("Re-applying schema...");
  await sql.unsafe(await readFile(new URL("../db/schema.sql", import.meta.url), "utf8"));
  console.log("Database reset successfully! All tables recreated clean.");
} catch (err) {
  console.error("Error resetting database:", err);
  process.exit(1);
} finally {
  await sql.end();
}
