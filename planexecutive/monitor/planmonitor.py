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
        self.active_links = [] # No active links until start action dispatched.

        # Encode the current_state as a mutable object.
        self.current_state = cs.CurrentState([],self.trace)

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

        # Deactivates active links that action consumes.
        consumed = []
        for link in self.active_links:
            if action == link.consumer:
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
        # Tells monitor that action was just completed and asks to check effects.
        # Monitor activates causal links produced by action, and
        # checks the produced links against the current state.
        # Assume:
        # - Action was just completed.
        # - State was observed and updated since action produced its effects.

        log.info("ACTION END: %s", action.operator)

        # Activate each link that action produces.
        slinks = action.successor_links
        if slinks == list():
            if self.trace:
                log.info("  %s produces no new links", action.operator)
        else:
            if self.trace:
                log.info("  %s activates %d link(s):", action.operator, len(slinks))
                for slink in slinks:
                    log.info("    Activated: %s", slink)
                log.info("  Checking newly activated links against current state:")

            # Check each link produced against the current state.
            for link in slinks:
                self.active_links.append(link)
                successp, conflicts = self.check_link_against_state(link, successp, conflicts)

                if self.trace:
                    if successp:
                        log.info("    OK: state satisfies %s", link)
                    else:
                        log.warning("    VIOLATION: state violates %s", link)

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
        The action name is derived by stripping start/end suffixes from the event name.
        :param event: Observed Event dict with 'action_name' and 'timing'
        :return: (successp, conflicts)
        """
        raw_name = event["action_name"]
        action_name = self._event_to_action_name(raw_name)
        timing = event["timing"]

        if self.trace:
            log.info("Observed event: raw=%s action=%s timing=%s", raw_name, action_name, timing)

        action = None
        for l in self.links:
            if l.producer.operator == action_name:
                action = l.producer
                break
            if l.consumer.operator == action_name:
                action = l.consumer
                break

        if action is None:
            log.warning("No action found in causal links matching '%s' (from event '%s') — event ignored",
                        action_name, raw_name)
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
        This function takes as input a new state update (one changed predicate) and determines if a causal link has been broken
        :param state: predicate with new assignment
        :return: True if causal links still hold, false otherwise
        """
        if self.trace:
            log.info("Observed state update: %s", state)
        return self.check_state_change(state, True, [])
