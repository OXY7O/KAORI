from app.infrastructure_automation.host_routes import bp as automation_host_registry_bp
from app.infrastructure_automation.plan_routes import bp as automation_plan_bp
from app.infrastructure_automation.routes import bp as infrastructure_automation_bp
from app.platform_operations.data_lifecycle import bp as data_lifecycle_bp
from app.platform_operations.global_search.routes import bp as global_search_bp
from app.platform_operations.kubernetes import bp as kubernetes_bp
from app.platform_operations.overview import bp as overview_bp
from app.platform_operations.routes import bp

bp.register_blueprint(overview_bp)
bp.register_blueprint(infrastructure_automation_bp, url_prefix='/infrastructure-automation')
bp.register_blueprint(automation_plan_bp, url_prefix='/infrastructure-automation')
bp.register_blueprint(automation_host_registry_bp, url_prefix='/infrastructure-automation/hosts')
bp.register_blueprint(data_lifecycle_bp, url_prefix='/data-lifecycle')
bp.register_blueprint(global_search_bp)
bp.register_blueprint(kubernetes_bp, url_prefix='/kubernetes')

__all__ = ['bp']
