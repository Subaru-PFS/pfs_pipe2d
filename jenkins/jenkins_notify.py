#!/usr/bin/env python

import os

from pfs.pipe2d.jenkins.slack import postSlack
from pfs.pipe2d.jenkins.email import sendEmail
from pfs.pipe2d.jenkins.users import getUser


def readSummary(filename, maxLines=2):
    """Read the head of a summary file, for inclusion in the notification

    We read lines up to the first blank line, to a maximum of ``maxLines``.

    Parameters
    ----------
    filename : `str`
        Name of summary file (e.g., ``checks/summary.md`` from
        ``pfsPipe2dChecks.py``).
    maxLines : `int`, optional
        Maximum number of lines to read.

    Returns
    -------
    summary : `str` or `None`
        Head of the summary, or ``None`` if the file is not available.
    """
    if not filename or not os.path.exists(filename):
        return None
    lines = []
    with open(filename) as fd:
        for line in fd:
            line = line.rstrip()
            if not line or len(lines) >= maxLines:
                break
            lines.append(line)
    return "\n".join(lines) if lines else None


def jenkinsNotify(workdir, username, description, failed=None, disable=False, summary=None):
    """Notify a user of the disposition of a Jenkins run

    We send a Slack message and an e-mail.

    Parameters
    ----------
    workdir : `str`
        Work directory for Jenkins run.
    username : `str`
        Username for originator of Jenkins run.
    description : `str`
        Description of Jenkins run (build number).
    failed : `str`, optional
        Jenkins state at failure, or ``None`` for success.
    disable : `bool`, optional
        Disable actually doing anything?
    summary : `str`, optional
        Filename of a summary (markdown) whose first lines are included in
        the message, if it exists.
    """
    user = getUser(username)
    status = f"failed at {failed}" if failed else "was successful"
    slackMessage = f"<@{user.slack}>: Jenkins build {description} {status}. See `{workdir}` for results."
    emailMessage = f"Jenkins build {description} {status}. See {workdir} for results."
    summaryText = readSummary(summary)
    if summaryText:
        slackMessage += "\n" + summaryText.replace("**", "*")  # Slack uses a single '*' for bold
        emailMessage += "\n\n" + summaryText.replace("**", "")
    postSlack(slackMessage, disable=disable)
    sendEmail(getUser().email, user.email, f"Jenkins build {description}", emailMessage, disable=disable)


def main():
    """Notify originator of Jenkins result"""
    from argparse import ArgumentParser
    parser = ArgumentParser(description="Notify originator of Jenkins result")
    parser.add_argument("--workdir", required=True, help="Work directory for Jenkins run")
    parser.add_argument("--username", required=True, help="Username for originator")
    parser.add_argument("--description", required=True, help="Description of the build")
    parser.add_argument("--failed", default=None, help="Jenkins state at failure; ")
    parser.add_argument("--disable", default=False, action="store_true",
                        help="Don't actually send/post anything?")
    parser.add_argument("--summary", default=None,
                        help="Summary file whose first lines are included in the message, if it exists")
    args = parser.parse_args()
    return jenkinsNotify(**vars(args))


if __name__ == "__main__":
    main()
