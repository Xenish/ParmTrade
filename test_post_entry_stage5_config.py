import unittest
from post_entry_research.derived_config import (
    DEFAULT_POST_ENTRY_DERIVED_CONFIG, POST_ENTRY_DERIVED_ENGINE_VERSION,
    POST_ENTRY_DERIVED_SCHEMA_VERSION, PostEntryDerivedConfig,
    post_entry_derived_config_hash,
)

class Stage5ConfigTest(unittest.TestCase):
    def test_versions(self):
        self.assertEqual(POST_ENTRY_DERIVED_SCHEMA_VERSION,'1.4')
        self.assertEqual(POST_ENTRY_DERIVED_ENGINE_VERSION,'1.4-shadow')
    def test_default_config(self):
        self.assertEqual(DEFAULT_POST_ENTRY_DERIVED_CONFIG.to_dict(),{'intervalMinutes':15,'deltaWindowsMinutes':[15,30,60]})
    def test_hash_deterministic(self):
        hashes={post_entry_derived_config_hash(DEFAULT_POST_ENTRY_DERIVED_CONFIG) for _ in range(100)}
        self.assertEqual(len(hashes),1); self.assertEqual(len(next(iter(hashes))),64)
    def test_invalid_windows_rejected(self):
        for value in ((15,15),(30,15),(10,30),()):
            with self.subTest(value=value), self.assertRaises((TypeError,ValueError)):
                PostEntryDerivedConfig(delta_windows_minutes=value)
    def test_bool_interval_rejected(self):
        with self.assertRaises(TypeError): PostEntryDerivedConfig(interval_minutes=True)

if __name__=='__main__': unittest.main()
