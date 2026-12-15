"""API documentation: the OpenAPI document and a Swagger UI page.

Both need the API key or the browser session, like everything that is not a
probe. The session only opens these read-only pages: "Try it out" calls the
API, so it needs the key entered under Authorize (kept in page memory only).
"""

import secrets

from flask import Blueprint, current_app, jsonify, render_template_string

docs_bp = Blueprint('docs', __name__)

# Swagger UI comes from a CDN, pinned by version and hash: the browser refuses any other content.
# To upgrade, change the version and recompute both hashes:
#   curl -s <url> | openssl dgst -sha384 -binary | openssl base64 -A
SWAGGER_UI = 'https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/'
SWAGGER_UI_JS_HASH = 'sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+'
SWAGGER_UI_CSS_HASH = 'sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc'

DOCS_PAGE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <title>dhan-gateway API</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="stylesheet" href="{{ base }}swagger-ui.css" integrity="{{ css_hash }}" crossorigin="anonymous">
</head>
<body>
    <div id="swagger-ui"></div>
    <script src="{{ base }}swagger-ui-bundle.js" integrity="{{ js_hash }}" crossorigin="anonymous"></script>
    <script nonce="{{ nonce }}">
        SwaggerUIBundle({ url: '/openapi.json', dom_id: '#swagger-ui', deepLinking: true, validatorUrl: null });
    </script>
</body>
</html>
"""


@docs_bp.route('/openapi.json', methods=['GET'])
def openapi_document():
    """The OpenAPI document, for client generators."""
    return jsonify(current_app.extensions['openapi'])


@docs_bp.route('/docs', methods=['GET'])
def swagger_ui():
    """Swagger UI for the OpenAPI document."""
    nonce = secrets.token_urlsafe(16)
    page = render_template_string(DOCS_PAGE, base=SWAGGER_UI, js_hash=SWAGGER_UI_JS_HASH,
                                  css_hash=SWAGGER_UI_CSS_HASH, nonce=nonce)
    return page, 200, {
        'Cache-Control': 'no-store',
        'X-Frame-Options': 'DENY',
        'Referrer-Policy': 'no-referrer',
        'Content-Security-Policy': (
            f"default-src 'none'; script-src {SWAGGER_UI} 'nonce-{nonce}'; style-src {SWAGGER_UI} 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"
        ),
    }
