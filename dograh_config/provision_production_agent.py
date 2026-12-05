"""Provision production Shashvat Diamond & Gold workflow + tools into Dograh Postgres."""

import asyncio
import json
from pathlib import Path
import sys

from sqlalchemy import select

from api.db import db_client
from api.db.models import UserModel

CONFIG_PATH = Path("/tmp/shashvat_diamond_workflow.json")


async def provision_all_orgs() -> None:
    if not CONFIG_PATH.exists():
        print(f"Missing workflow config at {CONFIG_PATH}", file=sys.stderr)
        sys.exit(1)

    spec = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    async with db_client.async_session() as session:
        users = (await session.execute(select(UserModel))).scalars().all()

    seen_orgs: set[int] = set()
    summary = []

    for user in users:
        org_id = user.selected_organization_id or 1
        if org_id in seen_orgs:
            continue
        seen_orgs.add(org_id)

        existing_tools = await db_client.get_tools_for_organization(org_id)
        tool_map = {
            t.name: t.tool_uuid
            for t in existing_tools
            if getattr(t, "status", "active") == "active"
        }
        ordered_uuids: list[str] = []

        for tool_def in spec["tools"]:
            name = tool_def["name"]
            definition = {
                "schema_version": 1,
                "type": tool_def["type"],
                "config": tool_def["config"],
            }
            if name in tool_map:
                updated = await db_client.update_tool(
                    tool_map[name],
                    org_id,
                    name=name,
                    description=tool_def["description"],
                    definition=definition,
                )
                ordered_uuids.append(str(updated.tool_uuid))
            else:
                created = await db_client.create_tool(
                    organization_id=org_id,
                    user_id=user.id,
                    name=name,
                    description=tool_def["description"],
                    category=tool_def["type"],
                    definition=definition,
                )
                ordered_uuids.append(str(created.tool_uuid))

        wf_def = json.loads(json.dumps(spec["workflow_definition"]))
        for node in wf_def["nodes"]:
            if node["id"] in {"start_1", "agent_1"}:
                node["data"]["tool_uuids"] = ordered_uuids

        workflows = await db_client.get_all_workflows(organization_id=org_id)
        target_wf = next((w for w in workflows if w.name == spec["workflow_name"]), None)
        if target_wf is None:
            target_wf = await db_client.create_workflow(
                name=spec["workflow_name"],
                workflow_definition=wf_def,
                user_id=user.id,
                organization_id=org_id,
                created_via="api",
            )
        else:
            await db_client.save_workflow_draft(
                target_wf.id,
                workflow_definition=wf_def,
                workflow_name=spec["workflow_name"],
            )
            await db_client.publish_workflow_draft(
                target_wf.id,
                version_name="v2-diamond-sheets-exotel",
                change_description="Live Google Sheets diamond pricing, GST guardrails, Exotel transfer & Call_Logs webhook.",
            )

        summary.append(
            {
                "organization_id": org_id,
                "workflow_id": target_wf.id,
                "workflow_name": spec["workflow_name"],
                "tool_uuids": ordered_uuids,
            }
        )

    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    asyncio.run(provision_all_orgs())
