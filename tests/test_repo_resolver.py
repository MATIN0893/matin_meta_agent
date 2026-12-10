import os
import sys
import unittest
from unittest import mock

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from core import coding_agent, repo_resolver

REPOS = [
    {"full_name": "MATIN0893/addition_utils", "name": "addition_utils", "description": "utils", "language": "Python", "default_branch": "master"},
    {"full_name": "MATIN0893/forge_cloud_bot", "name": "forge_cloud_bot", "description": "telegram bot", "language": "Python", "default_branch": "main"},
]


class TestResolveRepo(unittest.TestCase):

    def setUp(self):
        patcher = mock.patch.object(repo_resolver, "_load_repos", return_value=REPOS)
        self.addCleanup(patcher.stop)
        patcher.start()

    def test_explicit_slug(self):
        result = repo_resolver.resolve_repo("добавь тест в MATIN0893/forge_cloud_bot")
        self.assertEqual(result["repo"], "MATIN0893/forge_cloud_bot")
        self.assertEqual(result["base_branch"], "main")
        self.assertEqual(result["source"], "explicit")

    def test_name_mention(self):
        result = repo_resolver.resolve_repo("почини addition_utils, падает тест")
        self.assertEqual(result["repo"], "MATIN0893/addition_utils")
        self.assertEqual(result["source"], "match")

    def test_issue_url_uses_repo_and_context(self):
        with mock.patch.object(repo_resolver, "_issue_context", return_value="issue text") as issue:
            result = repo_resolver.resolve_repo("почини https://github.com/MATIN0893/addition_utils/issues/7")
        self.assertEqual(result["repo"], "MATIN0893/addition_utils")
        self.assertEqual(result["context"], "issue text")
        self.assertEqual(result["issue"], 7)
        issue.assert_called_once_with("MATIN0893/addition_utils", 7)

    def test_llm_choice(self):
        with mock.patch("core.llm_client.call_llm", return_value='{"repo": "MATIN0893/forge_cloud_bot"}') as llm:
            result = repo_resolver.resolve_repo("сделай чтобы бот отвечал быстрее")
        self.assertEqual(result["repo"], "MATIN0893/forge_cloud_bot")
        self.assertEqual(result["source"], "llm")
        self.assertTrue(llm.called)

    def test_new_project(self):
        with mock.patch("core.llm_client.call_llm", return_value='{"repo": "new"}'):
            result = repo_resolver.resolve_repo("напиши игру змейка")
        self.assertEqual(result["repo"], "")
        self.assertEqual(result["source"], "new")


class TestFeatureBranch(unittest.TestCase):

    def test_slug_and_uniqueness(self):
        first = coding_agent._feature_branch("Почини баг в checkout")
        second = coding_agent._feature_branch("Почини баг в checkout")
        self.assertTrue(first.startswith("matin/"))
        self.assertNotEqual(first, second)


if __name__ == "__main__":
    unittest.main()
