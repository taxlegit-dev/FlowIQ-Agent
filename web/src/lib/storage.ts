import "server-only";
import {
  CreateBucketCommand,
  DeleteObjectsCommand,
  GetObjectCommand,
  HeadBucketCommand,
  PutObjectCommand,
  S3Client,
} from "@aws-sdk/client-s3";
import { getSignedUrl } from "@aws-sdk/s3-request-presigner";
import { env } from "./env";

/** Transient storage for ENCRYPTED bundles only. Keys and plaintext never touch S3. Objects are deleted when a job ends
 *  (and a 1-day bucket lifecycle rule removes anything left behind). Supports MinIO for local dev and AWS S3 in prod. */
let client: S3Client | null = null;
const s3 = () =>
  (client ??= new S3Client({
    region: env().S3_REGION || "us-east-1",
    credentials: { accessKeyId: env().S3_ACCESS_KEY_ID, secretAccessKey: env().S3_SECRET_ACCESS_KEY },
    ...(env().S3_ENDPOINT
      ? {
          endpoint: env().S3_ENDPOINT,
          forcePathStyle: env().S3_FORCE_PATH_STYLE === "true" || Boolean(env().S3_ENDPOINT),
        }
      : {}),
  }));

export const bundleKey = (tenantId: string, jobId: string, dir: "in" | "out") => `${dir}/${tenantId}/${jobId}.bin`;

export const putUrl = (key: string, seconds = 3600) =>
  getSignedUrl(s3(), new PutObjectCommand({ Bucket: env().S3_BUCKET, Key: key, ContentType: "application/octet-stream" }), { expiresIn: seconds });

export const getUrl = (key: string, seconds = 900) =>
  getSignedUrl(s3(), new GetObjectCommand({ Bucket: env().S3_BUCKET, Key: key }), { expiresIn: seconds });

export async function removeObjects(keys: string[]) {
  if (!keys.length) return;
  await s3().send(new DeleteObjectsCommand({ Bucket: env().S3_BUCKET, Delete: { Objects: keys.map((Key) => ({ Key })), Quiet: true } }));
}

/** Ensures the storage bucket exists (primarily for local MinIO / S3 emulator). */
export async function ensureBucket() {
  const bucket = env().S3_BUCKET;
  try {
    await s3().send(new HeadBucketCommand({ Bucket: bucket }));
  } catch (err: unknown) {
    const status = (err as { $metadata?: { httpStatusCode?: number } })?.$metadata?.httpStatusCode;
    const name = (err as { name?: string })?.name;
    if (status === 404 || name === "NotFound" || name === "NoSuchBucket") {
      await s3().send(new CreateBucketCommand({ Bucket: bucket }));
    } else {
      throw err;
    }
  }
}
