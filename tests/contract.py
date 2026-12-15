"""Checks real responses against the gateway's own OpenAPI document."""
import copy

from jsonschema import Draft202012Validator


def _close_objects(schema):
    """Reject undocumented keys: every object schema that lists its properties lists all of them."""
    if isinstance(schema, dict):
        if "properties" in schema:
            schema.setdefault("additionalProperties", False)
        for value in schema.values():
            _close_objects(value)
    elif isinstance(schema, list):
        for value in schema:
            _close_objects(value)


def check_response(spec, path, method, response):
    """Assert that the spec documents this status and that the body has exactly the documented shape.

    Args:
        path: OpenAPI path template, e.g. '/api/v1/option-chain/{symbol}'.
    """
    documented = spec["paths"][path][method.lower()]["responses"]
    status = str(response.status_code)
    assert status in documented, f"{method} {path} answered an undocumented {status}"

    schema = documented[status]["content"]["application/json"]["schema"]
    root = copy.deepcopy({**schema, "components": spec["components"]})
    _close_objects(root)
    errors = [f"{error.json_path}: {error.message}" for error in
              Draft202012Validator(root).iter_errors(response.get_json())]
    assert not errors, f"{method} {path} {status} does not match the OpenAPI document: {errors}"
