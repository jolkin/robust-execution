import pytest
from fastapi.testclient import TestClient
import json
import sys
from pathlib import Path
import pickle
import base64

# Add the workspace root to the path
workspace_root = Path(__file__).parent.parent
sys.path.insert(0, str(workspace_root))

from planexecutive.monitor.server.server import create_app
from planlibrary import PlanLibrary


def spin_up_server():
    """
    Start up the monitor server using TestClient and return it.
    This allows us to test the server endpoints without needing a separate process.
    """
    app = create_app()
    client = TestClient(app)
    return client


def check_action_start():
    """
    Send a request to the server to observe an action start event.
    Verify that the monitor updates its active links correctly by:
    1. Loading a plan
    2. Initializing the monitor with the plan
    3. Observing an action start event
    4. Verifying the active links are updated
    """
    # Get the test client
    client = spin_up_server()
    
    # Load a simple test plan
    library = PlanLibrary(scenario_directory_name=str(workspace_root / "examples"), trace=False)
    with open(workspace_root / "examples/hello_plan.txt", 'r') as f:
        plan = library.readplan("hello_plan.txt")
        
        # Send request to initialize the plan
        response = client.post("/initialize-full-plan", json=f.read())
        assert response.status_code == 200, f"Failed to initialize plan: {response.text}"
        
        # Get initial active links (should be 0+ since we just initialized)
        response = client.get("/active-links")
        assert response.status_code == 200, f"Failed to get active links: {response.text}"
        initial_active_links = response.json()
        assert "active_links" in initial_active_links
        print(f"Initial active links: {initial_active_links['active_links']}")
        
        # Observe start event
        event = {"action_name": "start", "timing": "START"}
        response = client.post("/observe-event", json=event)
        assert response.status_code == 200, f"Failed to observe action start: {response.text}"
        event = {"action_name": "start", "timing": "END"}
        response = client.post("/observe-event", json=event)
        assert response.status_code == 200, f"Failed to observe action start: {response.text}"

        # Observe the first action starting
        event = {"action_name": plan.action_sequence[0].operator, "timing": "START"}
        response = client.post("/observe-event", json=event)
        assert response.status_code == 200, f"Failed to observe action start: {response.text}"
        
        # Observe the first finishing starting
        event = {"action_name": plan.action_sequence[0].operator, "timing": "END"}
        response = client.post("/observe-event", json=event)
        assert response.status_code == 200, f"Failed to observe action start: {response.text}"
        assert response.json().get("success") == True, f"Action start should succeed: {response.text}"
        assert response.json().get("conflicts") == [], f"Action start should have no conflicts: {response.text}"
        
        # The monitor should have updated based on the action Ending
        response = client.get("/active-links")
        active_links = response.json()
        assert isinstance(active_links, dict), "Active links response should be a dict"
        assert "active_links" in active_links, "Response should contain 'active_links' key"
        print(f"Action start test passed. Active links after event: {active_links['active_links']}")


def check_state_update():
    """
    Send a request to the server to observe a state update.
    Verify that the monitor reflects state changes correctly by:
    1. Loading a plan
    2. Initializing the monitor with the plan
    3. Observing an action start
    4. Observing a state update
    5. Verifying the monitor reflects the state change
    """
    # Get the test client
    client = spin_up_server()
    
    # Load a simple test plan
    library = PlanLibrary(scenario_directory_name=str(workspace_root / "examples"), trace=False)
    with open(workspace_root / "examples/hello_plan.txt", 'r') as f:
        plan = library.readplan("hello_plan.txt")
        plan_json = f.read()
        
        # Send request to initialize the plan
        response = client.post("/initialize-full-plan", json=plan_json)
        assert response.status_code == 200, f"Failed to initialize plan: {response.text}"
        
        # Get initial active links
        response = client.get("/active-links")
        assert response.status_code == 200, f"Failed to get active links: {response.text}"
        initial_active_links = response.json()
        assert "active_links" in initial_active_links
        print(f"Initial active links: {initial_active_links['active_links']}")
        
        # Observe the first action starting
        event = {"action_name": plan.action_sequence[0].operator, "timing": "START"}
        response = client.post("/observe-event", json=event)
        assert response.status_code == 200, f"Failed to observe action start: {response.text}"

        # Observe the first action starting
        event = {"action_name": plan.action_sequence[0].operator, "timing": "END"}
        response = client.post("/observe-event", json=event)
        assert response.status_code == 200, f"Failed to observe action start: {response.text}"
        
        # Get new active links
        response = client.get("/active-links")
        assert response.status_code == 200, f"Failed to get active links: {response.text}"
        initial_active_links = response.json()
        assert "active_links" in initial_active_links
        print(f"New active links: {initial_active_links['active_links']}")
        
        # Send a state update (Q = False from the hello plan)
        state_update = {"Q": "True"}
        response = client.post("/observe-state-update", json=state_update)
        assert response.status_code == 200, f"Failed to observe state update: {response.text}"
        
        # Verify that active links have been updated after the state change
        response = client.get("/active-links")
        assert response.status_code == 200, f"Failed to get active links: {response.text}"
        active_links = response.json()
        
        # The monitor should have updated based on the state change
        assert isinstance(active_links, dict), "Active links response should be a dict"
        assert "active_links" in active_links, "Response should contain 'active_links' key"
        print(f"State update test passed. Active links after update: {active_links['active_links']}")


if __name__ == "__main__":
    print("Testing spin_up_server...")
    client = spin_up_server()
    print(f"Server started successfully")
    
    print("\nTesting check_action_start...")
    try:
        check_action_start()
        print("✓ check_action_start passed")
    except Exception as e:
        print(f"✗ check_action_start failed: {e}")
    
    print("\nTesting check_state_update...")
    try:
        check_state_update()
        print("✓ check_state_update passed")
    except Exception as e:
        print(f"✗ check_state_update failed: {e}")
    
    print("\nDone!")