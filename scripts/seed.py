from __future__ import annotations

import asyncio
import json
from pathlib import Path

import asyncpg

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "data" / "service_state.json"


async def main() -> None:
    if not DATA_FILE.exists():
        raise SystemExit("data/service_state.json not found. Run: make import-data SOURCE=../mlops-hw-3-base")
    state = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    import os
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=2)
    async with pool.acquire() as conn:
        async with conn.transaction():
            for item in state.get("identities", []):
                await conn.execute(
                    """INSERT INTO identities(user_id, tenant_id, role) VALUES($1,$2,$3)
                       ON CONFLICT(user_id) DO UPDATE SET tenant_id=EXCLUDED.tenant_id, role=EXCLUDED.role""",
                    item["user_id"], item["tenant_id"], item["role"],
                )
            for item in state.get("accounts", []):
                await conn.execute(
                    """INSERT INTO accounts(tenant_id,name,plan,region,storage_used_gib,storage_limit_gib)
                       VALUES($1,$2,$3,$4,$5,$6)
                       ON CONFLICT(tenant_id) DO UPDATE SET name=EXCLUDED.name, plan=EXCLUDED.plan,
                       region=EXCLUDED.region, storage_used_gib=EXCLUDED.storage_used_gib,
                       storage_limit_gib=EXCLUDED.storage_limit_gib""",
                    item["tenant_id"], item["name"], item["plan"], item["region"],
                    item["storage_used_gib"], item["storage_limit_gib"],
                )
            for item in state.get("service_statuses", []):
                await conn.execute(
                    """INSERT INTO service_statuses(service_id,region,status,incident_id,description)
                       VALUES($1,$2,$3,$4,$5)
                       ON CONFLICT(service_id,region) DO UPDATE SET status=EXCLUDED.status,
                       incident_id=EXCLUDED.incident_id, description=EXCLUDED.description""",
                    item["service_id"], item["region"], item["status"], item.get("incident_id"), item["description"],
                )
            # Seed initial tickets only once. Re-running seed never overwrites new tickets.
            for item in state.get("tickets", []):
                await conn.execute(
                    """INSERT INTO tickets(ticket_id,user_id,tenant_id,service_id,subject,description,priority,status)
                       VALUES($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT(ticket_id) DO NOTHING""",
                    item["ticket_id"], item["user_id"], item["tenant_id"], item["service_id"],
                    item["subject"], item["description"], item["priority"], item["status"],
                )
    await pool.close()
    print("Seed completed: fixture rows upserted; existing/new tickets preserved.")


if __name__ == "__main__":
    asyncio.run(main())
