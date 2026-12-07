import postgres from './web/node_modules/postgres/src/index.js';
import crypto from 'node:crypto';

const sql = postgres('postgresql://postgres:123456@127.0.0.1:5432/aiagent');

async function main() {
  const [j] = await sql`select * from jobs where id = '617c0529-535f-4a48-901c-227599c94781'`;
  console.log('Job:', j.id, j.status, 'attempts:', j.attempts);
  console.log('Error currently:', j.error);
}

main().catch(console.error).finally(() => sql.end());

