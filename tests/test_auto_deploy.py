"""scripts/auto_deploy.sh: every guard, with a throwaway git repo and stubbed gh / curl / deploy script (nothing real is touched)."""
import os, subprocess, textwrap
import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "auto_deploy.sh")


def sh(*a, cwd=None, env=None):
    return subprocess.run(a, cwd=cwd, env=env, capture_output=True, text=True, check=True).stdout.strip()


class Rig:
    def __init__(self, tmp):
        self.t = str(tmp)
        o, self.repo = os.path.join(self.t, "origin"), os.path.join(self.t, "repo")
        sh("git", "init", "-q", "-b", "main", o)
        self.commit(o, "a")
        sh("git", "clone", "-q", o, self.repo)
        self.origin = o
        self.live = self.rev(self.repo)[:7]
        self.commit(o, "b")                                           # the new main commit
        self.target = self.rev(o)
        self.state, self.bin = os.path.join(self.t, "state"), os.path.join(self.t, "bin")
        self.rel = os.path.join(self.t, "releases")
        os.makedirs(os.path.join(self.rel, self.live)); os.makedirs(self.bin); os.makedirs(self.state)
        self.cur = os.path.join(self.t, "current")
        os.symlink(os.path.join(self.rel, self.live), self.cur)
        self.w("ci", "completed:success\ncompleted:success\n"); self.w("act", '{"clients":2,"busy":0}\n200'); self.w("deploy_rc", "0"); self.w("deploy_out", "DONE")
        self.stub("gh", 'cat "$RIG/ci"')
        self.stub("curl", 'case "$*" in *api/activity*) cat "$RIG/act";; *) echo "$*" >> "$RIG/atq";; esac')
        self.stub("deploy", 'echo "$@" >> "$RIG/deploy_calls"; cat "$RIG/deploy_out"; exit $(cat "$RIG/deploy_rc")')

    def commit(self, repo, name):
        open(os.path.join(repo, name), "w").write(name)
        sh("git", "-C", repo, "add", "-A")
        sh("git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", name)

    def rev(self, repo): return sh("git", "-C", repo, "rev-parse", "HEAD")
    def w(self, name, text): open(os.path.join(self.t, name), "w").write(text)
    def r(self, name):
        p = os.path.join(self.t, name)
        return open(p).read() if os.path.exists(p) else ""

    def stub(self, name, body):
        p = os.path.join(self.t, "bin", name)
        open(p, "w").write("#!/bin/bash\n" + body + "\n"); os.chmod(p, 0o755)

    def run(self, **extra):
        env = dict(os.environ, RIG=self.t, PATH=self.bin + ":" + os.environ["PATH"], NINA_REPO=self.repo, NINA_CURRENT=self.cur, NINA_STATE=self.state,
                   NINA_AUTH_DIR=self.t, NINA_DEPLOY_CMD=os.path.join(self.bin, "deploy"), ATQ_URL="http://atq.invalid", **extra)
        p = subprocess.run(["bash", SCRIPT], env=env, capture_output=True, text=True, timeout=60)
        return p.returncode, p.stdout + p.stderr


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def test_deploys_when_green_idle_and_on_main(rig):
    rc, out = rig.run()
    assert rc == 0 and "DONE" in out
    assert rig.r("deploy_calls").strip() == rig.target + " --force"


def test_up_to_date_is_silent(rig):
    os.remove(rig.cur); os.makedirs(os.path.join(rig.rel, rig.target[:7])); os.symlink(os.path.join(rig.rel, rig.target[:7]), rig.cur)
    rc, out = rig.run()
    assert rc == 0 and out.strip() == "" and not rig.r("deploy_calls")


@pytest.mark.parametrize("ci,why", [("completed:success\nin_progress:none\n", "still running"), ("", "no CI runs")])
def test_waits_for_ci(rig, ci, why):
    rig.w("ci", ci)
    rc, out = rig.run()
    assert rc == 0 and not rig.r("deploy_calls") and not os.path.exists(os.path.join(rig.state, "autodeploy.failed"))


def test_red_ci_never_deploys_and_is_remembered(rig):
    rig.w("ci", "completed:success\ncompleted:failure\n")
    rc, out = rig.run()
    assert "not green" in out and not rig.r("deploy_calls") and open(os.path.join(rig.state, "autodeploy.failed")).read().strip() == rig.target
    assert "atq.invalid/tasks" in rig.r("atq")
    rig.w("ci", "completed:success\n")                                     # even if CI turns green later, a marked commit needs a manual retry
    rc, out = rig.run()
    assert "already failed" in out and not rig.r("deploy_calls")


def test_waits_while_a_session_is_busy(rig):
    rig.w("act", '{"clients":2,"busy":1}\n200')
    rc, out = rig.run()
    assert "in use" in out and not rig.r("deploy_calls")


def test_old_release_without_activity_endpoint_is_not_guessed(rig):
    rig.w("act", "not found\n404")
    rc, out = rig.run()
    assert "deploy once by hand" in out and not rig.r("deploy_calls")


def test_never_overwrites_a_branch_release(rig):
    sh("git", "-C", rig.repo, "checkout", "-q", "-b", "feat")
    rig.commit(rig.repo, "feature")
    branch7 = rig.rev(rig.repo)[:7]
    os.remove(rig.cur); os.makedirs(os.path.join(rig.rel, branch7)); os.symlink(os.path.join(rig.rel, branch7), rig.cur)
    rc, out = rig.run()
    assert "not on main" in out and not rig.r("deploy_calls")


def test_unknown_live_release_is_left_alone(rig):
    os.remove(rig.cur); os.makedirs(os.path.join(rig.t, "legacy")); os.symlink(os.path.join(rig.t, "legacy"), rig.cur)
    rc, out = rig.run()
    assert "not a known commit" in out and not rig.r("deploy_calls")


def test_kill_switch(rig):
    open(os.path.join(rig.state, "autodeploy.off"), "w").close()
    rc, out = rig.run()
    assert "disabled" in out and not rig.r("deploy_calls")


def test_dry_run(rig):
    rc, out = rig.run(NINA_AUTODEPLOY_DRY="1")
    assert "DRY RUN" in out and not rig.r("deploy_calls")


def test_failed_deploy_with_rollback_is_marked_reported_and_not_retried(rig):
    rig.w("deploy_rc", "1"); rig.w("deploy_out", "NEW RELEASE FAILED its smoke test\nROLLED BACK: x is serving again")
    rc, out = rig.run()
    assert rc == 1 and "rolled back" in out
    assert open(os.path.join(rig.state, "autodeploy.failed")).read().strip() == rig.target
    assert '"priority":8' in rig.r("atq")
    rc, out = rig.run()
    assert rc == 0 and "already failed" in out and len(rig.r("deploy_calls").splitlines()) == 1


def test_failed_deploy_without_rollback_escalates_p0(rig):
    rig.w("deploy_rc", "1"); rig.w("deploy_out", "ERROR: rollback target did not come up either")
    rc, out = rig.run()
    assert rc == 1 and "VOICE MAY BE DOWN" in out and "escalate_user" in rig.r("atq") and '"priority":10' in rig.r("atq")
