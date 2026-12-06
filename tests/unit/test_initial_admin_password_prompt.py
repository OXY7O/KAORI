"""Password input errors are recoverable within the same installer prompt."""

import click
from click.testing import CliRunner

from app.commands.admin import _prompt_initial_admin_password


@click.command()
def prompt():
    _prompt_initial_admin_password()
    click.echo('ADMIN_INPUT_ACCEPTED')


def test_invalid_password_retries_without_restarting_installation():
    result = CliRunner().invoke(
        prompt, input='short\nshort\npassword1234\npassword1234\nSynthetic-unique-42\nSynthetic-unique-42\n'
    )
    assert result.exit_code == 0
    assert '12-1024 characters' in result.output
    assert result.output.count('Please try again.') == 2
    assert result.output.count('ADMIN_INPUT_ACCEPTED') == 1
    assert 'Synthetic-unique-42' not in result.output


def test_mismatched_confirmation_retries():
    result = CliRunner().invoke(prompt, input='Synthetic-unique-42\nwrong\nSynthetic-unique-42\nSynthetic-unique-42\n')
    assert result.exit_code == 0
    assert 'ADMIN_INPUT_ACCEPTED' in result.output


def test_cancel_does_not_accept_password():
    result = CliRunner().invoke(prompt, input='')
    assert result.exit_code != 0
    assert 'ADMIN_INPUT_ACCEPTED' not in result.output
