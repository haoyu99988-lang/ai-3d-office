import unittest
from unittest.mock import patch

import server


class LanMobileAuthTests(unittest.TestCase):
    def setUp(self):
        self.client = server.app.test_client()
        self.lan_ip = "192.168.1.42"
        self.token = "TEST-ABCD-7890"

    def test_lan_unauthenticated_blocked_for_api_and_html(self):
        with (
            patch.object(server, "get_lan_ip", return_value=self.lan_ip),
            patch.object(server, "get_lan_token", return_value=self.token),
        ):
            r_api = self.client.get("/api/shared_board", headers={"Host": f"{self.lan_ip}:8765"})
            self.assertEqual(r_api.status_code, 401)
            self.assertTrue(r_api.get_json().get("auth_required"))

            r_html = self.client.get("/", headers={"Host": f"{self.lan_ip}:8765"})
            self.assertEqual(r_html.status_code, 401)
            self.assertIn("局域网验证", r_html.get_data(as_text=True))

            # Wrong foreign host still 403
            r_evil = self.client.get("/api/shared_board", headers={"Host": "evil.local:8765"})
            self.assertEqual(r_evil.status_code, 403)

            # Wrong token on /api/mobile_auth -> 401
            r_bad_pin = self.client.post(
                "/api/mobile_auth",
                json={"token": "WRONG-TOKEN"},
                headers={"Host": f"{self.lan_ip}:8765", "Origin": f"http://{self.lan_ip}:8765"},
            )
            self.assertEqual(r_bad_pin.status_code, 401)

    def test_lan_query_token_sets_httponly_cookie_and_allows_access(self):
        with (
            patch.object(server, "get_lan_ip", return_value=self.lan_ip),
            patch.object(server, "get_lan_token", return_value=self.token),
        ):
            r_login = self.client.get(
                f"/?token={self.token}",
                headers={"Host": f"{self.lan_ip}:8765"},
            )
            self.assertEqual(r_login.status_code, 302)
            self.assertEqual(r_login.headers.get("Location"), "/")
            set_cookie = r_login.headers.get("Set-Cookie", "")
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("SameSite=Strict", set_cookie)

            # Authenticated cookie now grants API access on LAN host
            r_ok = self.client.get("/api/shared_board", headers={"Host": f"{self.lan_ip}:8765"})
            self.assertEqual(r_ok.status_code, 200)

            # Cross-origin POST on LAN even with cookie MUST still be blocked (403)
            r_csrf = self.client.post(
                "/api/privacy/preview",
                json={"prompt": "公开测试", "data_class": "public"},
                headers={"Host": f"{self.lan_ip}:8765", "Origin": "https://evil.example"},
            )
            self.assertEqual(r_csrf.status_code, 403)

    def test_loopback_mobile_info_exposes_url_and_token(self):
        with (
            patch.object(server, "get_lan_ip", return_value=self.lan_ip),
            patch.object(server, "get_lan_token", return_value=self.token),
        ):
            r = self.client.get("/api/mobile_info", headers={"Host": "127.0.0.1:8765"})
            self.assertEqual(r.status_code, 200)
            data = r.get_json()
            self.assertEqual(data["lan_ip"], self.lan_ip)
            self.assertEqual(data["token"], self.token)
            self.assertEqual(data["mobile_url"], f"http://{self.lan_ip}:8765/?token={self.token}")
            self.assertTrue(data["lan_enabled"])


    def test_shadowrocket_fake_ip_rejected(self):
        self.assertFalse(server._is_true_rfc1918_lan("198.18.0.1"))
        self.assertFalse(server._is_true_rfc1918_lan("169.254.1.2"))
        self.assertFalse(server._is_true_rfc1918_lan("127.0.0.1"))
        self.assertTrue(server._is_true_rfc1918_lan("192.168.1.42"))
        self.assertTrue(server._is_true_rfc1918_lan("10.0.1.25"))
        self.assertTrue(server._is_true_rfc1918_lan("172.16.5.9"))


if __name__ == "__main__":
    unittest.main()
