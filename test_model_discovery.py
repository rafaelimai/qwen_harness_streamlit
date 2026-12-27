from model_discovery import discover_models


class Response:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class Session:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response, error, []

    def get(self, url, timeout):
        self.calls.append((url, timeout))
        if self.error:
            raise self.error
        return self.response


def test_discovers_models_and_normalizes_endpoint():
    session = Session(Response({'data': [{'id': 'qwen'}, {'id': 'other'}]}))
    result = discover_models('http://localhost:8080/v1/', timeout_seconds=1.5, session=session)
    assert result.status == 'available'
    assert result.model_ids == ('qwen', 'other')
    assert result.contains('qwen')
    assert session.calls == [('http://localhost:8080/v1/models', 1.5)]


def test_network_failure_is_explicit():
    import requests
    session = Session(error=requests.ConnectionError('offline'))
    result = discover_models('http://localhost:8080/v1', session=session)
    assert result.status == 'unavailable'
    assert 'offline' in result.error


def test_malformed_response_is_invalid():
    result = discover_models('http://localhost:8080/v1', session=Session(Response({'models': []})))
    assert result.status == 'invalid'
    assert result.http_status == 200


def test_invalid_arguments_are_rejected():
    import pytest
    with pytest.raises(ValueError):
        discover_models('', session=Session())
    with pytest.raises(ValueError):
        discover_models('http://localhost/v1', timeout_seconds=0, session=Session())
