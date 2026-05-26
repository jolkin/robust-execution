import asyncio
import json
import logging
import os
from datetime import datetime, timezone

from contextlib import asynccontextmanager

import httpx
import websockets
from fastapi import FastAPI
from .routes import router
from threading import Lock
from planexecutive.monitor.planmonitor import CausalLinkMonitor

log = logging.getLogger("monitor.server")

TELEMETRY_WS_URL = os.environ.get("TELEMETRY_WS_URL", "ws://127.0.0.1:8002/ws")
VIOLATION_CALLBACK_URL = os.environ.get("VIOLATION_CALLBACK_URL", "")
PLAN_VIS_URL = os.environ.get("PLAN_VIS_URL", "")
RECONNECT_DELAY = float(os.environ.get("MONITOR_WS_RECONNECT_DELAY", "3.0"))
LINK_VERIFY_DELAY = float(os.environ.get("LINK_VERIFY_DELAY", "1.0"))


class MonitorServer:
    "This is the high level class that owns the monitor during execution"
    def __init__(self):
        self.monitor = None
        self.lock = Lock()
        self._callback_url = VIOLATION_CALLBACK_URL
        self._plan_vis_url = PLAN_VIS_URL

    def initialize_plan(self, plan, preserve_state: bool = False):
        """
        At the beginning of execution, initialize the plan we are monitoring.
        This acts as a preprocessing step for the monitor to associate each
        causal link with its respective start and end event.

        When ``preserve_state`` is True, the new monitor inherits the
        ``current_state`` assignments from the previous monitor (if any) so
        that mid-execution continuations (e.g. after a fault halts the mission)
        can re-plan without losing the observed world state.
        :param plan: Partially ordered plan to be executed
        :param preserve_state: Carry over assignments from the previous monitor
        :return: None
        """
        self.lock.acquire()
        try:
            log.info(
                "Initializing causal link monitor with plan '%s' (preserve_state=%s)",
                getattr(plan, 'name', '?'), preserve_state,
            )
            prior_assignments = None
            if preserve_state and self.monitor is not None:
                prior_assignments = dict(self.monitor.current_state.assignments)
                log.info("Carrying over %d state assignment(s) from previous monitor",
                         len(prior_assignments))

            self.monitor = CausalLinkMonitor(plan)

            if prior_assignments:
                # Copy over each prior Assignment into the new monitor's
                # CurrentState so subsequent link checks see the post-fault
                # world state instead of starting from a blank slate.
                self.monitor.current_state.assignments.update(prior_assignments)
        finally:
            self.lock.release()

    def initialize_full_plan(self, plan):
        """Alias for initialize_plan for API compatibility"""
        self.initialize_plan(plan)

    def observe_state_update(self, update):
        self.lock.acquire()
        successp, conflicts = self.monitor.observe_state(update)
        self.lock.release()
        return successp, conflicts

    def update_state(self, update):
        """Alias for observe_state_update for API compatibility"""
        return self.observe_state_update(update)

    def observe_event(self, event):
        self.lock.acquire()
        active_before = len(self.monitor.active_links)
        successp, conflicts = self.monitor.observe_event(event)
        links_activated = len(self.monitor.active_links) > active_before
        self.lock.release()
        if conflicts:
            log.warning("Event observation produced %d conflict(s): %s",
                        len(conflicts), [str(c) for c in conflicts])
        # When new causal links are activated, schedule a delayed verification
        # against the current world state.
        if links_activated:
            self._schedule_deferred_verification()
        return successp, conflicts

    def _schedule_deferred_verification(self):
        """Schedule a delayed check of active links against the current state."""
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            log.debug("No event loop available for deferred verification")
            return
        loop.create_task(self._deferred_link_verification())

    async def _deferred_link_verification(self):
        """Wait a short period then verify all active causal links against the
        current world state.  This catches violations shortly after link
        activation without waiting for an external state update."""
        await asyncio.sleep(LINK_VERIFY_DELAY)
        successp, conflicts = self.verify_active_links()
        if conflicts:
            await self.report_violations(conflicts, source="deferred-verification")
            # Build a synthetic update dict from the conflicting variables so
            # the plan visualization can highlight the violations.
            update = {}
            for c in conflicts:
                cond = c.link.condition
                update[cond.variable] = c.observed_value
            await self.report_to_plan_vis(update, successp, conflicts)

    def verify_active_links(self):
        """Check all active links against the current world state."""
        self.lock.acquire()
        if self.monitor is None:
            self.lock.release()
            return True, []
        successp, conflicts = self.monitor.verify_active_links()
        self.lock.release()
        if conflicts:
            log.warning("Deferred verification produced %d conflict(s): %s",
                        len(conflicts), [str(c) for c in conflicts])
        return successp, conflicts

    def get_active_links(self):
        """Get the current active links from the monitor"""
        self.lock.acquire()
        if self.monitor is None:
            active_links = []
            log.warning("No monitor initialized yet. Returning empty active links.")
        else:
            active_links = [str(link) for link in self.monitor.active_links]
        self.lock.release()
        return active_links

    def get_current_state(self):
        """Get the current state from the monitor as a JSON-serializable dict
        mapping variable names to their most recently observed values."""
        self.lock.acquire()
        try:
            if self.monitor is None or not hasattr(self.monitor, "current_state"):
                return {"assignments": {}}
            assignments = self.monitor.current_state.assignments
            return {
                "assignments": {
                    var: {"variable": a.variable, "value": a.value}
                    for var, a in assignments.items()
                }
            }
        finally:
            self.lock.release()

    async def report_violations(self, conflicts, source: str):
        """POST violation details to the configured callback URL."""
        if not self._callback_url or not conflicts:
            return
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "violations": [str(c) for c in conflicts],
        }
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.post(self._callback_url, json=payload)
                log.info("Reported %d violation(s) to callback (status=%s)",
                         len(conflicts), resp.status_code)
        except Exception as exc:
            log.warning("Failed to report violations to callback: %s", exc)

    async def report_to_plan_vis(self, update: dict, successp: bool, conflicts):
        """POST a state update (with any violations) to the plan visualization server."""
        if not self._plan_vis_url:
            return
        violation_details = []
        for c in conflicts:
            cond = c.link.condition
            violation_details.append({
                "variable": cond.variable,
                "expected": cond.value,
                "observed": c.observed_value,
                "causalLinkLabel": f"{cond.variable} = {cond.value}",
                "description": str(c),
            })
        payload = {
            "type": "state-update",
            "update": update,
            "success": successp,
            "violations": violation_details,
        }
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                await client.post(
                    f"{self._plan_vis_url}/monitor-event", json=payload)
        except Exception as exc:
            log.warning("Failed to report to plan vis: %s", exc)


def _event_name_to_timing(event_name: str) -> str:
    """Derive START or END timing from the event name itself.

    Kirk uppercase:  SCIENCE_START_18 → START,  SCIENCE_END_18 → END
    PDDL lowercase:  drive_1_start   → START,  drive_1_end    → END
    """
    import re
    m = re.match(r'^.+?_(START|END)_\d+$', event_name)
    if m:
        return m.group(1)
    if event_name.endswith("_start"):
        return "START"
    if event_name.endswith("_end"):
        return "END"
    return "END"


async def _telemetry_listener(monitor_server: MonitorServer):
    """Connect to the telemetry WebSocket and forward events to the monitor.

    Derives START/END timing from the event name (e.g. drive_1_start → START,
    drive_1_end → END) rather than from the telemetry message type.
    """
    while True:
        try:
            log.info("Connecting to telemetry WebSocket at %s", TELEMETRY_WS_URL)
            async with websockets.connect(TELEMETRY_WS_URL) as ws:
                log.info("Telemetry WebSocket connected")
                async for raw in ws:
                    try:
                        payload = json.loads(raw)
                    except json.JSONDecodeError:
                        log.debug("Ignoring non-JSON telemetry message")
                        continue

                    msg_type = payload.get("type")
                    data = payload.get("data", {})
                    event_name = data.get("event")

                    if not event_name:
                        continue

                    # Only process command and execution telemetry messages
                    if msg_type not in ("command", "execution"):
                        continue

                    timing = _event_name_to_timing(event_name)

                    if monitor_server.monitor is None:
                        log.debug("Monitor not yet initialized — skipping %s event for %s",
                                  timing, event_name)
                        continue

                    successp, conflicts = monitor_server.observe_event({
                        "action_name": event_name,
                        "timing": timing,
                    })
                    if conflicts:
                        await monitor_server.report_violations(
                            conflicts, source=f"event:{timing}:{event_name}")

        except (
            websockets.ConnectionClosed,
            ConnectionRefusedError,
            OSError,
        ) as exc:
            log.warning("Telemetry WebSocket disconnected (%s), retrying in %.1fs",
                        exc, RECONNECT_DELAY)
        except Exception as exc:
            log.error("Unexpected telemetry WebSocket error: %s", exc)
        await asyncio.sleep(RECONNECT_DELAY)


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_telemetry_listener(app.state.monitor_server))
    yield
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def create_app():
    """Create and configure the FastAPI application"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    app = FastAPI(lifespan=lifespan)
    app.state.monitor_server = MonitorServer()
    app.include_router(router)
    return app


app = create_app()
