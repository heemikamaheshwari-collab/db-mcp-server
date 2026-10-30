"""Phase 2: policy.yaml is validated before it can reach the database."""

import pytest

from backend.core.policy import POLICY_PATH, PolicyError, load_policy


def write(tmp_path, text: str):
    path = tmp_path / "policy.yaml"
    path.write_text(text)
    return path


BASE = """
tables: [orders]
roles:
  r:
    db_role: app_viewer
    group: g
    tables:
"""


def test_real_policy_loads():
    policy = load_policy(POLICY_PATH)
    assert set(policy.roles) == {"viewer", "editor", "regional_manager", "admin"}
    assert policy.roles["editor"].allows("orders", "update")
    assert not policy.roles["editor"].allows("orders", "delete")


def test_star_applies_to_every_table():
    policy = load_policy(POLICY_PATH)
    assert all(policy.roles["admin"].allows(t, "delete") for t in policy.tables)


@pytest.mark.parametrize("tables_block,message", [
    ('      nope: [select]\n', "unknown tables"),
    ('      orders: [select, drop]\n', "unknown operations"),
    ('      orders: [update]\n', "without select"),
])
def test_invalid_policies_are_rejected(tmp_path, tables_block, message):
    with pytest.raises(PolicyError, match=message):
        load_policy(write(tmp_path, BASE + tables_block))


def test_unmasked_only_for_admin_role(tmp_path):
    with pytest.raises(PolicyError, match="unmasked"):
        load_policy(write(tmp_path, BASE.replace("group: g", "group: g\n    unmasked: true") + '      "*": [select]\n'))
