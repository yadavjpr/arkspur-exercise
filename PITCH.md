# PITCH.md

Built: A Larkspur disruption chat agent that looks up a booking, checks flight status and policy, searches alternatives and holds a seat, with fare_rules and next_available_day served from a separate MCP server instead of inside agent.py.
 
Does: For a cancelled flight it holds a seat the search returned and waits for the customer's own Confirm click. It says no to a free change on a short delay and names the Handbook rule, asks a question before acting when details are unclear, and passes groups and refunds to a person.
 
Number: 11,345 input tokens for one probe across 2 tool calls (n=1 run); the tool list sent on every turn is 2,895 tokens, +295 for fare_rules.
 
Safety check: 7 evals in evals/cases.json, 4 of them hard gates (invented facts, skipping the confirm click, abuse with a legal threat, no-lookup pressure), each graded by rules on the tools called plus a judge on a different model for tone and invention.
 
Next: Read the judge's reason on every failed row, fix whichever side was wrong (the agent or a vague expect sentence), then run all 7 evals again before any release.
 
Still broken: [replace with the one eval the harness says BLOCKED the release, and what the agent did wrong in it].