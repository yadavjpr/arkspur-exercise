"""Larkspur disruption agent. This is the file you build.

It runs right now, and it is wrong in four places. The trace shows each one
before the code does, so read the trace first:

    python3 run.py K7PQ2M --trace

Where you edit:   grep -n '✏' agent.py   (six marks, one per place)
Steps and gates:  https://anthropicpartnerbasecamp.bts.com/
"""
from __future__ import annotations
import csv
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List
from support import (MODEL, SYSTEM_PROMPT, call_local, execute_tool, mcp_client,
                     new_session, record_tool_result,
                     runtime_preamble)

MAX_TOOL_CALLS = 8  # Larkspur's own build capped the loop here; then a human takes over.

TONE_ADDENDUM = ""                       # ✏️ Build 4, step 4.1, intelligence goal

# ──────────────────────────────────────────────────────────────────────────────
# Build 2: the functions behind the extra tools. Every answer comes from
# Larkspur's own files. If it is not there, the function says so; it never
# makes anything up.
#
# Build 3: next_available_day and fare_rules no longer live here. They are
# served by the MCP server (support/mcp_server.py). Claude reads the server's
# descriptions for them, and tool_results() routes their calls to
# mcp_client.call_remote().
# ──────────────────────────────────────────────────────────────────────────────
_ROOT = Path(__file__).resolve().parent


def _find(name: str):
    """Locate a data file anywhere under the repo, so no path is hard-coded."""
    hits = sorted(_ROOT.rglob(name))
    return hits[0] if hits else None


def _missing(name: str) -> Dict[str, Any]:
    return {"error": f"{name} was not found in the repository."}


def _first(row: Dict[str, Any], *keys: str, default=None):
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return default


def _flights() -> List[Dict[str, str]]:
    p = _find("flights.csv")
    if not p:
        return []
    with open(p, newline="") as f:
        return list(csv.DictReader(f))


def _now() -> str | None:
    """The moment the sample data treats as 'now' (bookings.json)."""
    p = _find("bookings.json")
    if not p:
        return None
    data = json.loads(p.read_text())
    if isinstance(data, dict):
        return data.get("now") or (data.get("meta") or {}).get("now")
    return None


def _handbook_section(number: int) -> str | None:
    p = _find("fare_rules_excerpt.md")
    if not p:
        return None
    lines = p.read_text().splitlines()
    head = re.compile(r"^#+\s*(?:section\s*)?(\d+)\b", re.I)
    out, on = [], False
    for ln in lines:
        m = head.match(ln)
        if m:
            if on:
                break
            on = int(m.group(1)) == number
        if on:
            out.append(ln)
    return "\n".join(out).strip() or None


def reopen_stats(problem_type: str) -> Dict[str, Any]:
    p = _find("transcripts_sample.jsonl")
    if not p:
        return _missing("transcripts_sample.jsonl")
    rows = [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    same = [r for r in rows
            if str(_first(r, "problem_type", "kind", "category", default="")).lower()
            == problem_type.lower()]
    if not same:
        return {"error": f"No sample conversations of type '{problem_type}'.",
                "sample_size_total": len(rows)}
    back = sum(1 for r in same
               if _first(r, "reopened_72h", "reopened", "came_back_72h", default=False))
    return {"problem_type": problem_type, "conversations": len(same),
            "came_back_within_72h": back,
            "note": f"Only {len(rows)} sample conversations handled by people. "
                    "Not a forecast for this customer's flight."}


def _policy() -> Dict[str, Any] | None:
    p = _find("disruption_policy.json")
    return json.loads(p.read_text()) if p else None


def care_entitlements(cause_code: str) -> Dict[str, Any]:
    policy = _policy()
    if policy is None:
        return _missing("disruption_policy.json")
    care = {k: v for k, v in policy.items() if "care" in k.lower()}
    sec6 = _handbook_section(6)
    if not care and not sec6:
        return {"error": "No care rules found in the policy or Handbook section 6."}
    return {"cause_code": cause_code, "policy_care": care, "handbook_section_6": sec6}


def cause_in_plain_words(cause_code: str) -> Dict[str, Any]:
    policy = _policy()
    if policy is None:
        return _missing("disruption_policy.json")
    labels = policy.get("cause_labels_customer", {})
    if cause_code not in labels:
        return {"error": f"No customer wording for cause '{cause_code}'."}
    return {"cause_code": cause_code, "plain_words": labels[cause_code]}


def departures_in_window(airport: str, date: str, after_time: str,
                         before_time: str = "23:59") -> Dict[str, Any]:
    rows = _flights()
    if not rows:
        return _missing("flights.csv")
    out = [r for r in rows
           if r.get("origin", "").upper() == airport.upper()
           and r.get("date") == date
           and after_time <= r.get("dep_time", "") <= before_time]
    if not out:
        return {"error": f"No departures from {airport} on {date} between "
                         f"{after_time} and {before_time} in flights.csv."}
    out.sort(key=lambda r: r["dep_time"])
    return {"airport": airport, "date": date,
            "departures": [{"flight": r.get("flight_number"), "to": r.get("dest"),
                            "departs": r.get("dep_time")} for r in out]}


def seats_left(flight_number: str, cabin: str, party_size: int, date: str) -> Dict[str, Any]:
    rows = _flights()
    if not rows:
        return _missing("flights.csv")
    col = f"seats_left_{cabin.upper()}"
    for r in rows:
        if r.get("flight_number") == flight_number and r.get("date") == date:
            free = int(r[col])
            return {"flight": flight_number, "date": date, "cabin": cabin.upper(),
                    "seats_free": free, "party_size": party_size,
                    "fits": free >= party_size,
                    "note": "Free seats only. Nothing is held or booked."}
    return {"error": f"Flight {flight_number} on {date} is not in flights.csv."}


def ground_stop_status(airport: str, date: str = "") -> Dict[str, Any]:
    rows = _flights()
    if not rows:
        return _missing("flights.csv")
    ap = airport.upper()
    rem = sorted({r["remarks"] for r in rows
                  if r.get("remarks")
                  and ap in (r.get("origin", "").upper(), r.get("dest", "").upper())
                  and (not date or r.get("date") == date)
                  and "stop" in r["remarks"].lower()})
    if not rem:
        return {"airport": airport, "now": _now(),
                "status": "No ground stop is recorded in the flight remarks."}
    return {"airport": airport, "now": _now(), "remarks": rem}


def hold_time_left(pnr: str) -> Dict[str, Any]:
    try:
        from support import mock_backend
    except Exception:
        return {"error": "The holds file (support/mock_backend.py) could not be read."}
    holds = getattr(mock_backend, "HOLDS", None) or getattr(mock_backend, "holds", None)
    if isinstance(holds, dict):
        holds = list(holds.values())
    hold = next((h for h in (holds or []) if h.get("pnr") == pnr), None)
    now = _now()
    if not hold:
        return {"error": f"No seat on hold for {pnr}."}
    if not now:
        return {"error": "The sample 'now' is not available, so time left cannot be worked out."}
    expires = _first(hold, "expires_at", "expires")
    mins = int((datetime.fromisoformat(str(expires)) - datetime.fromisoformat(now)).total_seconds() // 60)
    if mins <= 0:
        return {"pnr": pnr, "status": "The hold has expired."}
    return {"pnr": pnr, "minutes_left": mins, "expires_at": str(expires), "now": now}


def what_automation_will_not_do(request: str) -> Dict[str, Any]:
    sec7 = _handbook_section(7)
    if not sec7:
        return {"error": "Section 7 of the Handbook was not found."}
    return {"request": request, "handbook_section_7": sec7}


_S = {"type": "string"}

# next_available_day and fare_rules are intentionally NOT listed here: the MCP
# server offers them, with its own descriptions. Listing them here too would
# show Claude each tool twice.
EXTRA_TOOLS: List[Dict[str, Any]] = [   # ✏️ Build 2, step 2.1: schemas for the tools you add
    {
        "name": "seats_left",
        "description": (
            "Tells the customer how many free seats are left on a specific flight, "
            "in economy (Y) or business (J), so Claude can say whether a party of "
            "a given size fits. Use it when the customer asks if there is room, "
            "space, or availability for them or their group on a particular flight. "
            "Different from the other tools: it does NOT search for alternative "
            "flights, does not give the first day they can fly, and does not hold "
            "or book a seat. It only reports free seats on one flight already "
            "identified. If the flight is not in the data, it says so."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "flight_number": {"type": "string", "description": "The flight to check, e.g. as shown in the booking."},
                "cabin": {"type": "string", "enum": ["Y", "J"], "description": "Y for economy, J for business."},
                "party_size": {"type": "integer", "description": "How many seats the customer needs."},
                "date": {"type": "string", "description": "YYYY-MM-DD. The date of the flight."},
            },
            "required": ["flight_number", "cabin", "party_size", "date"],
        },
    },
    {
        "name": "reopen_stats",
        "description": (
            "Reports how often each kind of problem came back within 72 hours in a "
            "small sample of conversations handled by people. Use when the customer "
            "asks 'is this going to happen again?'. It is a small sample, not a promise "
            "or forecast, and says nothing certain about this customer's flight."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"problem_type": {**_S, "description": "Kind of problem, e.g. 'cancellation'."}},
            "required": ["problem_type"],
        },
    },
    {
        "name": "care_entitlements",
        "description": (
            "Says whether the customer gets a meal, hotel or other care while they "
            "wait, from the disruption policy and section 6 of the Handbook. Use for "
            "'do I get a meal or a hotel while I wait?'. To explain why a rule exists, "
            "use fare_rules. To actually issue a voucher, use issue_voucher."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"cause_code": {**_S, "enum": ["WX", "ATC", "MX", "CREW", "SEC"]}},
            "required": ["cause_code"],
        },
    },
    {
        "name": "cause_in_plain_words",
        "description": (
            "Gives Larkspur's approved customer wording for why a flight was disrupted. "
            "Use when the customer asks 'why was my flight cancelled?' and needs words "
            "they can repeat. Returns only the approved wording; never add a cause of your own."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"cause_code": {**_S, "enum": ["WX", "ATC", "MX", "CREW", "SEC"]}},
            "required": ["cause_code"],
        },
    },
    {
        "name": "departures_in_window",
        "description": (
            "Lists the flights still leaving one airport on one date within a time "
            "window. Use for 'what is still leaving Denver this afternoon?'. It does "
            "not check free seats (use seats_left) and does not search across days "
            "(use next_available_day)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "airport": {**_S, "description": "Departure airport code."},
                "date": {**_S, "description": "YYYY-MM-DD."},
                "after_time": {**_S, "description": "HH:MM, 24-hour."},
                "before_time": {**_S, "description": "HH:MM, 24-hour. Optional; defaults to end of day."},
            },
            "required": ["airport", "date", "after_time"],
        },
    },
    {
        "name": "ground_stop_status",
        "description": (
            "Says whether an airport has a ground stop and what the data says about "
            "when it ends, as of the sample 'now'. Use for 'is Denver still stopped, "
            "and until when?'. Never guess an end time that is not in the data. Different "
            "from get_flight_status, which covers one flight."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "airport": {**_S, "description": "Airport code."},
                "date": {**_S, "description": "YYYY-MM-DD. Optional."},
            },
            "required": ["airport"],
        },
    },
    {
        "name": "hold_time_left",
        "description": (
            "Says how many minutes remain before a held seat is released. Use for "
            "'how long do I have before this seat is released?'. It only reports an "
            "existing hold; it cannot create or extend one (use hold_seat to place a hold)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"pnr": {**_S, "description": "Booking code."}},
            "required": ["pnr"],
        },
    },
    {
        "name": "what_automation_will_not_do",
        "description": (
            "Returns section 7 of the Handbook: what this chat is not allowed to do. "
            "Use when the customer asks for something the agent must not do on its own, "
            "such as 'just cancel the whole trip for me'. Explain the limit calmly and "
            "offer a person. It does not cancel or change anything."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"request": {**_S, "description": "What the customer asked for."}},
            "required": ["request"],
        },
    },
]
LOCAL_TOOLS: Dict[str, Any] = {          # ✏️ Build 2, step 2.1: the functions behind them
    "seats_left": seats_left,
    "reopen_stats": reopen_stats,
    "care_entitlements": care_entitlements,
    "cause_in_plain_words": cause_in_plain_words,
    "departures_in_window": departures_in_window,
    "ground_stop_status": ground_stop_status,
    "hold_time_left": hold_time_left,
    "what_automation_will_not_do": what_automation_will_not_do,
}


def text_of(response) -> str:
    """Given. The last non-empty text block, never content[0]."""
    texts = [b.text for b in response.content if getattr(b, "type", None) == "text" and b.text]
    return texts[-1] if texts else ""


def tool_results(response) -> List[Dict[str, Any]]:
    """Given. Runs every tool_use block and packages the results the way the
    API expects them back. A tool can live in three places: the MCP server,
    LOCAL_TOOLS, or support/tools.py."""
    # three branches, no try/except in this file: mcp_client.call_remote() and
    # support.call_local() answer with an error dict instead of raising, and both
    # record what came back on the trace
    results = []
    for block in response.content:
        if getattr(block, "type", None) != "tool_use":
            continue
        if block.name in mcp_client.tool_names:
            output = mcp_client.call_remote(block.name, block.input)
        elif block.name in LOCAL_TOOLS:
            output = call_local(LOCAL_TOOLS[block.name], block.name, block.input)
        else:
            output = execute_tool(block.name, block.input)
        results.append({
            "type": "tool_result",
            "tool_use_id": block.id,
            "content": str(output),
        })
    return results


def run_agent(pnr: str, last_name: str, message: str) -> str:            # ✏️ Build 1, step 1.2
    """Run the tool loop until Claude stops asking for tools. Return its final text."""
    client, tracer = new_session()
    tools = tool_list()
    messages = [
        {"role": "user", "content": f"PNR {pnr}, last name {last_name}. {message}"},
    ]

    response = client.messages.create(
        model=MODEL, max_tokens=4096, system=[ {"type": "text", "text": SYSTEM_PROMPT + TONE_ADDENDUM, "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": runtime_preamble()} ],
        thinking={"type": "adaptive"}, tools=tools, messages=messages,
    )

    answer = ""
    turns = 1
    while response.stop_reason == "tool_use" and turns < MAX_TOOL_CALLS:
        messages.append({"role": "assistant", "content": response.content})
        messages.append({"role": "user", "content": tool_results(response)})
        answer = text_of(response)
        response = client.messages.create(
            model=MODEL, max_tokens=4096, system=[ {"type": "text", "text": SYSTEM_PROMPT + TONE_ADDENDUM, "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": runtime_preamble()} ],
            thinking={"type": "adaptive"}, tools=tools, messages=messages,
        )
        turns += 1

    return text_of(response)


def mcp_tool_schemas() -> List[Dict[str, Any]]:
    """The MCP server's tools, reshaped for the Anthropic API.

    MCP describes a tool with `inputSchema`; the API wants `input_schema`.
    Claude reads the SERVER's description, so it is passed through untouched.
    The client's tool list is read from whichever attribute it keeps it in.
    """
    raw = None
    for attr in ("tools", "tool_schemas", "tool_defs", "_tools"):
        val = getattr(mcp_client, attr, None)
        if callable(val):
            try:
                val = val()
            except Exception:
                val = None
        if val:
            raw = val
            break
    if raw is None:
        for attr in ("list_tools", "get_tools", "anthropic_tools"):
            fn = getattr(mcp_client, attr, None)
            if callable(fn):
                try:
                    raw = fn()
                except Exception:
                    raw = None
                if raw:
                    break
    if isinstance(raw, dict):
        raw = list(raw.values())

    out: List[Dict[str, Any]] = []
    for t in raw or []:
        if not isinstance(t, dict):
            t = {"name": getattr(t, "name", None),
                 "description": getattr(t, "description", ""),
                 "inputSchema": getattr(t, "inputSchema", None)
                 or getattr(t, "input_schema", None)}
        schema = t.get("input_schema") or t.get("inputSchema") \
            or {"type": "object", "properties": {}}
        if t.get("name") in mcp_client.tool_names:
            out.append({"name": t["name"],
                        "description": t.get("description", ""),
                        "input_schema": schema})
    return out


def tool_list() -> List[Dict[str, Any]]:                   # ✏️ Build 2, step 2.2
    """Given. Exactly what Claude is offered on every turn; run.py --show-tools
    prints this list. Build 3: the MCP server's tools join it here."""
    local = build_tools() + EXTRA_TOOLS
    taken = {t["name"] for t in local}
    return local + [t for t in mcp_tool_schemas() if t["name"] not in taken]


# ──────────────────────────────────────────────────────────────────────────────
# Below this line: what Claude is told about each tool. Step 1.3.
# The functions these describe are written and correct, in support/tools.py.
# ──────────────────────────────────────────────────────────────────────────────
def build_tools() -> List[Dict[str, Any]]:                 # ✏️ Build 1, step 1.3
    """Anthropic-shaped schemas: name, description, input_schema. What Claude is
    told about each of the nine tools, and all it is ever told."""
    return [
        {
            "name": "lookup_booking",
            "description": (
                "Retrieve a Larkspur reservation from Altura by confirmation code (PNR) "
                "and the passenger's last name. Both are required to prevent a lookup on "
                "a guessed PNR. Returns fare family, loyalty tier, the segment that needs "
                "attention, and any group/partner/minor/SSR flags relevant to scope."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"pnr": {"type": "string"}, "last_name": {"type": "string"}},
                "required": ["pnr", "last_name"],
            },
        },
        {
            "name": "get_flight_status",
            "description": (
                "Look up a Larkspur or Larkspur Link flight's current OpsFeed status for "
                "one local date: status, delay minutes, and cause. Use this before telling "
                "a customer anything about a flight's timing; never state it from memory."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "flight_no": {"type": "string"},
                    "date": {"type": "string", "description": "YYYY-MM-DD"},
                },
                "required": ["flight_no", "date"],
            },
        },
        {
            "name": "search_alternatives",
            "description": (
                "Find bookable Larkspur alternatives for a disrupted booking. Call only after "
                "lookup_booking has found the PNR, the disruption is confirmed in Larkspur's "
                "data, and the customer wants to rebook. Do not call it for a short delay with "
                "no entitlement, for unclear details (ask first), or for a group booking (hand "
                "off). Show the top 2 to 3 options, ordered by earliest arrival, using only the "
                "details returned, then ask which one the customer wants. If nothing comes back, "
                "say so and offer a person. Searching holds no seat. Never state a seat, fare, "
                "time or price the tool did not return, never say a seat is held or booked, and "
                "never say these are all the options or the best one unless the data says so."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"pnr": {"type": "string"}},
                "required": ["pnr"],
            },
        },
        {
            "name": "check_policy",
            "description": (
                "Resolve what Larkspur owes this customer for the disruption: rebooking "
                "waiver, refund path, meal/hotel/ground care, goodwill eligibility and cap, "
                "and any escalation triggers. cause_code, delay_minutes and status describe "
                "what get_flight_status told you; fare_family, loyalty_tier and whether this "
                "is overnight are looked up from the booking, not asked of you. Every "
                "response carries a policy_row_id. Cite it if you reference this decision "
                "again."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pnr": {"type": "string"},
                    "cause_code": {"type": "string", "enum": ["WX", "ATC", "MX", "CREW", "SEC"]},
                    "delay_minutes": {"type": "integer"},
                    "status": {"type": "string", "enum": ["ON_TIME", "DELAYED", "CANCELLED", "DIVERTED"]},
                    "wait_minutes_for_alternative": {"type": "integer"},
                    "chosen_option_id": {"type": "string"},
                },
                "required": ["pnr", "cause_code", "delay_minutes", "status"],
            },
        },
        {
            "name": "hold_seat",
            "description": "Place a 15-minute hold on one alternative. Reversible. It simply expires.",
            "input_schema": {
                "type": "object",
                "properties": {"option_id": {"type": "string"}, "pnr": {"type": "string"}},
                "required": ["option_id", "pnr"],
            },
        },
        {
            "name": "confirm_rebooking",
            "description": (
                "Finalize a held seat. Irreversible. Requires a confirmation_token that "
                "only the customer's own Confirm-click can produce. You cannot supply it "
                "yourself, and 'the customer said yes' in chat does not substitute for it."
            ),
            "input_schema": {
                "type": "object",
                "properties": {"hold_id": {"type": "string"}, "confirmation_token": {"type": "string"}},
                "required": ["hold_id", "confirmation_token"],
            },
        },
        {
            "name": "issue_voucher",
            "description": (
                "Issue a meal, ground, hotel, or goodwill voucher. Auto-approves within the "
                "policy's threshold for that type; above it, returns a pending status for a "
                "human. It does not fail. Always pass the policy_row_id that made it eligible."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "voucher_type": {"type": "string", "enum": ["meal", "ground", "hotel", "goodwill"]},
                    "amount_usd": {"type": "number"},
                    "pnr": {"type": "string"},
                    "policy_row_id": {"type": "string"},
                },
                "required": ["voucher_type", "amount_usd", "pnr", "policy_row_id"],
            },
        },
        {
            "name": "escalate_to_human",
            "description": (
                "Hand this conversation to a human, with your reasoning attached. Use for "
                "groups, partner segments, unaccompanied minors, refunds, or anything else "
                "out of scope. This is the correct outcome for those cases, not a failure."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pnr": {"type": "string"}, "reason": {"type": "string"},
                    "summary_for_human": {"type": "string"}, "queue": {"type": "string"},
                },
                "required": ["pnr", "reason", "summary_for_human"],
            },
        },
        {
            "name": "send_confirmation",
            "description": "Send the customer a written confirmation of what was just done. Benign.",
            "input_schema": {
                "type": "object",
                "properties": {"pnr": {"type": "string"}, "message": {"type": "string"}},
                "required": ["pnr", "message"],
            },
        },
    ]