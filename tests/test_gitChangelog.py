import dbm
import io
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import lsst.utils.tests
from pfs.pipe2d import gitChangelog
from pfs.pipe2d.gitChangelog import NOT_TAGGED, TicketInfo


def makeCommit(sha, message, parent=None):
    """Make a fake ``github.Commit.Commit``"""
    return SimpleNamespace(
        sha=sha,
        raw_data={"commit": {"message": message}},
        parents=[parent] if parent is not None else [],
    )


class GitChangelogTestCase(lsst.utils.tests.TestCase):
    def testTicketsForTags(self):
        """Merge commits with a message body are recognised"""
        messages = [
            "Initial commit",
            "Merge branch 'tickets/PIPE2D-1'\n\n",
            "Merge pull request #412 from Subaru-PFS/tickets/PIPE2D-2\n\nPIPE2D-2: do something\n",
            "Some direct commit\n\nMentions tickets/PIPE2D-99\n",
            "Merge branch 'tickets/PIPE2D-3'\n\nCo-Authored-By: Somebody <somebody@example.com>\n\n",
        ]
        commit = None
        for ii, message in enumerate(messages):
            commit = makeCommit(f"sha{ii}", message, commit)
        repo = SimpleNamespace(
            full_name="test/repo",
            get_branch=lambda name: SimpleNamespace(commit=commit),
        )
        tagTickets = gitChangelog.getTicketsForTags(
            repo, "master", {"sha0": "w.2026.00", "sha1": "w.2026.01"}
        )
        self.assertEqual(tagTickets, {NOT_TAGGED: {"PIPE2D-2", "PIPE2D-3"}, "w.2026.01": {"PIPE2D-1"}})

    def testRedFlag(self):
        """Tickets that are not done are flagged"""
        infos = {
            "PIPE2D-1": TicketInfo("Finished {thing}", "Done"),
            "PIPE2D-2": TicketInfo("Unfinished <thing>", "In Review"),
        }
        writer = io.StringIO()
        with mock.patch.object(gitChangelog, "getTicketInfo", infos.__getitem__):
            gitChangelog.writeTagSummary(
                writer, "w.2026.01", {"PIPE2D-1": {"drp_stella"}, "PIPE2D-2": {"obs_pfs"}}
            )
        lines = {line for line in writer.getvalue().split("\n") if line.startswith("<li>")}
        self.assertEqual(len(lines), 2)
        done = [line for line in lines if "PIPE2D-1" in line][0]
        notDone = [line for line in lines if "PIPE2D-2" in line][0]
        self.assertNotIn("&#x1F6A9;", done)
        self.assertIn("Finished {thing}", done)
        self.assertIn("&#x1F6A9; In Review", notDone)
        self.assertIn("Unfinished &lt;thing&gt;", notDone)

    def testTicketCache(self):
        """Only done tickets are cached"""
        responses = {
            "PIPE2D-1": {"fields": {"summary": "One", "status": {"name": "Done"}}},
            "PIPE2D-2": {"fields": {"summary": "Two", "status": {"name": "In Review"}}},
        }
        calls = []

        def get(url):
            ticket = url.split("/")[-1].split("?")[0]
            calls.append(ticket)
            return SimpleNamespace(json=lambda: responses[ticket])

        with tempfile.TemporaryDirectory() as tempDir:
            cache = os.path.join(tempDir, "ticket.cache")
            with mock.patch.object(gitChangelog, "JIRA_TICKET_CACHE", cache), mock.patch.object(
                gitChangelog.requests, "get", get
            ):
                # Old-style cache entry: summary only
                with dbm.open(cache, "c") as db:
                    db["PIPE2D-1"] = "Old summary".encode("UTF-8")

                for _ in range(2):
                    self.assertEqual(gitChangelog.getTicketInfo("PIPE2D-1"), TicketInfo("One", "Done"))
                    self.assertEqual(gitChangelog.getTicketInfo("PIPE2D-2"), TicketInfo("Two", "In Review"))
        self.assertEqual(calls, ["PIPE2D-1", "PIPE2D-2", "PIPE2D-2"])


class TestMemory(lsst.utils.tests.MemoryTestCase):
    pass


def setup_module(module):
    lsst.utils.tests.init()


if __name__ == "__main__":
    setup_module(None)
    unittest.main()
