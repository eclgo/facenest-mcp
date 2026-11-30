# -*- coding: utf-8 -*-
"""Endpoint discovery and the quality of its error messages."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from facenest_mcp.endpoint import EndpointError, load_endpoint  # noqa: E402


class EndpointTest(unittest.TestCase):
    def test_load_explicit_path(self):
        d = tempfile.mkdtemp()
        p = Path(d) / "mcp_endpoint.json"
        p.write_text(json.dumps({"host": "127.0.0.1", "port": 1992,
                                 "token": "abc", "api_version": "1"}), encoding="utf-8")
        ep = load_endpoint(str(p))
        self.assertEqual(ep.base_url, "http://127.0.0.1:1992")
        self.assertEqual(ep.token, "abc")

    def test_missing_file_message_tells_user_what_to_do(self):
        with self.assertRaises(EndpointError) as ctx:
            load_endpoint(str(Path(tempfile.mkdtemp()) / "nope.json"))
        msg = str(ctx.exception)
        self.assertIn("mcp_endpoint.json", msg)
        self.assertIn("Expose the MCP service", msg)

    def test_incomplete_file_is_rejected(self):
        d = tempfile.mkdtemp()
        p = Path(d) / "mcp_endpoint.json"
        p.write_text(json.dumps({"host": "127.0.0.1"}), encoding="utf-8")
        with self.assertRaises(EndpointError) as ctx:
            load_endpoint(str(p))
        self.assertIn("port/token", str(ctx.exception))

    # -- what the auto-detection consults, and what its failure message offers ----------

    def _write_endpoint_in(self, d, port):
        (Path(d) / "mcp_endpoint.json").write_text(
            json.dumps({"host": "127.0.0.1", "port": port, "token": "abc"}), encoding="utf-8")

    def test_facenest_data_dir_env_var_is_consulted(self):
        """Control: the adapter's own data-dir variable puts that folder into the search."""
        d = tempfile.mkdtemp()
        self._write_endpoint_in(d, 1992)
        os.environ["FACENEST_DATA_DIR"] = d
        try:
            self.assertEqual(load_endpoint().port, 1992)
        finally:
            os.environ.pop("FACENEST_DATA_DIR", None)

    def test_face_data_dir_env_var_is_consulted(self):
        """FACE_DATA_DIR is the variable FaceNest itself uses for its data folder; a user
        who set it for the app expects the adapter to follow the same folder."""
        d = tempfile.mkdtemp()
        self._write_endpoint_in(d, 1993)
        os.environ["FACE_DATA_DIR"] = d
        try:
            self.assertEqual(load_endpoint().port, 1993)
        finally:
            os.environ.pop("FACE_DATA_DIR", None)

    def test_sibling_folder_guess_is_gone(self):
        """The old <cwd>/../FaceNest/data candidate guessed one developer's checkout
        layout and could pick up a stale copy and connect to the wrong target, so it is
        out of the list and stays out."""
        from facenest_mcp import endpoint
        guess = str(Path.cwd().parent / "FaceNest" / "data" / "mcp_endpoint.json")
        self.assertNotIn(guess, [str(p) for p in endpoint._candidate_paths()])

    def test_not_found_message_names_the_endpoint_flag(self):
        """A list of tried paths with no next step dead-ends the terminal user: the
        message must name the flag and the page that shows the path."""
        with self.assertRaises(EndpointError) as ctx:
            load_endpoint(str(Path(tempfile.mkdtemp()) / "nope.json"))
        msg = str(ctx.exception)
        self.assertIn("--endpoint", msg)
        self.assertIn("Settings", msg)

    # -- the app's pointer, and several installed copies --------------------------------
    # Pointer assertions patch `_pointer_candidates`: on a machine where FaceNest is
    # installed, the real per-user pointer file exists and would register into the
    # same list, so a test that reads it is asserting against runtime data (T5).

    def _pointer_with(self, d, entries):
        ptr = Path(d) / "mcp_endpoint_pointer.json"
        ptr.write_text(json.dumps({"version": 1, "endpoints": entries}), encoding="utf-8")
        return ptr

    def test_pointer_file_is_found_in_the_per_user_config_folder(self):
        """The adapter looks in the per-user config folder by default; the override
        names a pointer anywhere (the sandbox uses it)."""
        from facenest_mcp import endpoint
        d = tempfile.mkdtemp()
        ptr = self._pointer_with(d, [])
        names = [p.name for p in endpoint._pointer_candidates()]
        self.assertIn("mcp_endpoint_pointer.json", names)
        os.environ["FACENEST_POINTER"] = str(ptr)
        try:
            self.assertEqual(endpoint._pointer_candidates()[0], ptr)
        finally:
            os.environ.pop("FACENEST_POINTER", None)

    def test_pointer_registers_the_portable_install_location(self):
        """A portable install's data folder is unguessable, so the app records its
        endpoint path in a per-user pointer file; the adapter must follow it."""
        from facenest_mcp import endpoint
        d = tempfile.mkdtemp()
        ep = Path(d) / "mcp_endpoint.json"
        ep.write_text(json.dumps({"host": "127.0.0.1", "port": 1996,
                                  "token": "abc"}), encoding="utf-8")
        ptr = self._pointer_with(d, [{"path": str(ep), "updated": 100}])
        with mock.patch.object(endpoint, "_pointer_candidates", return_value=[ptr]):
            self.assertEqual(endpoint._pointer_paths(), [ep])
            with mock.patch.object(endpoint, "_alive", return_value=False), \
                    mock.patch.object(endpoint, "_candidate_paths", return_value=[ep]):
                self.assertEqual(load_endpoint().port, 1996)

    def test_pointer_entries_are_ordered_newest_first(self):
        """Two installed copies each register an entry; the runner must consider the
        most recently started one first."""
        from facenest_mcp import endpoint
        d = tempfile.mkdtemp()
        old = Path(d) / "old.json"
        new = Path(d) / "new.json"
        for p in (old, new):
            p.write_text(json.dumps({"host": "127.0.0.1", "port": 65101,
                                     "token": "abc"}), encoding="utf-8")
        ptr = self._pointer_with(d, [
            {"path": str(old), "updated": 100},
            {"path": str(new), "updated": 200},
        ])
        with mock.patch.object(endpoint, "_pointer_candidates", return_value=[ptr]):
            self.assertEqual(endpoint._pointer_paths()[:2], [new, old])

    def test_a_reachable_copy_wins_over_the_newest_one(self):
        """With the newer copy not running, the reachable (older) one is used, so a
        stale registration cannot shadow the app the user is actually looking at."""
        from facenest_mcp import endpoint
        d = tempfile.mkdtemp()
        old = Path(d) / "old.json"
        new = Path(d) / "new.json"
        old.write_text(json.dumps({"host": "127.0.0.1", "port": 65101,
                                   "token": "abc"}), encoding="utf-8")
        new.write_text(json.dumps({"host": "127.0.0.1", "port": 65102,
                                   "token": "abc"}), encoding="utf-8")
        with mock.patch.object(endpoint, "_candidate_paths", return_value=[new, old]), \
                mock.patch.object(endpoint, "_alive",
                                  side_effect=lambda ep, timeout=0.4: ep.port == 65101):
            self.assertEqual(load_endpoint().port, 65101)

    def test_pointer_holds_paths_not_the_token(self):
        """The pointer is readable by any process; it must never carry the token."""
        from facenest_mcp import endpoint
        d = tempfile.mkdtemp()
        ep = Path(d) / "mcp_endpoint.json"
        ep.write_text(json.dumps({"host": "127.0.0.1", "port": 1997,
                                  "token": "secret-from-endpoint"}), encoding="utf-8")
        ptr = self._pointer_with(d, [{"path": str(ep), "updated": 100}])
        raw = ptr.read_text(encoding="utf-8")
        self.assertNotIn("secret-from-endpoint", raw)
        with mock.patch.object(endpoint, "_alive", return_value=True), \
                mock.patch.object(endpoint, "_candidate_paths", return_value=[ep]):
            self.assertEqual(load_endpoint().token, "secret-from-endpoint")


if __name__ == "__main__":
    unittest.main()
