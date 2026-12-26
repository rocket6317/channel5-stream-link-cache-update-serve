import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import renew


class RenewalTests(unittest.TestCase):
    def setUp(self):
        self.state = {'expires_at': time.time() + 10800,
                      'captured_at': time.time() - 60,
                      'manifest_url': 'https://example.com/manifest.mpd'}

    def test_fresh_license_with_gone_session_requires_renewal(self):
        for code in (404, 410):
            with self.subTest(code=code):
                error = urllib.error.HTTPError(self.state['manifest_url'], code, 'unavailable', {}, None)
                with patch.object(renew, 'resolve_manifest', side_effect=error):
                    self.assertTrue(renew.renewal_needed(self.state))

    def test_valid_session_skips_browser_renewal(self):
        with patch.object(renew, 'resolve_manifest') as probe:
            self.assertFalse(renew.renewal_needed(self.state))
            probe.assert_called_once_with(self.state['manifest_url'])

    def test_transient_failure_does_not_trigger_browser_capture(self):
        error = urllib.error.HTTPError(self.state['manifest_url'], 503, 'unavailable', {}, None)
        with patch.object(renew, 'resolve_manifest', side_effect=error):
            with self.assertRaises(urllib.error.HTTPError):
                renew.renewal_needed(self.state)

    def test_expiry_or_age_renews_without_probing_old_session(self):
        for field, value in [('expires_at', time.time() + 300),
                             ('captured_at', time.time() - 21601)]:
            with self.subTest(field=field), patch.object(renew, 'resolve_manifest') as probe:
                self.assertTrue(renew.renewal_needed(dict(self.state, **{field: value})))
                probe.assert_not_called()

    def test_current_playback_reuses_fresh_state_and_renews_stale_state(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(renew, 'STATE', Path(directory) / 'playback.json'), \
             patch.object(renew, 'load_state', return_value=self.state), \
             patch.object(renew, 'resolve_manifest', return_value='new-session'), \
             patch.object(renew, 'capture', return_value=('fixture-licence', 'fixture-entry')) as capture, \
             patch.object(renew, 'save_state', return_value={'manifest_url': 'new-session'}) as save:
            self.assertEqual(renew.current_playback(), self.state)
            capture.assert_not_called()
            self.state['captured_at'] = time.time() - 21601
            self.assertEqual(renew.current_playback(), {'manifest_url': 'new-session'})
            capture.assert_called_once_with()
            save.assert_called_once_with('fixture-licence', 'new-session')
