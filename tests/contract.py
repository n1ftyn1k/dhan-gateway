"""Checks real requests and responses against the gateway's own OpenAPI document."""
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


def _errors(spec, schema, value):
    root = copy.deepcopy({**schema, "components": spec["components"]})
    _close_objects(root)
    return [f"{error.json_path}: {error.message}" for error in Draft202012Validator(root).iter_errors(value)]


def _parse(text, schema):
    """A path or query value as the type its schema declares; the text itself when it does not parse."""
    convert = {"integer": int, "number": float}.get(schema["type"], str)
    try:
        return convert(text)
    except ValueError:
        return text


def check_request(spec, path, method, path_values, query, body):
    """Assert that a request the gateway accepted is one the document allows.

    Args:
        path_values, query: name -> text, as received.
        body: parsed JSON body, or None.
    """
    operation = spec["paths"][path][method.lower()]
    parameters = {(p["in"], p["name"]): p for p in operation["parameters"]}
    sent = {("path", name): value for name, value in path_values.items()}
    sent |= {("query", name): value for name, value in query.items()}
    for key, value in sent.items():
        assert key in parameters, f"{method} {path} accepted an undocumented parameter {key}"
        schema = parameters[key]["schema"]
        errors = _errors(spec, schema, _parse(value, schema))
        assert not errors, f"{method} {path} accepted {key} = {value!r}, the document does not: {errors}"
    missing = [key for key, parameter in parameters.items() if parameter["required"] and key not in sent]
    assert not missing, f"{method} {path} answered without the required {missing}"

    if "requestBody" in operation:
        errors = _errors(spec, operation["requestBody"]["content"]["application/json"]["schema"], body)
        assert not errors, f"{method} {path} accepted a body the document does not allow: {errors}"


def check_response(spec, path, method, response):
    """Assert that the spec documents this status and that the body has exactly the documented shape.

    Args:
        path: OpenAPI path template, e.g. '/api/v1/option-chain/{symbol}'.
    """
    documented = spec["paths"][path][method.lower()]["responses"]
    status = str(response.status_code)
    assert status in documented, f"{method} {path} answered an undocumented {status}"

    content = documented[status]["content"]
    assert response.mimetype in content, f"{method} {path} {status} answered with undocumented {response.mimetype}"
    body = response.get_json() if response.is_json else response.get_data(as_text=True)
    errors = _errors(spec, content[response.mimetype]["schema"], body)
    assert not errors, f"{method} {path} {status} does not match the OpenAPI document: {errors}"
