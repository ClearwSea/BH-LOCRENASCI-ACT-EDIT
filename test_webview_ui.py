import json
from pathlib import Path
import tempfile
import unittest

import webview_ui


class WebViewBridgeTests(unittest.TestCase):
    def test_catalog_index_and_ui_entry_exist(self):
        self.assertTrue(webview_ui._ui_index_path().is_file())
        bridge = webview_ui.WebViewBridge()
        idx = bridge.get_catalog_index()
        self.assertEqual(idx['version'], 'v0.8.5')
        self.assertEqual(len(idx['avatars']), 26)
        self.assertEqual(idx['storyMissionCount'], 438)
        preset_ids = {p['id'] for p in idx['materialPresets']}
        self.assertIn('stigmata_cultivation', preset_ids)

    def test_template_edits_preview_and_save_roundtrip(self):
        bridge = webview_ui.WebViewBridge()
        created = bridge.new_template('满级体验号')
        self.assertTrue(created['ok'])
        self.assertTrue(created['state']['hasAccount'])
        self.assertTrue(created['state']['dirty'])
        self.assertEqual(created['state']['captain']['level'], 80)

        # Edit captain currency
        res = bridge.apply_op({'op': 'captain', 'hcoin': 66666})
        self.assertTrue(res['ok'])
        self.assertEqual(res['state']['captain']['hcoin'], 66666)

        # Add stigmata with identified=True
        stig_id = bridge.get_catalog_index()['stigmata'][0]['id']
        res = bridge.apply_op({'op': 'equipment_add', 'kind': 'stigmata', 'id': stig_id, 'identified': True})
        self.assertTrue(res['ok'])

        # Preview changes
        prev = bridge.preview_changes()
        self.assertTrue(prev['ok'])
        self.assertTrue(any('水晶' in line for line in prev['changes']))

        # Save to temp file, reload, edit, and verify backup
        with tempfile.TemporaryDirectory(prefix='bh3-wv-test-') as tmp:
            target = Path(tmp) / 'account.json'
            webview_ui.save_editor.save_new(target, bridge.data)
            loaded = bridge.load_path(str(target))
            self.assertTrue(loaded['ok'])
            self.assertFalse(loaded['state']['dirty'])

            res = bridge.apply_op({'op': 'captain', 'scoin': 888888})
            self.assertTrue(res['ok'])
            self.assertTrue(res['state']['dirty'])

            saved = bridge.save_current()
            self.assertTrue(saved['ok'])
            self.assertFalse(saved['state']['dirty'])
            self.assertTrue(Path(saved['backup']).is_file())
            reloaded = json.loads(target.read_text(encoding='utf-8'))
            self.assertEqual(reloaded['main']['scoin'], 888888)


if __name__ == '__main__':
    unittest.main()
