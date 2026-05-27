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


def _find_effect_establisher(actions, condition):
    """Return the first action whose end-effect produces ``condition``
    (matching both variable and value), or None if no action establishes it.

    Used by the causal-link reconstruction in `StatePlanPayloadAdapter` to
    rewire links that Kirk routed back to the plan's start event when an
    intermediate action's effect is actually what re-establishes the
    precondition.  Selecting the first match is good enough for the
    monitoring path — if multiple actions establish the same condition,
    the link will be activated on whichever one's end event the monitor
    sees first and then consumed by the consumer's start, which is the
    correct dynamic-monitoring behaviour.
    """
    if condition is None:
        return None
    target_var = condition.variable
    target_val = condition.value
    for action in actions:
        for eff in getattr(action, "effects", []) or []:
            if eff.variable == target_var and eff.value == target_val:
                return action
    return None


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

        for (start_ev, end_ev), info in action_info.items():
            action = am.Action(info["name"], info["preconditions"], info["effects"])
            actions.append(action)
            start_event_to_action[start_ev] = action
            end_event_to_action[end_ev] = action

        # Build a SYNTHETIC start action that exists solely to be the
        # producer of any causal link rooted at the plan's start event
        # (a "supported-by-initial-state" precondition).  Keeping this
        # separate from the real actions means the monitor can route a
        # `"start"` END observation directly to it via the event-id map
        # without conflating it with the first real action — and a
        # later observation of a real action's END can't accidentally
        # consume the synthetic start_action's successor links.
        start_action = am.Action("_plan_start_", [], [])

        # Map every reasonable id for the plan's start event to the
        # synthetic start_action so the monitor can resolve it by event
        # id in either map.  We cover:
        #   - the plan's declared `startEvent` field (e.g. "EV66596"),
        #   - any state-space event whose $id matches "start"
        #     (case-insensitive) — Kirk lowercases symbol names on
        #     output so the same event can show up here under a
        #     different id than what's in `startEvent`.
        plan_start_event = plan_data.get("startEvent", "")
        if plan_start_event:
            start_event_to_action.setdefault(plan_start_event, start_action)
            end_event_to_action.setdefault(plan_start_event, start_action)
        for ev in plan_data.get("stateSpace", {}).get("events", []):
            ev_id = ev.get("$id", "")
            if isinstance(ev_id, str) and ev_id.lower() == "start":
                start_event_to_action.setdefault(ev_id, start_action)
                end_event_to_action.setdefault(ev_id, start_action)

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

            # Kirk emits causal links rooted at the plan start event even
            # when the precondition is actually re-established by an
            # intervening action's effect.  For monitoring purposes we
            # want the producer to be the ACTUAL establisher so the link
            # only goes active between that action's end and the
            # consumer's start — not from t=0 onward, which would fire
            # spurious violations on any intermediate write to the same
            # variable.
            #
            # When the from_event isn't an episode-end, look through every
            # action's end-effects for one that matches the link's
            # (variable, value).  If we find one, rewire the producer to
            # that action; otherwise the precondition is truly initial
            # and we attach it to start_action.
            if producer is None and consumer is not None:
                establisher = _find_effect_establisher(actions, condition)
                if establisher is not None:
                    producer = establisher
                elif start_action is not None:
                    producer = start_action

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
        # Expose the event-id → Action maps so the monitor can resolve
        # observed events directly (by id) instead of round-tripping
        # through `_event_to_action_name` and string-matching against
        # every action's operator.  The synthetic start_action is one of
        # the values here too, which lets the monitor route a "start"
        # END observation to it naturally — no pre-activation needed.
        plan.start_event_to_action = start_event_to_action
        plan.end_event_to_action = end_event_to_action

        # Pull initial values out of every state-space variable's
        # `rmpl/initialValue` annotation and pass them along so the
        # monitor can seed `current_state` at plan-load time.  Otherwise
        # variables like HOUSE1.FIRE only enter the monitor's world view
        # when an action's effect explicitly posts a change — which means
        # the /state endpoint reports an incomplete world, and any link
        # condition rooted at the initial value silently passes its check
        # because `state.value(var)` returns None.
        #
        # Variable ids in the state space are typically lowercase
        # (`house1.fire`), but causal-link conditions and external state
        # observations are typically uppercase (`HOUSE1.FIRE`).  We
        # canonicalise on UPPERCASE here — that matches what causal-link
        # conditions use and what the visualization posts in
        # `/observe-state-update` — and rely on the route normalising
        # incoming keys to uppercase too so the world view has a single
        # entry per logical variable.
        initial_assignments = {}
        state_space = plan_data.get("stateSpace", {})
        for sv in state_space.get("stateVariables", []):
            var_id = sv.get("$id", "")
            sv_anns = sv.get("$annotations", {}) or {}
            if "rmpl/initialValue" not in sv_anns:
                continue
            init_val = sv_anns["rmpl/initialValue"]
            if not isinstance(var_id, str) or not var_id:
                continue
            initial_assignments[var_id.upper()] = init_val
        plan.initial_assignments = initial_assignments
        return plan

    @staticmethod
    def _constraint_to_assignment(constraint: dict):
        """Convert a state constraint dict to an Assignment (or None).

        Variable names are upper-cased so action preconditions/effects
        line up with causal-link condition variables (which the adapter
        also upper-cases) — that lets ``_find_effect_establisher`` match
        an action's effect against a from-start link's condition and
        rewire the producer correctly.
        """
        expr = constraint.get("expression", {})
        if expr.get("$type") == "equalApplication":
            left = expr.get("left", {})
            if isinstance(left, dict) and left.get("$type") == "stateVarApplication":
                variable = left.get("stateVar", "")
                value = expr.get("right")
                if variable:
                    return asn.Assignment(variable.upper(), value)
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
        """Convert a causalLink annotation (StateConstraintExpression) to an Assignment.

        Variable names are upper-cased so they match the canonical form
        used everywhere else in the monitor (current_state keys, action
        preconditions/effects, incoming state updates).
        """
        if cl_annotation.get("$type") == "equalApplication":
            variable = cl_annotation.get("left", "")
            value = cl_annotation.get("right")
            if variable and isinstance(variable, str):
                return asn.Assignment(variable.upper(), value)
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
        """Parse a state update JSON from the request body.

        Normalises variable keys to UPPERCASE so the monitor's
        ``current_state`` ends up with one entry per logical variable.
        Causal-link conditions use uppercase too, so this keeps writes,
        lookups, and reads aligned on a single canonical spelling.
        """
        try:
            body = await request.json()
            if isinstance(body, dict):
                return {
                    (k.upper() if isinstance(k, str) else k): v
                    for k, v in body.items()
                }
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