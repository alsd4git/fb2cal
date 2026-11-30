import json
import types
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs

import requests

from fb2cal import __title__, __version__
from fb2cal.errors import (
    FacebookCheckpointError,
    GraphQLQueryError,
    SessionExpiredError,
)
from fb2cal.facebook_client import BIRTHDAY_PAGE_URL, FacebookClient
from fb2cal.facebook_queries import BIRTHDAY_QUERY_DOC_ID, GRAPHQL_ENDPOINT


class FixtureAdapter(requests.adapters.BaseAdapter):
    """Exercise Requests preparation without opening a network connection."""

    def __init__(self):
        self.requests = []

    def send(self, request, **kwargs):
        self.requests.append(request)
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response.request = request
        response.encoding = "utf-8"
        if request.method == "GET" and request.url == BIRTHDAY_PAGE_URL:
            response.headers["Content-Type"] = "text/html; charset=utf-8"
            response._content = (
                b'<html><script>["DTSGInitialData",[],{"token":"fixture-token"}]'
                b"</script></html>"
            )
        elif request.method == "POST" and request.url == GRAPHQL_ENDPOINT:
            response.headers["Content-Type"] = "application/json"
            response._content = b'for (;;);{"data":{"viewer":{}}}'
        else:
            raise AssertionError(
                f"Unexpected fixture request: {request.method} {request.url}"
            )
        return response

    def close(self):
        pass


class TestFacebookClient(unittest.TestCase):
    def test_requests_preserve_session_cookies_headers_and_payload(self):
        with requests.Session() as session:
            session.trust_env = False
            session.cookies.set("c_user", "fixture-user", domain=".facebook.com")
            session.cookies.set("xs", "fixture-session", domain=".facebook.com")
            session.headers["X-Fixture"] = "preserved"
            session.headers["User-Agent"] = "previous-user-agent"
            adapter = FixtureAdapter()
            session.mount("https://", adapter)

            client = FacebookClient(session=session)
            validation = client.validate_session()
            self.assertIs(client.session, session)
            self.assertEqual(validation.user_id, "fixture-user")
            self.assertEqual(validation.fb_dtsg, "fixture-token")
            self.assertEqual(client.get_token(), "fixture-token")
            self.assertEqual(len(adapter.requests), 1)

            result = client.query_graph_ql_birthday_comet_monthly(3)

            self.assertEqual(result, {"data": {"viewer": {}}})
            self.assertEqual(len(adapter.requests), 2)
            for request in adapter.requests:
                self.assertEqual(
                    request.headers["User-Agent"], f"{__title__}/{__version__}"
                )
                self.assertEqual(request.headers["X-Fixture"], "preserved")
                self.assertIn("c_user=fixture-user", request.headers["Cookie"])
                self.assertIn("xs=fixture-session", request.headers["Cookie"])
            payload = parse_qs(adapter.requests[1].body)
            self.assertEqual(payload["fb_dtsg"], ["fixture-token"])
            self.assertEqual(payload["doc_id"], [str(BIRTHDAY_QUERY_DOC_ID)])
            self.assertEqual(json.loads(payload["variables"][0])["offset_month"], 3)

    def _client(self, page_text, status_code=200, url=BIRTHDAY_PAGE_URL):
        session = requests.Session()
        session.cookies.set("c_user", "123", domain=".facebook.com")
        client = FacebookClient(session=session)
        client.session.get = Mock(
            return_value=types.SimpleNamespace(
                status_code=status_code,
                text=page_text,
                url=url,
            )
        )
        return client

    def test_validate_session_extracts_token_without_network(self):
        client = self._client('["DTSGInitialData",[],{"token":"fixture-token"}]')
        validation = client.validate_session()
        self.assertEqual(validation.status, "authenticated")
        self.assertEqual(validation.user_id, "123")
        self.assertTrue(client.is_authenticated())

    def test_expired_and_checkpoint_states_are_typed(self):
        expired = self._client("<form id='login_form'></form>")
        with self.assertRaises(SessionExpiredError):
            expired.validate_session()

        checkpoint = self._client("checkpointSubmitButton")
        with self.assertRaises(FacebookCheckpointError):
            checkpoint.validate_session()

    def test_http_auth_failures_and_login_redirects_are_typed(self):
        for status_code, url in (
            (401, BIRTHDAY_PAGE_URL),
            (403, BIRTHDAY_PAGE_URL),
            (200, "https://www.facebook.com/login/"),
        ):
            with self.subTest(status_code=status_code, url=url):
                client = self._client("", status_code=status_code, url=url)
                with self.assertRaises(SessionExpiredError):
                    client.get_token()

    def test_query_uses_sanitized_response_parser(self):
        client = self._client('["DTSGInitialData",[],{"token":"fixture-token"}]')
        client.session.post = Mock(
            return_value=types.SimpleNamespace(
                status_code=200,
                text="for (;;);" + json.dumps({"data": {"viewer": {}}}),
            )
        )
        response = client.query_graph_ql_birthday_comet_monthly(0)
        self.assertIn("data", response)
        payload = client.session.post.call_args.kwargs["data"]
        self.assertEqual(payload["fb_dtsg"], "fixture-token")

    def test_graphql_http_failure_is_typed(self):
        client = self._client('["DTSGInitialData",[],{"token":"fixture-token"}]')
        client.session.post = Mock(
            return_value=types.SimpleNamespace(status_code=500, text="upstream error")
        )
        with self.assertRaisesRegex(GraphQLQueryError, "HTTP 500"):
            client.query_graph_ql_birthday_comet_monthly(0)
