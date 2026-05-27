import logging

import model.actions.action as am
import planexecutive.stateestimator.currentstate as cs
import model.plans.partialorderplan as pp

log = logging.getLogger("monitor.causal_links")

# Causal Link Monitor:

class CausalLinkMonitor:
    # Monitors the (causal) links of a plan as state is observed over time.
    # Current state starts with start_assignments.

    def __init__(self, total_order_plan, trace = True):
        self.trace = trace  # Should we trace monitoring?
        p = total_order_plan.partial_order_plan
        self.links = p.links # All links to be monitored.
        self.active_links = []  # Populated as actions are observed.

        # Encode the current_state as a mutable object.
        self.current_state = cs.CurrentState([],self.trace)

        # Seed `current_state` with the plan's declared initial values so
        # variables like HOUSE1.FIRE appear in the world view immediately
        # — without this, they only enter `current_state` when an action's
        # effect explicitly posts a change, which means the /state
        # endpoint reports an incomplete world and link checks rooted at
        # the initial value silently no-op (state.value(var) returns
        # None).  The adapter supplies a {variable: value} map under
        # both lowercase and uppercase spellings so whatever convention
        # downstream code uses, the lookup succeeds.
        initial = getattr(total_order_plan, "initial_assignments", None) or {}
        if initial:
            self.current_state.update_state(initial)
            log.info("Seeded current_state with %d initial assignment(s)",
                     len(initial))

        # Event-id → Action maps from the adapter (when available).  These
        # let `observe_event` resolve an observed event directly to its
        # corresponding Action without parsing the event name and string-
        # matching against operators — and they're how observations of the
        # plan-start event reach the synthetic start_action so its
        # initial-state precondition links activate naturally on the first
        # observation of the "start" event.
        self._start_event_to_action = getattr(total_order_plan, "start_event_to_action", None)
        self._end_event_to_action = getattr(total_order_plan, "end_event_to_action", None)

        # Log plan summary on initialization.
        log.info("CausalLinkMonitor initialized with %d causal link(s) across %d action(s)",
                 len(self.links), len(p.actions))
        if self.trace:
            for i, link in enumerate(self.links):
                log.info("  Link[%d]: %s", i, link)
            if p.start_action:
                log.info("  Start action: %s", p.start_action.operator)

    # Check a state change against all active links.

    def check_state_change(self, changed_assignments: dict, successp: bool, conflicts: list[pp.LinkConflict]):
        # Checks if any assignment in changed_assignments
        # violates one of the active links.

        if self.active_links == list():
            if self.trace:
                log.debug("State change check: no active links to check")

        else:
            if self.trace:
                log.info("Checking state change against %d active link(s)", len(self.active_links))

            for variable, value in changed_assignments.items():

                # Check changed variable assignment against all active links.
                for link in self.active_links:
                    successp, conflicts = self.check_link_against_variable_assignment(link, variable, value, successp, conflicts)

                    if self.trace:
                        if successp:
                            log.debug("    OK: %s", link)
                        else:
                            log.warning("    VIOLATION: %s=%s violates link %s", variable, value, link)

        return successp, conflicts

# Update monitor for action that is about to be invoked.
# - Disable links consumed by action.

    def monitor_action_start(self, action: am.Action):
        # Tells monitor that action just started.
        # Monitor removes the active causal links that action consumes.

        log.info("ACTION START: %s", action.operator)

        # Deactivates active links that action consumes.  We match by
        # operator-name string rather than by `==` because `Action` does
        # not define `__eq__`, so a default identity comparison would miss
        # any case where the link's consumer Action and the resolved
        # `action` happen to be distinct instances representing the same
        # logical action.  Matching by `operator` is the canonical
        # identifier used everywhere else (Action.__str__, link strings,
        # event-name parsing) so it's the safe comparison.
        consumed = []
        for link in self.active_links:
            if action.operator == link.consumer.operator:
                consumed.append(link)

        # Always remove consumed links.
        for link in consumed:
            self.active_links.remove(link)

        if self.trace:
            if not consumed:
                log.info("  No links consumed by %s", action.operator)
            else:
                log.info("  Links consumed by %s:", action.operator)
                for link in consumed:
                    log.info("    Consumed: %s", link)
            log.info("  Active links remaining: %d", len(self.active_links))

        return True, []

    # Update monitor for completed action.
    # - Enable links produced by action.
    #  - Check new links against state.

    def monitor_completed_action(self, action: am.Action, successp: bool, conflicts: list[pp.LinkConflict]):
        # Tells monitor that action was just completed and activates the
        # causal links it produces.  We DO NOT immediately check those links
        # against ``self.current_state``: the END event almost always races
        # the state observation that reflects the action's effects, so a
        # synchronous check here would report spurious conflicts against the
        # pre-action world state.  The two real check paths handle this:
        #   1. ``check_state_change`` — fires when the state observation
        #      arrives via ``/observe-state-update``, and inspects every
        #      active link against the incoming assignment.
        #   2. ``verify_active_links`` — the deferred re-check scheduled by
        #      ``MonitorServer._schedule_deferred_verification`` after
        #      ``LINK_VERIFY_DELAY`` seconds (default 2s), which catches
        #      links whose state observation never arrived through
        #      ``/observe-state-update``.

        log.info("ACTION END: %s", action.operator)

        # Activate each link that action produces.  Skip any link that is
        # already in `active_links` so a duplicate END observation
        # (e.g. one arriving via the telemetry WebSocket *and* a direct
        # POST to /observe-event from a visualization-as-oracle setup)
        # doesn't double-register the same link — that would inflate the
        # active-links list and cause spurious conflicts when the next
        # state observation lands.
        slinks = action.successor_links
        if slinks == list():
            if self.trace:
                log.info("  %s produces no new links", action.operator)
        else:
            newly_activated = [link for link in slinks if link not in self.active_links]
            if self.trace:
                log.info("  %s produced %d link(s); %d newly activated, %d already active",
                         action.operator, len(slinks),
                         len(newly_activated), len(slinks) - len(newly_activated))
                for slink in newly_activated:
                    log.info("    Activated: %s", slink)
            for link in newly_activated:
                self.active_links.append(link)

        if self.trace:
            if self.active_links == list():
                log.info("  No links currently active")
            else:
                log.info("  Currently active links (%d):", len(self.active_links))
                for link in self.active_links:
                     log.info("    %s", link)

        return successp, conflicts

    def check_link_against_state(self, link: pp.CausalLink, satisfiedp: bool, conflicts: list[pp.LinkConflict]):
        # Check the condition of link against the current state.
        # Assumes the current state is up to date.
        # Updates satisfiedp and conflicts if link is violated.
        # A conflict is a violated link plus the state value that violates the condition.
        state = self.current_state

        condition = link.condition
        cvar = condition.variable
        cval = condition.value
        oval = state.value(cvar)
        if oval is not None and oval != cval:
            # Record conflict when state violates the link's condition.
            satisfiedp = False
            conflict = pp.LinkConflict(link, oval)
            conflicts.append(conflict)
            if self.trace:
                log.warning("  CONFLICT: %s (expected %s=%s, observed %s=%s)", link, cvar, cval, cvar, oval)
        return satisfiedp, conflicts

    @staticmethod
    def check_link_against_variable_assignment(link: pp.CausalLink, variable: str, value: str, successp: bool, conflicts: list[pp.LinkConflict]):
        # Check that the observed assignment (variable value)
        # agrees with the condition of link.
        cond = link.condition
        cvar = cond.variable

        # obs disagrees with the condition of link
        # if they assign different values to the same variable.
        if variable == cvar and value != cond.value:
            successp = False
            conflicts.append(pp.LinkConflict(link, value))
            log.warning("  CONFLICT: assignment %s=%s violates link %s (expected %s=%s)",
                        variable, value, link, cvar, cond.value)
        return successp, conflicts

    @staticmethod
    def _event_to_action_name(event_name: str) -> str:
        """Derive the action name from a dispatched event name.

        Strips '_start'/'_end' (PDDL) or '_START_N'/'_END_N' (Kirk)
        suffixes to match the operator name assigned during plan parsing.
        E.g. 'SCIENCE_START_18' -> 'SCIENCE_18',
             'SCIENCE_END_18'   -> 'SCIENCE_18',
             'drive_1_start'    -> 'drive_1',
             'drive_1_end'      -> 'drive_1'.
        """
        import re
        # Kirk uppercase: NAME_START_ID or NAME_END_ID
        m = re.match(r'^(.+?)_(?:START|END)_(\d+)$', event_name)
        if m:
            return f"{m.group(1)}_{m.group(2)}"
        # PDDL lowercase: name_N_start or name_N_end
        if event_name.endswith("_start"):
            return event_name[:-6]
        if event_name.endswith("_end"):
            return event_name[:-4]
        return event_name

    def observe_event(self, event):
        """
        This function takes as input an event, and updates the active causal links based on which event has just been observed.

        Resolution is by event id when the plan was built via
        ``StatePlanPayloadAdapter`` (which attaches
        ``start_event_to_action`` / ``end_event_to_action`` maps for direct
        lookup).  This is both faster than the legacy operator-string
        search AND lets the plan-start event resolve cleanly to the
        synthetic start_action — observing the plan-start event then
        activates its successor links via ``monitor_completed_action`` the
        same way any other action's END event does.

        Falls back to the legacy operator-string match for plans built via
        other adapters that don't expose the event-id maps.

        :param event: Observed Event dict with 'action_name' and 'timing'
        :return: (successp, conflicts)
        """
        raw_name = event["action_name"]
        timing = event["timing"]

        action = None

        # Preferred path: direct event-id lookup.
        if timing == "START" and self._start_event_to_action is not None:
            action = self._start_event_to_action.get(raw_name)
        elif self._end_event_to_action is not None:
            action = self._end_event_to_action.get(raw_name)

        if action is not None:
            action_name = action.operator
            if self.trace:
                log.info("Observed event: raw=%s action=%s timing=%s",
                         raw_name, action_name, timing)
        else:
            # Fallback: parse the event name and string-match against
            # action operators.  Kept for compatibility with PlanPayload
            # adapter-built plans that don't carry the event-id maps.
            action_name = self._event_to_action_name(raw_name)
            if self.trace:
                log.info("Observed event: raw=%s action=%s timing=%s (operator match)",
                         raw_name, action_name, timing)
            prefer_consumer = (timing == "START")
            for l in self.links:
                if prefer_consumer and l.consumer.operator == action_name:
                    action = l.consumer
                    break
                if (not prefer_consumer) and l.producer.operator == action_name:
                    action = l.producer
                    break
            if action is None:
                for l in self.links:
                    if l.producer.operator == action_name:
                        action = l.producer
                        break
                    if l.consumer.operator == action_name:
                        action = l.consumer
                        break

        if action is None:
            log.warning("No action found in causal links matching '%s' (timing=%s) — event ignored",
                        raw_name, timing)
            return True, []

        if timing == "START":
            return self.monitor_action_start(action)
        else:
            return self.monitor_completed_action(action, True, [])


    def verify_active_links(self):
        """Check all currently active links against the current state.

        Returns (successp, conflicts) just like the other check methods.
        """
        if not self.active_links:
            if self.trace:
                log.debug("Deferred verification: no active links to check")
            return True, []

        if self.trace:
            log.info("Deferred verification: checking %d active link(s) against current state",
                     len(self.active_links))

        successp = True
        conflicts = []
        for link in self.active_links:
            successp, conflicts = self.check_link_against_state(link, successp, conflicts)
            if self.trace:
                if successp:
                    log.info("    OK: %s", link)
                else:
                    log.warning("    VIOLATION: %s", link)

        return successp, conflicts

    def observe_state(self, state):
        """
        This function takes as input a new state update (one or more changed
        predicates) and determines if a causal link has been broken.

        The update is always applied to ``self.current_state`` *before* link
        checking, so the recorded world state stays in sync with reality even
        when the update itself violates an active causal link.  Reporting the
        violation is independent from recording the new value: callers see the
        conflict via the returned tuple while the monitor's view of the world
        still advances.
        :param state: dict of variable → value assignments
        :return: (successp, conflicts)
        """
        if self.trace:
            log.info("Observed state update: %s", state)
        # Record the update first so subsequent link-vs-state checks (and the
        # /current-state endpoint) reflect the latest observation, regardless
        # of whether this update violates an active link.
        self.current_state.update_state(state)
        return self.check_state_change(state, True, [])
