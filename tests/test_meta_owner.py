import os
import unittest
from unittest import mock

from core.owner import is_owner, owner_chat_id


class TestOwner(unittest.TestCase):
    def test_owner_by_default_username(self):
        self.assertTrue(is_owner(1, "MATIN_0893"))
        self.assertTrue(is_owner(1, "@matin_0893"))
        self.assertFalse(is_owner(2, "someone"))
        self.assertFalse(is_owner(2, None))

    def test_explicit_owner_id_wins(self):
        with mock.patch.dict(os.environ, {"MATIN_OWNER_ID": "42", "MATIN_OWNER_USERNAME": ""}):
            self.assertTrue(is_owner(42, None))
            self.assertFalse(is_owner(1, "MATIN_0893"))
            self.assertEqual(owner_chat_id(), 42)


if __name__ == "__main__":
    unittest.main()
