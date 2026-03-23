from fastapi import FastAPI
from .routes import router
from threading import Lock
from planexecutive.monitor.planmonitor import CausalLinkMonitor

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
        self.observe_state_update(update)

    def observe_event(self, event):
        self.lock.acquire()
        successp, conflicts = self.monitor.observe_event(event)
        self.lock.release()
        return successp, conflicts

    def get_active_links(self):
        """Get the current active links from the monitor"""
        self.lock.acquire()
        if self.monitor is None:
            active_links = []
            print('No monitor initialized yet. Returning empty active links.')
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


def create_app():
    """Create and configure the FastAPI application"""
    app = FastAPI()
    app.state.monitor_server = MonitorServer()
    app.include_router(router)
    return app


app = create_app()