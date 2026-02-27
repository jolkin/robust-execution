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

    def observe_state_update(self, update):
        self.lock.acquire()
        self.monitor.observe_state(update)
        self.lock.release()

    def observe_event(self, event):
        self.lock.acquire()
        self.monitor.observe_event(event)
        self.lock.release()

def create_app(self):
    app = FastAPI()
    app.include_router(router)
    app.state = MonitorServer()
    return app

app = create_app()