import unittest
from unittest.mock import patch
import check
import group_alerts
import report_state


class EnhancementTests(unittest.TestCase):
    def test_language_checks(self):
        for lang, expected in (("es-ES", True), ("en-US", False)):
            with patch.object(check, "http_request", return_value=(200, "https://example.com", f'<html lang="{lang}">'.encode(), 1)):
                self.assertEqual(check.probe({"url": "https://example.com", "language": "es"})["up"], expected)

    def test_performance_requires_three_slow_then_two_fast_checks(self):
        state, sites = {}, [{"id": "one", "name": "One", "url": "https://example.com"}]
        for seconds, expected in ((6, 0), (6, 0), (6, 1), (3, 1), (3, 0)):
            state, bad = report_state.performance(state, sites, [{"up": True, "seconds": seconds}])
            self.assertEqual(len(bad), expected)

    def test_unavailable_page_cannot_resolve_slow_incident(self):
        state, bad = report_state.performance({"one": {"active": True}}, [{"id": "one"}], [{"up": False, "seconds": 15}])
        self.assertEqual(len(bad), 1)

    def test_bounded_history_and_reruns(self):
        data = {"ids": ["one"], "history": [{"run": str(i)} for i in range(2020)]}
        history = report_state.append_sample(data, [{"id": "one"}], [{"up": True, "seconds": 1}], "2019", "now")
        self.assertEqual(len(history), 2016)
        self.assertEqual(sum(r["run"] == "2019" for r in history), 1)

    def test_changed_monitor_list_starts_new_series(self):
        history = report_state.append_sample({"ids": ["old"], "history": [{"run": "old"}]}, [{"id": "new"}], [{"up": True, "seconds": 1}], "new", "now")
        self.assertEqual(len(history), 1)

    def test_five_failed_pages_generate_one_grouped_issue(self):
        failures = [{"id": str(i), "name": str(i), "url": "https://example.com", "detail": "HTTP 500"} for i in range(5)]
        with patch.dict(group_alerts.os.environ, {"GITHUB_RUN_ID": "1"}), patch.object(group_alerts, "api", return_value=[]) as api:
            group_alerts.reconcile_group("owner/repo", "availability", failures)
        posts = [c for c in api.call_args_list if c.args[0] == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertIn("5 pages", posts[0].args[2]["title"])

    def test_unchanged_incident_does_not_notify_again(self):
        failures = [{"id": "one", "name": "One", "url": "https://example.com", "detail": "HTTP 500"}]
        with patch.dict(group_alerts.os.environ, {"GITHUB_RUN_ID": "1"}), patch.object(group_alerts, "api", return_value=[]) as api:
            group_alerts.reconcile_group("owner/repo", "availability", failures)
            body = api.call_args.args[2]["body"]
        row = {"number": 1, "body": body, "user": {"login": "github-actions[bot]"}}
        with patch.dict(group_alerts.os.environ, {"GITHUB_RUN_ID": "2"}), patch.object(group_alerts, "api", return_value=[row]) as api:
            group_alerts.reconcile_group("owner/repo", "availability", failures)
        self.assertEqual([c.args[0] for c in api.call_args_list], ["GET"])

    def test_cloudflare_interstitial_is_blocked_not_broken(self):
        challenge = ('<html lang="en"><head><title>Just a moment...</title></head>'
                     '<body><script>window._cf_chl_opt = {};</script></body></html>')
        site = {"url": "https://example.com", "keyword": "Beneficios", "language": "es"}
        with patch.object(check, "http_request", return_value=(200, "https://example.com", challenge.encode(), 1)):
            result = check.probe(site)
        self.assertFalse(result["up"])
        self.assertTrue(result["blocked"])

    def test_waf_one_moment_shell_is_blocked(self):
        # The exact shell observed live on premierconsumer.org Dec 17, 2026.
        shell = ('<!DOCTYPE html><html lang="en"><head><title>One moment, please...</title>'
                 '<script nonce="x">(function(){ setTimeout(function(){ window.location.reload(); }, 5000); })();</script>'
                 '</head><body></body></html>')
        site = {"url": "https://example.com", "keyword": "Beneficios", "language": "es"}
        with patch.object(check, "http_request", return_value=(200, "https://example.com", shell.encode(), 1)):
            result = check.probe(site)
        self.assertFalse(result["up"])
        self.assertTrue(result["blocked"])

    def test_real_page_with_cloudflare_bot_scripts_is_not_blocked(self):
        # Healthy pages carry Cloudflare bot-management scripts; they must not
        # be mistaken for an interstitial.
        page = ('<html lang="en"><head><title>Home</title>'
                '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>'
                '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script></head>'
                '<body>Premier debt credit payment free</body></html>')
        with patch.object(check, "http_request", return_value=(200, "https://example.com", page.encode(), 1)):
            result = check.probe({"url": "https://example.com", "keyword": "Premier", "language": "en"})
        self.assertTrue(result["up"])
        self.assertNotIn("blocked", result)

    def test_cloudflare_challenge_with_error_status_is_blocked(self):
        challenge = '<html lang="en"><body>Attention Required! | Cloudflare __cf_chl</body></html>'
        with patch.object(check, "http_request", return_value=(403, "https://example.com", challenge.encode(), 1)):
            result = check.probe({"url": "https://example.com"})
        self.assertTrue(result["blocked"])

    def test_real_page_missing_keyword_still_fails_unblocked(self):
        page = '<html lang="es"><body>deuda crédito bancarrota gratis pago</body></html>'
        with patch.object(check, "http_request", return_value=(200, "https://example.com", page.encode(), 1)):
            result = check.probe({"url": "https://example.com", "keyword": "Beneficios"})
        self.assertFalse(result["up"])
        self.assertNotIn("blocked", result)

    def test_any_blocked_attempt_taints_the_run(self):
        blocked = {"up": False, "blocked": True, "detail": check.BLOCKED_DETAIL, "seconds": 1}
        failed = {"up": False, "detail": "HTTP 500", "seconds": 1}
        with patch.object(check, "probe", side_effect=[blocked, failed, failed]), patch.object(check.time, "sleep"):
            result = check.check()
        self.assertFalse(result["up"])
        self.assertTrue(result["blocked"])

    def test_availability_requires_two_consecutive_failed_runs(self):
        sites = [{"id": "one", "name": "One", "url": "https://example.com"}]
        down = {"up": False, "detail": "HTTP 500"}
        state, failures = report_state.availability({}, sites, [down])
        self.assertEqual(len(failures), 0)
        state, failures = report_state.availability(state, sites, [down])
        self.assertEqual(len(failures), 1)
        state, failures = report_state.availability(state, sites, [down])
        self.assertEqual(len(failures), 1)
        state, failures = report_state.availability(state, sites, [{"up": True}])
        self.assertEqual(len(failures), 0)
        state, failures = report_state.availability(state, sites, [down])
        self.assertEqual(len(failures), 0)

    def test_blocked_run_neither_counts_nor_clears_failures(self):
        sites = [{"id": "one", "name": "One", "url": "https://example.com"}]
        down = {"up": False, "detail": "HTTP 500"}
        blocked = {"up": False, "blocked": True, "detail": check.BLOCKED_DETAIL}
        state, failures = report_state.availability({}, sites, [down])
        state, failures = report_state.availability(state, sites, [blocked])
        self.assertEqual(len(failures), 0)
        self.assertEqual(state["one"]["failures"], 1)
        state, failures = report_state.availability(state, sites, [down])
        self.assertEqual(len(failures), 1)

    def test_group_recovery_closes_issue(self):
        row = {"number": 1, "body": "<!-- premier-group:v1:availability -->", "user": {"login": "github-actions[bot]"}}
        with patch.dict(group_alerts.os.environ, {"GITHUB_RUN_ID": "2"}), patch.object(group_alerts, "api", return_value=[row]) as api:
            group_alerts.reconcile_group("owner/repo", "availability", [])
        self.assertEqual(api.call_args.args[2]["state"], "closed")


if __name__ == "__main__":
    unittest.main()
