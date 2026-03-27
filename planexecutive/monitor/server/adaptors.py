import json
import pickle
import base64
from fastapi import Request
from plancompiler.extractpartialorderplan import extract_partial_order_plan
from model.plans.partialorderplan import PartialOrderPlan, CausalLink
from planlibrary import PlanLibrary
import model.plans.totalorderplan as tp
import model.actions.action as am
import model.states.assignment as asn


class StatePlanPayloadAdapter:
    """Parse a Kirk state plan JSON and build a plan with a PartialOrderPlan
    whose causal links come directly from the annotated temporal constraints."""

    @staticmethod
    async def parse_state_plan_json(request: Request):
        try:
            raw = await request.json()
            plan_data = raw.get("goalPlan", raw)
            return StatePlanPayloadAdapter.convert_state_plan(plan_data)
        except json.JSONDecodeError:
            raise ValueError("Invalid JSON in request body")
        except Exception as e:
            raise ValueError(f"Error parsing state plan: {str(e)}")

    @staticmethod
    def convert_state_plan(plan_data: dict):
        """Convert a state plan dict into a wrapper with .partial_order_plan."""
        goal_episodes = plan_data.get("goalEpisodes", [])
        value_episodes = plan_data.get("valueEpisodes", [])
        constraints = plan_data.get("constraints", [])

        # ── Build Action objects from episodes ──────────────────────────
        # Key actions by (startEvent, endEvent).
        # goalEpisodes supply preconditions; valueEpisodes supply effects.
        # Action names are derived from the start event (not the activity
        # name) so that actions with the same activity are distinguishable.
        action_info = {}  # (startEvent, endEvent) -> dict

        for ep in goal_episodes:
            key = (ep["startEvent"], ep["endEvent"])
            if key not in action_info:
                action_info[key] = {
                    "name": StatePlanPayloadAdapter._event_to_action_name(ep["startEvent"]),
                    "preconditions": [],
                    "effects": [],
                }
            for sc in ep.get("startConstraints", []):
                a = StatePlanPayloadAdapter._constraint_to_assignment(sc)
                if a:
                    action_info[key]["preconditions"].append(a)
            for sc in ep.get("overAllConstraints", []):
                a = StatePlanPayloadAdapter._constraint_to_assignment(sc)
                if a:
                    action_info[key]["preconditions"].append(a)

        for ep in value_episodes:
            key = (ep["startEvent"], ep["endEvent"])
            if key not in action_info:
                action_info[key] = {
                    "name": StatePlanPayloadAdapter._event_to_action_name(ep["startEvent"]),
                    "preconditions": [],
                    "effects": [],
                }
            for ec in ep.get("endConstraints", []):
                a = StatePlanPayloadAdapter._constraint_to_assignment(ec)
                if a:
                    action_info[key]["effects"].append(a)

        # Create Action objects and map events → Action for causal link wiring.
        start_event_to_action = {}
        end_event_to_action = {}
        actions = []
        start_action = None

        for (start_ev, end_ev), info in action_info.items():
            action = am.Action(info["name"], info["preconditions"], info["effects"])
            actions.append(action)
            start_event_to_action[start_ev] = action
            end_event_to_action[end_ev] = action
            if start_ev.startswith("plan-setup"):
                start_action = action

        if start_action is None and actions:
            start_action = actions[0]

        # Map the plan's declared startEvent to the start action so causal
        # links originating from it can find their producer.
        if start_action is not None:
            plan_start_event = plan_data.get("startEvent", "")
            if plan_start_event:
                end_event_to_action.setdefault(plan_start_event, start_action)
                start_event_to_action.setdefault(plan_start_event, start_action)

        # ── Build CausalLinks from annotated temporal constraints ───────
        links = []
        for c in constraints:
            annotations = c.get("$annotations", {})
            cl_ann = annotations.get("causalLink", False)

            # Only process constraints whose causalLink annotation is a
            # state constraint expression (dict), not a bare boolean.
            if not isinstance(cl_ann, dict):
                continue

            expr = c.get("expression", {})
            from_event = expr.get("from", {}).get("ref", "")
            to_event = expr.get("to", {}).get("ref", "")

            # causalLink annotation format:
            # {"$type": "equalApplication", "left": "VAR_NAME", "right": value}
            condition = StatePlanPayloadAdapter._causal_link_to_assignment(cl_ann)
            if condition is None:
                continue

            producer = end_event_to_action.get(from_event)
            consumer = start_event_to_action.get(to_event)

            if producer and consumer:
                link = CausalLink(condition, producer, consumer)
                producer.successor_links.append(link)
                producer.successor_actions.append(consumer)
                consumer.predecessor_links.append(link)
                consumer.predecessor_actions.append(producer)
                links.append(link)

        # ── Assemble PartialOrderPlan ───────────────────────────────────
        plan_name = plan_data.get("$id", "state-plan")
        partial_order_plan = PartialOrderPlan(
            plan_name, actions, links, orderings=[], start_action=start_action,
        )

        # Wrapper with .partial_order_plan for the CausalLinkMonitor.
        class _PlanWrapper:
            pass

        plan = _PlanWrapper()
        plan.name = plan_name
        plan.partial_order_plan = partial_order_plan
        return plan

    @staticmethod
    def _constraint_to_assignment(constraint: dict):
        """Convert a state constraint dict to an Assignment (or None)."""
        expr = constraint.get("expression", {})
        if expr.get("$type") == "equalApplication":
            left = expr.get("left", {})
            if isinstance(left, dict) and left.get("$type") == "stateVarApplication":
                variable = left.get("stateVar", "")
                value = expr.get("right")
                if variable:
                    return asn.Assignment(variable, value)
        return None

    @staticmethod
    def _event_to_action_name(start_event: str) -> str:
        """Derive a unique action name from a start event name.

        Strips the '_start' or '_START_<id>' suffix so the name matches
        what the monitor will extract from dispatched event names.
        E.g. 'SCIENCE_START_18' -> 'SCIENCE_18',
             'drive_1_start'    -> 'drive_1',
             'plan-setup_start' -> 'plan-setup'.
        """
        import re
        # Kirk uppercase: NAME_START_ID  (e.g. SCIENCE_START_18)
        m = re.match(r'^(.+?)_START_(\d+)$', start_event)
        if m:
            return f"{m.group(1)}_{m.group(2)}"
        # PDDL lowercase: name_N_start  (e.g. drive_1_start)
        if start_event.endswith("_start"):
            return start_event[:-6]  # remove '_start'
        # Fallback: return as-is
        return start_event

    @staticmethod
    def _causal_link_to_assignment(cl_annotation: dict):
        """Convert a causalLink annotation (StateConstraintExpression) to an Assignment."""
        if cl_annotation.get("$type") == "equalApplication":
            variable = cl_annotation.get("left", "")
            value = cl_annotation.get("right")
            if variable and isinstance(variable, str):
                return asn.Assignment(variable, value)
        return None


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