import json
import pickle
import base64
from fastapi import Request
from plancompiler.extractpartialorderplan import extract_partial_order_plan
from model.plans.partialorderplan import PartialOrderPlan 
from planlibrary import PlanLibrary
import model.plans.totalorderplan as tp

class PlanPayloadAdapter:
    """Parse JSON plan payload"""

    @staticmethod
    async def parse_plan_json(request: Request):
        """Parse a plan JSON from the request body"""
        try:
            plan = await request.json()
            # Check if this is a serialized plan object
            # Deserialize the plan object from base64-encoded pickle
            lib = PlanLibrary(scenario_directory_name="examples", trace=False)
            total_order_plan = lib.json2plan(plan)
            plan_encode = tp.encode_total_order_plan(total_order_plan.action_sequence, total_order_plan.start, total_order_plan.goal)
            partial_order_plan, _ = extract_partial_order_plan(total_order_plan.name, plan_encode)
            total_order_plan.partial_order_plan = partial_order_plan
            return total_order_plan
        except json.JSONDecodeError:
            raise ValueError("Invalid JSON in request body")
        except Exception as e:
            raise ValueError(f"Error parsing plan: {str(e)}")


class StateUpdatePayloadAdapter:
    """Parse JSON state update payload"""

    @staticmethod
    async def parse_update_json(request: Request):
        """Parse a state update JSON from the request body"""
        try:
            body = await request.json()
            # The state update should be a dictionary of variable -> value mappings
            # For example: {"Q": "False", "P": "True"}
            return body
        except json.JSONDecodeError:
            raise ValueError("Invalid JSON in request body")


class EventPayloadAdapter:
    """Parse JSON event payload"""

    @staticmethod
    async def parse_event_json(request: Request):
        """Parse an event JSON from the request body"""
        try:
            body = await request.json()
            # The event should contain action_name and timing
            # For example: {"action_name": "A1", "timing": "START"}
            return body
        except json.JSONDecodeError:
            raise ValueError("Invalid JSON in request body")