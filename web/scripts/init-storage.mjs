// Initializes S3/MinIO bucket (idempotent). Usage: npm run storage:init
import { readFileSync, existsSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { S3Client, HeadBucketCommand, CreateBucketCommand } from "@aws-sdk/client-s3";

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

const endpoint = process.env.S3_ENDPOINT;
const bucket = process.env.S3_BUCKET || "flowiq-transfer";
const region = process.env.S3_REGION || "us-east-1";
const accessKeyId = process.env.S3_ACCESS_KEY_ID || "minioadmin";
const secretAccessKey = process.env.S3_SECRET_ACCESS_KEY || "minioadmin";

console.log(`Connecting to storage provider at: ${endpoint || "AWS default"} (Bucket: ${bucket})`);

const s3 = new S3Client({
  region,
  credentials: { accessKeyId, secretAccessKey },
  ...(endpoint ? { endpoint, forcePathStyle: true } : {}),
});

try {
  await s3.send(new HeadBucketCommand({ Bucket: bucket }));
  console.log(`✓ Bucket '${bucket}' exists and is accessible.`);
} catch (err) {
  try {
    await s3.send(new CreateBucketCommand({ Bucket: bucket }));
    console.log(`✓ Bucket '${bucket}' created successfully.`);
  } catch (createErr) {
    console.error(`✗ Failed to create or access bucket '${bucket}':`, createErr.message);
    if (!endpoint) {
      console.error("\nTip: To use local MinIO, ensure S3_ENDPOINT=http://127.0.0.1:9000 is set in web/.env.local");
    }
    process.exit(1);
  }
}
