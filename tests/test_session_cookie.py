import unittest
from http.cookies import SimpleCookie
from unittest.mock import patch

from fastapi import Response

from app.core.config import settings
from app.core.security import (
    ACCESS_TOKEN_COOKIE,
    delete_access_token_cookie,
    set_access_token_cookie,
)


class SessionCookieTest(unittest.TestCase):
    def test_login_and_logout_cookie_attributes_match_the_environment(self):
        environments = (("local", "lax", False), ("production", "none", True))
        for environment, same_site, secure in environments:
            with (
                self.subTest(environment=environment),
                patch.object(settings, "app_env", environment),
            ):
                login, logout = Response(), Response()
                set_access_token_cookie(login, "test-session")
                delete_access_token_cookie(logout)
                for response in (login, logout):
                    cookie = SimpleCookie(response.headers["set-cookie"])[ACCESS_TOKEN_COOKIE]
                    self.assertEqual(cookie["samesite"].lower(), same_site)
                    self.assertEqual(bool(cookie["secure"]), secure)
                    self.assertTrue(cookie["httponly"])
                    self.assertEqual(cookie["path"], "/")
