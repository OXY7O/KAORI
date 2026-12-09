"""Provider create/edit must preserve form state and expose recoverable SQL failures."""

import ast
from pathlib import Path

ROUTES = Path(__file__).resolve().parents[3] / 'app/access/identity_providers/routes.py'


def test_create_and_edit_have_safe_database_failure_feedback() -> None:
    source = ROUTES.read_text(encoding='utf-8')
    tree = ast.parse(source)
    functions = {
        node.name: ast.get_source_segment(source, node) for node in tree.body if isinstance(node, ast.FunctionDef)
    }

    for route_name, operation, event_type in (
        ('create', 'create_identity_provider', 'identity_provider_create_failed'),
        ('edit', 'update_identity_provider', 'identity_provider_update_failed'),
    ):
        code = functions[route_name]
        assert code is not None
        assert f'{operation}(' in code
        assert 'except IntegrityError:' in code
        handler = 'except (SQLAlchemyError, IdentityProviderEvidenceError):'
        assert handler in code
        block = code.split(handler, 1)[1].split('else:', 1)[0]
        assert 'rollback_identity_provider_transaction()' in block
        assert 'current_app.logger.error(' in block
        assert 'current_app.logger.exception(' not in block
        assert 'exc_info=True' not in block
        assert 'form.key.errors' in block
        assert event_type in block
        assert 'No provider configuration' in block or 'No provider configuration changes' in block
        assert 'str(exc)' not in block
        assert "render_template('access/identity_providers/form.html'" in code


def test_service_already_rolls_back_failed_create_update_commits() -> None:
    service = (Path(__file__).resolve().parents[3] / 'app/access/identity_providers/service.py').read_text(
        encoding='utf-8'
    )
    functions = {node.name: node for node in ast.parse(service).body if isinstance(node, ast.FunctionDef)}
    scope = functions['_identity_provider_mutation_transaction']
    cleanup = next(node for node in scope.body if isinstance(node, ast.Try))
    assert not cleanup.handlers
    assert any(isinstance(node, ast.Yield) for statement in cleanup.body for node in ast.walk(statement))
    assert [ast.unparse(node) for node in cleanup.finalbody] == ['if not completed:\n    db.session.rollback()']
    assert ast.unparse(cleanup.body[-1]) == 'completed = True'

    for method in ('create_identity_provider', 'update_identity_provider'):
        mutation = next(node for node in functions[method].body if isinstance(node, ast.With))
        assert [ast.unparse(item.context_expr) for item in mutation.items] == [
            '_identity_provider_mutation_transaction()'
        ]
        assert ast.unparse(mutation.body[-1]) == 'db.session.commit()'
