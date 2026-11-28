"""Project an empty role package with role terms Off for the pre-role AST tests."""

from test_autobalance import World, one, parse


def without_role_terms(nodes, source):
    world = World(source)
    triggers_path = source / "common/scripted_triggers/tnt_72_role_terms.txt"
    triggers = {key: body for key, _, body in parse(triggers_path.read_text(encoding="utf-8-sig"))}
    neutral_values = {"tnt_role_p_base_value", "tnt_role_r_base_value", "tnt_role_count_value"}
    assert all(world.value(name) == 0 for name in neutral_values)
    assert world.trigger(triggers["tnt_role_preflight_trigger"])
    for name in ("tnt_role_special_participant_trigger", "tnt_role_landless_office_trigger",
                 "tnt_role_any_valid_trigger"):
        assert ("has_game_rule", "=", "tnt_role_terms_on") in triggers[name], name
    assert triggers["tnt_role_actor_trigger"] == parse(
        "OR = { is_landed = yes tnt_role_special_participant_trigger = yes tnt_role_landless_office_trigger = yes }")
    no_envoy = parse("has_game_rule = tnt_role_terms_on NOT = { exists = scope:tnt_ai_target }")
    special = parse("OR = { tnt_role_special_participant_trigger = yes "
                    "var:tnt_partner ?= { tnt_role_special_participant_trigger = yes } exists = scope:tnt_role_envoi }")
    candidate = parse("tnt_role_any_valid_trigger = { OTHER = root.var:tnt_partner }")

    # With an ordinary landed arranger the role permission adds no restriction.
    # Project only this exact addition, in its original committed-marriage guard.
    # A changed argument, a duplicate check or a change to the old guard survives
    # the projection and fails the pinned comparison.
    marriage_guard = parse(
        "limit = { exists = var:tnt_marriage_p } "
        "tnt_marriage_role_capacity_trigger = { OTHER = $PARTNER$ MAX_EXISTING = 1 } "
        "trigger_if = { limit = { has_variable_list = tnt_wed_list } "
        "variable_list_size = { name = tnt_wed_list value > 0 } } "
        "trigger_else = { always = no }")

    def project(block):
        projected = []
        index = 0
        while index < len(block):
            key, op, value = block[index]
            index += 1
            if key == "trigger_if" and value == marriage_guard:
                projected.append((key, op, [row for row in value if row[0] != "tnt_marriage_role_capacity_trigger"]))
                continue
            if key in ("add", "subtract") and isinstance(value, str) and value in neutral_values:
                continue
            if (key, op, value) == ("tnt_role_preflight_trigger", "=", "yes"):
                continue
            if (key, op, value) == ("tnt_role_actor_trigger", "=", "yes"):
                projected.append(("is_landed", "=", "yes"))
                continue
            if key == "if" and one(value, "limit") in (no_envoy, special):
                # The envoy marker is written only in the skipped, rule-gated search.
                # Keep the complete old composer branch, including its original weights.
                if index < len(block) and block[index][0] == "else":
                    projected.extend(project(block[index][2]))
                    index += 1
                continue
            if key.isdigit() and isinstance(value, list) and one(value, "trigger") == candidate:
                assert value == [("trigger", "=", candidate), ("tnt_role_ai_choose_effect", "=", "yes")]
                continue
            projected.append((key, op, project(value) if isinstance(value, list) else value))
        return projected

    return project(nodes)
