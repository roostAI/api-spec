import pytest
import os
import re
import yaml
import json
from pathlib import Path
import requests
from requests.adapters import HTTPAdapter, Retry

# --- 1) CONFIG LOADING WITH ENV EXPANSION ---

_ENV_VAR_PATTERN = re.compile(r"\${([^}:]+):-([^}]+)}")

def _expand_env_vars(obj):
    if isinstance(obj, dict):
        return {k: _expand_env_vars(v) for k, v in obj.items()}
    elif isinstance(obj, list):
        return [_expand_env_vars(i) for i in obj]
    elif isinstance(obj, str):
        def replacer(match):
            env_var, default = match.group(1), match.group(2)
            return os.environ.get(env_var, default)
        return _ENV_VAR_PATTERN.sub(replacer, obj)
    else:
        return obj

@pytest.fixture(scope="session")
def config():
    """Loads config.yml from the same directory as conftest.py with env var expansion"""
    here = Path(__file__).parent
    config_path = here / "config.yml"
    if not config_path.is_file():
        raise FileNotFoundError(f"Missing config.yml at {config_path}")
    try:
        with config_path.open("r", encoding="utf-8") as f:
            raw_cfg = yaml.safe_load(f)
    except Exception as e:
        raise RuntimeError(f"Error loading YAML: {e}")
    config_expanded = _expand_env_vars(raw_cfg)
    return config_expanded


# --- 2) ENDPOINT TEST DATA LOADING AND MERGE ---

@pytest.fixture
def load_endpoint_test_data():
    """Fixture returning a loader function for endpoint test data JSON files"""
    def _loader(path):
        file_path = Path(path)
        if not file_path.is_file():
            raise FileNotFoundError(f"Endpoint test data JSON does not exist: {path}")
        try:
            with file_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            raise RuntimeError(f"Error loading endpoint test data '{path}': {e}")
        return data
    return _loader

@pytest.fixture
def merged_test_data(config, load_endpoint_test_data):
    """Fixture that merges config['test_data'] with endpoint test data, with endpoint test data taking precedence"""
    def _merger(endpoint_test_data_path):
        config_data = config.get("test_data", {})
        endpoint_data = load_endpoint_test_data(endpoint_test_data_path)
        merged = dict(config_data)
        merged.update(endpoint_data or {})
        return merged
    return _merger


# --- 3) API CLIENT FIXTURE ---

class APIClient:
    def __init__(self, base_url, timeout=None, retries=3, backoff_factor=0.3, headers=None):
        self.base_url = base_url.strip().rstrip("/")
        self.session = requests.Session()
        self.timeout = float(timeout) if timeout else 10.0

        if headers:
            self.session.headers.update(headers)

        adapter = HTTPAdapter(
            max_retries=Retry(
                total=retries,
                backoff_factor=backoff_factor,
                method_whitelist=["HEAD", "GET", "PUT", "DELETE", "OPTIONS", "POST", "PATCH"],
                status_forcelist=[429, 500, 502, 503, 504],
                raise_on_status=False
            )
        )
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)

    def make_request(self, endpoint, method="GET", headers=None, **kwargs):
        url = f"{self.base_url}/{endpoint.lstrip('/')}"
        all_headers = self.session.headers.copy()
        if headers:
            all_headers.update(headers)
        try:
            resp = self.session.request(
                method=method.upper(),
                url=url,
                headers=all_headers,
                timeout=self.timeout,
                **kwargs
            )
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            raise

    def get(self, endpoint, **kwargs):
        return self.make_request(endpoint, "GET", **kwargs)

    def post(self, endpoint, **kwargs):
        return self.make_request(endpoint, "POST", **kwargs)

    def put(self, endpoint, **kwargs):
        return self.make_request(endpoint, "PUT", **kwargs)

    def patch(self, endpoint, **kwargs):
        return self.make_request(endpoint, "PATCH", **kwargs)

    def delete(self, endpoint, **kwargs):
        return self.make_request(endpoint, "DELETE", **kwargs)

@pytest.fixture
def api_client(config):
    api_conf = config.get("api", {})
    base_url = api_conf.get("host", "")
    if not base_url:
        raise RuntimeError("'api.host' must be present in config.yml")
    timeout = api_conf.get("timeout", 10)
    retries = api_conf.get("retries", 3)
    backoff = api_conf.get("backoff_factor", 0.3)
    # Optional headers such as API key
    headers = {}
    if "api_key_header" in config.get("auth", {}):
        k = config["auth"]["api_key_header"]
        if k in api_conf:
            headers[k] = api_conf[k]
    return APIClient(
        base_url=base_url,
        timeout=timeout,
        retries=retries,
        backoff_factor=backoff,
        headers=headers
    )


# --- 4) DYNAMIC CONFIG GETTER FIXTURE ---

@pytest.fixture
def get_config(config):
    """Provides a function get_config('api.host') for dotted key lookup"""
    def getter(dotted_key, default=None):
        keys = dotted_key.split(".")
        value = config
        for k in keys:
            if not isinstance(value, dict):
                return default
            value = value.get(k, default)
        return value
    return getter


# --- 5) REGISTER SMOKE MARKER ---

def pytest_configure(config):
    config.addinivalue_line("markers", "smoke: mark a test as part of the smoke suite")
