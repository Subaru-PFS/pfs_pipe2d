import unittest
from types import SimpleNamespace

import lsst.utils.tests
from pfs.pipe2d import gitChangelog
from pfs.pipe2d.gitChangelog import NOT_TAGGED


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


class TestMemory(lsst.utils.tests.MemoryTestCase):
    pass


def setup_module(module):
    lsst.utils.tests.init()


if __name__ == "__main__":
    setup_module(None)
    unittest.main()
