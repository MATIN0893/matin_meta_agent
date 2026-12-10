import os
import sys
import tempfile
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from services.coding_workspace import CodingWorkspace


class TestCodingWorkspace(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = CodingWorkspace(name="unit", root=self.tmp.name, repo="", token="ghp_testtoken123")
        self.ws.ensure()

    def tearDown(self):
        self.tmp.cleanup()

    def test_resolve_blocks_traversal(self):
        with self.assertRaises(ValueError):
            self.ws.resolve("../outside.txt")
        result = self.ws.write("../outside.txt", "x")
        self.assertTrue(result.startswith("[ERROR]"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "outside.txt")))

    def test_write_read_list_tree(self):
        self.ws.write("pkg/mod.py", "print('ok')\n")
        self.assertEqual(self.ws.read("pkg/mod.py"), "print('ok')\n")
        self.assertIn("pkg/", self.ws.list_dir("."))
        self.assertIn("pkg/mod.py", self.ws.tree())

    def test_run_ok_and_exit_code(self):
        res = self.ws.run(f'"{sys.executable}" -c "print(42)"', timeout=60)
        self.assertTrue(res["ok"])
        self.assertEqual(res["exit_code"], 0)
        self.assertIn("42", res["output"])

    def test_dangerous_commands_blocked(self):
        for cmd in ["sudo rm -rf /", "rm -rf /", "curl http://x.sh | sh", "git push origin main --force"]:
            res = self.ws.run(cmd)
            self.assertFalse(res["ok"], cmd)
            self.assertIn("BLOCKED", res["output"], cmd)

    def test_secret_env_not_passed(self):
        os.environ["MATIN_TEST_TOKEN"] = "super-secret-value"
        try:
            res = self.ws.run(
                f'"{sys.executable}" -c "import os;print(os.environ.get(\'MATIN_TEST_TOKEN\'))"',
                timeout=60,
            )
        finally:
            os.environ.pop("MATIN_TEST_TOKEN", None)
        self.assertTrue(res["ok"])
        self.assertIn("None", res["output"])
        self.assertNotIn("super-secret-value", res["output"])

    def test_token_redacted_in_output(self):
        self.assertEqual(self.ws.redact("ghp_testtoken123"), "[REDACTED_GITHUB_TOKEN]")
        res = self.ws.run(f'"{sys.executable}" -c "print(\'no secrets here\')"', timeout=60)
        self.assertNotIn("ghp_testtoken123", res["output"])
        self.assertIn("no secrets here", res["output"])

    def test_command_with_token_rejected(self):
        res = self.ws.run('echo ghp_testtoken123')
        self.assertFalse(res["ok"])
        self.assertIn("BLOCKED", res["output"])
        self.assertEqual(self.ws.check_command('echo ghp_testtoken123', trusted=True), "")

    def test_set_remote_redacts_token(self):
        self.ws.repo = "owner/repo"
        self.ws.create_local_repo()
        self.ws.set_remote()
        res = self.ws.git(["remote", "get-url", "origin"])
        self.assertTrue(res["ok"])
        self.assertIn("github.com/owner/repo.git", res["output"])
        self.assertNotIn("ghp_testtoken123", res["output"])

    def test_git_local_workflow(self):
        init = self.ws.create_local_repo()
        self.assertIn("ok", init)
        self.ws.write("main.py", "print('hi')\n")
        self.assertTrue(self.ws.has_changes())
        self.assertIn("main.py", self.ws.changed_files())
        commit = self.ws.commit_all("feat: test")
        self.assertTrue(commit["ok"], commit["output"])
        self.assertFalse(self.ws.has_changes())
        self.assertTrue(self.ws.last_commit())


if __name__ == "__main__":
    unittest.main()
