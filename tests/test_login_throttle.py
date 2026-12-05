import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from mailapi_shared.web_security import LoginThrottle


class LoginThrottleTests(unittest.TestCase):
    def test_parallel_attempts_reserve_the_account_budget_and_success_releases_it(self):
        throttle = LoginThrottle()
        with ThreadPoolExecutor(max_workers=16) as pool:
            results = list(pool.map(lambda _: throttle.begin("192.0.2.1", "admin"), range(32)))
        admitted = [reservation for reservation, _ in results if reservation is not None]
        self.assertEqual(len(admitted), 8)
        self.assertTrue(all(wait == 1 for reservation, wait in results if reservation is None))
        for reservation in admitted:
            throttle.finish(reservation, failed=False)
        admitted = [throttle.begin("192.0.2.1", "admin")[0] for _ in range(8)]
        self.assertTrue(all(reservation is not None for reservation in admitted))
        for reservation in admitted:
            throttle.finish(reservation, failed=True)
        reservation, wait = throttle.begin("192.0.2.2", "ADMIN")
        self.assertIsNone(reservation)
        self.assertGreater(wait, 1)

    def test_ip_failure_budget_is_shared_but_successful_users_do_not_consume_it(self):
        throttle = LoginThrottle()
        for number in range(50):
            reservation, wait = throttle.begin("192.0.2.1", str(number))
            self.assertEqual(wait, 0)
            throttle.finish(reservation, failed=False)
        for number in range(30):
            reservation, wait = throttle.begin("192.0.2.1", str(number))
            self.assertEqual(wait, 0)
            throttle.finish(reservation, failed=True)
        self.assertIsNone(throttle.begin("192.0.2.1", "another")[0])
        self.assertIsNotNone(throttle.begin("192.0.2.2", "another")[0])

    def test_old_inflight_attempt_cannot_modify_a_new_window(self):
        throttle = LoginThrottle()
        with patch("mailapi_shared.web_security.time.monotonic", return_value=100):
            old, _ = throttle.begin("192.0.2.1", "admin")
        with patch("mailapi_shared.web_security.time.monotonic", return_value=401):
            current, _ = throttle.begin("192.0.2.1", "admin")
            throttle.finish(old, failed=True)
            throttle.finish(current, failed=False)
            self.assertTrue(all(throttle.begin("192.0.2.1", "admin")[0] is not None for _ in range(8)))
