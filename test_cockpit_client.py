import pytest

from cockpit_client import CockpitClient, CockpitError
from inference import CockpitInferenceGateway, InferenceConfigurationError, InferenceRequest


class Response:
    status_code = 200
    def __init__(self, payload): self.payload = payload
    def raise_for_status(self): pass
    def json(self): return self.payload


class Session:
    def __init__(self, response): self.response, self.calls = response, []
    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.response


def test_client_health_and_models_send_token():
    session = Session(Response({'status': 'ok', 'data': [{'id': 'qwen-next'}]}))
    client = CockpitClient('http://cockpit:8765', token='secret', session=session)
    assert client.health().status == 'ok'
    assert client.list_models() == ('qwen-next',)
    assert session.calls[0][2]['headers']['Authorization'] == 'Bearer secret'


def test_gateway_rejects_non_cockpit_url():
    gateway = CockpitInferenceGateway(CockpitClient('http://cockpit:8765'), model_factory=lambda **k: object())
    request = InferenceRequest('http://127.0.0.1:8080/v1', 'qwen', .2, 100)
    with pytest.raises(InferenceConfigurationError):
        gateway.create_chat_model(request)


def test_client_rejects_bad_payload():
    client = CockpitClient(session=Session(Response({'data': [{}]})))
    with pytest.raises(CockpitError):
        client.list_models()
