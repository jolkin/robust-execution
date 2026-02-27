from fastapi import APIRouter, Request
from .adaptors import PlanPayloadAdapter, EventPayloadAdapter, StateUpdatePayloadAdapter
import time

router = APIRouter()

@router.post("/initialize-full-plan")
async def initialize_full_plan(request: Request):
    monitor_server = request.state.monitor_server
    plan = await PlanPayloadAdapter.parse_plan_json(request)
    monitor_server.initialize_full_plan(plan)

@router.post("/observe-state-update")
async def receive_state_update(request: Request):
    monitor_server = request.state.monitor_server
    update = await StateUpdatePayloadAdapter.parse_update_json(request)
    monitor_server.update_state(update)

@router.post("/observe-event")
async def observe_event(request: Request):
    monitor_server = request.state.monitor_server
    event = await EventPayloadAdapter.parse_event_json(request)
    monitor_server.observe_event(event)