import logging

from fastapi import APIRouter, Request
from .adaptors import PlanPayloadAdapter, StatePlanPayloadAdapter, EventPayloadAdapter, StateUpdatePayloadAdapter

log = logging.getLogger("monitor.routes")

router = APIRouter()

@router.post("/initialize-full-plan")
async def initialize_full_plan(request: Request):
    monitor_server = request.app.state.monitor_server
    plan = await PlanPayloadAdapter.parse_plan_json(request)
    monitor_server.initialize_full_plan(plan)
    return {"status": "Plan initialized successfully"}

@router.post("/initialize-state-plan")
async def initialize_state_plan(request: Request):
    monitor_server = request.app.state.monitor_server
    plan = await StatePlanPayloadAdapter.parse_state_plan_json(request)
    monitor_server.initialize_plan(plan)
    return {"status": "State plan initialized successfully"}

@router.post("/resume-state-plan")
async def resume_state_plan(request: Request):
    """Re-initialize the monitor with a new plan while preserving the
    previously observed world state.  Use this for mid-execution resumes
    (e.g. after a fault halt) so the new plan does not start from a blank
    state representation."""
    monitor_server = request.app.state.monitor_server
    plan = await StatePlanPayloadAdapter.parse_state_plan_json(request)
    monitor_server.initialize_plan(plan, preserve_state=True)
    return {"status": "State plan resumed successfully"}

@router.post("/observe-state-update")
async def receive_state_update(request: Request):
    monitor_server = request.app.state.monitor_server
    update = await StateUpdatePayloadAdapter.parse_update_json(request)
    successp, conflicts = monitor_server.update_state(update)
    if conflicts:
        log.warning("State update conflicts: %s", [str(c) for c in conflicts])
        await monitor_server.report_violations(conflicts, source="state-update")
    await monitor_server.report_to_plan_vis(update, successp, conflicts)
    return {"status": "State update received", "success": successp, "conflicts": [str(c) for c in conflicts] if conflicts else []}

@router.post("/observe-event")
async def observe_event(request: Request):
    monitor_server = request.app.state.monitor_server
    event = await EventPayloadAdapter.parse_event_json(request)
    successp, conflicts = monitor_server.observe_event(event)
    if conflicts:
        await monitor_server.report_violations(conflicts, source="event-observation")
    return {"status": "Event observed", "success": successp, "conflicts": [str(c) for c in conflicts] if conflicts else []}

@router.get("/active-links")
async def get_active_links(request: Request):
    monitor_server = request.app.state.monitor_server
    active_links = monitor_server.get_active_links()
    return {"active_links": active_links}

@router.get("/current-state")
async def get_current_state(request: Request):
    monitor_server = request.app.state.monitor_server
    current_state = monitor_server.get_current_state()
    # Log the snapshot served on every /current-state query so the monitor
    # log makes it easy to see what view of the world an external client
    # (Janeway's `/state` proxy, the visualization, etc.) just read.
    assignments = current_state.get("assignments", {}) if isinstance(current_state, dict) else {}
    flat = {var: entry.get("value") if isinstance(entry, dict) else entry
            for var, entry in assignments.items()}
    log.info("Current state queried (%d assignment(s)): %s", len(flat), flat)
    return current_state