---
name: trax-mcp
description: Use the Trackinizer (trax) MCP to find prior work, manage issues, file research evidence, and inspect agent sessions or connected workspaces. Use when a user asks to look up or update Trackinizer records through MCP.
---

# Use the Trackinizer MCP

Use the connected Trackinizer server's advertised tool names and schemas. Inquiry references are UUIDs or `Kind#number`, such as `Issue#42`. Canvas UUIDs and job IDs use their own tool arguments. If the desired server or account is ambiguous, confirm the target before writing.

## Find the relevant work

- Use `search_inquiries` for a topic or error, and `list_inquiries` to browse a kind or filter by owner, status, labels, or priority. For example, pass `{"field":"owner","op":"is","value":"worker-a"}` as a list filter to recover that worker's assignments.
- Open the matching record with `get_inquiry`. Use `get_related_inquiries` for one-hop links by relation and direction. Use `list_changes` for the audit trail and pass its `next_after_id` back as `after_id` to page back.
- Use `search_sessions` for prior attempts and tool output. When the sessions group is available, use `get_session_records` for context around a hit. Pass the hit's part and an `after_idx` below its index to include the hit.

## Take or hand back an issue

- Use `next_issue` to preview available work. When asked to take work from the queue, use `claim_next_issue` with the intended owner so selection and assignment happen together.
- Use `assign_issue` for a specific issue. Pass its expected owner, or `null` for an unowned issue. Use `release_issue` to clear a claim and `transition_issue` to change lifecycle status. On a conflict, reread the issue and reconcile the new owner or status with the user's intent before retrying.
- Use `create_subissue` for a smaller piece of a broader issue. Use `add_issue_dependency` when one issue must finish before another can start.

## File results and evidence

- Use `file_issue_result` to create and link a Belief, completed Experiment, or CodeChange in one transaction. It leaves the issue's status and owner alone. Use `record_issue_output` when the result already exists.
- Record a Belief as a proposition, an Experiment as an observed outcome, and a CodeChange with the repository and full commit SHA. Use `get_belief_assessment` to distinguish the recorded judgement and confidence from derived confidence.
- Point evidence from the artifact to the claim. Use `favors` for contextual evidence and `proves` for load-bearing evidence. Positive valence supports the claim and negative valence contradicts it. Call `describe_schema` for valid edge types, direction, and annotations.
- For a timed-out creation, batch submission, claim, or message, reuse the original idempotency key for the same intended operation. Preserve each batch item's key across retries.

## Capabilities and reporting

The advertised tools follow the caller's effective Trackinizer role. Viewer tokens get read tools. Writer and admin tokens also get write tools, subject to the server's record permissions. Session messages and record pages use the `sessions` group, canvas tools use `workspaces`, and host and job inspection uses `operations`. A deployment also needs the corresponding API. Report a missing capability or permission when it blocks the requested operation.

Report the inquiry references and the changes the server confirmed. An empty message delivery list means no session accepted it.
