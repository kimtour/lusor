"""Maintenance for two specific public PR heads. Only the publish job has write access."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request

repo = os.environ["GITHUB_REPOSITORY"]
number, branch, base = {
    "kimtour/lusor": (263, "docs/samsung-display-verification", "e8046466e31fd242bde34fdf4a09f6af4a6a8e65"),
    "kimtour/phone-cli": (82, "fix/snapshot-diagnostic", "ce25e962d5a3014b56a48d0053404fadeeb71594"),
}[repo]
rust = number == 82
upstream = repo.replace("kimtour/", "lusor-ai/")
proof = os.getenv("PROOF") == "true"
target = "ci/lusor-repair-proof" if proof else branch
source = Path("source")
paths = (["crates/lusor-drivers/src/interact.rs"] if rust else [
    "skills/settings/SKILL.md", "skills/settings/references/samsung-display.md",
    "skills/settings/verification.json"])
marker = "ci: repair verified Lusor checks"


def require(ok, message):
    if not ok:
        raise SystemExit(message)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=source, text=True).strip()


def api(path):
    req = urllib.request.Request("https://api.github.com/repos/" + upstream + "/" + path,
                                 headers={"User-Agent": "lusor-fork-check"})
    with urllib.request.urlopen(req, timeout=30) as res:
        return json.load(res)


def output(key, value):
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        print(f"{key}={value}", file=f)


def state():
    pr = api(f"pulls/{number}")
    if pr["state"] != "open":
        print("PR closed. No change.")
        return None, False
    h = pr["head"]
    require(h["repo"]["full_name"] == repo and h["ref"] == branch, "Unexpected PR head")
    sha = h["sha"]
    runs = api(f"actions/runs?head_sha={sha}&event=pull_request&per_page=100")["workflow_runs"]
    ci = [r for r in runs if r["name"] == "CI" and r["head_sha"] == sha]
    latest = max(ci, key=lambda r: r["id"], default={})
    print(upstream, number, sha, latest.get("html_url"), latest.get("conclusion") or latest.get("status", "waiting"))
    return sha, latest.get("conclusion") == "failure"


def checkout():
    source.mkdir()
    git("init", "-q")
    git("remote", "add", "origin", f"https://github.com/{repo}.git")
    git("fetch", "-q", "--depth=40", "origin", f"refs/heads/{target}")
    git("checkout", "-q", "--detach", "FETCH_HEAD")
    sha = git("rev-parse", "HEAD")
    require(set(git("diff", "--name-only", base, sha).splitlines()) <= set(paths),
            "Unexpected changes outside reviewed PR scope")
    for name in paths:
        require(git("ls-files", "-s", "--", name).startswith("100644 "), "Unexpected file mode")
    print("Checked out", repo, target, sha)
    return sha


def validate():
    for name in paths:
        data = (source / name).read_text()
        require(data.endswith("\n") and not re.search(r"[ \t]+$", data, re.M),
                "Whitespace error in " + name)
    if rust:
        subprocess.run(["rustfmt", "+1.94.1", "--edition", "2021", "--check", paths[0]],
                       cwd=source, check=True)
        require('was not found on snapshot seq {searched_seq} (element count: {count}, current seq: {current_seq})' in data,
                "Diagnostic must pair the count with the searched snapshot")
        return
    skill, guide, records = [(source / n).read_text() for n in paths]
    require("[Verify display options](references/samsung-display.md)" in skill, "Broken Samsung link")
    require(skill.startswith("---\nname: settings\n") and "---\n" in skill[4:], "Missing frontmatter")
    require("--" not in skill.split("---", 2)[-1] and not re.search("[–—]", skill + guide),
            "Unexpected punctuation")
    old = json.loads(git("show", base + ":" + paths[2]))["runs"]
    rows = json.loads(records)["runs"]
    require(rows[:len(old)] == old and len(rows) == len(old) + 4, "Unexpected verification history")
    for row, label in zip(rows[len(old):], ["motion smoothness", "screen mode", "dark mode", "screen timeout"]):
        require(label in guide.lower() and label in row["task"].lower() and row["result"] == "pass"
                and row["device"] == "Samsung SM-A175F", "Check device records manually")
    require(json.dumps(json.loads(records), indent=2, ensure_ascii=False) + "\n" == records,
            "JSON formatting differs")


def repair():
    for name in paths:
        path = source / name
        data = re.sub(r"[ \t]+$", "", path.read_text(), flags=re.M).rstrip("\n") + "\n"
        if rust:
            data = data.replace("was not found on snapshot seq {current_seq} (element count: {count},",
                                "was not found on snapshot seq {searched_seq} (element count: {count},")
        elif name.endswith("SKILL.md"):
            data = re.sub(r"\[Verify display options\]\((?:\./)?(?:references/)?samsung-display\.md\)",
                          "[Verify display options](references/samsung-display.md)", data)
        elif name.endswith(".json"):
            fixed = json.dumps(json.loads(data), indent=2, ensure_ascii=False) + "\n"
            require(re.sub(r"\s", "", fixed) == re.sub(r"\s", "", data), "Refuse to change evidence")
            data = fixed
        path.write_text(data)
    if rust:
        subprocess.run(["rustfmt", "+1.94.1", "--edition", "2021", paths[0]], cwd=source, check=True)


def prepare():
    if not proof:
        head, failed = state()
        if not failed:
            print("No failed upstream CI on the current head. No write.")
            return
    sha = checkout()
    if not proof:
        require(sha == head, "PR head changed")
        require(not git("log", "-1", "--format=%s").startswith(marker), "Previous repair failed. Review required.")
    try:
        validate()
    except (SystemExit, subprocess.CalledProcessError, ValueError) as err:
        print("Reproduced failure:", err)
    else:
        raise SystemExit("No supported fault reproduced. Inspect upstream job logs.")
    repair()
    validate()
    git("add", "--", *paths)
    git("diff", "--cached", "--check")
    tree = git("write-tree")
    require(tree != git("rev-parse", "HEAD^{tree}"), "Empty repair")
    print(git("diff", "--cached", "--stat"))
    output("head", sha)
    output("tree", tree)


def publish():
    sha = checkout()
    require(sha == os.environ["EXPECTED_HEAD"], "Stale repair")
    if not proof:
        require(state() == (sha, True), "PR or CI state changed")
    repair()
    validate()
    git("add", "--", *paths)
    require(git("write-tree") == os.environ["TESTED_TREE"], "Candidate differs from tested tree")
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git("commit", "-s", "-m", marker, "-m", "Automated repair of the scoped check on " + sha)
    token = os.environ["PUSH_TOKEN"]
    auth = base64.b64encode(("x-access-token:" + token).encode()).decode()
    env = dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
               GIT_CONFIG_VALUE_0="Authorization: Basic " + auth)
    subprocess.run(["git", "push", "origin", f"HEAD:refs/heads/{target}"], env=env, cwd=source, check=True)
    new = git("rev-parse", "HEAD")
    require(git("ls-remote", "origin", "refs/heads/" + target).split()[0] == new, "Remote SHA mismatch")
    output("commit", new)
    print("Verified remote commit", new)


def verify():
    require(checkout() == os.environ["NEW_HEAD"], "Unexpected remote revision")
    require(git("rev-parse", "HEAD^{tree}") == os.environ["TESTED_TREE"], "Unexpected remote tree")
    validate()
    print("Confirmed published tree matches the tested candidate")


if __name__ == "__main__":
    {"prepare": prepare, "publish": publish, "verify": verify}[sys.argv[1]]()
