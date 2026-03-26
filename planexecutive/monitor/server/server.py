import asyncio
import json
import logging
import os

from contextlib import asynccontextmanager

import websockets
from fastapi import FastAPI
from .routes import router
from threading import Lock
from planexecutive.monitor.planmonitor import CausalLinkMonitor

log = logging.getLogger("monitor.server")

TELEMETRY_WS_URL = os.environ.get("TELEMETRY_WS_URL", "ws://127.0.0.1:8002/ws")
RECONNECT_DELAY = float(os.environ.get("MONITOR_WS_RECONNECT_DELAY", "3.0"))


class MonitorServer:
    "This is the high level class that owns the monitor during execution"
    def __init__(self):
        self.monitor = None
        self.lock = Lock()

    def initialize_plan(self, plan):
        """
        At the beginning ofexecution, we need to initialize the plan we are monitoring
        This acts as a preprocessing step for the monitor to associate each causal link with its respective start and end event.
        NOTE: This is currently implemented for a non-receding horizon executive without mid-execution plan updates.
        :param plan: Partially ordered plan to be executed
        :return:None
        """
        self.lock.acquire()
        #TODO: Currently this is just initializing the causal monitor but that code right now does not do the expected preprocessing
        log.info("Initializing causal link monitor with plan '%s'", getattr(plan, 'name', '?'))
        self.monitor = CausalLinkMonitor(plan)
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
        successp, conflicts = self.monitor.observe_event(event)
        self.lock.release()
        if conflicts:
            log.warning("Event observation produced %d conflict(s): %s",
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
        """Get the current state from the monitor"""
        self.lock.acquire()
        if self.monitor is None:
            state = {}
        else:
            state = self.monitor.current_state.__dict__ if hasattr(self.monitor, 'current_state') else {}
        self.lock.release()
        return state


async def _telemetry_listener(monitor_server: MonitorServer):
    """Connect to the telemetry WebSocket and forward events to the monitor.

    Translates telemetry messages into observe_event calls:
      - "command" events (dispatcher dispatched an action) → timing "START"
      - "execution" events (action completed)              → timing "END"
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

                    if msg_type == "command":
                        timing = "START"
                    elif msg_type == "execution":
                        timing = "END"
                    else:
                        continue

                    if monitor_server.monitor is None:
                        log.debug("Monitor not yet initialized — skipping %s event for %s",
                                  timing, event_name)
                        continue

                    monitor_server.observe_event({
                        "action_name": event_name,
                        "timing": timing,
                    })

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
