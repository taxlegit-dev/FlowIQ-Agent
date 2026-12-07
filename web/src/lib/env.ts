import "server-only";
import { z } from "zod";

const secret = z.string().min(32, "must be at least 32 characters");
const schema = z.object({
  DATABASE_URL: z.string().url(),
  APP_URL: z.string().url().transform((u) => u.replace(/\/$/, "")),
  SESSION_SECRET: secret,
  APP_ENCRYPTION_KEY: z.string().refine((k) => Buffer.from(k, "base64").length === 32, "must be 32 bytes, base64"),
  CRON_SECRET: secret,
  ENGINE_URL: z.string().url().transform((u) => u.replace(/\/$/, "")),
  ENGINE_SHARED_SECRET: secret,
  S3_BUCKET: z.string().min(3),
  S3_REGION: z.string().min(1).default("us-east-1"),
  S3_ACCESS_KEY_ID: z.string().min(1),
  S3_SECRET_ACCESS_KEY: z.string().min(1),
  S3_ENDPOINT: z.string().optional().default(""),
  S3_FORCE_PATH_STYLE: z.enum(["true", "false"]).optional().default("false"),
  BREVO_API_KEY: z.string().default(""),
  BREVO_DEFAULT_SENDER_EMAIL: z.string().email().default("noreply@example.com"),
  BREVO_DEFAULT_SENDER_NAME: z.string().default("FlowIQ"),
  BREVO_INBOUND_DOMAIN: z.string().default(""),
  BREVO_INBOUND_SECRET: z.string().default(""),
  BREVO_EVENTS_SECRET: z.string().default(""),        // token on the delivery-events webhook URL (blank = BREVO_INBOUND_SECRET)
  SMARTPING_API_URL: z.string().default(""),
  SMARTPING_API_KEY: z.string().default(""),
  SMARTPING_CAMPAIGN: z.string().default(""),
  SMARTPING_DESTINATION_FORMAT: z.enum(["91XXXXXXXXXX", "10digit"]).default("91XXXXXXXXXX"),
  SIGNUP_ENABLED: z.enum(["true", "false"]).default("true"),
});

let cached: z.infer<typeof schema> | null = null;

/** Validated configuration. Fails loudly on first use if anything required is missing. */
export function env() {
  if (cached) return cached;
  const r = schema.safeParse(process.env);
  if (!r.success) {
    const bad = r.error.issues.map((i) => `${i.path.join(".")}: ${i.message}`).join("; ");
    throw new Error(`FlowIQ configuration error: ${bad}`);
  }
  cached = r.data;
  return cached;
}
