"""The daily dbt run in GitHub Actions: who may assume the AWS role, what the role may do, and what the workflow runs.

Terraform and GitHub cannot run inside the tests, so these tests read the text of infra/github_oidc.tf,
.github/workflows/dbt-daily.yml and the dbt profile, and check that they agree with each other.
They catch the quiet mistakes: a role that any branch can assume, a write right on the source tables, a secret name
that the workflow uses but the README never explains.
"""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
OIDC = (ROOT / "infra" / "github_oidc.tf").read_text()
VARIABLES = (ROOT / "infra" / "variables.tf").read_text()
OUTPUTS = (ROOT / "infra" / "outputs.tf").read_text()
ATHENA = (ROOT / "infra" / "athena.tf").read_text()
TOPUP_TF = (ROOT / "infra" / "topup.tf").read_text()
INFRA_README = (ROOT / "infra" / "README.md").read_text()
WORKFLOW_TEXT = (ROOT / ".github" / "workflows" / "dbt-daily.yml").read_text()
WORKFLOW = yaml.safe_load(WORKFLOW_TEXT)
PROFILE = yaml.safe_load((ROOT / "dbt" / "profiles.yml").read_text())["mandimind"]["outputs"]["dev"]


def brace_block(text, start):
    depth, i = 0, text.index("{", start)
    for j in range(i, len(text)):
        depth += text[j] == "{"
        depth -= text[j] == "}"
        if depth == 0:
            return text[start:j + 1]
    raise AssertionError("no closing brace")


def statement(sid):
    """The policy statement with this sid."""
    at = re.search(rf'sid\s*=\s*"{sid}"', OIDC).start()
    return brace_block(OIDC, OIDC.rindex("statement {", 0, at))


TRUST = brace_block(OIDC, OIDC.index('data "aws_iam_policy_document" "github_assume"'))
POLICY = brace_block(OIDC, OIDC.index('data "aws_iam_policy_document" "github_dbt"'))
SIDS = re.findall(r'sid\s*=\s*"(\w+)"', POLICY)
TRIGGERS = WORKFLOW[True]                      # YAML reads the key `on` as the value True


# ---- who may assume the role ----
def test_only_the_web_identity_login_is_allowed_and_only_from_github():
    assert re.findall(r'actions\s*=\s*\[([^\]]*)\]', TRUST) == ['"sts:AssumeRoleWithWebIdentity"']
    assert re.search(r'type\s*=\s*"Federated"', TRUST)


def test_the_token_must_be_for_aws_and_from_the_main_branch_of_this_repository():
    conditions = re.findall(r'condition\s*\{\s*test\s*=\s*"(\w+)"\s*variable\s*=\s*"([^"]+)"\s*values\s*=\s*(.+?)\n\s*\}', TRUST, re.S)
    by_variable = {v: (t, vals.strip()) for t, v, vals in conditions}
    assert by_variable["token.actions.githubusercontent.com:aud"] == ("StringEquals", '["sts.amazonaws.com"]')
    test, values = by_variable["token.actions.githubusercontent.com:sub"]
    assert test == "StringEquals" and values == "[local.github_subject]"          # exact text, no wildcard
    subject = re.search(r'github_subject\s*=\s*"([^"]+)"', OIDC).group(1)
    assert subject == ("repo:${local.github_owner}@${var.github_owner_id}/${local.github_name}@${var.github_repo_id}"
                       ":ref:refs/heads/main")
    assert "*" not in subject and "pull_request" not in subject


def default(name):
    return re.search(rf'variable "{name}".*?default\s*=\s*"([^"]+)"', VARIABLES, re.S).group(1)


def test_the_subject_built_from_the_defaults_is_the_one_github_really_sends():
    """CloudTrail showed this exact text on 2027-01-01 when the first run was refused (GitHub writes the numeric IDs in it)."""
    owner, name = default("github_repo").split("/")
    built = f"repo:{owner}@{default('github_owner_id')}/{name}@{default('github_repo_id')}:ref:refs/heads/main"
    assert built == "repo:Hemanth4994@150212310/MandiMind@1459995228:ref:refs/heads/main"


def test_the_ids_must_be_digits():
    for name in ("github_owner_id", "github_repo_id"):
        block = brace_block(VARIABLES, VARIABLES.index(f'variable "{name}"'))
        assert re.search(r'regex\("\^\[0-9\]\+\$", var\.' + name + r'\)', block)
        assert default(name).isdigit()


def test_the_default_repository_is_an_owner_and_name():
    repo = re.search(r'variable "github_repo".*?default\s*=\s*"([^"]+)"', VARIABLES, re.S).group(1)
    assert re.fullmatch(r"[\w.-]+/[\w.-]+", repo)


def test_the_identity_provider_is_githubs_and_is_skipped_when_the_account_has_one():
    provider = brace_block(OIDC, OIDC.index('resource "aws_iam_openid_connect_provider" "github"'))
    assert 'url            = "https://token.actions.githubusercontent.com"' in provider
    assert 'client_id_list = ["sts.amazonaws.com"]' in provider
    assert re.search(r'count\s*=\s*var\.github_oidc_provider_arn == "" \? 1 : 0', provider)
    assert re.search(r'variable "github_oidc_provider_arn".*?default\s*=\s*""', VARIABLES, re.S)


# ---- what the role may do ----
def actions(sid):
    return re.findall(r'"((?:athena|glue|s3|\w+):[\w*]+)"', re.search(r"actions\s*=\s*\[([^\]]*)\]", statement(sid)).group(1))


def resources(sid):
    return re.findall(r'"([^"]+)"', re.search(r"resources\s*=\s*\[([^\]]*)\]", statement(sid)).group(1))


def test_the_role_uses_only_athena_glue_and_s3_and_no_wildcard_actions():
    every_action = re.findall(r'"(\w+:[\w*]+)"', "\n".join(re.search(r"actions\s*=\s*\[([^\]]*)\]", statement(s)).group(1) for s in SIDS))
    assert {a.split(":")[0] for a in every_action} == {"athena", "glue", "s3"}
    assert not [a for a in every_action if a.endswith(":*")]
    assert not re.search(r'resources\s*=\s*\["\*"\]', POLICY)


def test_the_role_can_change_tables_only_in_the_dbt_database():
    writes = re.compile(r"glue:(Create|Update|Delete|BatchCreate|BatchDelete)\w*")
    for sid in SIDS:
        has_writes = any(writes.fullmatch(a) for a in actions(sid))
        assert has_writes == (sid == "WriteOnlyTheDbtDatabase"), sid
    for r in resources("WriteOnlyTheDbtDatabase"):
        assert r.endswith(":catalog") or "local.dbt_schema" in r, r           # never the database of the source tables
    assert not any("aws_glue_catalog_database" in r for r in resources("WriteOnlyTheDbtDatabase"))


def test_the_role_can_write_files_only_under_dbt_and_athena_results():
    for sid in SIDS:
        writes_s3 = any(a in ("s3:PutObject", "s3:DeleteObject") for a in actions(sid))
        assert writes_s3 == (sid == "WriteDbtTablesAndQueryResults"), sid
    assert resources("WriteDbtTablesAndQueryResults") == ["${aws_s3_bucket.lake.arn}/dbt/*", "${aws_s3_bucket.lake.arn}/athena-results/*"]


def test_the_role_reads_only_the_curated_and_recent_files_and_never_the_raw_lake():
    assert resources("ReadTheCuratedAndRecentFiles") == ["${aws_s3_bucket.lake.arn}/lake_curated/*", "${aws_s3_bucket.lake.arn}/lake_recent/*"]
    assert not re.search(r'/lake/\*|"lake/\*"', POLICY)


def test_listing_the_bucket_is_limited_to_the_four_folders_that_dbt_uses():
    listing = statement("ListOnlyTheFoldersThatDbtUses")
    assert re.search(r'variable\s*=\s*"s3:prefix"', listing)
    assert re.findall(r'"([\w-]+/\*)"', listing) == ["lake_curated/*", "lake_recent/*", "dbt/*", "athena-results/*"]


def test_the_queries_run_only_in_the_workgroup_that_has_the_scan_limit():
    raw = re.search(r"resources\s*=\s*\[([^\]]*)\]", statement("RunQueriesInTheWorkgroup")).group(1).strip()
    assert raw == "aws_athena_workgroup.lake.arn"                          # one resource: the workgroup of this project
    assert PROFILE["work_group"] == re.search(r'resource "aws_athena_workgroup" "lake" \{\s*name\s*=\s*"([^"]+)"', ATHENA).group(1)


def test_the_policy_fits_the_dbt_profile():
    """What the profile writes must be what the policy allows, and the region must be the same."""
    assert PROFILE["schema"] == re.search(r'dbt_schema\s*=\s*"([^"]+)"', OIDC).group(1)
    assert PROFILE["region_name"] == re.search(r'variable "region".*?default\s*=\s*"([^"]+)"', VARIABLES, re.S).group(1)
    folders = {re.search(r"s3://\{\{[^}]+\}\}/([\w-]+)/", PROFILE[k]).group(1) for k in ("s3_staging_dir", "s3_data_dir")}
    assert folders == {"athena-results", "dbt"}
    assert folders == {r.rsplit("/", 2)[-2] for r in resources("WriteDbtTablesAndQueryResults")}


def test_the_role_name_is_kept_out_of_the_plan_text():
    out = brace_block(OUTPUTS, OUTPUTS.index('output "github_dbt_role_arn"'))
    assert re.search(r"sensitive\s*=\s*true", out) and "aws_iam_role.github_dbt.arn" in out


# ---- the workflow ----
def test_the_workflow_runs_only_on_a_schedule_or_by_hand():
    assert set(TRIGGERS) == {"schedule", "workflow_dispatch"}                  # no push and no pull_request
    assert len(TRIGGERS["schedule"]) == 1


def test_the_job_may_ask_for_a_token_and_read_the_repository_and_nothing_else():
    assert WORKFLOW["permissions"] == {"id-token": "write", "contents": "read"}


def test_the_workflow_uses_exactly_two_secrets_and_the_readme_explains_both():
    names = set(re.findall(r"secrets\.(\w+)", WORKFLOW_TEXT))
    assert names == {"AWS_DBT_ROLE_ARN", "LAKE_BUCKET"}
    assert all(name in INFRA_README for name in names)


def test_credentials_come_before_dbt_and_dbt_runs_in_the_dbt_folder():
    steps = WORKFLOW["jobs"]["dbt-build"]["steps"]
    uses = [s.get("uses", "") for s in steps]
    login = next(i for i, u in enumerate(uses) if u.startswith("aws-actions/configure-aws-credentials@"))
    build = next(i for i, s in enumerate(steps) if s.get("run") == "dbt build")
    assert login < build
    assert steps[build]["working-directory"] == "dbt" and steps[build]["env"] == {"LAKE_BUCKET": "${{ secrets.LAKE_BUCKET }}"}
    assert steps[login]["with"]["role-to-assume"] == "${{ secrets.AWS_DBT_ROLE_ARN }}"
    assert steps[login]["with"]["aws-region"] == PROFILE["region_name"]


def test_every_action_is_pinned_to_a_major_version_and_the_job_has_a_time_limit():
    job = WORKFLOW["jobs"]["dbt-build"]
    assert all(re.fullmatch(r"[\w./-]+@v\d+", s["uses"]) for s in job["steps"] if "uses" in s)
    assert 0 < job["timeout-minutes"] <= 60


def test_the_workflow_keeps_no_artifact_because_a_public_repository_shows_it_to_everybody():
    assert "upload-artifact" not in WORKFLOW_TEXT


def test_dbt_starts_at_least_30_minutes_after_the_top_up():
    minute, hour, *rest = TRIGGERS["schedule"][0]["cron"].split()
    assert rest == ["*", "*", "*"] and minute.isdigit() and hour.isdigit()
    dbt_utc = int(hour) * 60 + int(minute)
    topup = re.search(r'variable "topup_schedule".*?default\s*=\s*"cron\((\d+) (\d+) ', VARIABLES, re.S)
    assert re.search(r'variable "topup_timezone".*?default\s*=\s*"Asia/Kolkata"', VARIABLES, re.S)
    topup_utc = (int(topup.group(2)) * 60 + int(topup.group(1)) - (5 * 60 + 30)) % (24 * 60)      # India is UTC+5:30 all year
    assert (dbt_utc - topup_utc) % (24 * 60) >= 30
