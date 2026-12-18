import os
from urllib.parse import urlsplit
from uuid import uuid4

from flask import abort, request

from app import create_app

app = create_app()

if app.config.get('APP_ENV') == 'development' and os.getenv('KAORI_LOCAL_DEV_RELOAD') == '1':
    app.config['TEMPLATES_AUTO_RELOAD'] = True
    app.jinja_env.auto_reload = True
    _reload_revision = uuid4().hex

    @app.get('/__kaori_dev_reload')
    def dev_reload_revision():
        if not request.is_secure or urlsplit(request.host_url).hostname not in {'localhost', '127.0.0.1'}:
            abort(404)
        return '', 204, {'Cache-Control': 'no-store', 'X-Kaori-Dev-Revision': _reload_revision}

    @app.context_processor
    def local_dev_reload_context():
        enabled = (
            request.method == 'GET'
            and request.is_secure
            and urlsplit(request.host_url).hostname in {'localhost', '127.0.0.1'}
        )
        return {'kaori_local_dev_revision': _reload_revision if enabled else None}


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
