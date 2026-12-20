"""Check user-visible states without booting an app or accessing credentials."""

from pathlib import Path

import pytest
from jinja2 import ChoiceLoader, DictLoader, Environment, FileSystemLoader, select_autoescape


@pytest.mark.parametrize(
    ("choices", "ready", "pending", "reauth", "title", "action"),
    [
        ([], False, False, True, "Sign in again to continue", None),
        ([], False, False, False, "SSH credential not available", None),
        ([], True, False, False, "Request visibility for this credential", "Request Metadata Review"),
        ([], True, True, False, "Waiting for Super Admin", None),
        (
            [{"provider": "OpenBao", "mount": "lab", "fingerprint_hint": "SHA256:test",
              "version": 1, "scope_ref": "example", "secret_identity_id": 1}],
            True, False, False, "Choose an approved SSH reference", "Link Reference",
        ),
    ],
)
def test_picker_shows_only_the_next_valid_ssh_action(choices, ready, pending, reauth, title, action):
    template_root = Path(__file__).resolve().parents[2] / "app/templates"
    env = Environment(
        loader=ChoiceLoader([
            DictLoader({
                "layouts/app.html": "{% block dashboard_content %}{% endblock %}",
                "components/action_button.html": "{% macro classes(name) %}x{% endmacro %}",
            }),
            FileSystemLoader(template_root),
        ]),
        autoescape=select_autoescape(),
    )
    env.globals.update(url_for=lambda view, **_: "/" + view, csrf_token=lambda: "test-token")
    html = env.get_template("infrastructure_automation/_access_reference_picker.html").render(
        choices=choices, metadata_ready=ready, metadata_pending=pending, reauth_required=reauth,
        connection_id=2, host_id="test-host", host_name="k8s-master-01", host_revision="test",
    )

    assert title in html
    assert "k8s-master-01" in html
    assert "Do not upload or paste a private key" in html
    assert ("name=\"csrf_token\"" in html) is (action is not None)
    assert ("Request Metadata Review</button>" in html) is (action == "Request Metadata Review")
    assert ("Link Reference</button>" in html) is (action == "Link Reference")
