import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer

from finance_budget.model import Budget
from finance_budget.server import App, make_handler


class Server(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = os.path.join(self.tmp.name, "budget.db")
        b = Budget(path)
        self.acct = b.add_account("Checking", "checking", 50000)
        b.close()
        self.app = App(path)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.app))
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.app.budget.close)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def call(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Host": f"127.0.0.1:{self.port}", **(headers or {})}
        if isinstance(body, dict):
            body = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=body, headers=hdrs)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, r.getheader("Content-Type") or "", data

    def test_page_and_its_files(self):
        for path, kind in (("/", "text/html"), ("/app.js", "javascript"), ("/app.css", "text/css"), ("/icons.js", "javascript")):
            status, ctype, body = self.call("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn(kind, ctype)
        status, _, body = self.call("GET", "/")
        self.assertIn(b"<title>Finance Budget</title>", body)
        self.assertEqual(self.call("GET", "/../model.py")[0], 404)

    def test_state_and_changes_go_through_the_engine(self):
        status, _, body = self.call("GET", "/api/budget/state")
        self.assertEqual(status, 200)
        self.assertIn("month", json.loads(body))
        status, _, body = self.call("POST", "/api/budget/do", {"action": "add_group", "name": "Bills"})
        self.assertEqual(status, 200, body)
        status, _, body = self.call("POST", "/api/budget/do", {"action": "no_such_action"})
        self.assertEqual(status, 400)
        self.assertIn("error", json.loads(body))

    def test_other_hosts_and_sites_are_refused(self):
        self.assertEqual(self.call("GET", "/api/budget/state", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.call("POST", "/api/budget/do", {"action": "add_group", "name": "x"},
                                   headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("POST", "/api/budget/do", b'{"action":"add_group"}', {"Content-Type": "text/plain"})[0], 403)
        self.assertEqual(self.call("POST", "/api/upload?path=a.csv", b"x", {"Content-Type": "application/octet-stream"})[0], 403)

    def test_bank_file_import_and_cleanup(self):
        csv = b"Date,Description,Amount\n" + f"{__import__('datetime').date.today():%m/%d/%Y},COFFEE SHOP,-4.50\n".encode()
        status, _, body = self.call("POST", "/api/upload?path=../../bank.csv", csv,
                                    {"Content-Type": "application/octet-stream", "X-Capture-Upload": "1"})
        self.assertEqual(status, 200, body)
        name = json.loads(body)["name"]
        self.assertNotIn("/", name)
        self.assertTrue((self.app.incoming / name).is_file())
        status, _, body = self.call("POST", "/api/budget/import/preview", {"account": self.acct, "file": name})
        self.assertEqual(status, 200, body)
        preview = json.loads(body)
        self.assertEqual(len(preview["rows"]), 1)
        status, _, body = self.call("POST", "/api/budget/import/commit", {"account": self.acct, "file": name,
                                    "start": preview["start"], "invert": preview["invert"],
                                    "keep": [r["id"] for r in preview["rows"]], "categories": {}})
        self.assertEqual(status, 200, body)
        self.assertFalse((self.app.incoming / name).exists())
        status, ctype, body = self.call("GET", "/api/budget/export")
        self.assertEqual(status, 200)
        self.assertIn(b"COFFEE SHOP", body)
        self.assertEqual(self.call("POST", "/api/budget/import/preview", {"account": self.acct, "file": "../x"})[0], 400)


if __name__ == "__main__":
    unittest.main()
